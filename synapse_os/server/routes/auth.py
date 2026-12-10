"""Pairing, sessions and device management."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ..auth import SCOPES, AuthError, Device
from ..deps import COOKIE_NAME, client_ip, core, device_for, public_base, require
from ..security import is_loopback_peer

router = APIRouter(prefix="/api", tags=["auth"])


class PairBody(BaseModel):
    code: str = Field(min_length=4, max_length=200)
    name: str = Field(default="", max_length=60)
    kind: str = Field(default="browser", max_length=20)


class PairingCodeBody(BaseModel):
    scopes: list[str] | None = None
    label: str = Field(default="", max_length=60)


class DeviceUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=60)


def _secure(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    peer = request.client.host if request.client else ""
    # Tailscale Serve (or another proxy on this computer) terminates HTTPS and forwards plain HTTP to SYNAPSE.
    return is_loopback_peer(peer) and request.headers.get("x-forwarded-proto", "").lower() == "https"


def set_session_cookie(request: Request, response: Response, token: str, days: int) -> None:
    response.set_cookie(COOKIE_NAME, token, max_age=days * 86400, httponly=True, samesite="strict",
                        secure=_secure(request), path="/")


@router.get("/auth/state")
def auth_state(request: Request):
    """Unauthenticated: tells the interface whether it must show the pairing screen."""
    dev = device_for(request)
    return {"name": "SYNAPSE", "paired": dev is not None, "device": dev.as_dict() if dev else None,
            "pairing_locked_seconds": int(request.app.state.auth.pairing_locked())}


@router.post("/auth/pair")
def pair(body: PairBody, request: Request, response: Response):
    auth = request.app.state.auth
    try:
        device, token = auth.pair(body.code, name=body.name or _default_name(request), kind=body.kind,
                                  ip=client_ip(request), user_agent=request.headers.get("user-agent", ""))
    except AuthError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    set_session_cookie(request, response, token, auth.session_days)
    return {"device": device.as_dict(), "token": token}


def _default_name(request: Request) -> str:
    ua = request.headers.get("user-agent", "")
    for marker, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android phone"), ("Windows", "Windows PC"),
                         ("Macintosh", "Mac"), ("Linux", "Linux computer")):
        if marker in ua:
            return name
    return "Device"


@router.get("/auth/me")
def me(dev: Device = Depends(require("read"))):
    return dev.as_dict()


@router.post("/auth/logout")
def logout(request: Request, response: Response, dev: Device = Depends(require("read"))):
    request.app.state.auth.revoke(dev.id, actor=dev.id)
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/devices")
def devices(request: Request, dev: Device = Depends(require("admin"))):
    return {"devices": request.app.state.auth.list_devices(current_id=dev.id), "scopes": list(SCOPES)}


@router.post("/devices/pairing-code")
def new_pairing_code(body: PairingCodeBody, request: Request, dev: Device = Depends(require("admin")),
                     app=Depends(core)):
    scopes = body.scopes
    if scopes is not None and any(s not in SCOPES for s in scopes):
        raise HTTPException(400, f"Unknown scope; choose from {', '.join(SCOPES)}")
    info = request.app.state.auth.create_pairing_code(scopes=scopes, label=body.label, created_by=dev.id)
    base, how = public_base(request, app)
    info["url"] = f"{base}/#pair={info['code'].replace('-', '')}"
    info["base_url"] = base
    info["access"] = how
    info["secure"] = base.startswith("https://") or how == "local"
    return info


@router.patch("/devices/{device_id}")
def rename_device(device_id: str, body: DeviceUpdate, request: Request, dev: Device = Depends(require("admin"))):
    if not request.app.state.auth.rename(device_id, body.name):
        raise HTTPException(404, "No such device")
    return {"ok": True}


@router.delete("/devices/{device_id}")
def revoke_device(device_id: str, request: Request, dev: Device = Depends(require("admin"))):
    if not request.app.state.auth.revoke(device_id, actor=dev.id):
        raise HTTPException(404, "No such device")
    return {"ok": True, "signed_out_self": device_id == dev.id}
