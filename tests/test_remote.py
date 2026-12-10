"""Access from other devices through Tailscale: reading Tailscale's state, trusting this computer's tailnet name,
the address put in pairing codes, the origin check behind Tailscale Serve, and `synapse remote`.

The JSON below follows the layout of `tailscale status --json` (ipnstate.Status) and `tailscale serve status
--json` (ipn.ServeConfig). Only the fields SYNAPSE reads are included. No test runs the real `tailscale` program:
the command-line tests use a fake one on PATH.
"""

from __future__ import annotations

import json
import os
import stat
import sys

import pytest
from fastapi.testclient import TestClient

from synapse_os.remote import (RemoteMonitor, RemoteStatus, _loopback_target, detect, enable_serve, find_tailscale,
                               parse_serve)
from synapse_os.server import create_app
from tests.test_server import BASE, CSRF, pair

NAME = "desktop.tail1234.ts.net"
PORT = 8765


def status_json(*, state="Running", certs=True, magic=True, peers=True) -> dict:
    data = {
        "Version": "1.90.4-t1234abcd",
        "BackendState": state,
        "Self": {"HostName": "desktop", "DNSName": NAME + ".", "OS": "windows",
                 "TailscaleIPs": ["100.101.102.103", "fd7a:115c:a1e0::1"], "Online": True},
        "MagicDNSSuffix": "tail1234.ts.net",
        "CurrentTailnet": {"MagicDNSSuffix": "tail1234.ts.net", "MagicDNSEnabled": magic},
        "Peer": {},
        "User": {"1": {"LoginName": "someone@example.com", "DisplayName": "Someone"}},
    }
    if certs:
        data["CertDomains"] = [NAME]
    if peers:
        data["Peer"] = {
            "nodekey:a": {"HostName": "iphone", "DNSName": "iphone.tail1234.ts.net.", "OS": "iOS", "Online": True},
            "nodekey:b": {"HostName": "zephyrus", "DNSName": "zephyrus.tail1234.ts.net.", "OS": "windows",
                          "Online": False},
            "nodekey:c": {"HostName": "surface", "DNSName": "surface.tail1234.ts.net.", "OS": "windows", "Online": True},
        }
    return data


def serve_json(target=f"http://127.0.0.1:{PORT}", *, path="/", funnel=False) -> dict:
    data = {"TCP": {"443": {"HTTPS": True}},
            "Web": {f"{NAME}:443": {"Handlers": {path: {"Proxy": target}}}}}
    if funnel:
        data["AllowFunnel"] = {f"{NAME}:443": True}
    return data


def fake_runner(status: dict | None, serve: dict | None, calls: list | None = None):
    def run(args, timeout):
        if calls is not None:
            calls.append(list(args))
        if args[:2] == ["status", "--json"]:
            return 0, json.dumps(status or {}), ""
        if args[:3] == ["serve", "status", "--json"]:
            return 0, json.dumps(serve or {}), ""
        if args[:2] == ["serve", "--bg"]:
            return 0, f"Available within your tailnet:\n\nhttps://{NAME}/\n|-- proxy http://127.0.0.1:{args[2]}\n", ""
        return 1, "", "unexpected command"

    return run


def reading(status=None, serve=None, port=PORT) -> RemoteStatus:
    return detect(port, runner=fake_runner(status if status is not None else status_json(),
                                           serve if serve is not None else serve_json()))


# ---------------------------------------------------------------------------------------------- reading the state
def test_a_working_setup_gives_the_address_for_other_devices():
    s = reading()
    assert s.installed and s.running and s.dns_name == NAME and s.ipv4 == "100.101.102.103"
    assert s.https is True and s.magic_dns is True
    assert s.url == f"https://{NAME}"
    assert s.problems() == []
    assert s.summary() == f"Your other devices can reach SYNAPSE at https://{NAME}"
    assert s.trusted_hosts() == {NAME}
    names = [(d["name"], d["online"]) for d in s.devices]
    # this computer first, then online devices before offline ones
    assert names == [("desktop", True), ("iphone", True), ("surface", True), ("zephyrus", False)]
    view = s.as_dict()
    assert view["ok"] is True and view["serve_command"] == f"tailscale serve --bg {PORT}"
    assert "someone@example.com" not in json.dumps(view)  # account details are never kept


@pytest.mark.parametrize("status,serve,key", [
    (None, None, "install"),
    (status_json(state="NeedsLogin"), {}, "login"),
    (status_json(state="Stopped"), {}, "stopped"),
    (status_json(certs=False), serve_json(), "https"),
    (status_json(magic=False), serve_json(), "magicdns"),
    (status_json(), {}, "serve"),
    (status_json(), serve_json("http://127.0.0.1:3000"), "serve-port"),
    (status_json(), serve_json(path="/synapse"), "serve-path"),
    (status_json(), serve_json(funnel=True), "funnel"),
])
def test_each_problem_says_what_to_do(status, serve, key):
    if status is None:
        s = RemoteStatus(port=PORT)  # not installed
    else:
        s = detect(PORT, runner=fake_runner(status, serve))
    problems = {p["key"]: p for p in s.problems()}
    assert key in problems, s.problems()
    assert problems[key]["fix"]
    if key in ("serve", "serve-port", "serve-path"):
        assert f"tailscale serve --bg {PORT}" in problems[key]["fix"]
    if key == "funnel":
        assert problems[key]["severity"] == "critical" and "public internet" in problems[key]["text"]
        assert not s.as_dict()["ok"]


def test_serve_targets_that_mean_synapse():
    for target in (f"http://127.0.0.1:{PORT}", f"localhost:{PORT}", str(PORT), f"http://[::1]:{PORT}",
                   f"http://localhost:{PORT}/"):
        assert _loopback_target(target, PORT), target
    for target in ("http://127.0.0.1:3000", f"http://192.168.1.5:{PORT}", "https+insecure://localhost:8443", "", "x"):
        assert not _loopback_target(target, PORT), target


def test_serve_started_in_the_foreground_is_understood():
    data = {"Foreground": {"session-1": serve_json(f"localhost:{PORT}")}}
    serve = parse_serve(data, PORT)
    assert serve["forwards_here"] and serve["url"] == f"https://{NAME}" and serve["hosts"] == [NAME]
    other_port = parse_serve({"Web": {f"{NAME}:8443": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{PORT}"}}}}},
                             PORT)
    assert other_port["url"] == f"https://{NAME}:8443"


def test_detect_runs_only_read_only_commands_and_survives_failures():
    calls: list = []
    detect(PORT, runner=fake_runner(status_json(), serve_json(), calls))
    assert calls == [["status", "--json"], ["serve", "status", "--json"]]

    def broken(args, timeout):
        raise OSError("no such program")

    s = detect(PORT, runner=broken)
    assert s.installed and not s.running and s.error
    s = detect(PORT, runner=lambda args, timeout: (1, "", "failed to connect to local tailscaled"))
    assert not s.running and "tailscaled" in s.error
    assert s.problems()[0]["key"] == "stopped"
    # serve status that is not JSON (an old version printing text) means "not set up", not a crash
    s = detect(PORT, runner=lambda args, timeout: (0, json.dumps(status_json()), "") if args[0] == "status"
               else (0, "No serve config", ""))
    assert s.running and not s.serve["configured"]


def test_enable_serve_runs_serve_in_the_background_and_never_funnel():
    calls: list = []
    ok, out = enable_serve(PORT, runner=fake_runner(status_json(), serve_json(), calls))
    assert ok and NAME in out
    assert calls == [["serve", "--bg", str(PORT)]]
    assert not any("funnel" in " ".join(c) for c in calls)
    denied = enable_serve(PORT, runner=lambda args, timeout: (1, "", "Access denied: serve config denied"))
    assert denied[0] is False and "administrator" in denied[1]
    old = enable_serve(PORT, runner=lambda args, timeout: (2, "", "flag provided but not defined: -bg"))
    assert old[0] is False and "Update Tailscale" in old[1]


def test_tailscale_is_found_where_the_windows_installer_puts_it(tmp_path, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    exe = tmp_path / "Tailscale" / "tailscale.exe"
    exe.parent.mkdir()
    exe.write_text("")
    assert find_tailscale(system="windows", environ={"ProgramFiles": str(tmp_path)}) == str(exe)
    assert find_tailscale(system="windows", environ={}) is None


def test_the_monitor_answers_from_its_cache():
    calls: list = []

    def detector(port):
        calls.append(port)
        return reading()

    monitor = RemoteMonitor(lambda: PORT, detector=detector)
    assert monitor.trusted_hosts() == set() and monitor.cached() is None  # never read during a request
    monitor.refresh()
    assert monitor.trusted_hosts() == {NAME}
    monitor.get()
    monitor.get()
    assert calls == [PORT]


# ---------------------------------------------------------------------------------------------- the server
def serving(app, status=None, serve=None):
    s = reading(status, serve)
    app.__dict__["remote"] = RemoteMonitor(lambda: PORT, detector=lambda port: s)
    app.remote.refresh()
    return s


@pytest.fixture()
def web(app, tmp_path):
    return create_app(app, static_dir=tmp_path / "no-interface")


def test_requests_for_this_computers_tailnet_name_are_accepted(app, web):
    with TestClient(web, base_url=BASE) as api:
        assert api.get("/api/health", headers={"Host": NAME}).status_code == 403  # Tailscale not seen yet
        r = api.get("/api/health", headers={"Host": NAME})
        assert "Tailscale address" in r.json()["error"]
        serving(app)
        assert api.get("/api/health", headers={"Host": NAME}).status_code == 200
        assert api.get("/api/health", headers={"Host": NAME + "."}).status_code == 200
        # another device's name, or any other ts.net name, is not this computer
        assert api.get("/api/health", headers={"Host": "iphone.tail1234.ts.net"}).status_code == 403
        assert api.get("/api/health", headers={"Host": "evil.example"}).status_code == 403
        app.config.server.trust_tailscale_name = False
        assert api.get("/api/health", headers={"Host": NAME}).status_code == 403


def test_a_phone_through_tailscale_serve_can_pair_and_post(app, web):
    serving(app)
    with TestClient(web, base_url=f"https://{NAME}") as phone:
        code = phone.app.state.auth.create_pairing_code(scopes=["read", "write", "ask"], label="iPhone")
        r = phone.post("/api/auth/pair", json={"code": code["code"], "name": "iPhone"},
                       headers={**CSRF, "Origin": f"https://{NAME}"})
        assert r.status_code == 200, r.text
        assert "secure" in r.headers["set-cookie"].lower()
        r = phone.post("/api/auth/pair", json={"code": "WRONG-CODE"}, headers={**CSRF, "Origin": "https://evil.example"})
        assert r.status_code == 403 and "Cross-origin" in r.json()["error"]


def test_behind_a_local_proxy_the_forwarded_address_counts_for_the_origin_check(app, web):
    serving(app)
    headers = {**CSRF, "Origin": f"https://{NAME}", "X-Forwarded-Host": NAME, "X-Forwarded-Proto": "https"}
    with TestClient(web, base_url=BASE, client=("127.0.0.1", 50123)) as proxy:
        code = proxy.app.state.auth.create_pairing_code(scopes=["read"], label="Tablet")
        r = proxy.post("/api/auth/pair", json={"code": code["code"], "name": "Tablet"}, headers=headers)
        assert r.status_code == 200, r.text
        assert "secure" in r.headers["set-cookie"].lower()
        # the forwarded name must itself be one SYNAPSE accepts
        bad = {**headers, "Origin": "https://evil.example", "X-Forwarded-Host": "evil.example"}
        assert proxy.post("/api/auth/pair", json={"code": "X"}, headers=bad).status_code == 403
    # Tailscale Serve that keeps the Host header: plain HTTP from this computer, marked as HTTPS by the proxy
    with TestClient(web, base_url=f"http://{NAME}", client=("127.0.0.1", 50124)) as served:
        code = served.app.state.auth.create_pairing_code(scopes=["read"], label="Laptop")
        r = served.post("/api/auth/pair", json={"code": code["code"], "name": "Laptop"},
                        headers={**CSRF, "Origin": f"https://{NAME}", "X-Forwarded-Proto": "https"})
        assert r.status_code == 200, r.text
        assert "secure" in r.headers["set-cookie"].lower()
    # and only a connection from this computer may claim a forwarded address
    with TestClient(web, base_url=BASE, client=("100.64.0.9", 50123)) as remote:
        assert remote.post("/api/auth/pair", json={"code": "X"}, headers=headers).status_code == 403


def test_pairing_codes_point_other_devices_at_the_https_tailnet_address(app, web):
    with TestClient(web, base_url=BASE) as api:
        token = pair(api)
        local = api.post("/api/devices/pairing-code", json={"label": "Phone"}, headers={**token, **CSRF}).json()
        assert local["base_url"] == BASE and local["access"] == "local"
        serving(app)
        info = api.post("/api/devices/pairing-code", json={"label": "Phone"}, headers={**token, **CSRF}).json()
        assert info["base_url"] == f"https://{NAME}" and info["access"] == "tailscale" and info["secure"]
        assert info["url"].startswith(f"https://{NAME}/#pair=")
        # opened through Serve itself: the address in use, with https even though SYNAPSE sees plain http
        via = api.post("/api/devices/pairing-code", json={"label": "Laptop"},
                       headers={**token, **CSRF, "Host": NAME, "Origin": f"https://{NAME}"}).json()
        assert via["base_url"] == f"https://{NAME}" and via["access"] == "this-address"
        app.config.server.public_base_url = "https://pinned.tail1234.ts.net"
        pinned = api.post("/api/devices/pairing-code", json={}, headers={**token, **CSRF}).json()
        assert pinned["base_url"] == "https://pinned.tail1234.ts.net" and pinned["access"] == "configured"


def test_remote_status_endpoint_needs_admin_and_lists_problems(app, web):
    serving(app, serve={})
    with TestClient(web, base_url=BASE) as api:
        admin = pair(api)
        phone = pair(api, scopes=["read", "write"], kind="device", name="Phone")
        assert api.get("/api/system/remote", headers=phone).status_code == 403
        data = api.get("/api/system/remote", headers=admin).json()
        assert data["running"] and not data["ok"] and data["problems"][0]["key"] == "serve"
        assert [d["name"] for d in data["devices"]][:2] == ["desktop", "iphone"]
        assert data["this_device"]["access"] == "local"
        serving(app)
        data = api.post("/api/system/remote/refresh", headers={**admin, **CSRF}).json()
        assert data["ok"] and data["url"] == f"https://{NAME}"


# ---------------------------------------------------------------------------------------------- the command line
def fake_tailscale(tmp_path, monkeypatch, status: dict, serve: dict):
    """A stand-in `tailscale` program on PATH that answers from files and records how it was called."""
    folder = tmp_path / "fakebin"
    folder.mkdir()
    (folder / "status.json").write_text(json.dumps(status))
    (folder / "serve.json").write_text(json.dumps(serve))
    log = folder / "calls.log"
    script = folder / "tailscale"
    script.write_text(f"""#!{sys.executable}
import sys, pathlib
here = pathlib.Path({str(folder)!r})
args = sys.argv[1:]
with open(here / "calls.log", "a") as f:
    f.write(" ".join(args) + "\\n")
if args[:2] == ["status", "--json"]:
    print((here / "status.json").read_text())
elif args[:3] == ["serve", "status", "--json"]:
    print((here / "serve.json").read_text())
elif args[:2] == ["serve", "--bg"]:
    import json
    (here / "serve.json").write_text(json.dumps({{"Web": {{"{NAME}:443": {{"Handlers": {{"/": {{"Proxy":
        "http://127.0.0.1:" + args[2]}}}}}}}}}}))
    print("Available within your tailnet: https://{NAME}/")
else:
    sys.exit(3)
""")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(folder) + os.pathsep + os.environ.get("PATH", ""))
    return log


@pytest.mark.skipif(os.name == "nt", reason="the fake program is a POSIX script")
def test_synapse_remote_checks_and_sets_up_serve_with_a_fake_tailscale(app, tmp_path, monkeypatch, capsys):
    from synapse_os.cli import main
    from synapse_os.config import save_config

    save_config(app.paths, app.config)
    home = str(app.paths.home)
    log = fake_tailscale(tmp_path, monkeypatch, status_json(), {})
    assert main(["--home", home, "remote", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["running"] and data["problems"][0]["key"] == "serve" and data["url"] is None

    assert main(["--home", home, "remote", "--serve", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "Tailscale Serve is set up." in out and f"https://{NAME}" in out and "iphone" in out
    calls = log.read_text().splitlines()
    assert f"serve --bg {app.config.server.port}" in calls
    assert not any("funnel" in c for c in calls)

    assert main(["--home", home, "remote", "--apply"]) == 0
    from synapse_os.config import load_config

    saved = load_config(app.paths)
    assert saved.server.public_base_url == f"https://{NAME}" and NAME in saved.server.allowed_hosts
