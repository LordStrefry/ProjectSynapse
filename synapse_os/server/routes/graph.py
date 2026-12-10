"""The knowledge graph (every visualisation mode) and the discovery dashboard."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ...research.engine import MODES
from ..auth import Device
from ..deps import RateLimiter, core, require

router = APIRouter(prefix="/api", tags=["graph"])
approve_limiter = RateLimiter(limit=10, window=60.0)


def _csv(value: str | None) -> list[str] | None:
    items = [v.strip() for v in (value or "").split(",") if v.strip()]
    return items or None


def _node(func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except KeyError as exc:
        raise HTTPException(404, "No such note in the knowledge graph.") from exc


# ------------------------------------------------------------------------------------------ graph
@router.get("/graph/overview")
def overview(app=Depends(core), dev: Device = Depends(require("read"))):
    """Universe mode: clusters of related notes, the disciplines they belong to and how they connect."""
    return app.graph.overview()


@router.get("/graph/subgraph")
def subgraph(app=Depends(core), dev: Device = Depends(require("read")),
             cluster: str | None = None, domain: str | None = None, group: str | None = None,
             types: str | None = None, since: str | None = Query(default=None, max_length=10),
             until: str | None = Query(default=None, max_length=10), evidence: str | None = None,
             statuses: str | None = None, categories: str | None = None, include_links: bool = True,
             min_strength: float = Query(default=0.0, ge=0.0, le=1.0), q: str | None = Query(default=None, max_length=200),
             limit: int = Query(default=1500, ge=1, le=5000)):
    """Discipline, cluster, date and evidence filters (Discipline and Timeline modes use this)."""
    return app.graph.subgraph(cluster=cluster, domain=domain, group=group, types=_csv(types), since=since, until=until,
                              evidence=_csv(evidence), statuses=_csv(statuses), categories=_csv(categories),
                              include_links=include_links, min_strength=min_strength, query=q, limit=limit)


@router.get("/graph/node/{note_id}")
def neighborhood(note_id: str, app=Depends(core), dev: Device = Depends(require("read")),
                 depth: int = Query(default=1, ge=1, le=3), limit: int = Query(default=250, ge=1, le=5000),
                 include_links: bool = True):
    """Focus mode: a note and its neighbourhood, strongest connections first."""
    return _node(app.graph.neighborhood, note_id, depth=depth, limit=limit, include_links=include_links)


@router.get("/graph/edge/{edge_id}")
def relationship(edge_id: int, app=Depends(core), dev: Device = Depends(require("read"))):
    try:
        return app.graph.relationship(edge_id)
    except KeyError as exc:
        raise HTTPException(404, "This relationship is no longer in the knowledge graph.") from exc


@router.get("/graph/paths")
def paths(app=Depends(core), dev: Device = Depends(require("read")), source: str = Query(max_length=40),
          target: str = Query(max_length=40), k: int = Query(default=3, ge=1, le=5),
          max_hops: int = Query(default=6, ge=1, le=10), established_only: bool = False):
    """Connection mode: chains of relationships between two notes, with the weakest link shown."""
    return _node(app.graph.paths, source, target, k=k, max_hops=max_hops, established_only=established_only)


@router.get("/graph/timeline")
def timeline(app=Depends(core), dev: Device = Depends(require("read")), bucket: str = "month"):
    return app.graph.timeline(bucket=bucket)


@router.get("/graph/research/{note_id}")
def research_view(note_id: str, app=Depends(core), dev: Device = Depends(require("read"))):
    """Research mode: sources, claims, evidence levels, questions and contradictions around a topic."""
    return _node(app.graph.research_view, note_id)


@router.get("/graph/project/{note_id}")
def project_view(note_id: str, app=Depends(core), dev: Device = Depends(require("read"))):
    return _node(app.graph.project_view, note_id)


@router.get("/graph/suggestions")
def suggestions(app=Depends(core), dev: Device = Depends(require("read")), limit: int = Query(default=40, ge=1, le=500)):
    """Discovery mode: plausible relationships your notes do not record yet (hypotheses, computed locally)."""
    return {"suggestions": app.graph.suggest_links(limit=limit)}


@router.get("/graph/stats")
def stats(app=Depends(core), dev: Device = Depends(require("read"))):
    return app.graph.stats()


class Positions(BaseModel):
    positions: list[dict] = Field(max_length=50_000)


@router.put("/graph/positions")
def save_positions(body: Positions, app=Depends(core), dev: Device = Depends(require("write"))):
    """Remember the layout the interface computed, so the graph looks the same next time and on other devices."""
    return {"saved": app.graph.save_positions(body.positions)}


# ------------------------------------------------------------------------------------------ discovery
@router.get("/discoveries")
def discoveries(app=Depends(core), dev: Device = Depends(require("read")), status: str = "new",
                kind: str | None = None, limit: int = Query(default=50, ge=1, le=500)):
    weights = sorted(app.discovery.weights().items(), key=lambda kv: -abs(kv[1]))[:20]
    return {"items": app.discovery.list(status=status, kind=kind, limit=limit), "counts": app.discovery.counts(),
            "refreshed": app.db.get_meta("discovery_refreshed"),
            "interests": [{"key": k, "weight": w} for k, w in weights]}


@router.post("/discoveries/refresh")
def refresh(app=Depends(core), dev: Device = Depends(require("write"))):
    """Recompute suggestions from your notes. Local analysis only: nothing is sent anywhere."""
    return app.discovery.refresh()


class ApproveBody(BaseModel):
    research: bool = True
    mode: str = "standard"
    question: str | None = Field(default=None, max_length=2000)


def _discovery(func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except KeyError as exc:
        raise HTTPException(404, "No such suggestion.") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/discoveries/{discovery_id}/approve")
def approve(discovery_id: str, body: ApproveBody, app=Depends(core), dev: Device = Depends(require("ask"))):
    """Approve a suggestion; with research on, this authorises research on its question (a background job)."""
    approve_limiter.check(dev.id)
    if body.mode not in MODES:
        raise HTTPException(400, f"Unknown research mode '{body.mode}'.")
    return _discovery(app.discovery.approve, discovery_id, research=body.research, mode=body.mode,
                      actor=dev.id, question=body.question)


class DismissBody(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


@router.post("/discoveries/{discovery_id}/dismiss")
def dismiss(discovery_id: str, body: DismissBody, app=Depends(core), dev: Device = Depends(require("write"))):
    return _discovery(app.discovery.dismiss, discovery_id, reason=body.reason, actor=dev.id)


class FeedbackBody(BaseModel):
    useful: bool
    comment: str | None = Field(default=None, max_length=500)


@router.post("/discoveries/{discovery_id}/feedback")
def feedback(discovery_id: str, body: FeedbackBody, app=Depends(core), dev: Device = Depends(require("write"))):
    return _discovery(app.discovery.feedback, discovery_id, useful=body.useful, comment=body.comment)
