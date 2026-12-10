"""Duplicates, merging notes, and SYNAPSE's trash."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ...vault.fs import VaultPathError
from ..auth import Device
from ..deps import core, require

router = APIRouter(prefix="/api", tags=["curation"])


@router.get("/duplicates")
def duplicates(app=Depends(core), dev: Device = Depends(require("read")),
               min_score: float = Query(default=0.7, ge=0.3, le=1.0), limit: int = Query(default=100, ge=1, le=500)):
    """Pairs of notes that may be the same thing, with the reasons. Read-only."""
    return {"pairs": app.curation.find_duplicates(flag=False, min_score=min_score, limit=limit)}


@router.post("/duplicates/scan")
def scan_duplicates(app=Depends(core), dev: Device = Depends(require("write"))):
    """Look for duplicates and put new ones in the review queue (local analysis only)."""
    pairs = app.curation.find_duplicates(flag=True)
    return {"pairs": pairs, "new_review_items": sum(1 for p in pairs if p.get("review_id") and
                                                    not p.get("review_status"))}


class MergeBody(BaseModel):
    keep: str = Field(min_length=1, max_length=200)
    merge: str = Field(min_length=1, max_length=200)
    confirm_token: str | None = Field(default=None, max_length=100)


@router.post("/notes/merge")
def merge(body: MergeBody, app=Depends(core), dev: Device = Depends(require("write"))):
    """Merge one note into another. The first call returns what would change and a token to confirm it."""
    try:
        plan = app.curation.merge_plan(body.keep, body.merge)
        target = f"{plan['keep']['id']}<-{plan['merge']['id']}"
        if not app.sentinel.consume_confirmation(body.confirm_token, "merge-notes", target):
            raise HTTPException(409, {"message": f"Merge “{plan['merge']['title']}” into “{plan['keep']['title']}”? "
                                                 "Confirm with the token to go ahead.", "plan": plan,
                                      "confirm_token": app.sentinel.issue_confirmation("merge-notes", target)})
        return app.curation.merge(plan["keep"]["id"], plan["merge"]["id"], actor=dev.id)
    except LookupError as exc:
        raise HTTPException(404, f"No such note: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/trash")
def trash(app=Depends(core), dev: Device = Depends(require("read")), limit: int = Query(default=200, ge=1, le=2000)):
    return {"items": app.fs.list_trash(limit=limit), "kept_days": app.config.vault.trash_days}


class RestoreBody(BaseModel):
    id: str = Field(min_length=3, max_length=500)


@router.post("/trash/restore")
def restore(body: RestoreBody, app=Depends(core), dev: Device = Depends(require("write"))):
    try:
        path = app.fs.restore_from_trash(body.id, actor=dev.id)
    except (VaultPathError, FileNotFoundError) as exc:
        raise HTTPException(404, "No such item in the trash.") from exc
    note_id = app.indexer.index_path(path)
    app.indexer.resolve_links()
    app.sentinel.audit(dev.id, "trash-restored", path, body.id)
    return {"path": path, "note_id": note_id}
