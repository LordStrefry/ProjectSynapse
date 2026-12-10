"""CORTEX: claim-level verification of the knowledge in the vault."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ...vault.notes import NoteFormatError
from ..auth import Device
from ..deps import core, require

router = APIRouter(prefix="/api/cortex", tags=["cortex"])


@router.get("/claims/overview")
def claims_overview(app=Depends(core), dev: Device = Depends(require("read"))):
    """How many claims are in each knowledge layer (verified, candidate, contested, personal, historical)."""
    return app.claims.overview()


@router.get("/claims/{claim_id:path}")
def claim_assessment(claim_id: str, app=Depends(core), dev: Device = Depends(require("read"))):
    """One claim: the verdict of each cited source with its passage, certainty, consensus category and layer."""
    try:
        return app.claims.assess(claim_id)
    except LookupError as exc:
        raise HTTPException(404, "No such claim") from exc


class VerifyBody(BaseModel):
    block_ids: list[str] | None = Field(default=None, max_length=500)
    use_model: bool = False  # ask the routed model to re-read the passages (free local model, or as configured)
    fetch: bool = False      # read missing abstracts / open-access full text from Europe PMC and PubMed


@router.post("/notes/{ref:path}/verify")
def verify_note(ref: str, body: VerifyBody, app=Depends(core), dev: Device = Depends(require("write"))):
    """Check a note's claims against the sources their footnotes cite, and record the verdicts in the note."""
    if (body.fetch or body.use_model) and not dev.allows("ask"):
        raise HTTPException(403, "Reading sources online or asking a model needs the 'ask' permission for this device.")
    try:
        result = app.claims.verify_note(ref, block_ids=body.block_ids, use_model=body.use_model, fetch=body.fetch,
                                        actor=dev.id)
    except LookupError as exc:
        raise HTTPException(404, "No such note") from exc
    except NoteFormatError as exc:
        raise HTTPException(409, str(exc)) from exc
    app.sentinel.audit(dev.id, "verify-claims", result["note"]["path"],
                       f"{result['checked']} claim(s) checked; changed={result['changed']}")
    return result
