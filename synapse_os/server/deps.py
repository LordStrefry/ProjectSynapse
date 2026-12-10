"""Request dependencies: the SYNAPSE core, authenticated devices with scopes, and rate limits."""

from __future__ import annotations

import threading
import time

from fastapi import HTTPException, Request

from .auth import Device

COOKIE_NAME = "synapse_session"


def public_base(request: Request, core) -> tuple[str, str]:
    """The address another device should open to reach SYNAPSE, and how it was chosen.

    "configured": ``server.public_base_url``; "this-address": the address this request arrived on (from another
    device, or through Tailscale Serve); "tailscale": this computer's Tailscale Serve address, offered when you are
    using SYNAPSE on the computer itself; "local": only this computer can use it (Tailscale Serve is not set up)."""
    from .security import LOOPBACK_NAMES, forwarded_host, is_loopback_peer, split_host

    configured = core.config.server.public_base_url
    if configured:
        return configured.rstrip("/"), "configured"
    peer = request.client.host if request.client else ""
    headers = {k.lower(): v for k, v in request.headers.items()}
    host = forwarded_host(headers, peer) or request.headers.get("host", "")
    name, port = split_host(host)
    name = name.rstrip(".")
    status = core.remote.cached()
    trusted = status.trusted_hosts() if status is not None else set()
    proto = headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() if is_loopback_peer(peer) else ""
    if name and name not in LOOPBACK_NAMES:
        if request.url.scheme == "https" or proto == "https" or (name in trusted and port in ("", "443")):
            scheme = "https"
        else:
            scheme = request.url.scheme
        return f"{scheme}://{host}", "this-address"
    if status is not None and status.url:
        return status.url.rstrip("/"), "tailscale"
    return str(request.base_url).rstrip("/"), "local"


def core(request: Request):
    return request.app.state.core


def client_ip(request: Request) -> str:
    ip = request.client.host if request.client else ""
    if ip in ("127.0.0.1", "::1"):
        # Behind Tailscale Serve (or another local reverse proxy) show the forwarded address. It is only
        # used for display in the device list, never for authorisation decisions.
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        if forwarded:
            return forwarded[:64]
    return ip


def token_from(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip() or None
    return request.cookies.get(COOKIE_NAME)


def device_for(request: Request) -> Device | None:
    cached = getattr(request.state, "device", None)
    if cached is not None:
        return cached
    dev = request.app.state.auth.verify(token_from(request), ip=client_ip(request),
                                        user_agent=request.headers.get("user-agent", ""))
    request.state.device = dev
    return dev


def require(scope: str):
    """Dependency factory: the request must come from a paired device holding ``scope``."""

    def dependency(request: Request) -> Device:
        dev = device_for(request)
        if dev is None:
            raise HTTPException(401, "Not signed in. Pair this device with a code from SYNAPSE on your computer.")
        if not dev.allows(scope):
            raise HTTPException(403, f"This device is not allowed to perform '{scope}' actions. Change its permissions "
                                     "in Settings → Devices on your computer.")
        return dev

    dependency.__name__ = f"require_{scope}"
    return dependency


class RateLimiter:
    """Sliding-window limiter keyed by device (protects the AI providers and research services)."""

    def __init__(self, limit: int, window: float):
        self.limit = limit
        self.window = window
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            hits = [t for t in self._hits.get(key, []) if now - t < self.window]
            if len(hits) >= self.limit:
                retry = int(self.window - (now - hits[0])) + 1
                raise HTTPException(429, f"Too many requests; try again in {retry} s.", headers={"Retry-After": str(retry)})
            hits.append(now)
            self._hits[key] = hits
