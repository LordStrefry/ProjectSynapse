"""Web server: pairing, sessions, scopes, Host/CSRF protection, and the main API flows."""

import json
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from synapse_os.research import ResearchEngine
from synapse_os.research import http as rhttp
from synapse_os.server import create_app
from synapse_os.server.auth import MAX_FAILURES, SCOPES
from synapse_os.util import iso, utcnow
from tests.research_fixtures import Router

BASE = "http://127.0.0.1:8765"
CSRF = {"X-SYNAPSE": "1"}


@pytest.fixture(autouse=True)
def no_rate_limit_waits(monkeypatch):
    monkeypatch.setattr(rhttp, "HOST_INTERVALS", {})
    monkeypatch.setattr(rhttp, "DEFAULT_INTERVAL", 0.0)


@pytest.fixture()
def api(app, tmp_path):
    app.__dict__["research"] = ResearchEngine(app, transport=httpx.MockTransport(Router()))
    web = create_app(app, static_dir=tmp_path / "no-interface")
    with TestClient(web, base_url=BASE) as client:
        yield client


def pair(api, *, scopes=None, kind="bootstrap", name="Test PC") -> dict:
    info = api.app.state.auth.create_pairing_code(kind=kind, scopes=scopes or list(SCOPES))
    r = api.post("/api/auth/pair", json={"code": info["code"], "name": name}, headers=CSRF)
    assert r.status_code == 200, r.text
    api.cookies.clear()  # tests authenticate explicitly with the bearer token
    return {"Authorization": f"Bearer {r.json()['token']}"}


def sse_events(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.split("\n\n"):
        kind, data = None, None
        for line in block.split("\n"):
            if line.startswith("event: "):
                kind = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if kind:
            out.append((kind, data))
    return out


def test_health_is_public_but_everything_else_needs_a_device(api):
    assert api.get("/api/health").json() == {"ok": True, "name": "SYNAPSE"}
    for path in ("/api/status", "/api/notes", "/api/conversations", "/api/memory", "/api/settings"):
        assert api.get(path).status_code == 401, path
    assert api.get("/api/auth/state").json()["paired"] is False
    assert api.get("/api/does-not-exist").status_code in (401, 404)


def test_host_allowlist_blocks_dns_rebinding(api, app):
    assert api.get("/api/health", headers={"Host": "attacker.example"}).status_code == 403
    assert api.get("/api/health", headers={"Host": "localhost:8765"}).status_code == 200
    assert api.get("/api/health", headers={"Host": "100.101.102.103:8765"}).status_code == 200
    assert api.get("/api/health", headers={"Host": "my-pc.tail1234.ts.net"}).status_code == 403
    app.config.server.allowed_hosts = ["my-pc.tail1234.ts.net"]
    assert api.get("/api/health", headers={"Host": "my-pc.tail1234.ts.net"}).status_code == 200


def test_cross_site_requests_are_refused(api):
    info = api.app.state.auth.create_pairing_code(kind="bootstrap")
    body = {"code": info["code"], "name": "x"}
    assert api.post("/api/auth/pair", json=body).status_code == 403, "no X-SYNAPSE header"
    assert api.post("/api/auth/pair", json=body,
                    headers={**CSRF, "Origin": "https://attacker.example"}).status_code == 403
    assert api.post("/api/auth/pair", json=body, headers={**CSRF, "Origin": "null"}).status_code == 403
    ok = api.post("/api/auth/pair", json=body, headers={**CSRF, "Origin": BASE})
    assert ok.status_code == 200
    # The session cookie alone cannot be used for a state-changing request without the header.
    assert "synapse_session" in api.cookies
    assert api.get("/api/auth/me").status_code == 200
    assert api.post("/api/memory/remember", json={"text": "I like maps"}).status_code == 403
    assert api.post("/api/memory/remember", json={"text": "I like maps"}, headers=CSRF).status_code == 200


def test_phone_pairing_scopes_and_revocation(api):
    admin = pair(api)
    code = api.post("/api/devices/pairing-code", json={"label": "iPhone"}, headers=admin).json()
    assert len(code["code"]) == 9 and code["code"][4] == "-" and "#pair=" in code["url"]
    assert "admin" not in code["scopes"]
    r = api.post("/api/auth/pair", json={"code": code["code"].replace("-", "").lower(), "name": "My iPhone",
                                         "kind": "phone"}, headers=CSRF)
    assert r.status_code == 200
    phone = {"Authorization": f"Bearer {r.json()['token']}"}
    api.cookies.clear()
    assert api.get("/api/status", headers=phone).status_code == 200
    assert api.get("/api/settings", headers=phone).status_code == 403
    assert api.get("/api/devices", headers=phone).status_code == 403
    devices = api.get("/api/devices", headers=admin).json()["devices"]
    assert {d["name"] for d in devices} == {"Test PC", "My iPhone"}
    phone_id = next(d["id"] for d in devices if d["name"] == "My iPhone")
    assert api.delete(f"/api/devices/{phone_id}", headers=admin).status_code == 200
    assert api.get("/api/status", headers=phone).status_code == 401
    # Tokens are stored only as hashes.
    token = phone["Authorization"].split()[1]
    assert api.app.state.core.db.scalar("SELECT COUNT(*) FROM devices WHERE token_hash = ?", (token,)) == 0


def test_pairing_codes_are_single_use_and_expire(api, app):
    info = api.app.state.auth.create_pairing_code()
    assert api.post("/api/auth/pair", json={"code": info["code"]}, headers=CSRF).status_code == 200
    assert api.post("/api/auth/pair", json={"code": info["code"]}, headers=CSRF).status_code == 401
    info = api.app.state.auth.create_pairing_code()
    app.db.execute("UPDATE pairing_codes SET expires = ? WHERE used = 0", (iso(utcnow() - timedelta(minutes=1)),))
    assert api.post("/api/auth/pair", json={"code": info["code"]}, headers=CSRF).status_code == 401


def test_guessing_pairing_codes_locks_pairing(api):
    good = api.app.state.auth.create_pairing_code()
    for i in range(MAX_FAILURES):
        r = api.post("/api/auth/pair", json={"code": f"WRONG{i:03d}"}, headers=CSRF)
        assert r.status_code == 401
    assert api.post("/api/auth/pair", json={"code": good["code"]}, headers=CSRF).status_code == 429
    assert api.get("/api/auth/state").json()["pairing_locked_seconds"] > 0


def test_security_headers_and_size_limits(api):
    admin = pair(api)
    r = api.get("/api/status", headers=admin)
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "no-store"
    assert r.headers["referrer-policy"] == "no-referrer"
    big = "x" * (5 * 1024 * 1024)
    assert api.post("/api/memory/remember", content=big, headers={**admin, "Content-Type": "application/json"}
                    ).status_code == 413


def test_status_reports_real_numbers(api, app):
    admin = pair(api)
    before = api.get("/api/status", headers=admin).json()
    assert before["knowledge"]["notes"] == app.db.scalar("SELECT COUNT(*) FROM notes")
    api.post("/api/notes", json={"title": "Wolbachia", "type": "concept", "body": "An endosymbiont."}, headers=admin)
    after = api.get("/api/status", headers=admin).json()
    assert after["knowledge"]["notes"] == before["knowledge"]["notes"] + 1
    assert after["cost"]["zero_cost_mode"] is True
    names = {p["name"] for p in after["intelligence"]["providers"]}
    assert {"extractive", "ollama", "claude_code", "anthropic_api"} <= names


def test_activity_lists_recent_notes_and_public_research(api, app):
    admin = pair(api)
    api.post("/api/notes", json={"title": "Wolbachia", "type": "concept", "body": "An endosymbiont."}, headers=admin)
    for sid, question, private in (("rs_pub", "Does Wolbachia block dengue?", 0), ("rs_priv", "(private question)", 1)):
        app.db.execute("INSERT INTO research_sessions(id, question, mode, status, created, finished, private) "
                       "VALUES(?,?,?,?,?,?,?)", (sid, question, "standard", "done", iso(), iso(), private))
    r = api.get("/api/activity", headers=admin)
    assert r.status_code == 200
    data = r.json()
    assert data["recent_notes"][0]["title"] == "Wolbachia"
    assert [s["id"] for s in data["research_sessions"]] == ["rs_pub"]
    assert data["research_sessions"][0]["question"] == "Does Wolbachia block dengue?"


def test_ask_streams_every_step(api):
    admin = pair(api)
    r = api.post("/api/ask", json={"question": "What is antibody-dependent enhancement in dengue?", "research": True},
                 headers=admin)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    events = sse_events(r.text)
    kinds = [k for k, _ in events]
    assert "step" in kinds and kinds[-1] == "done"
    done = events[-1][1]
    assert done["answer"] and done["provider"]["provider"] == "extractive"
    assert done["research"]["performed"] and done["sources"]
    steps = {s["key"]: s["status"] for s in done["steps"]}
    assert steps["research"] == "done" and steps["integrate"] == "done"
    cid = done["conversation"]["id"]
    conv = api.get(f"/api/conversations/{cid}", headers=admin).json()
    assert [m["role"] for m in conv["messages"]] == ["user", "assistant"]
    assert api.delete(f"/api/conversations/{cid}", headers=admin).status_code == 200
    assert api.get(f"/api/conversations/{cid}", headers=admin).status_code == 404


def test_ask_validation_and_json_mode(api):
    admin = pair(api)
    assert api.post("/api/ask", json={"question": "x", "agent": "nobody"}, headers=admin).status_code == 400
    assert api.post("/api/ask", json={"question": "x", "mode": "telepathy"}, headers=admin).status_code == 400
    r = api.post("/api/ask", json={"question": "Remember that I prefer short answers", "stream": False}, headers=admin)
    assert r.status_code == 200 and r.json()["memory_suggestions"][0]["text"] == "I prefer short answers"
    r = api.post("/api/ask", json={"question": "hello?", "conversation_id": "cnv_missing", "stream": False}, headers=admin)
    assert r.status_code == 404


def test_note_editing_detects_obsidian_conflicts(api, app):
    admin = pair(api)
    created = api.post("/api/notes", json={"title": "Extremophiles", "type": "concept", "body": "Life at the limits.",
                                           "domain": "astrobiology", "tags": ["microbes"]}, headers=admin).json()
    note = api.get(f"/api/notes/{created['id']}", headers=admin).json()
    assert "Life at the limits." in note["text"] and note["note"]["domain"] == "astrobiology"
    edited = note["text"].replace("Life at the limits.", "Organisms thriving in extreme conditions.")
    ok = api.put(f"/api/notes/{created['id']}", json={"text": edited, "expected_hash": note["hash"]}, headers=admin)
    assert ok.status_code == 200
    # Someone edits the same note in Obsidian; the stale editor must not overwrite it.
    path = app.config.vault_path / created["path"]
    path.write_text(path.read_text(encoding="utf-8") + "\nAdded in Obsidian.\n", encoding="utf-8")
    stale = api.put(f"/api/notes/{created['id']}", json={"text": edited + "\nmine", "expected_hash": ok.json()["hash"]},
                    headers=admin)
    assert stale.status_code == 409 and "Added in Obsidian." in stale.json()["current_text"]
    assert "Added in Obsidian." in path.read_text(encoding="utf-8")
    history = api.get(f"/api/notes/{created['id']}", headers=admin).json()["history"]
    assert history, "earlier versions are kept"
    restored = api.post(f"/api/notes/{created['id']}/restore", json={"version": history[-1]["version"]}, headers=admin)
    assert restored.status_code == 200
    listed = api.get("/api/notes", params={"domain": "astrobiology"}, headers=admin).json()
    assert [n["title"] for n in listed["notes"]] == ["Extremophiles"]
    found = api.get("/api/search", params={"q": "extremophiles"}, headers=admin).json()
    assert found["results"][0]["id"] == created["id"] and found["results"][0]["reasons"]


def test_attachment_paths_cannot_escape_the_vault(api, app):
    admin = pair(api)
    assert api.get("/api/vault-file", params={"path": "../../etc/passwd"}, headers=admin).status_code == 400
    note = app.db.one("SELECT path FROM notes LIMIT 1")["path"]
    assert api.get("/api/vault-file", params={"path": note}, headers=admin).status_code == 404, "notes are not files"
    (app.config.vault_path / "12 - Attachments").mkdir(exist_ok=True)
    (app.config.vault_path / "12 - Attachments" / "chart.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    r = api.get("/api/vault-file", params={"path": "12 - Attachments/chart.png"}, headers=admin)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"


def test_cost_relevant_settings_need_confirmation(api, app):
    admin = pair(api)
    r = api.patch("/api/settings", json={"changes": {"cost.zero_cost_mode": False}}, headers=admin)
    assert r.status_code == 409 and r.json()["confirm_required"]
    assert app.config.cost.zero_cost_mode is True
    token = r.json()["confirm_token"]
    wrong = api.patch("/api/settings", json={"changes": {"cost.zero_cost_mode": False,
                                                         "cost.metered_monthly_budget_usd": 50},
                                             "confirm_token": token}, headers=admin)
    assert wrong.status_code == 409, "a confirmation only covers the exact change it was issued for"
    replay = api.patch("/api/settings", json={"changes": {"cost.zero_cost_mode": False}, "confirm_token": token},
                       headers=admin)
    assert replay.status_code == 409, "a confirmation token is single-use, even when misused"
    token = api.patch("/api/settings", json={"changes": {"cost.zero_cost_mode": False}}, headers=admin).json()["confirm_token"]
    r = api.patch("/api/settings", json={"changes": {"cost.zero_cost_mode": False}, "confirm_token": token}, headers=admin)
    assert r.status_code == 200 and app.config.cost.zero_cost_mode is False
    assert api.patch("/api/settings", json={"changes": {"server.host": "0.0.0.0"}}, headers=admin).status_code == 403
    assert api.patch("/api/settings", json={"changes": {"ui.reduced_motion": True}}, headers=admin).status_code == 200
    assert app.paths.config_file.exists()


def test_memory_and_review_api(api):
    pair(api)  # a full-scope device exists; the phone below is paired with the default, narrower scopes
    phone_code = api.app.state.auth.create_pairing_code()
    phone = {"Authorization": "Bearer " + api.post("/api/auth/pair", json={"code": phone_code["code"]},
                                                     headers=CSRF).json()["token"]}
    api.cookies.clear()
    m = api.post("/api/memory/remember", json={"text": "I am studying vector-borne diseases"}, headers=phone).json()
    assert m["created"]
    listed = api.get("/api/memory", params={"kind": "personal"}, headers=phone).json()
    assert [x["text"] for x in listed["memories"]] == ["I am studying vector-borne diseases"]
    denied = api.post("/api/memory/forget", json={"target": m["id"], "permanent": True}, headers=phone)
    assert denied.status_code == 403
    assert api.post("/api/memory/forget", json={"target": m["id"]}, headers=phone).status_code == 200
    assert api.get("/api/memory", params={"kind": "personal"}, headers=phone).json()["memories"] == []
    assert api.get("/api/review", headers=phone).status_code == 200
