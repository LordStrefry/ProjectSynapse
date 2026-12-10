"""STRATEGIST's project workspaces: objectives, milestones, tasks, decisions, progress and shared knowledge."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ...knowledge.projects import SHARING, STATUSES
from ..auth import Device
from ..deps import core, require

router = APIRouter(prefix="/api/projects", tags=["projects"])

Status = Literal[STATUSES]  # type: ignore[valid-type]
Sharing = Literal[SHARING]  # type: ignore[valid-type]
DATE = r"^\d{4}-\d{2}-\d{2}$"


def _call(func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except LookupError as exc:
        raise HTTPException(404, f"Not found: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(409 if "already" in str(exc) else 400, str(exc)) from exc


class ProjectBody(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    overview: str = Field(default="", max_length=8000)
    objectives: list[str] = Field(default_factory=list, max_length=30)
    target: str | None = Field(default=None, max_length=10)
    privacy: Literal["public", "personal", "private", "academic-confidential", "restricted"] | None = None
    sharing: Sharing = "open"  # type: ignore[valid-type]
    status: Status = "active"  # type: ignore[valid-type]


@router.get("")
def list_projects(app=Depends(core), dev: Device = Depends(require("read")),
                  status: str | None = Query(default=None, max_length=20), include_closed: bool = True):
    return {"projects": app.projects.list(status=status, include_closed=include_closed)}


@router.post("")
def create_project(body: ProjectBody, app=Depends(core), dev: Device = Depends(require("write"))):
    return _call(app.projects.create, body.title, overview=body.overview, objectives=body.objectives,
                 target=body.target, privacy=body.privacy, sharing=body.sharing, status=body.status,
                 actor=f"device:{dev.name}")


@router.get("/agenda")
def agenda(app=Depends(core), dev: Device = Depends(require("read")), days: int = Query(default=14, ge=0, le=366)):
    """Open tasks and milestones of every active project, overdue first."""
    return app.projects.agenda(days=days)


class TaskDone(BaseModel):
    task: str = Field(min_length=3, max_length=120)
    done: bool = True


@router.post("/tasks/done")
def task_done(body: TaskDone, app=Depends(core), dev: Device = Depends(require("write"))):
    """Tick or untick a checkbox in the note that holds it (Obsidian Tasks ✅ date included)."""
    return _call(app.projects.set_task_done, body.task, body.done, actor=f"device:{dev.name}")


@router.get("/{project}")
def dashboard(project: str, app=Depends(core), dev: Device = Depends(require("read"))):
    return _call(app.projects.dashboard, project)


class ProjectPatch(BaseModel):
    status: Status | None = None  # type: ignore[valid-type]
    status_note: str = Field(default="", max_length=500)
    overview: str | None = Field(default=None, max_length=8000)
    target: str | None = Field(default=None, max_length=10, description="YYYY-MM-DD, or an empty string to clear it")
    sharing: Sharing | None = None  # type: ignore[valid-type]


@router.patch("/{project}")
def update_project(project: str, body: ProjectPatch, app=Depends(core), dev: Device = Depends(require("write"))):
    actor = f"device:{dev.name}"
    if body.status is not None:
        _call(app.projects.set_status, project, body.status, note=body.status_note, actor=actor)
    if body.overview is not None or body.target is not None or body.sharing is not None:
        return _call(app.projects.update, project, overview=body.overview, target=body.target, sharing=body.sharing,
                     actor=actor)
    return _call(app.projects.dashboard, project)


class TaskBody(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    due: str | None = Field(default=None, max_length=10)
    priority: Literal["highest", "high", "medium", "low", "lowest"] | None = None


@router.post("/{project}/tasks")
def add_task(project: str, body: TaskBody, app=Depends(core), dev: Device = Depends(require("write"))):
    return _call(app.projects.add_task, project, body.text, due=body.due, priority=body.priority,
                 actor=f"device:{dev.name}")


class MilestoneBody(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    due: str | None = Field(default=None, max_length=10)


@router.post("/{project}/milestones")
def add_milestone(project: str, body: MilestoneBody, app=Depends(core), dev: Device = Depends(require("write"))):
    return _call(app.projects.add_milestone, project, body.text, due=body.due, actor=f"device:{dev.name}")


class TextBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


@router.post("/{project}/objectives")
def add_objective(project: str, body: TextBody, app=Depends(core), dev: Device = Depends(require("write"))):
    return _call(app.projects.add_objective, project, body.text, actor=f"device:{dev.name}")


class DecisionBody(BaseModel):
    decision: str = Field(min_length=1, max_length=500)
    rationale: str = Field(default="", max_length=2000)


@router.post("/{project}/decisions")
def add_decision(project: str, body: DecisionBody, app=Depends(core), dev: Device = Depends(require("write"))):
    return _call(app.projects.add_decision, project, body.decision, rationale=body.rationale, actor=f"device:{dev.name}")


@router.post("/{project}/progress")
def log_progress(project: str, body: TextBody, app=Depends(core), dev: Device = Depends(require("write"))):
    return _call(app.projects.log_progress, project, body.text, actor=f"device:{dev.name}")


@router.post("/{project}/questions")
def add_question(project: str, body: TextBody, app=Depends(core), dev: Device = Depends(require("write"))):
    return _call(app.projects.add_question, project, body.text, actor=f"device:{dev.name}")


class NoteRefBody(BaseModel):
    note: str = Field(min_length=1, max_length=300)


@router.post("/{project}/attach")
def attach(project: str, body: NoteRefBody, app=Depends(core), dev: Device = Depends(require("write"))):
    """Make an existing note part of the project (its frontmatter gains the project; nothing is copied)."""
    return _call(app.projects.attach, project, body.note, actor=f"device:{dev.name}")


@router.post("/{project}/detach")
def detach(project: str, body: NoteRefBody, app=Depends(core), dev: Device = Depends(require("write"))):
    return _call(app.projects.detach, project, body.note, actor=f"device:{dev.name}")


@router.post("/{project}/dependencies")
def add_dependency(project: str, body: NoteRefBody, app=Depends(core), dev: Device = Depends(require("write"))):
    return _call(app.projects.add_dependency, project, body.note, actor=f"device:{dev.name}")


@router.delete("/{project}/dependencies")
def remove_dependency(project: str, note: str = Query(min_length=1, max_length=300), app=Depends(core),
                      dev: Device = Depends(require("write"))):
    return _call(app.projects.remove_dependency, project, note, actor=f"device:{dev.name}")


@router.get("/{project}/related")
def related(project: str, app=Depends(core), dev: Device = Depends(require("read")),
            limit: int = Query(default=15, ge=1, le=60)):
    """Notes elsewhere in the vault the project could use, each with the reason it was suggested."""
    return {"items": _call(app.projects.related_knowledge, project, limit=limit)}
