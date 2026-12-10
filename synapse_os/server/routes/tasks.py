"""NOCTURNE: the research queue (submit, follow, pause, resume, cancel, approve) and the knowledge-gap tracker."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ...nocturne.store import KINDS, QUEUES, STATES, TaskError
from ..auth import Device
from ..deps import RateLimiter, core, require

router = APIRouter(prefix="/api", tags=["research queue"])
submit_limiter = RateLimiter(limit=30, window=60.0)
Action = Literal["pause", "resume", "cancel", "approve", "retry", "run-now"]


def _public(task: dict) -> dict:
    return {k: v for k, v in task.items() if k not in ("lease_owner", "lease_expires")}


@router.get("/tasks")
def list_tasks(app=Depends(core), dev: Device = Depends(require("read")), state: str | None = None,
               queue: str | None = None, roots: bool = True, root: str | None = None, limit: int = 100):
    """Research tasks, running ones first. ``state`` may be a comma-separated list."""
    states = [s for s in (state or "").split(",") if s] or None
    if states and any(s not in STATES for s in states):
        raise HTTPException(400, "Unknown task state")
    if queue and queue not in QUEUES:
        raise HTTPException(400, "Unknown queue")
    store = app.nocturne.store
    tasks = store.list(states=states, queue=queue, root=root, roots_only=roots and not root, limit=limit)
    return {"tasks": [_public(t) for t in tasks], "counts": store.counts(),
            "kinds": KINDS, "states": STATES, "queues": list(QUEUES)}


class TaskBody(BaseModel):
    request: str = Field(min_length=3, max_length=4000)
    kind: str | None = None
    queue: str | None = None
    when: str | None = Field(default=None, max_length=40)  # now, tonight, or an ISO date and time
    priority: int | None = Field(default=None, ge=0, le=100)
    mode: str | None = None
    agent: str | None = None
    level: str | None = None
    project: str | None = Field(default=None, max_length=200)
    privacy: str | None = None
    recurrence: str | None = Field(default=None, max_length=40)
    journals: list[str] | None = Field(default=None, max_length=12)  # ids from /api/journals (monitoring only)


@router.get("/journals")
def list_journals(dev: Device = Depends(require("read"))):
    """Journals a monitoring task can watch, and where SYNAPSE looks for their new records."""
    from ...research.journals import GROUPS, JOURNALS

    return {"journals": [j.as_dict() for j in JOURNALS], "groups": list(GROUPS),
            "note": "Only bibliographic records and abstracts are read; articles are not opened on publishers' "
                    "sites, so a paywalled article is never read in full."}


@router.post("/tasks")
def submit_task(body: TaskBody, app=Depends(core), dev: Device = Depends(require("ask"))):
    """Queue a research request. Broad requests are split into questions when the task runs."""
    submit_limiter.check(dev.id)
    try:
        out = app.nocturne.submit(body.request, kind=body.kind, queue=body.queue, when=body.when,
                                  priority=body.priority, mode=body.mode, agent=body.agent, level=body.level,
                                  project=body.project, privacy=body.privacy, recurrence=body.recurrence,
                                  origin="user", origin_ref=dev.id, journals=body.journals)
    except TaskError as exc:
        raise HTTPException(400, str(exc)) from exc
    task = out["task"]
    if not out["duplicate"]:
        app.sentinel.audit(dev.id, "task-submitted", task["id"], f"{task['kind']} · {task['queue']}: "
                                                                 f"{task['request'][:200]}")
    return {**out, "task": _public(task)}


@router.get("/tasks/{task_id}")
def get_task(task_id: str, app=Depends(core), dev: Device = Depends(require("read"))):
    """One task with its history of events, its sub-tasks and the note it wrote."""
    try:
        return {"task": _public(app.nocturne.detail(task_id))}
    except LookupError as exc:
        raise HTTPException(404, "No such task") from exc


@router.post("/tasks/{task_id}/{action}")
def task_action(task_id: str, action: Action, app=Depends(core), dev: Device = Depends(require("ask"))):
    """Pause, resume, cancel, approve, retry or start a task now (pausing and cancelling include its sub-tasks)."""
    try:
        task = app.nocturne.action(task_id, action)
    except LookupError as exc:
        raise HTTPException(404, "No such task") from exc
    except TaskError as exc:
        raise HTTPException(409, str(exc)) from exc
    app.sentinel.audit(dev.id, f"task-{action}", task_id, task["title"][:200])
    return {"task": _public(task)}


@router.delete("/tasks/{task_id}")
def delete_task(task_id: str, app=Depends(core), dev: Device = Depends(require("write"))):
    """Forget a finished task's queue record and its sub-tasks. What it wrote into the vault stays."""
    store = app.nocturne.store
    try:
        task = store.require(task_id)
    except LookupError as exc:
        raise HTTPException(404, "No such task") from exc
    if not task["terminal"] or task["parent_id"]:
        raise HTTPException(409, "Only a finished top-level task can be removed; cancel it first.")
    app.db.execute("DELETE FROM research_tasks WHERE id = ?", (task_id,))
    app.sentinel.audit(dev.id, "task-deleted", task_id, task["title"][:200])
    return {"ok": True}


@router.get("/nocturne/status")
def nocturne_status(app=Depends(core), dev: Device = Depends(require("read"))):
    """Whether research may run now on each queue, and why not; this computer's load; today's usage and limits."""
    return app.nocturne.status()


# ---------------------------------------------------------------------------------------------- knowledge gaps
@router.get("/gaps")
def list_gaps(app=Depends(core), dev: Device = Depends(require("read")), kind: str | None = None,
              status: str | None = "open", limit: int = 100):
    gaps = app.nocturne.gaps
    return {"gaps": gaps.list(kind=kind, status=status or None, limit=limit), "counts": gaps.counts()}


class GapBody(BaseModel):
    status: Literal["open", "resolved", "dismissed"]


@router.post("/gaps/{gap_id}")
def update_gap(gap_id: str, body: GapBody, app=Depends(core), dev: Device = Depends(require("write"))):
    try:
        return {"gap": app.nocturne.gaps.set_status(gap_id, body.status)}
    except LookupError as exc:
        raise HTTPException(404, "No such gap") from exc


@router.post("/gaps/{gap_id}/research")
def research_gap(gap_id: str, app=Depends(core), dev: Device = Depends(require("ask"))):
    """Queue research on a gap (you asked for it, so it needs no further approval)."""
    try:
        out = app.nocturne.research_gap(gap_id)
    except LookupError as exc:
        raise HTTPException(404, "No such gap") from exc
    except TaskError as exc:
        raise HTTPException(400, str(exc)) from exc
    app.sentinel.audit(dev.id, "task-submitted", out["task"]["id"], f"from gap {gap_id}")
    return {**out, "task": _public(out["task"])}
