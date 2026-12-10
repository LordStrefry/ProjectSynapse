"""System status (real numbers only), live events, settings, secrets, logs and jobs."""

from __future__ import annotations

import asyncio
import json
import queue
import threading
import time
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ... import __version__
from ...knowledge import taxonomy
from ...secrets import SecretNameError
from ...settings import change_fingerprint, plan_changes, public_config
from ...util import iso, utcnow
from ..auth import Device
from ..deps import core, public_base, require

router = APIRouter(prefix="/api", tags=["system"])

_status_cache: dict[str, tuple[float, object]] = {}
_status_lock = threading.Lock()


def _cached(key: str, ttl: float, func):
    now = time.monotonic()
    with _status_lock:
        hit = _status_cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    value = func()
    with _status_lock:
        _status_cache[key] = (now, value)
    return value


def clear_status_cache() -> None:
    with _status_lock:
        _status_cache.clear()


@router.get("/health")
def health():
    """Unauthenticated liveness probe (used by the offline-capable phone app). Reveals nothing else."""
    return {"ok": True, "name": "SYNAPSE"}


def knowledge_stats(app) -> dict:
    db = app.db
    by_type = {r["type"]: r["n"] for r in db.query("SELECT type, COUNT(*) AS n FROM notes GROUP BY type")}
    claims = {r["status"]: r["n"] for r in db.query("SELECT status, COUNT(*) AS n FROM claims GROUP BY status")}
    domains = [dict(r) for r in db.query(
        "SELECT domain, COUNT(*) AS n FROM notes WHERE domain IS NOT NULL AND domain != '' AND type != 'system' "
        "GROUP BY domain ORDER BY n DESC LIMIT 12")]
    for d in domains:
        d["label"] = taxonomy.domain_label(d["domain"])
    since = iso(utcnow() - timedelta(days=7 * 12))
    weekly = [dict(r) for r in db.query(
        "SELECT strftime('%Y-%W', created) AS week, COUNT(*) AS n FROM notes WHERE created >= ? AND type != 'system' "
        "GROUP BY week ORDER BY week", (since,))]
    return {
        "notes": sum(by_type.values()),
        "notes_by_type": by_type,
        "claims": sum(claims.values()),
        "claims_by_status": claims,
        "relations": db.scalar("SELECT COUNT(*) FROM links WHERE kind = 'relation'"),
        "proposed_relations": db.scalar("SELECT COUNT(*) FROM links WHERE kind = 'relation' AND status = 'proposed'"),
        "links": db.scalar("SELECT COUNT(*) FROM links"),
        "sources": db.scalar("SELECT COUNT(*) FROM sources"),
        "conversations": db.scalar("SELECT COUNT(*) FROM conversations"),
        "messages": db.scalar("SELECT COUNT(*) FROM messages"),
        "memories_by_kind": {r["kind"]: r["n"] for r in db.query("SELECT kind, COUNT(*) AS n FROM memories GROUP BY kind")},
        "open_questions": db.scalar("SELECT COUNT(*) FROM questions WHERE answered = 0"),
        "research_sessions": db.scalar("SELECT COUNT(*) FROM research_sessions"),
        "documents": db.scalar("SELECT COUNT(*) FROM ingested_files"),
        "top_domains": domains,
        "notes_per_week": weekly,
        "review_open": app.review.counts(),
        "discoveries_new": db.scalar("SELECT COUNT(*) FROM discoveries WHERE status = 'new'"),
    }


def provider_status(app) -> dict:
    def build():
        tiers = {t: app.ai.best_label(t) for t in ("light", "standard", "advanced")}
        return {"providers": app.ai.status(), "best": tiers}

    return _cached("providers", 15.0, build)


@router.get("/status")
def status(app=Depends(core), dev: Device = Depends(require("read"))):
    cfg = app.config
    vault = cfg.vault_path
    return {
        "version": __version__,
        "server_time": iso(),
        "device": dev.as_dict(),
        "vault": {"path": str(vault), "exists": vault.exists(), "watching": app._watcher is not None},
        "knowledge": knowledge_stats(app),
        "intelligence": provider_status(app),
        "research_sources": _cached("sources", 30.0, app.research.source_status),
        "search": _cached("search", 10.0, app.search.status),
        "cost": {"zero_cost_mode": cfg.cost.zero_cost_mode, "usage": app.sentinel.usage_summary()},
        "privacy": {"external_ai_allowed": cfg.privacy.external_ai_allowed, "default": cfg.privacy.default_privacy,
                    "default_document": cfg.privacy.default_document_privacy},
        "voice": voice_status(app),
        "backup": backup_status(app),
        "devices": app.db.scalar("SELECT COUNT(*) FROM devices WHERE revoked = 0"),
        "jobs_running": app.db.scalar("SELECT COUNT(*) FROM jobs WHERE status IN ('queued', 'running')"),
    }


def voice_status(app) -> dict:
    services = getattr(app, "voice", None)
    try:
        return services.status() if services is not None else {"enabled": app.config.voice.enabled}
    except Exception as exc:  # noqa: BLE001
        return {"enabled": app.config.voice.enabled, "error": str(exc)}


def backup_status(app) -> dict:
    """The part of the backup status every paired device may see (the full status is admin-only)."""
    status = app.backups.status()
    latest = status["latest"]
    return {"enabled": status["enabled"], "snapshots": status["snapshots"], "next_due": status["next_due"],
            "latest": {"id": latest["id"], "created": latest["created"], "reason": latest["reason"]} if latest else None,
            "busy": status["busy"], "last_error": status["last_error"]}


@router.get("/activity")
def activity(app=Depends(core), dev: Device = Depends(require("read")), limit: int = 30):
    limit = max(1, min(limit, 200))
    db = app.db
    recent_notes = [dict(r) for r in db.query(
        "SELECT id, title, type, path, domain, updated, created, status FROM notes WHERE type != 'system' "
        "ORDER BY updated DESC LIMIT ?", (limit,))]
    research = [dict(r) for r in db.query(
        "SELECT id, question, mode, status, created, finished, conversation_id, note_id, summary "
        "FROM research_sessions WHERE private = 0 ORDER BY created DESC LIMIT ?", (min(limit, 20),))]
    events = [e for e in app.events.recent[-limit:]][::-1]
    return {"recent_notes": recent_notes, "research_sessions": research, "events": events}


@router.get("/events")
async def events(request: Request, app=Depends(core), dev: Device = Depends(require("read"))):
    """Server-sent events: note changes, review items, job progress... (no content of private notes)."""
    token, q = app.events.subscribe()

    async def stream():
        try:
            yield "retry: 4000\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.to_thread(q.get, True, 15.0)
                except queue.Empty:
                    yield ": keep-alive\n\n"
                    continue
                payload = json.dumps(event.get("data"), default=str, ensure_ascii=False)
                yield f"event: {event['kind']}\ndata: {payload}\n\n"
        finally:
            app.events.unsubscribe(token)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------------------------------------- jobs
@router.get("/jobs")
def jobs(app=Depends(core), dev: Device = Depends(require("read")), limit: int = 50):
    return {"jobs": app.jobs.list(limit=max(1, min(limit, 200)))}


@router.get("/jobs/{job_id}")
def job(job_id: str, app=Depends(core), dev: Device = Depends(require("read"))):
    data = app.jobs.get(job_id)
    if data is None:
        raise HTTPException(404, "No such job")
    return data


@router.post("/index/rebuild")
def rebuild(app=Depends(core), dev: Device = Depends(require("admin"))):
    def work(progress):
        progress(0.05, "Rebuilding indexes from the vault")
        report = app.indexer.rebuild()
        return report.as_dict()

    app.sentinel.audit(dev.id, "index-rebuild", "", "")
    return {"job": app.jobs.submit("rebuild", work)}


# ---------------------------------------------------------------------------------------------- settings
class SettingsPatch(BaseModel):
    changes: dict[str, object] = Field(default_factory=dict)
    confirm_token: str | None = None


@router.get("/settings")
def get_settings(app=Depends(core), dev: Device = Depends(require("admin"))):
    return {"config": public_config(app.config), "secrets": app.secrets.names(),
            "config_file": str(app.paths.config_file), "home": str(app.paths.home)}


@router.patch("/settings")
def patch_settings(body: SettingsPatch, app=Depends(core), dev: Device = Depends(require("admin"))):
    if not body.changes:
        raise HTTPException(400, "No changes given")
    try:
        new_config, confirmations = plan_changes(app.config, body.changes)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(400, f"Unknown setting {exc}") from exc
    except ValueError as exc:
        raise HTTPException(400, f"Invalid value: {exc}") from exc
    fingerprint = change_fingerprint(body.changes)
    if confirmations and not app.sentinel.consume_confirmation(body.confirm_token, "settings", fingerprint):
        token = app.sentinel.issue_confirmation("settings", fingerprint)
        raise HTTPException(409, {"confirm_required": True, "confirmations": confirmations, "confirm_token": token,
                                  "message": "These changes need your explicit confirmation."})
    app.apply_config(new_config)
    clear_status_cache()
    app.sentinel.audit(dev.id, "settings-changed", ",".join(sorted(body.changes)), json.dumps(body.changes, default=str)[:900])
    return {"ok": True, "config": public_config(app.config)}


class SecretBody(BaseModel):
    value: str = Field(min_length=1, max_length=4000)


@router.put("/secrets/{name}")
def put_secret(name: str, body: SecretBody, app=Depends(core), dev: Device = Depends(require("admin"))):
    try:
        where = app.secrets.set(name, body.value.strip())
    except SecretNameError as exc:
        raise HTTPException(400, str(exc)) from exc
    clear_status_cache()
    app.sentinel.audit(dev.id, "secret-set", name, where)
    return {"ok": True, "stored_in": where}


@router.delete("/secrets/{name}")
def delete_secret(name: str, app=Depends(core), dev: Device = Depends(require("admin"))):
    try:
        app.secrets.delete(name)
    except SecretNameError as exc:
        raise HTTPException(400, str(exc)) from exc
    clear_status_cache()
    app.sentinel.audit(dev.id, "secret-deleted", name, "")
    return {"ok": True}


# ---------------------------------------------------------------------------------------------- transparency
@router.get("/providers")
def providers(app=Depends(core), dev: Device = Depends(require("read"))):
    return {**provider_status(app), "routing": app.config.providers.routing.model_dump(),
            "zero_cost_mode": app.config.cost.zero_cost_mode, "usage": app.sentinel.usage_summary()}


@router.post("/providers/refresh")
def refresh_providers(app=Depends(core), dev: Device = Depends(require("read"))):
    clear_status_cache()
    return provider_status(app)


@router.get("/transmissions")
def transmissions(app=Depends(core), dev: Device = Depends(require("admin")), limit: int = 200):
    return {"transmissions": app.sentinel.transmissions(limit=max(1, min(limit, 1000)))}


@router.get("/audit")
def audit(app=Depends(core), dev: Device = Depends(require("admin")), limit: int = 200):
    return {"audit": app.sentinel.audit_log(limit=max(1, min(limit, 1000)))}


@router.get("/system/hardware")
def hardware(app=Depends(core), dev: Device = Depends(require("admin"))):
    from ...hardware import detect

    return _cached("hardware", 300.0, lambda: detect(app.paths.home, app.config.vault_path,
                                                      app.config.providers.ollama.base_url))


def _remote_view(request: Request, app, status) -> dict:
    base, how = public_base(request, app)
    return {**status.as_dict(), "trust_tailscale_name": app.config.server.trust_tailscale_name,
            "pinned_url": app.config.server.public_base_url,
            "this_device": {"base_url": base, "access": how, "secure": base.startswith("https://") or how == "local"}}


@router.get("/system/remote")
def remote_access(request: Request, app=Depends(core), dev: Device = Depends(require("admin"))):
    """Whether your other devices can reach SYNAPSE through Tailscale, and what to do if not (read-only)."""
    return _remote_view(request, app, app.remote.get(max_age=60))


@router.post("/system/remote/refresh")
def remote_refresh(request: Request, app=Depends(core), dev: Device = Depends(require("admin"))):
    return _remote_view(request, app, app.remote.refresh())
