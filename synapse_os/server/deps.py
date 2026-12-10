"""Request dependencies: the SYNAPSE core, authenticated devices with scopes, and rate limits."""

from __future__ import annotations

import threading
import time

from fastapi import HTTPException, Request

from .auth import Device

COOKIE_NAME = "synapse_session"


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
