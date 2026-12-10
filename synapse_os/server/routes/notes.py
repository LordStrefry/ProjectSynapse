"""Notes (read, create, edit with conflict protection, history, restore), search and attachments."""

from __future__ import annotations

import mimetypes
import re

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ...knowledge import taxonomy
from ...schema import NOTE_TYPES, PRIVACY_CLASSES, TYPE_FOLDERS, relation_phrase
from ...util import loads
from ...vault.fs import ConflictError, VaultPathError
from ...vault.markdown import parse_note
from ..auth import Device
from ..deps import core, require

router = APIRouter(prefix="/api", tags=["notes"])
NOTE_COLUMNS = ("id, title, type, path, domain, domains, tags, aliases, status, evidence, privacy, importance, summary, "
                "projects, created, updated, word_count, managed, parse_error")
SORTS = {"updated": "updated DESC", "created": "created DESC", "title": "title COLLATE NOCASE ASC",
         "words": "word_count DESC"}
# Files that may be served from the vault as attachments (never notes, never executable or HTML content).
ATTACHMENT_TYPES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".pdf", ".mp3", ".m4a", ".wav", ".ogg", ".webm",
                    ".mp4", ".csv", ".txt", ".json", ".xlsx", ".docx", ".pptx", ".bib", ".ris"}


def note_row(row) -> dict:
    out = dict(row)
    for key in ("domains", "tags", "aliases", "projects"):
        if key in out:
            out[key] = loads(out[key], [])
    if "managed" in out:
        out["managed"] = bool(out["managed"])
    return out


@router.get("/notes")
def list_notes(app=Depends(core), dev: Device = Depends(require("read")), type: str | None = None,
               domain: str | None = None, tag: str | None = None, q: str | None = None, status: str | None = None,
               privacy: str | None = None, project: str | None = None, sort: str = "updated",
               include_system: bool = False, limit: int = 100, offset: int = 0):
    sql = f"SELECT {NOTE_COLUMNS} FROM notes WHERE 1=1"
    params: list = []
    if type:
        sql += " AND type = ?"
        params.append(type)
    elif not include_system:
        sql += " AND type != 'system'"
    if domain:
        sql += " AND (domain = ? OR domains LIKE ?)"
        params += [domain, f'%"{domain}"%']
    if tag:
        sql += " AND tags LIKE ?"
        params.append(f'%"{tag}"%')
    if status:
        sql += " AND status = ?"
        params.append(status)
    if privacy:
        sql += " AND privacy = ?"
        params.append(privacy)
    if project:
        sql += " AND projects LIKE ?"
        params.append(f"%{project}%")
    if q:
        sql += " AND (title LIKE ? OR aliases LIKE ?)"
        params += [f"%{q}%", f"%{q}%"]
    total = app.db.scalar(sql.replace(f"SELECT {NOTE_COLUMNS}", "SELECT COUNT(*)", 1), params)
    sql += f" ORDER BY {SORTS.get(sort, SORTS['updated'])} LIMIT ? OFFSET ?"
    params += [max(1, min(limit, 500)), max(0, offset)]
    return {"total": total, "notes": [note_row(r) for r in app.db.query(sql, params)]}


@router.get("/notes/types")
def note_types(dev: Device = Depends(require("read"))):
    return {"types": NOTE_TYPES, "folders": TYPE_FOLDERS, "privacy_classes": PRIVACY_CLASSES,
            "domains": {k: d.label for k, d in taxonomy.DOMAINS.items()},
            "groups": {k: g.label for k, g in taxonomy.GROUPS.items()}}


@router.get("/notes/{note_id}")
def get_note(note_id: str, app=Depends(core), dev: Device = Depends(require("read"))):
    try:
        row, text, file_hash = app.notes.read(note_id)
    except LookupError as exc:
        raise HTTPException(404, "No such note") from exc
    parsed = parse_note(text, row["path"])
    db = app.db
    # "label" says how each link reads from this note: (A, causes, B) is "causes" from A and "is caused by" from B,
    # and a link written with an inverse spelling ("caused_by") is marked reversed.
    outgoing = [{**dict(r), "reversed": bool(r["reversed"]), "label": relation_phrase(r["rel"], r["reversed"], "out")}
                for r in db.query(
        "SELECT l.rel, l.kind, l.status, l.confidence, l.evidence, l.dst_id, l.dst_name, l.by, l.reversed, "
        "n.title AS dst_title, n.type AS dst_type FROM links l LEFT JOIN notes n ON n.id = l.dst_id WHERE l.src_id = ? "
        "ORDER BY l.kind != 'relation', l.rel", (row["id"],))]
    incoming = [{**dict(r), "reversed": bool(r["reversed"]), "label": relation_phrase(r["rel"], r["reversed"], "in")}
                for r in db.query(
        "SELECT l.rel, l.kind, l.status, l.confidence, l.src_id, l.reversed, n.title AS src_title, n.type AS src_type "
        "FROM links l JOIN notes n ON n.id = l.src_id WHERE l.dst_id = ? AND l.src_id != ? ORDER BY l.kind != 'relation', "
        "n.title", (row["id"], row["id"]))]
    claims = [{**dict(r), "sources": loads(r["sources"], []), "attrs": loads(r["attrs"], {})}
              for r in db.query("SELECT * FROM claims WHERE note_id = ? ORDER BY line", (row["id"],))]
    source = db.one("SELECT * FROM sources WHERE note_id = ?", (row["id"],))
    return {
        "note": note_row(db.one(f"SELECT {NOTE_COLUMNS} FROM notes WHERE id = ?", (row["id"],))),
        "text": text,
        "hash": file_hash,
        "frontmatter": parsed.frontmatter,
        "body": parsed.body,
        "outgoing": outgoing,
        "incoming": incoming,
        "claims": claims,
        "questions": [dict(r) for r in db.query("SELECT * FROM questions WHERE note_id = ? ORDER BY line", (row["id"],))],
        "source": ({**dict(source), "authors": loads(source["authors"], [])} if source else None),
        "history": app.fs.history(row["path"])[:50],
    }


class NoteCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    type: str = "note"
    body: str = Field(default="", max_length=500_000)
    summary: str | None = Field(default=None, max_length=2000)
    domain: str | None = None
    tags: list[str] = Field(default_factory=list)
    privacy: str | None = None
    project: str | None = None


@router.post("/notes")
def create_note(body: NoteCreate, app=Depends(core), dev: Device = Depends(require("write"))):
    if body.type not in NOTE_TYPES or body.type in ("system", "conversation"):
        raise HTTPException(400, f"Notes of type '{body.type}' cannot be created here")
    if body.privacy and body.privacy not in PRIVACY_CLASSES:
        raise HTTPException(400, "Unknown privacy class")
    tags = [re.sub(r"[^\w/\-]", "-", t.strip().lstrip("#"))[:60] for t in body.tags if t.strip()]
    fm = {"domain": body.domain, "tags": tags, "created_by": "user", "status": "user-asserted"}
    if body.project:
        fm["projects"] = [f"[[{body.project}]]"]
    ref = app.notes.create(note_type=body.type, title=body.title.strip(), summary=body.summary, frontmatter=fm,
                           privacy=body.privacy, body_prefix=body.body or None, summary_label="Summary")
    app.sentinel.audit(dev.id, "note-created", ref.path, "")
    return {"id": ref.id, "path": ref.path, "title": ref.title}


class NoteUpdate(BaseModel):
    text: str = Field(max_length=2_000_000)
    expected_hash: str = Field(min_length=8, max_length=128)


@router.put("/notes/{note_id}")
def update_note(note_id: str, body: NoteUpdate, app=Depends(core), dev: Device = Depends(require("write"))):
    """Replace the whole note text. Refused (409) if the file changed since it was loaded, e.g. in Obsidian."""
    try:
        result = app.notes.write_full(note_id, body.text, expected_hash=body.expected_hash, actor=dev.id)
    except LookupError as exc:
        raise HTTPException(404, "No such note") from exc
    except ConflictError as exc:
        _row, current, current_hash = app.notes.read(note_id)
        raise HTTPException(409, {"error": "The note was changed elsewhere (for example in Obsidian) after you opened "
                                           "it. Your text was not saved; merge your changes into the current version.",
                                  "current_text": current, "current_hash": current_hash}) from exc
    return {"id": result.id, "path": result.path, "hash": app.fs.file_hash(result.path)}


class FrontmatterPatch(BaseModel):
    values: dict[str, object]


PROTECTED_FM = {"id", "synapse", "created"}


@router.patch("/notes/{note_id}/frontmatter")
def patch_frontmatter(note_id: str, body: FrontmatterPatch, app=Depends(core), dev: Device = Depends(require("write"))):
    bad = PROTECTED_FM.intersection(body.values)
    if bad:
        raise HTTPException(400, f"These fields are managed by SYNAPSE: {', '.join(sorted(bad))}")
    if "privacy" in body.values and body.values["privacy"] not in PRIVACY_CLASSES:
        raise HTTPException(400, "Unknown privacy class")
    try:
        result = app.notes.set_frontmatter(note_id, body.values, history="Properties edited in SYNAPSE")
    except LookupError as exc:
        raise HTTPException(404, "No such note") from exc
    return {"changed": result.changed}


class RenameBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)


@router.post("/notes/{note_id}/rename")
def rename_note(note_id: str, body: RenameBody, app=Depends(core), dev: Device = Depends(require("write"))):
    try:
        ref = app.notes.rename(note_id, body.title.strip())
    except LookupError as exc:
        raise HTTPException(404, "No such note") from exc
    return {"id": ref.id, "path": ref.path, "title": ref.title}


@router.get("/notes/{note_id}/history/{version}")
def note_version(note_id: str, version: str, app=Depends(core), dev: Device = Depends(require("read"))):
    row = _row(app, note_id)
    try:
        return {"version": version, "text": app.fs.read_version(row["path"], version)}
    except (FileNotFoundError, VaultPathError) as exc:
        raise HTTPException(404, "No such version") from exc


class RestoreBody(BaseModel):
    version: str


@router.post("/notes/{note_id}/restore")
def restore_version(note_id: str, body: RestoreBody, app=Depends(core), dev: Device = Depends(require("write"))):
    row = _row(app, note_id)
    try:
        old = app.fs.read_version(row["path"], body.version)
    except (FileNotFoundError, VaultPathError) as exc:
        raise HTTPException(404, "No such version") from exc
    current_hash = app.fs.file_hash(row["path"])
    app.notes.write_full(row["id"], old, expected_hash=current_hash, actor=dev.id)
    app.sentinel.audit(dev.id, "note-restored", row["path"], body.version)
    return {"ok": True, "hash": app.fs.file_hash(row["path"])}


def _row(app, note_id: str):
    try:
        return app.notes.get_row(note_id)
    except LookupError as exc:
        raise HTTPException(404, "No such note") from exc


# ---------------------------------------------------------------------------------------------- search
@router.get("/search")
def search(q: str = Query("", max_length=500), app=Depends(core), dev: Device = Depends(require("read")),
           limit: int = 20, offset: int = 0, type: str | None = None, domain: str | None = None,
           expand: bool = True):
    filters = {}
    if type:
        filters["types"] = [type]
    if domain:
        filters["domains"] = [domain]
    return app.search.search(q, limit=max(1, min(limit, 100)), offset=max(0, offset), filters=filters, expand=expand)


@router.get("/search/everything")
def search_everything(q: str = Query(..., min_length=1, max_length=500), app=Depends(core),
                      dev: Device = Depends(require("read")), limit: int = 8):
    return app.search.search_everything(q, limit=max(1, min(limit, 50)))


# ---------------------------------------------------------------------------------------------- attachments
@router.get("/vault-file")
def vault_file(path: str = Query(..., max_length=500), app=Depends(core), dev: Device = Depends(require("read"))):
    """Serve an attachment from the vault. Path traversal and note/HTML files are refused."""
    try:
        resolved = app.fs.resolve(path)
    except VaultPathError as exc:
        raise HTTPException(400, str(exc)) from exc
    suffix = resolved.suffix.lower()
    if suffix not in ATTACHMENT_TYPES or not resolved.is_file():
        raise HTTPException(404, "No such attachment")
    media = mimetypes.guess_type(resolved.name)[0] or "application/octet-stream"
    headers = {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"}
    if suffix == ".svg":
        media = "image/svg+xml"
    disposition = "inline" if suffix in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".pdf", ".mp3", ".m4a", ".wav",
                                         ".ogg", ".webm", ".mp4", ".txt"} else "attachment"
    return FileResponse(resolved, media_type=media, headers=headers, content_disposition_type=disposition)
