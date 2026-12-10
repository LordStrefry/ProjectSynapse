"""Document ingestion: uploads (raw request body), web pages, the ingestion log and reprocessing.

Uploads are sent as the raw request body (``Content-Type: application/octet-stream``) with the file name in the
query string, so nothing is spooled to temporary files before SENTINEL has screened it. Ingestion runs as a
background job unless ``wait=true``; progress is published on ``/api/events`` as ``job.updated``.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ...config import PRIVACY_ORDER
from ...ingest import IngestError
from ..auth import Device
from ..deps import RateLimiter, core, require

router = APIRouter(prefix="/api", tags=["ingest"])
ingest_limiter = RateLimiter(limit=60, window=300.0)


def _actor(dev: Device) -> str:
    return f"device:{dev.name}"


def _check_privacy(privacy: str | None) -> None:
    if privacy is not None and privacy not in PRIVACY_ORDER:
        raise HTTPException(400, f"Unknown privacy class. Use one of: {', '.join(PRIVACY_ORDER)}.")


def _run(app, kind: str, label: str, func, *, wait: bool, params: dict):
    """Run ``func(progress)`` now (wait=true) or as a background job (202 + job id)."""
    if wait:
        return func(lambda _f, _m="": None)
    job_id = app.jobs.submit(kind, lambda progress: func(progress), params=params, message=f"Queued: {label}")
    return JSONResponse({"job": job_id, "status": "queued"}, status_code=202)


@router.post("/ingest/upload")
async def upload(request: Request, app=Depends(core), dev: Device = Depends(require("write")),
                 filename: str = Query(min_length=1, max_length=255), privacy: str | None = None,
                 allow_sensitive: bool = False, use_ai: bool = True, lookup: bool | None = None,
                 approve_external_ai: bool = False, project: str | None = Query(default=None, max_length=200),
                 title: str | None = Query(default=None, max_length=200), wait: bool = False,
                 replace_existing: bool = False):
    ingest_limiter.check(dev.id)
    _check_privacy(privacy)
    data = await request.body()
    if not data:
        raise HTTPException(400, "The upload is empty.")
    options = dict(privacy=privacy, allow_sensitive=allow_sensitive, use_ai=use_ai, lookup_metadata=lookup,
                   approve_external_ai=approve_external_ai, project=project, title=title, actor=_actor(dev),
                   replace_existing=replace_existing)

    def work(progress):
        return app.ingest.ingest_bytes(data, filename, progress=progress, **options).as_dict()

    if wait:
        try:
            return await run_in_threadpool(work, lambda _f, _m="": None)
        except IngestError as exc:
            raise HTTPException(400, str(exc)) from exc
    return _run(app, "ingest", filename, work, wait=False, params={"filename": filename, "size": len(data)})


class UrlBody(BaseModel):
    url: str = Field(min_length=4, max_length=2000)
    privacy: str | None = None
    allow_sensitive: bool = False
    use_ai: bool = True
    lookup: bool | None = None
    approve_external_ai: bool = False
    project: str | None = Field(default=None, max_length=200)
    title: str | None = Field(default=None, max_length=200)
    wait: bool = False
    replace_existing: bool = False


@router.post("/ingest/url")
def ingest_url(body: UrlBody, app=Depends(core), dev: Device = Depends(require("write"))):
    ingest_limiter.check(dev.id)
    _check_privacy(body.privacy)
    options = dict(privacy=body.privacy, allow_sensitive=body.allow_sensitive, use_ai=body.use_ai,
                   lookup_metadata=body.lookup, approve_external_ai=body.approve_external_ai, project=body.project,
                   title=body.title, actor=_actor(dev), replace_existing=body.replace_existing)

    def work(progress):
        return app.ingest.ingest_url(body.url, progress=progress, **options).as_dict()

    try:
        return _run(app, "ingest", body.url[:80], work, wait=body.wait, params={"url": body.url[:300]})
    except IngestError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/ingest")
def ingest_log(app=Depends(core), dev: Device = Depends(require("read")), limit: int = 50, offset: int = 0):
    return {"files": app.ingest.list(limit=max(1, min(limit, 500)), offset=max(0, offset))}


@router.get("/ingest/{ingest_id}")
def ingest_get(ingest_id: str, app=Depends(core), dev: Device = Depends(require("read"))):
    try:
        return app.ingest.get(ingest_id)
    except LookupError as exc:
        raise HTTPException(404, "No such ingested file.") from exc


class ReprocessBody(BaseModel):
    use_ai: bool = True
    lookup: bool | None = None
    allow_sensitive: bool = False
    approve_external_ai: bool = False
    wait: bool = False


@router.post("/ingest/{ingest_id}/reprocess")
def reprocess(ingest_id: str, body: ReprocessBody, app=Depends(core), dev: Device = Depends(require("write"))):
    ingest_limiter.check(dev.id)
    try:
        app.ingest.get(ingest_id)
    except LookupError as exc:
        raise HTTPException(404, "No such ingested file.") from exc

    def work(progress):
        return app.ingest.reprocess(ingest_id, use_ai=body.use_ai, lookup_metadata=body.lookup,
                                    allow_sensitive=body.allow_sensitive, approve_external_ai=body.approve_external_ai,
                                    progress=progress, actor=_actor(dev)).as_dict()

    try:
        return _run(app, "reprocess", ingest_id, work, wait=body.wait, params={"ingest_id": ingest_id})
    except IngestError as exc:
        raise HTTPException(400, str(exc)) from exc
