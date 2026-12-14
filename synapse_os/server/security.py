"""HTTP-level protections, enforced before any route runs (pure ASGI, so streaming responses work).

* **Host allowlist** – requests whose ``Host`` is a domain name not configured for SYNAPSE are refused,
  which defeats DNS-rebinding attacks from web pages. Loopback names and IP literals are accepted.
* **Cross-site request protection** – state-changing API calls must either carry a bearer token or the
  custom ``X-SYNAPSE`` header (which a cross-site form or image cannot send), and a present ``Origin``
  must match the host.
* **Size limits** – request bodies are capped (larger for uploads), including chunked bodies.
* **Security headers** – a strict Content-Security-Policy, no framing, no referrers, no caching of API
  responses.
"""

from __future__ import annotations

import ipaddress
import json
from urllib.parse import urlsplit

LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1"}
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
JSON_LIMIT = 4 * 1024 * 1024
UPLOAD_PATHS = ("/api/ingest/upload", "/api/voice/transcribe", "/api/backups/import")
# Backup archives hold a whole vault; only admin devices may upload them (authentication runs before the body is read).
ARCHIVE_UPLOAD_PATH = "/api/backups/import"
ARCHIVE_UPLOAD_LIMIT = 50 * 1024 ** 3
# One piece of a resumable upload (PUT /api/uploads/{id}): a book is sent as many requests of at most one piece
# (``library.chunk_mb``, a little more is allowed for the framing), so no request limit has to grow with the file.
PIECE_PATH = "/api/uploads/"

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "media-src 'self' blob:; connect-src 'self'; font-src 'self' data:; object-src 'none'; base-uri 'none'; "
       "frame-ancestors 'none'; form-action 'self'; worker-src 'self'; manifest-src 'self'")
BASE_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"DENY"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"cross-origin-resource-policy", b"same-origin"),
    (b"permissions-policy", b"microphone=(self), camera=(self), geolocation=(), payment=(), usb=()"),
]


def split_host(host: str) -> tuple[str, str]:
    host = (host or "").strip().lower()
    if host.startswith("["):
        end = host.find("]")
        return (host[1:end], host[end + 2:]) if end > 0 else (host, "")
    if host.count(":") == 1:
        name, port = host.split(":", 1)
        return name, port
    return host, ""


def configured_hosts(config) -> set[str]:
    hosts = {h.strip().lower().rstrip(".") for h in config.server.allowed_hosts if h.strip()}
    if config.server.public_base_url:
        name = urlsplit(config.server.public_base_url).hostname
        if name:
            hosts.add(name.lower())
    return hosts


def host_allowed(host_header: str, config, extra: set[str] | frozenset[str] = frozenset()) -> bool:
    """Whether a Host header names this computer. ``extra`` holds names found at run time, such as this computer's
    own Tailscale name (an attacker cannot point a name inside your tailnet at your computer)."""
    name, _port = split_host(host_header)
    name = name.rstrip(".")
    if not name:
        return False
    if name in LOOPBACK_NAMES:
        return True
    try:
        ipaddress.ip_address(name)
        return True  # an IP literal cannot be a DNS-rebinding vector
    except ValueError:
        pass
    return name in configured_hosts(config) or name in extra


def is_loopback_peer(peer: str) -> bool:
    try:
        return ipaddress.ip_address((peer or "").strip("[]")).is_loopback
    except ValueError:
        return False


def forwarded_host(headers: dict, peer: str) -> str:
    """The address the browser used, as a reverse proxy on this computer (Tailscale Serve) reports it. Only a
    connection from this computer itself can claim one."""
    if not is_loopback_peer(peer):
        return ""
    return headers.get("x-forwarded-host", "").split(",")[0].strip()


def same_origin(origin: str, host_header: str) -> bool:
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    if not parts.hostname:
        return False
    o_host = parts.hostname.lower()
    o_port = str(parts.port or (443 if parts.scheme == "https" else 80))
    h_name, h_port = split_host(host_header)
    if not h_port:
        h_port = o_port  # a proxy (e.g. Tailscale Serve on 443) may omit the default port
    return o_host == h_name.rstrip(".") and o_port == h_port


class BodyTooLarge(Exception):
    pass


class SecurityMiddleware:
    def __init__(self, app, *, get_config, upload_limit_mb: int = 200, get_extra_hosts=None, on_unknown_host=None):
        self.app = app
        self.get_config = get_config
        self.upload_limit = upload_limit_mb * 1024 * 1024
        self.get_extra_hosts = get_extra_hosts or (lambda: frozenset())
        self.on_unknown_host = on_unknown_host

    async def _reject(self, send, status: int, message: str) -> None:
        body = json.dumps({"error": message}).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                                (b"cache-control", b"no-store"), *BASE_HEADERS]})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        config = self.get_config()
        host = headers.get("host", "")
        try:
            extra = set(self.get_extra_hosts() or ())
        except Exception:  # noqa: BLE001 - a failed lookup must not take the server down
            extra = set()
        if not host_allowed(host, config, extra):
            if split_host(host)[0].rstrip(".").endswith(".ts.net"):
                if self.on_unknown_host is not None:
                    self.on_unknown_host()
                return await self._reject(send, 403, "SYNAPSE does not recognise this Tailscale address yet. If it is "
                                                     "this computer, wait a few seconds and reload, or run `synapse "
                                                     "remote` on the computer to check the setup.")
            return await self._reject(send, 403, "This host name is not configured for SYNAPSE. Add it to "
                                                 "server.allowed_hosts if you use it on purpose.")
        path = scope.get("path", "")
        method = scope.get("method", "GET").upper()
        is_api = path.startswith("/api/")
        if method in UNSAFE_METHODS and is_api:
            origin = headers.get("origin")
            if origin and origin != "null" and not same_origin(origin, host):
                # Behind a reverse proxy on this computer the Host header may be the proxy's target; the address
                # the browser used then arrives as X-Forwarded-Host, and it must be a name SYNAPSE accepts.
                peer = (scope.get("client") or ("", 0))[0]
                proxied = forwarded_host(headers, peer)
                if not (proxied and host_allowed(proxied, config, extra) and same_origin(origin, proxied)):
                    return await self._reject(send, 403, "Cross-origin request refused.")
            if origin == "null":
                return await self._reject(send, 403, "Cross-origin request refused.")
            if not headers.get("authorization", "").lower().startswith("bearer ") and headers.get("x-synapse") != "1":
                return await self._reject(send, 403, "Missing X-SYNAPSE header (cross-site request protection).")
        if path == ARCHIVE_UPLOAD_PATH:
            limit = ARCHIVE_UPLOAD_LIMIT
        elif method == "PUT" and path.startswith(PIECE_PATH) and path.count("/") == 3:
            limit = (config.library.chunk_mb + 1) * 1024 * 1024
        else:
            limit = self.upload_limit if path.startswith(UPLOAD_PATHS) else JSON_LIMIT
        length = headers.get("content-length")
        if length and length.isdigit() and int(length) > limit:
            return await self._reject(send, 413, f"Request too large (limit {limit // (1024 * 1024)} MB).")

        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise BodyTooLarge()
            return message

        started = False

        async def send_with_headers(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                extra = list(BASE_HEADERS)
                existing = {k.lower() for k, _ in message.get("headers", [])}
                if b"content-security-policy" not in existing:
                    extra.append((b"content-security-policy", CSP.encode()))
                if is_api and b"cache-control" not in existing:
                    extra.append((b"cache-control", b"no-store"))
                message = {**message, "headers": [*message.get("headers", []), *extra]}
            await send(message)

        try:
            await self.app(scope, limited_receive, send_with_headers)
        except BodyTooLarge:
            if not started:
                await self._reject(send, 413, f"Request too large (limit {limit // (1024 * 1024)} MB).")
