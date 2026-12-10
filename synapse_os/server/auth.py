"""Device authentication for the web interface and the iPhone app (PWA).

Design (deterministic, no AI involved):

* Every browser or phone is a **device** holding a random 256-bit bearer token. Only the SHA-256
  of each token is stored, so a copy of the database cannot be used to log in.
* A device is added with a short-lived, single-use **pairing code** created by an already trusted
  device (or printed by ``synapse start`` on the desktop itself). Codes expire after 10 minutes.
* Failed pairing attempts are counted globally (behind Tailscale Serve every request appears to come
  from 127.0.0.1, so per-address limits alone would be meaningless). Too many failures lock pairing
  for a while and invalidate every outstanding code, which makes guessing a 40-bit code hopeless.
* Scopes limit what a device may do: ``read``, ``write``, ``ask``, ``voice`` and ``admin``
  (settings, devices, backups/restore, permanent deletion). Phones get everything but ``admin`` by
  default.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import timedelta

from ..util import dumps, iso, loads, new_id, parse_iso, utcnow

SCOPES = ("read", "write", "ask", "voice", "admin")
DEFAULT_DEVICE_SCOPES = ["read", "write", "ask", "voice"]
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I: easy to type on a phone
CODE_LENGTH = 8                                     # 32**8 = 2**40 possibilities
CODE_TTL_SECONDS = 600
MAX_FAILURES = 12                                   # per window, across all clients
FAILURE_WINDOW_SECONDS = 600
LOCKOUT_SECONDS = 900
LAST_SEEN_INTERVAL = 60.0


class AuthError(Exception):
    def __init__(self, message: str, status: int = 401):
        super().__init__(message)
        self.status = status


@dataclass
class Device:
    id: str
    name: str
    kind: str
    scopes: list[str]
    created: str
    expires: str | None
    last_seen: str | None = None
    current: bool = False

    def allows(self, scope: str) -> bool:
        return scope in self.scopes or ("admin" in self.scopes and scope in SCOPES)

    def as_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "kind": self.kind, "scopes": self.scopes, "created": self.created,
                "expires": self.expires, "last_seen": self.last_seen, "current": self.current}


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def normalize_code(code: str) -> str:
    """Accept codes typed with spaces, dashes or in lower case."""
    return "".join(ch for ch in (code or "").upper() if ch.isascii() and ch.isalnum())


def format_code(code: str) -> str:
    return f"{code[:4]}-{code[4:]}" if len(code) == 8 else code


@dataclass
class _Limiter:
    failures: list[float] = field(default_factory=list)
    locked_until: float = 0.0


class DeviceAuth:
    def __init__(self, app):
        self.app = app
        self.db = app.db
        self._lock = threading.Lock()
        self._limiter = _Limiter()
        self._seen: dict[str, float] = {}

    @property
    def session_days(self) -> int:
        return max(1, int(self.app.config.server.session_days))

    # ------------------------------------------------------------------ pairing codes
    def create_pairing_code(self, *, scopes: list[str] | None = None, label: str = "", kind: str = "pair",
                            ttl: int = CODE_TTL_SECONDS, created_by: str = "") -> dict:
        scopes = sorted({s for s in (scopes or DEFAULT_DEVICE_SCOPES) if s in SCOPES}) or list(DEFAULT_DEVICE_SCOPES)
        if kind == "bootstrap":
            code = secrets.token_urlsafe(24)  # only ever travels inside a local URL
        else:
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        now = utcnow()
        expires = now + timedelta(seconds=ttl)
        self.db.execute("DELETE FROM pairing_codes WHERE expires < ? OR used = 1", (iso(now - timedelta(days=1)),))
        self.db.execute(
            "INSERT INTO pairing_codes(code_hash, kind, created, expires, scopes, label, used, attempts) "
            "VALUES(?,?,?,?,?,?,0,0)", (_hash(code if kind == "bootstrap" else normalize_code(code)), kind, iso(now),
                                         iso(expires), dumps(scopes), label[:80]))
        self.app.sentinel.audit(created_by or "system", "pairing-code-created", kind, f"scopes={','.join(scopes)}")
        return {"code": code if kind == "bootstrap" else format_code(code), "expires": iso(expires), "scopes": scopes,
                "kind": kind, "ttl_seconds": ttl}

    def pairing_locked(self) -> float:
        """Seconds until pairing is possible again (0 when not locked)."""
        with self._lock:
            return max(0.0, self._limiter.locked_until - time.monotonic())

    def _record_failure(self) -> None:
        with self._lock:
            now = time.monotonic()
            lim = self._limiter
            lim.failures = [t for t in lim.failures if now - t < FAILURE_WINDOW_SECONDS] + [now]
            if len(lim.failures) >= MAX_FAILURES:
                lim.locked_until = now + LOCKOUT_SECONDS
                lim.failures.clear()
                lock = True
            else:
                lock = False
        if lock:
            # Invalidate every outstanding code: whoever is guessing has to start over after the lockout.
            self.db.execute("UPDATE pairing_codes SET used = 1 WHERE used = 0")
            self.app.sentinel.audit("system", "pairing-locked", "", "too many failed pairing attempts", ok=False)

    def pair(self, code: str, *, name: str, kind: str = "browser", ip: str = "", user_agent: str = "") -> tuple[Device, str]:
        """Exchange a pairing code for a device token. Raises AuthError on failure."""
        wait = self.pairing_locked()
        if wait:
            raise AuthError(f"Pairing is temporarily locked after repeated failures. Try again in {int(wait // 60) + 1} "
                            "minute(s).", 429)
        raw = (code or "").strip()
        candidates = {_hash(raw), _hash(normalize_code(raw))} if raw else set()
        row = None
        for digest in candidates:
            row = self.db.one("SELECT * FROM pairing_codes WHERE code_hash = ?", (digest,))
            if row is not None:
                break
        now = utcnow()
        if row is None or row["used"] or (parse_iso(row["expires"]) or now) <= now:
            self._record_failure()
            self.app.sentinel.audit("anonymous", "pair-failed", ip, user_agent[:120], ok=False)
            raise AuthError("That pairing code is not valid (it may have expired or been used already).", 401)
        claimed = self.db.execute("UPDATE pairing_codes SET used = 1 WHERE code_hash = ? AND used = 0",
                                  (row["code_hash"],)).rowcount
        if not claimed:  # lost a race with another request using the same code
            raise AuthError("That pairing code has already been used.", 401)
        scopes = [s for s in loads(row["scopes"], []) if s in SCOPES]
        device_kind = "desktop" if row["kind"] == "bootstrap" else (kind or "browser")[:20]
        device, token = self._create_device(name or row["label"] or "Device", device_kind, scopes, ip=ip,
                                            user_agent=user_agent)
        self.app.sentinel.audit(device.id, "device-paired", device.name, f"scopes={','.join(scopes)} ip={ip}")
        return device, token

    def _create_device(self, name: str, kind: str, scopes: list[str], *, ip: str = "",
                       user_agent: str = "") -> tuple[Device, str]:
        token = secrets.token_urlsafe(32)
        now = utcnow()
        expires = now + timedelta(days=self.session_days)
        device_id = new_id("dev", 10)
        clean_name = " ".join((name or "Device").split())[:60] or "Device"
        self.db.execute(
            "INSERT INTO devices(id, name, token_hash, scopes, kind, created, last_seen, last_ip, user_agent, revoked, "
            "expires) VALUES(?,?,?,?,?,?,?,?,?,0,?)",
            (device_id, clean_name, _hash(token), dumps(scopes), kind, iso(now), iso(now), ip[:64], user_agent[:200],
             iso(expires)))
        return Device(device_id, clean_name, kind, scopes, iso(now), iso(expires), iso(now)), token

    def issue_local_token(self, name: str, scopes: list[str] | None = None, kind: str = "cli") -> tuple[Device, str]:
        """For trusted local tools (CLI on the same computer). Not reachable over the network."""
        device, token = self._create_device(name, kind, list(scopes or SCOPES))
        self.app.sentinel.audit("local", "device-created", device.name, kind)
        return device, token

    # ------------------------------------------------------------------ verification
    def verify(self, token: str | None, *, ip: str = "", user_agent: str = "") -> Device | None:
        if not token or len(token) > 200:
            return None
        row = self.db.one("SELECT * FROM devices WHERE token_hash = ?", (_hash(token),))
        if row is None or row["revoked"]:
            return None
        now = utcnow()
        expires = parse_iso(row["expires"]) if row["expires"] else None
        if expires is not None and expires <= now:
            return None
        mono = time.monotonic()
        if mono - self._seen.get(row["id"], 0.0) > LAST_SEEN_INTERVAL:
            self._seen[row["id"]] = mono
            self.db.execute("UPDATE devices SET last_seen = ?, last_ip = ?, user_agent = COALESCE(NULLIF(?, ''), user_agent) "
                            "WHERE id = ?", (iso(now), ip[:64], user_agent[:200], row["id"]))
        return Device(row["id"], row["name"], row["kind"] or "browser", loads(row["scopes"], []), row["created"],
                      row["expires"], row["last_seen"])

    # ------------------------------------------------------------------ management
    def list_devices(self, current_id: str | None = None) -> list[dict]:
        out = []
        for row in self.db.query("SELECT * FROM devices WHERE revoked = 0 ORDER BY last_seen DESC"):
            out.append({"id": row["id"], "name": row["name"], "kind": row["kind"], "scopes": loads(row["scopes"], []),
                        "created": row["created"], "last_seen": row["last_seen"], "last_ip": row["last_ip"],
                        "user_agent": row["user_agent"], "expires": row["expires"], "current": row["id"] == current_id})
        return out

    def revoke(self, device_id: str, *, actor: str = "user") -> bool:
        changed = self.db.execute("UPDATE devices SET revoked = 1 WHERE id = ? AND revoked = 0", (device_id,)).rowcount
        if changed:
            self._seen.pop(device_id, None)
            self.app.sentinel.audit(actor, "device-revoked", device_id, "")
        return bool(changed)

    def rename(self, device_id: str, name: str) -> bool:
        clean = " ".join((name or "").split())[:60]
        if not clean:
            raise ValueError("A device name is required.")
        return bool(self.db.execute("UPDATE devices SET name = ? WHERE id = ? AND revoked = 0", (clean, device_id)).rowcount)

    def revoke_all(self, *, except_id: str | None = None, actor: str = "user") -> int:
        n = self.db.execute("UPDATE devices SET revoked = 1 WHERE revoked = 0 AND id != ?", (except_id or "",)).rowcount
        self.db.execute("UPDATE pairing_codes SET used = 1 WHERE used = 0")
        self._seen.clear()
        self.app.sentinel.audit(actor, "devices-revoked-all", "", f"{n} device(s)")
        return n
