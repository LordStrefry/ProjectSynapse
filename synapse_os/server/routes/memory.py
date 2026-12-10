"""Memory (remember / recall / correct / forget / reflect), claims and the review queue."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ...knowledge.memory import PROFILE_SECTIONS, MemoryError_
from ...schema import VERIFICATION_STATUSES
from ...util import loads
from ..auth import Device
from ..deps import core, device_for, require

router = APIRouter(prefix="/api", tags=["memory"])
MEMORY_KINDS = ("episodic", "semantic", "procedural", "personal", "reflective")


@router.get("/memory")
def memories(app=Depends(core), dev: Device = Depends(require("read")), kind: str | None = None, q: str | None = None,
             limit: int = 100, offset: int = 0):
    if kind and kind not in MEMORY_KINDS:
        raise HTTPException(400, "Unknown memory kind")
    return {"memories": app.memory.list(kind=kind, query=q or None, limit=max(1, min(limit, 500)), offset=max(0, offset)),
            "stats": app.memory.stats(), "profile_sections": PROFILE_SECTIONS}


@router.get("/memory/timeline")
def timeline(app=Depends(core), dev: Device = Depends(require("read")), days: int = 90):
    return {"timeline": app.memory.timeline(days=max(1, min(days, 3650)))}


class RememberBody(BaseModel):
    text: str = Field(min_length=1, max_length=600)
    section: str | None = None


@router.post("/memory/remember")
def remember(body: RememberBody, app=Depends(core), dev: Device = Depends(require("write"))):
    try:
        return app.memory.remember(body.text, section=body.section)
    except (MemoryError_, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


class ForgetBody(BaseModel):
    target: str = Field(min_length=1, max_length=300)
    permanent: bool = False


@router.post("/memory/forget")
def forget(body: ForgetBody, request_dev: Device = Depends(require("write")), app=Depends(core)):
    if body.permanent and not request_dev.allows("admin"):
        raise HTTPException(403, "Permanent deletion needs a device with the admin permission (your computer).")
    try:
        report = app.memory.forget(body.target, permanent=body.permanent)
    except MemoryError_ as exc:
        raise HTTPException(400, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, f"Nothing to forget: {exc}") from exc
    return report.as_dict()


class ReflectBody(BaseModel):
    text: str = Field(min_length=3, max_length=2000)
    kind: str = Field(default="lesson", pattern=r"^(lesson|gap|correction|dispute|decision|insight)$")


@router.post("/memory/reflect")
def reflect(body: ReflectBody, app=Depends(core), dev: Device = Depends(require("write"))):
    app.memory.reflect(body.text, kind=body.kind)
    return {"ok": True}


# ---------------------------------------------------------------------------------------------- claims
@router.get("/claims")
def claims(app=Depends(core), dev: Device = Depends(require("read")), note_id: str | None = None,
           status: str | None = None, q: str | None = None, limit: int = 100, offset: int = 0):
    if q:
        return {"claims": app.search.search_claims(q, limit=max(1, min(limit, 200)))}
    sql = "SELECT c.*, n.title AS note_title, n.path AS note_path FROM claims c JOIN notes n ON n.id = c.note_id WHERE 1=1"
    params: list = []
    if note_id:
        sql += " AND c.note_id = ?"
        params.append(note_id)
    if status:
        sql += " AND c.status = ?"
        params.append(status)
    sql += " ORDER BY c.added DESC, c.id LIMIT ? OFFSET ?"
    params += [max(1, min(limit, 500)), max(0, offset)]
    rows = [{**dict(r), "sources": loads(r["sources"], []), "attrs": loads(r["attrs"], {})} for r in app.db.query(sql, params)]
    return {"claims": rows, "statuses": VERIFICATION_STATUSES}


class CorrectBody(BaseModel):
    text: str = Field(min_length=5, max_length=2000)
    reason: str = Field(min_length=2, max_length=1000)
    evidence: str | None = Field(default=None, max_length=1000)
    uncertainty: str | None = Field(default=None, max_length=1000)
    sources: list[str] | None = None


@router.post("/claims/{claim_id:path}/correct")
def correct_claim(claim_id: str, body: CorrectBody, app=Depends(core), dev: Device = Depends(require("write"))):
    try:
        return app.memory.correct_claim(claim_id, body.text, reason=body.reason, evidence=body.evidence,
                                        uncertainty=body.uncertainty, sources=body.sources)
    except LookupError as exc:
        raise HTTPException(404, "No such claim") from exc
    except (MemoryError_, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


class StatusBody(BaseModel):
    status: str
    reason: str = Field(default="", max_length=1000)


@router.post("/claims/{claim_id:path}/status")
def claim_status(claim_id: str, body: StatusBody, app=Depends(core), dev: Device = Depends(require("write"))):
    try:
        return app.memory.set_claim_status(claim_id, body.status, reason=body.reason)
    except LookupError as exc:
        raise HTTPException(404, "No such claim") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


# ---------------------------------------------------------------------------------------------- review queue
@router.get("/review")
def review(app=Depends(core), dev: Device = Depends(require("read")), status: str | None = "open",
           kind: str | None = None, category: str | None = None, severity: str | None = None,
           origin: str | None = None, snoozed: bool = False, limit: int = 200):
    items = app.review.list(status=status or None, kind=kind, category=category or None, severity=severity or None,
                            origin=origin or None, include_snoozed=snoozed, limit=max(1, min(limit, 1000)))
    for item in items:
        item["actions"] = app.curation.actions_for_item(item) if item["status"] == "open" else {}
    return {"items": items, "counts": app.review.counts(), "summary": app.review.summary()}


class SnoozeBody(BaseModel):
    days: int = Field(default=7, ge=1, le=365)


@router.post("/review/{item_id}/snooze")
def review_snooze(item_id: str, body: SnoozeBody, app=Depends(core), dev: Device = Depends(require("write"))):
    """Hide an open item for a while; it comes back by itself."""
    from datetime import timedelta

    from ...util import iso, utcnow

    until = iso(utcnow() + timedelta(days=body.days))
    if not app.review.snooze(item_id, until):
        raise HTTPException(404, "No open review item with that id")
    return {"item": app.review.get(item_id)}


class ReviewAction(BaseModel):
    action: str = Field(pattern=r"^(accept|reject|dismiss|done)$")
    note: str = Field(default="", max_length=1000)


@router.post("/review/{item_id}")
def review_action(item_id: str, body: ReviewAction, app=Depends(core), dev: Device = Depends(require("write"))):
    """Decide a review item. Decisions are written into the note concerned (for example a relationship's status)."""
    item = app.review.get(item_id)
    if item is None:
        raise HTTPException(404, "No such review item")
    try:
        return app.curation.apply_review(item, body.action, note=body.note, actor=dev.id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409 if "already" in str(exc) else 400, str(exc)) from exc


__all__ = ["router", "device_for"]
