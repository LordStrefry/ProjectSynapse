"""Items captured on a phone while this computer was unreachable: questions and notes, sent when it is back."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..auth import Device
from ..deps import RateLimiter, core, require

router = APIRouter(prefix="/api/offline", tags=["offline"])
sync_limiter = RateLimiter(limit=20, window=60.0)


class SyncBody(BaseModel):
    items: list[dict] = Field(max_length=200)


@router.post("/sync")
def sync(body: SyncBody, app=Depends(core), dev: Device = Depends(require("read"))):
    """Send queued items. Each needs an ``id`` made on the phone; sending one again returns its status instead."""
    sync_limiter.check(dev.id)
    return {"results": app.offline.sync(dev, body.items)}


@router.get("/queue")
def queue(app=Depends(core), dev: Device = Depends(require("read")), limit: int = 100):
    """This device's queued items and what became of them (answered questions link to their conversation)."""
    return {"items": app.offline.list(dev, limit)}
