"""Deterministic epidemiology and biostatistics calculators, and analyses saved in the vault."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ...analysis import AnalysisError
from ..auth import Device
from ..deps import core, require

router = APIRouter(prefix="/api/analysis", tags=["analysis"])


def _call(func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except LookupError as exc:
        raise HTTPException(404, str(exc).strip("'\"")) from exc
    except (AnalysisError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


class CalculateBody(BaseModel):
    inputs: dict[str, Any] = Field(default_factory=dict)
    save: bool = False
    title: str | None = Field(default=None, max_length=150)
    question: str | None = Field(default=None, max_length=4000)
    project: str | None = Field(default=None, max_length=200)
    privacy: Literal["public", "personal", "private", "academic-confidential", "restricted"] | None = None


class RerunBody(BaseModel):
    note: str = Field(min_length=1, max_length=500)


@router.get("/calculators")
def calculators(app=Depends(core), dev: Device = Depends(require("read"))):
    return {"calculators": app.analysis.catalog()}


@router.post("/rerun")
def rerun(body: RerunBody, app=Depends(core), dev: Device = Depends(require("read"))):
    """Recompute a saved analysis from its stored inputs and report any difference (changes nothing)."""
    return _call(app.analysis.rerun, body.note)


@router.post("/{calculator}")
def calculate(calculator: str, body: CalculateBody, app=Depends(core), dev: Device = Depends(require("read"))):
    """Run a calculator. Computing needs only 'read'; saving the analysis as a note needs 'write'."""
    if len(str(body.inputs)) > 200_000:
        raise HTTPException(413, "The inputs are too large.")
    calc = _call(app.analysis.compute, calculator, body.inputs)
    out: dict[str, Any] = {"calculation": calc.to_dict()}
    if body.save:
        if not dev.allows("write"):
            raise HTTPException(403, "Saving an analysis needs the 'write' permission for this device.")
        out["note"] = _call(app.analysis.save, calc, title=body.title, question=body.question, project=body.project,
                            privacy=body.privacy, actor=f"device:{dev.name}")
    return out
