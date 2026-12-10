"""Backups, restore, backup archives and knowledge exports (admin devices only).

Restoring and deleting a backup are destructive: the first request answers 409 with a single-use confirmation
token and a description of what will happen; the client repeats the request with that token. Archives and
exports are prepared as jobs and then downloaded from ``/api/downloads/{name}``; prepared files are removed
after a day.
"""

from __future__ import annotations

import os
import re
import tempfile
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from ...backup import BackupError
from ...config import PRIVACY_ORDER
from ...export import FORMATS, export_knowledge
from ..auth import Device
from ..deps import core, require

router = APIRouter(prefix="/api", tags=["backups"])
DOWNLOAD_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.zip$")
DOWNLOAD_TTL_SECONDS = 24 * 3600


def _actor(dev: Device) -> str:
    return f"device:{dev.name}"


def _job(app, kind: str, label: str, func, *, wait: bool, params: dict):
    if wait:
        try:
            return func(lambda _f, _m="": None)
        except BackupError as exc:
            raise HTTPException(400, str(exc)) from exc
    job_id = app.jobs.submit(kind, func, params=params, message=f"Queued: {label}")
    return JSONResponse({"job": job_id, "status": "queued"}, status_code=202)


def _clean_downloads(app) -> None:
    folder = app.paths.exports_dir
    folder.mkdir(parents=True, exist_ok=True)
    for item in folder.iterdir():
        try:
            if time.time() - item.stat().st_mtime > DOWNLOAD_TTL_SECONDS:
                item.unlink()
        except OSError:
            pass


def _snapshot(app, snapshot_id: str) -> dict:
    snap = next((s for s in app.backups.list() if s["id"] == snapshot_id), None)
    if snap is None:
        raise HTTPException(404, "No such backup snapshot.")
    return snap


# ------------------------------------------------------------------------------------------ backups
@router.get("/backups")
def backups(app=Depends(core), dev: Device = Depends(require("admin"))):
    return {"status": app.backups.status(), "snapshots": app.backups.list()}


class CreateBody(BaseModel):
    label: str | None = Field(default=None, max_length=200)
    keep: bool = False
    wait: bool = False


@router.post("/backups")
def create_backup(body: CreateBody, app=Depends(core), dev: Device = Depends(require("admin"))):
    def work(progress):
        return app.backups.create("manual", label=body.label, keep=body.keep, progress=progress)

    return _job(app, "backup", "backup", work, wait=body.wait, params={"label": body.label})


class VerifyBody(BaseModel):
    deep: bool = False
    wait: bool = True


@router.post("/backups/{snapshot_id}/verify")
def verify_backup(snapshot_id: str, body: VerifyBody, app=Depends(core), dev: Device = Depends(require("admin"))):
    _snapshot(app, snapshot_id)
    return _job(app, "backup-verify", snapshot_id, lambda progress: app.backups.verify(snapshot_id, deep=body.deep),
                wait=body.wait, params={"id": snapshot_id, "deep": body.deep})


class ConfirmBody(BaseModel):
    confirm_token: str | None = None
    wait: bool = False


def _confirm(app, action: str, snapshot_id: str, token: str | None, message: str) -> None:
    if not app.sentinel.consume_confirmation(token, action, snapshot_id):
        raise HTTPException(409, {"confirm_required": True, "message": message,
                                  "confirm_token": app.sentinel.issue_confirmation(action, snapshot_id)})


@router.post("/backups/{snapshot_id}/restore")
def restore_backup(snapshot_id: str, body: ConfirmBody, app=Depends(core), dev: Device = Depends(require("admin"))):
    snap = _snapshot(app, snapshot_id)
    _confirm(app, "backup-restore", snapshot_id, body.confirm_token,
             f"Restore the backup from {snap['created']}? Your vault, settings and records will be made to match it. "
             "Files that differ are moved to SYNAPSE's trash and a safety backup is taken first, so this can be undone.")
    return _job(app, "backup-restore", snapshot_id,
                lambda progress: app.backups.restore(snapshot_id, actor=_actor(dev), progress=progress),
                wait=body.wait, params={"id": snapshot_id})


@router.delete("/backups/{snapshot_id}")
def delete_backup(snapshot_id: str, confirm_token: str | None = None, app=Depends(core),
                  dev: Device = Depends(require("admin"))):
    snap = _snapshot(app, snapshot_id)
    _confirm(app, "backup-delete", snapshot_id, confirm_token,
             f"Delete the backup from {snap['created']}? Files only this backup holds are removed permanently.")
    try:
        result = app.backups.delete(snapshot_id)
    except BackupError as exc:
        raise HTTPException(409, str(exc)) from exc
    app.sentinel.audit(_actor(dev), "backup-delete", snapshot_id, "")
    return result


@router.post("/backups/{snapshot_id}/archive")
def archive_backup(snapshot_id: str, body: ConfirmBody, app=Depends(core), dev: Device = Depends(require("admin"))):
    _snapshot(app, snapshot_id)
    _clean_downloads(app)
    name = f"synapse-backup-{snapshot_id}.zip"

    def work(progress):
        info = app.backups.archive(snapshot_id, app.paths.exports_dir / name, progress=progress)
        app.sentinel.audit(_actor(dev), "backup-archive", snapshot_id, "prepared for download")
        return {**info, "download": f"/api/downloads/{name}", "path": None}

    return _job(app, "backup-archive", snapshot_id, work, wait=body.wait, params={"id": snapshot_id})


@router.post("/backups/import")
async def import_backup(request: Request, app=Depends(core), dev: Device = Depends(require("admin"))):
    """Upload a backup archive (raw request body). It is added to the backup store; restore it afterwards."""
    folder = app.paths.uploads_dir
    folder.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(folder), prefix="archive-", suffix=".zip")
    try:
        size = 0
        with os.fdopen(fd, "wb") as out:
            async for chunk in request.stream():
                out.write(chunk)
                size += len(chunk)
        if not size:
            raise HTTPException(400, "The upload is empty.")
        from fastapi.concurrency import run_in_threadpool

        try:
            result = await run_in_threadpool(app.backups.import_archive, tmp)
        except BackupError as exc:
            raise HTTPException(400, str(exc)) from exc
        app.sentinel.audit(_actor(dev), "backup-import", result["id"], f"{size} bytes")
        return result
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


# ------------------------------------------------------------------------------------------ exports
class ExportBody(BaseModel):
    max_privacy: str = "academic-confidential"
    formats: list[str] = Field(default_factory=lambda: list(FORMATS))
    wait: bool = False


@router.post("/export")
def export(body: ExportBody, app=Depends(core), dev: Device = Depends(require("admin"))):
    if body.max_privacy not in PRIVACY_ORDER:
        raise HTTPException(400, f"Unknown privacy class. Use one of: {', '.join(PRIVACY_ORDER)}.")
    if not body.formats or any(f not in FORMATS for f in body.formats):
        raise HTTPException(400, f"Formats must be among: {', '.join(FORMATS)}.")
    _clean_downloads(app)
    name = time.strftime("synapse-export-%Y%m%d-%H%M%S.zip", time.gmtime())

    def work(progress):
        info = export_knowledge(app, app.paths.exports_dir / name, max_privacy=body.max_privacy,
                                formats=tuple(body.formats), progress=progress)
        app.sentinel.audit(_actor(dev), "export", name, f"up to {body.max_privacy}: {info['counts'].get('notes', 0)} notes")
        return {**info, "download": f"/api/downloads/{name}", "path": None}

    return _job(app, "export", name, work, wait=body.wait, params={"max_privacy": body.max_privacy})


@router.get("/downloads/{name}")
def download(name: str, app=Depends(core), dev: Device = Depends(require("admin"))):
    if not DOWNLOAD_NAME.match(name):
        raise HTTPException(404, "No such download.")
    path = app.paths.exports_dir / name
    if not path.is_file():
        raise HTTPException(404, "No such download (prepared files are removed after a day).")
    return FileResponse(path, media_type="application/zip", filename=name)
