"""GENESIS: curricula, how much of each the vault covers, and learning requests that follow them."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ...nocturne.store import TaskError
from ..auth import Device
from ..deps import core, require

router = APIRouter(prefix="/api/genesis", tags=["genesis"])


@router.get("")
def overview(app=Depends(core), dev: Device = Depends(require("read"))):
    """Every curriculum with its measured coverage (counts of concepts acquired, indexed, synthesized, ...)."""
    return app.genesis.coverage().summary()


@router.get("/growth")
def growth(app=Depends(core), dev: Device = Depends(require("read")), days: int = 90):
    """Curriculum concepts acquired per day, from the creation dates of their notes."""
    return {"days": app.genesis.coverage().growth(days)}


@router.get("/{discipline_id}")
def discipline(discipline_id: str, app=Depends(core), dev: Device = Depends(require("read"))):
    """One curriculum: its units by level, each concept's status and the cross-disciplinary links."""
    if discipline_id not in app.genesis.catalog.disciplines:
        raise HTTPException(404, "No such curriculum")
    return app.genesis.coverage().discipline(discipline_id)


class LearnBody(BaseModel):
    discipline: str | None = Field(default=None, max_length=80)
    unit: str | None = Field(default=None, max_length=120)
    level: str | None = Field(default=None, max_length=40)
    when: str | None = Field(default="tonight", max_length=40)


@router.post("/learn")
def learn(body: LearnBody, app=Depends(core), dev: Device = Depends(require("ask"))):
    """Queue a learning task for a curriculum (at a level) or one unit; it is planned from the curriculum."""
    try:
        out = app.genesis.learn(discipline=body.discipline, unit=body.unit, level=body.level, when=body.when,
                                origin_ref=dev.id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (ValueError, TaskError) as exc:
        raise HTTPException(400, str(exc)) from exc
    task = out["task"]
    if not out["duplicate"]:
        app.sentinel.audit(dev.id, "task-submitted", task["id"], f"learn (GENESIS): {task['request'][:200]}")
    return {"task": {k: v for k, v in task.items() if k not in ("lease_owner", "lease_expires")},
            "duplicate": out["duplicate"], "note": out.get("note")}
