"""Reaching SYNAPSE from your other devices through Tailscale: what is set up, what is missing, which address to use.

SYNAPSE listens on 127.0.0.1 only. Your phone, tablet and other computers reach it through *Tailscale Serve*, which
gives this computer an HTTPS address inside your private tailnet (``https://<computer>.<tailnet>.ts.net``) and
forwards it to SYNAPSE. Nothing is reachable from the public internet unless *Tailscale Funnel* is switched on for
that address, which SYNAPSE reports as a problem.

Everything here only reads Tailscale's state (``tailscale status --json`` and ``tailscale serve status --json``)
except :func:`enable_serve`, which runs ``tailscale serve --bg <port>`` and is called only when you ask for it
(``synapse remote --serve``). Tailscale's account details (login names, e-mail addresses) are never read into
SYNAPSE's records: only device names, operating systems and online state are kept, in memory.
"""

from __future__ import annotations

import ipaddress
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from .util import iso

TIMEOUT = 6.0
SERVE_TIMEOUT = 40.0
CACHE_SECONDS = 120.0
LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1"}

Runner = Callable[[list[str], float], "tuple[int, str, str]"]


# ---------------------------------------------------------------------------------------------- the command
def find_tailscale(*, system: str | None = None, environ: dict | None = None) -> str | None:
    """The Tailscale command-line program, also where installers put it without adding it to PATH."""
    exe = shutil.which("tailscale")
    if exe:
        return exe
    system = system or ("windows" if os.name == "nt" else sys.platform)
    environ = os.environ if environ is None else environ
    candidates: list[Path] = []
    if system == "windows":
        for var in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
            base = environ.get(var)
            if base:
                candidates.append(Path(base) / "Tailscale" / "tailscale.exe")
    elif system == "darwin":
        candidates += [Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale"),
                       Path("/opt/homebrew/bin/tailscale"), Path("/usr/local/bin/tailscale")]
    else:
        candidates += [Path("/usr/bin/tailscale"), Path("/usr/local/bin/tailscale"), Path("/usr/sbin/tailscale")]
    for path in candidates:
        if path.is_file():
            return str(path)
    return None


def _subprocess_runner(exe: str) -> Runner:
    def run(args: list[str], timeout: float) -> tuple[int, str, str]:
        proc = subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout, encoding="utf-8",
                              errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return proc.returncode, proc.stdout or "", proc.stderr or ""

    return run


# ---------------------------------------------------------------------------------------------- reading the state
@dataclass
class RemoteStatus:
    """What Tailscale says about this computer, and what that means for your other devices."""

    port: int
    installed: bool = False
    running: bool = False
    state: str = ""                       # Tailscale's BackendState, e.g. Running, NeedsLogin, Stopped
    version: str = ""
    dns_name: str = ""                    # this computer's MagicDNS name, without the trailing dot
    ipv4: str | None = None
    magic_dns: bool | None = None
    https: bool | None = None             # HTTPS certificates enabled for the tailnet
    cert_domains: list[str] = field(default_factory=list)
    serve: dict = field(default_factory=dict)
    devices: list[dict] = field(default_factory=list)
    error: str | None = None
    checked: str = ""

    # ------------------------------------------------------------------ derived
    @property
    def url(self) -> str | None:
        """The HTTPS address your other devices should open, when Tailscale Serve forwards it to SYNAPSE."""
        return self.serve.get("url") if self.serve.get("forwards_here") else None

    def trusted_hosts(self) -> set[str]:
        """Host names that are this computer inside your tailnet (accepted without listing them in the settings)."""
        if not self.running:
            return set()
        names = {self.dns_name, *self.cert_domains, *self.serve.get("hosts", [])}
        return {n.lower().rstrip(".") for n in names if n and not _is_ip(n)}

    def problems(self) -> list[dict]:
        """What stops your other devices from reaching SYNAPSE, each with what to do (empty when all is well)."""
        port = self.port
        out: list[dict] = []

        def add(key: str, text: str, fix: str, severity: str = "warning") -> None:
            out.append({"key": key, "text": text, "fix": fix, "severity": severity})

        if self.serve.get("funnel"):
            add("funnel", "Tailscale Funnel is publishing SYNAPSE on the public internet.",
                "Turn Funnel off for this address (in the Tailscale app, or run: tailscale funnel reset). Paired-device "
                "sign-in still protects SYNAPSE, but it should not be reachable from outside your tailnet.", "critical")
        if not self.installed:
            add("install", "Tailscale is not installed on this computer.",
                "Install Tailscale (free personal plan) on this computer and on each device you want to use, and sign "
                "in to the same account on all of them.")
            return out
        if not self.running:
            if self.state in ("NeedsLogin", "NeedsMachineAuth"):
                add("login", "Tailscale is installed but not signed in.", "Open Tailscale on this computer and sign in.")
            else:
                add("stopped", "Tailscale is not connected" + (f" ({self.state})." if self.state else "."),
                    "Open Tailscale on this computer and connect.")
            return out
        if not self.dns_name or self.magic_dns is False:
            add("magicdns", "MagicDNS is off, so this computer has no private name.",
                "In the Tailscale admin console, open DNS and enable MagicDNS.")
        if self.https is False:
            add("https", "HTTPS certificates are off for your tailnet.",
                "In the Tailscale admin console, open DNS and enable HTTPS certificates. Phones need HTTPS to install "
                "the app, to work offline and to use the microphone.")
        if not self.serve.get("configured"):
            add("serve", "Tailscale Serve is not set up, so other devices cannot reach SYNAPSE yet.",
                f"Run `synapse remote --serve` (or: tailscale serve --bg {port}).")
        elif not self.serve.get("forwards_here"):
            other = ", ".join(self.serve.get("targets") or []) or "something else"
            add("serve-port", f"Tailscale Serve forwards to {other}, not to SYNAPSE on port {port}.",
                f"Run `synapse remote --serve` (or: tailscale serve --bg {port}).")
        elif self.serve.get("subpath"):
            add("serve-path", f"Tailscale Serve forwards only the path {self.serve['subpath']} to SYNAPSE.",
                f"SYNAPSE needs the whole address. Run: tailscale serve --bg {port}")
        return out

    def summary(self) -> str:
        if self.url and not any(p["severity"] == "critical" for p in self.problems()):
            return f"Your other devices can reach SYNAPSE at {self.url}"
        problems = self.problems()
        return problems[0]["text"] if problems else "Not checked yet."

    def as_dict(self) -> dict:
        problems = self.problems()
        return {
            "port": self.port, "installed": self.installed, "running": self.running, "state": self.state,
            "version": self.version, "dns_name": self.dns_name, "ipv4": self.ipv4, "magic_dns": self.magic_dns,
            "https": self.https, "serve": self.serve, "url": self.url, "devices": self.devices,
            "problems": problems, "ok": bool(self.url) and not problems, "summary": self.summary(),
            "error": self.error, "checked": self.checked,
            "serve_command": f"tailscale serve --bg {self.port}",
        }


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value.strip("[]"))
        return True
    except ValueError:
        return False


def _loopback_target(target: str, port: int) -> bool:
    """Whether a Tailscale Serve proxy target is SYNAPSE on this computer (``http://127.0.0.1:8765`` and the like)."""
    text = target.strip()
    if text.isdigit():
        return int(text) == port
    if "://" not in text:
        text = "http://" + text
    try:
        parts = urlsplit(text)
        host, target_port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        return False
    return host in LOOPBACK_NAMES | {"0.0.0.0"} and target_port == port and parts.scheme in ("http", "https")


def parse_status(data: dict, status: RemoteStatus) -> RemoteStatus:
    """Fill ``status`` from the JSON of ``tailscale status --json``."""
    me = data.get("Self") or {}
    status.state = str(data.get("BackendState") or "")
    status.running = status.state == "Running"
    status.version = str(data.get("Version") or "")[:40]
    status.dns_name = str(me.get("DNSName") or "").rstrip(".").lower()
    ips = me.get("TailscaleIPs") or []
    status.ipv4 = next((ip for ip in ips if "." in ip), None)
    tailnet = data.get("CurrentTailnet") or {}
    if "MagicDNSEnabled" in tailnet:
        status.magic_dns = bool(tailnet.get("MagicDNSEnabled"))
    certs = data.get("CertDomains")
    status.cert_domains = [str(c).rstrip(".").lower() for c in certs or []]
    if status.running:
        # CertDomains is listed only when HTTPS certificates are enabled for the tailnet.
        status.https = bool(status.cert_domains)
    devices = [{"name": str(me.get("HostName") or status.dns_name.split(".")[0] or "this computer")[:60],
                "os": str(me.get("OS") or "")[:20], "online": True, "this": True,
                "dns_name": status.dns_name}] if me else []
    for peer in (data.get("Peer") or {}).values():
        if not isinstance(peer, dict):
            continue
        dns = str(peer.get("DNSName") or "").rstrip(".").lower()
        devices.append({"name": str(peer.get("HostName") or dns.split(".")[0] or "device")[:60],
                        "os": str(peer.get("OS") or "")[:20], "online": bool(peer.get("Online")), "this": False,
                        "dns_name": dns, "shared": bool(peer.get("ShareeNode"))})
    devices[1:] = sorted(devices[1:], key=lambda d: (not d["online"], d["name"].lower()))
    status.devices = devices[:60]
    return status


def parse_serve(data: dict, port: int) -> dict:
    """What Tailscale Serve is doing, from ``tailscale serve status --json`` (any of its known layouts)."""
    configs = [data] if isinstance(data, dict) else []
    for nested in ("Foreground", "Services"):
        for value in ((data or {}).get(nested) or {}).values() if isinstance(data, dict) else []:
            if isinstance(value, dict):
                configs.append(value)
    targets: list[str] = []
    hosts: list[str] = []
    found: dict = {}
    funnel = False
    for cfg in configs:
        allow_funnel = cfg.get("AllowFunnel") or {}
        for hostport, web in (cfg.get("Web") or {}).items():
            hostport = str(hostport)
            host, sep, web_port = hostport.rpartition(":")
            if not sep:
                host, web_port = hostport, ""
            here = False
            for path, handler in ((web or {}).get("Handlers") or {}).items():
                proxy = handler.get("Proxy") if isinstance(handler, dict) else None
                if not proxy:
                    continue
                targets.append(str(proxy))
                if _loopback_target(str(proxy), port):
                    here = True
                    if not found:
                        url = f"https://{host}" + ("" if web_port in ("", "443") else f":{web_port}")
                        found = {"url": url, "path": path}
            if here:
                hosts.append(host.lower())
                funnel = funnel or bool(allow_funnel.get(hostport))
    return {
        "configured": bool(targets),
        "forwards_here": bool(found),
        "url": found.get("url"),
        "hosts": hosts,
        "subpath": found.get("path") if found and found.get("path") not in ("/", "", None) else None,
        "targets": sorted(set(targets))[:6],
        "funnel": funnel,
    }


def detect(port: int, *, runner: Runner | None = None, exe: str | None = None) -> RemoteStatus:
    """Read Tailscale's state now (two quick, read-only commands)."""
    status = RemoteStatus(port=port, checked=iso())
    if runner is None:
        exe = exe or find_tailscale()
        if not exe:
            return status
        runner = _subprocess_runner(exe)
    status.installed = True
    try:
        code, out, err = runner(["status", "--json"], TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        status.error = f"tailscale status failed: {type(exc).__name__}"
        return status
    try:
        data = json.loads(out or "{}")
    except ValueError:
        data = None
    if not isinstance(data, dict) or (code != 0 and not data):
        # e.g. "failed to connect to local tailscaled; it doesn't appear to be running"
        status.error = ((err or out or "").strip() or "tailscale status failed")[:300]
        return status
    parse_status(data, status)
    if not status.running:
        return status
    try:
        code, out, err = runner(["serve", "status", "--json"], TIMEOUT)
        serve = json.loads(out) if (out or "").strip().startswith("{") else {}
    except (OSError, ValueError, subprocess.SubprocessError):
        serve = {}
    status.serve = parse_serve(serve if isinstance(serve, dict) else {}, port)
    return status


def enable_serve(port: int, *, runner: Runner | None = None, exe: str | None = None) -> tuple[bool, str]:
    """Run ``tailscale serve --bg <port>``: HTTPS inside your tailnet, forwarded to SYNAPSE on 127.0.0.1.

    Only called when you ask (``synapse remote --serve``). Never turns on Funnel. Returns (succeeded, output)."""
    if runner is None:
        exe = exe or find_tailscale()
        if not exe:
            return False, "Tailscale is not installed on this computer."
        runner = _subprocess_runner(exe)
    try:
        code, out, err = runner(["serve", "--bg", str(int(port))], SERVE_TIMEOUT)
    except subprocess.TimeoutExpired:
        return False, ("Tailscale did not answer within 40 seconds. If it printed a link to enable HTTPS or Serve for "
                       "your tailnet, open it, then run this again.")
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"Could not run Tailscale: {exc}"
    text = "\n".join(part.strip() for part in (out, err) if part and part.strip())
    if code != 0:
        lowered = text.lower()
        if "access denied" in lowered or "permission" in lowered or "operator" in lowered:
            text += ("\n\nTailscale refused the change for this user. On Windows run the terminal as administrator "
                     "once; on Linux run `sudo tailscale set --operator=$USER` first.")
        elif "flag provided but not defined" in lowered or "unknown flag" in lowered:
            text += "\n\nThis version of Tailscale is too old for `tailscale serve --bg`. Update Tailscale."
        return False, text or f"tailscale serve exited with code {code}"
    return True, text


# ---------------------------------------------------------------------------------------------- the cache
class RemoteMonitor:
    """The last reading of Tailscale's state, refreshed in the background, so requests never wait for it."""

    def __init__(self, get_port: Callable[[], int], *, detector: Callable[[int], RemoteStatus] | None = None):
        self._get_port = get_port
        self._detector = detector or detect
        self._status: RemoteStatus | None = None
        self._read_at = 0.0
        self._lock = threading.Lock()
        self._refreshing = threading.Lock()

    def refresh(self) -> RemoteStatus:
        with self._refreshing:
            status = self._detector(self._get_port())
            with self._lock:
                self._status, self._read_at = status, time.monotonic()
            return status

    def get(self, max_age: float = CACHE_SECONDS) -> RemoteStatus:
        with self._lock:
            fresh = self._status is not None and time.monotonic() - self._read_at <= max_age
            status = self._status
        return status if fresh and status is not None else self.refresh()

    def cached(self) -> RemoteStatus | None:
        with self._lock:
            return self._status

    def trusted_hosts(self) -> set[str]:
        status = self.cached()
        return status.trusted_hosts() if status is not None else set()

    def refresh_soon(self) -> None:
        """Refresh in a background thread unless a refresh is already running (used when an unknown name arrives)."""
        if self._refreshing.locked() or time.monotonic() - self._read_at < 10:
            return
        threading.Thread(target=self._safe_refresh, name="synapse-remote-check", daemon=True).start()

    def _safe_refresh(self) -> None:
        try:
            self.refresh()
        except Exception:  # noqa: BLE001 - a failed check must never affect the server
            pass
