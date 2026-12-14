"""The document library: resumable uploads of large books, the list of imported books, and folder imports.

**Uploads.** A 400 MB textbook is never one request. The client creates an upload (``POST /api/uploads``), sends the
file in pieces of the size the server names (``PUT /api/uploads/{id}?offset=N``, each piece the raw request body), and
the server starts checking and registering the book as soon as the last piece is in. After a dropped connection, a
sleeping phone or a restart of SYNAPSE the client asks where the upload stands (``GET /api/uploads/{id}``) and goes on
from there. No request limit is raised: the ordinary ones stay, and a piece may be a little over the piece size.

**Books.** ``/api/library`` lists the imported books with progress and an estimate of the time left; a book's pages
are readable, searchable and citable while it is still being imported.

**Folders.** ``/api/library/folders`` imports every book in a folder of the computer that runs SYNAPSE, without any
browser upload. Paired devices can do it only for the folders listed on that computer in ``library.import_folders``.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.requests import ClientDisconnect

from ...library.folders import FolderError, allowed_roots, folder_view, resolve_folder, scan_folder, start_folder_import
from ...library.service import ACTIONS, LibraryError
from ...library.uploads import UploadError
from ..auth import Device
from ..deps import RateLimiter, core, require

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["library"])
upload_limiter = RateLimiter(limit=60, window=300.0)   # new uploads per device; pieces are not limited
folder_limiter = RateLimiter(limit=10, window=300.0)
FLUSH_BYTES = 1024 * 1024  # blocks of the request are gathered to about this size before each write


def _error(exc: UploadError) -> HTTPException:
    detail: dict = {"error": str(exc)}
    if exc.received is not None:
        detail["received"] = exc.received
    return HTTPException(exc.status, detail)


def _library(app):
    return app.library


# ================================================================================================ uploads
class UploadBody(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0)
    fingerprint: str | None = Field(default=None, max_length=200)   # name + size + modified time, made by the client
    sha256: str | None = Field(default=None, max_length=64)         # of the whole file, when the client has it
    privacy: str | None = None
    project: str | None = Field(default=None, max_length=200)
    title: str | None = Field(default=None, max_length=200)
    when: str | None = Field(default=None, max_length=40)           # start the import: now, tonight, or a time


@router.post("/uploads")
def create_upload(body: UploadBody, app=Depends(core), dev: Device = Depends(require("write"))):
    """Start an upload of a PDF or EPUB, or continue an unfinished one of the same file from this device."""
    upload_limiter.check(dev.id)
    try:
        out = _library(app).uploads.create(device=dev.id, filename=body.filename, size=body.size,
                                           fingerprint=body.fingerprint, sha256=body.sha256, privacy=body.privacy,
                                           project=body.project, title=body.title, when=body.when,
                                           origin="phone" if dev.kind == "phone" else "user")
    except UploadError as exc:
        raise _error(exc) from exc
    return out


@router.get("/uploads")
def list_uploads(app=Depends(core), dev: Device = Depends(require("write")), all: bool = False):
    """This device's uploads (an administrator can ask for everyone's with ``all=true``)."""
    admin = dev.allows("admin") and all
    manager = _library(app).uploads
    return {"uploads": manager.list(dev.id, admin=admin), "chunk_size": manager.chunk_size}


@router.get("/uploads/{upload_id}")
def get_upload(upload_id: str, app=Depends(core), dev: Device = Depends(require("write"))):
    try:
        return _library(app).uploads.get(upload_id, dev.id, admin=dev.allows("admin"))
    except UploadError as exc:
        raise _error(exc) from exc


@router.put("/uploads/{upload_id}")
async def put_piece(upload_id: str, request: Request, offset: int = Query(ge=0), app=Depends(core),
                    dev: Device = Depends(require("write"))):
    """One piece of an upload: the raw request body, starting at ``offset``. The server must hold exactly
    ``offset`` bytes already; if it does not, it answers 409 with the offset to continue from. A piece is written to
    disk in small blocks as it arrives, so even a large piece is never held in memory."""
    manager = _library(app).uploads
    admin = dev.allows("admin")
    try:
        piece = manager.chunk(upload_id, dev.id, offset, checksum=request.headers.get("x-chunk-sha256"), admin=admin)
        await run_in_threadpool(piece.open)
    except UploadError as exc:
        raise _error(exc) from exc
    try:
        buffer, held = [], 0
        async for block in request.stream():
            if not block:
                continue
            buffer.append(block)
            held += len(block)
            if held >= FLUSH_BYTES:
                await run_in_threadpool(piece.write, b"".join(buffer))
                buffer, held = [], 0
        if buffer:
            await run_in_threadpool(piece.write, b"".join(buffer))
        result = await run_in_threadpool(piece.commit)
    except ClientDisconnect:
        await run_in_threadpool(piece.abort)
        return JSONResponse({"error": "The connection was closed before the piece arrived."}, status_code=499)
    except UploadError as exc:
        await run_in_threadpool(piece.abort)
        raise _error(exc) from exc
    except BaseException:
        await run_in_threadpool(piece.abort)
        raise
    out = dict(result)
    if result["complete"]:
        # The last piece starts the check and the registration at once, so a phone that goes to sleep right after
        # sending it does not leave the book waiting for a second request.
        try:
            out["upload"] = await run_in_threadpool(manager.complete, upload_id, dev.id, admin=admin)
        except UploadError as exc:
            raise _error(exc) from exc
    return out


@router.post("/uploads/{upload_id}/complete")
def complete_upload(upload_id: str, app=Depends(core), dev: Device = Depends(require("write"))):
    """Check the finished file and add it to the library (done automatically with the last piece; this is for a
    retry after a failure that left the data on this computer). Returns at once; the upload shows ``verifying``."""
    try:
        return JSONResponse(_library(app).uploads.complete(upload_id, dev.id, admin=dev.allows("admin")),
                            status_code=202)
    except UploadError as exc:
        raise _error(exc) from exc


@router.delete("/uploads/{upload_id}")
def cancel_upload(upload_id: str, app=Depends(core), dev: Device = Depends(require("write"))):
    try:
        _library(app).uploads.cancel(upload_id, dev.id, admin=dev.allows("admin"))
    except UploadError as exc:
        raise _error(exc) from exc
    return {"ok": True}


# ================================================================================================ folders
class FolderBody(BaseModel):
    path: str = Field(min_length=1, max_length=1000)
    recursive: bool = True
    mode: str = "reference"           # reference: read the books where they are; copy: keep a copy in SYNAPSE
    privacy: str | None = None
    project: str | None = Field(default=None, max_length=200)
    again: bool = False               # also look at files seen by an earlier import


@router.get("/library/folders")
def folders(app=Depends(core), dev: Device = Depends(require("admin"))):
    """The folders other devices may import from (set on the computer itself) and the recent folder imports."""
    lib = _library(app)
    return {"roots": [str(r) for r in allowed_roots(app)],
            "imports": [folder_view(lib, j) for j in lib.store.folder_imports(limit=20)],
            "how_to_add": "On the computer that runs SYNAPSE: synapse library folders add <folder>"}


@router.get("/library/folders/browse")
def browse_folder(app=Depends(core), dev: Device = Depends(require("admin")),
                  path: str | None = Query(default=None, max_length=1000)):
    """Sub-folders of an allowed folder, with how many books each holds directly (to choose what to import)."""
    roots = allowed_roots(app)
    if not path:
        return {"path": None, "parent": None, "folders": [{"path": str(r), "name": r.name or str(r), "books": None}
                                                          for r in roots]}
    try:
        here = resolve_folder(app, path, trusted=False)
    except FolderError as exc:
        raise HTTPException(400, str(exc)) from exc
    entries = []
    try:
        names = sorted(p for p in here.iterdir() if p.is_dir() and not p.is_symlink() and not p.name.startswith("."))
    except OSError as exc:
        raise HTTPException(400, f"This folder cannot be read: {exc.strerror or exc}") from exc
    for sub in names[:300]:
        count = scan_folder(sub, recursive=False, max_books=10000, max_entries=10000)
        entries.append({"path": str(sub), "name": sub.name, "books": len(count.books)})
    direct = scan_folder(here, recursive=False, max_books=10000, max_entries=10000)
    parent = here.parent if any(here != r for r in roots) and any(r in here.parents for r in roots) else None
    return {"path": str(here), "parent": str(parent) if parent else None, "books_here": len(direct.books),
            "folders": entries}


@router.post("/library/folders/import")
def import_folder(body: FolderBody, app=Depends(core), dev: Device = Depends(require("admin"))):
    """Queue the import of every book in an allowed folder. Returns at once; the books are read in the background."""
    folder_limiter.check(dev.id)
    try:
        job = start_folder_import(_library(app), body.path, recursive=body.recursive, mode=body.mode,
                                  privacy=body.privacy, project=body.project, origin="api", again=body.again)
    except FolderError as exc:
        raise HTTPException(400, str(exc)) from exc
    except LibraryError as exc:
        raise HTTPException(400, str(exc)) from exc
    return JSONResponse(job, status_code=202)


# ================================================================================================ books
class ActionBody(BaseModel):
    action: str


@router.get("/library")
def library_overview(app=Depends(core), dev: Device = Depends(require("read")),
                     state: str | None = Query(default=None, max_length=200), limit: int = Query(100, ge=1, le=500),
                     offset: int = Query(0, ge=0)):
    """The imported books (newest first) with their progress, and totals for the whole library."""
    lib = _library(app)
    states = [s for s in (state or "").split(",") if s] or None
    return {"documents": lib.list(status=states, limit=limit, offset=offset), "status": lib.status()}


@router.get("/library/{doc_id}")
def get_document(doc_id: str, app=Depends(core), dev: Device = Depends(require("read"))):
    try:
        return _library(app).get(doc_id)
    except LookupError as exc:
        raise HTTPException(404, "No such book in the library.") from exc


@router.get("/library/{doc_id}/pages/{page}")
def get_page(doc_id: str, page: int, app=Depends(core), dev: Device = Depends(require("read"))):
    """One page (or chapter) as it was read, with its printed page number and the citation of the book."""
    try:
        return _library(app).page(doc_id, page)
    except LookupError as exc:
        raise HTTPException(404, "No such book in the library.") from exc
    except LibraryError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/library/{doc_id}/action")
def document_action(doc_id: str, body: ActionBody, app=Depends(core), dev: Device = Depends(require("write"))):
    """pause, resume, cancel, retry, run-now, approve (a book with personal identifiers) or reread."""
    if body.action not in ACTIONS:
        raise HTTPException(400, f"Unknown action. Use one of: {', '.join(ACTIONS)}.")
    try:
        out = _library(app).action(doc_id, body.action)
    except LookupError as exc:
        raise HTTPException(404, "No such book in the library.") from exc
    except (LibraryError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    app.sentinel.audit(dev.id, f"library-{body.action}", doc_id, "")
    return out


@router.delete("/library/{doc_id}")
def remove_document(doc_id: str, app=Depends(core), dev: Device = Depends(require("write")),
                    permanent: bool = False):
    """Remove a book: its pages, its note, and the copy SYNAPSE keeps (moved to the trash unless ``permanent``,
    which needs the admin permission). A file that was only referenced in a folder is never touched."""
    if permanent and not dev.allows("admin"):
        raise HTTPException(403, "Deleting permanently needs the admin permission on this device.")
    try:
        out = _library(app).remove(doc_id, permanent=permanent)
    except LookupError as exc:
        raise HTTPException(404, "No such book in the library.") from exc
    app.sentinel.audit(dev.id, "library-remove", doc_id, "permanent" if permanent else "to the trash")
    return out

