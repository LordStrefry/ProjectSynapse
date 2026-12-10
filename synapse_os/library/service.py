"""The document library: textbooks and other long documents, imported in the background and searchable by page.

How a book gets in (none of it needs the network or an AI model):

1. **Arrive.** A file comes from a chunked browser upload, from a folder on this computer (read in place or copied),
   or from the command line. It is never read into memory whole: it is hashed and copied in blocks.
2. **Register.** Its SHA-256 identifies it. The same book twice (even if it was first ingested the ordinary way) is
   reported, not stored again. The size is checked against the document, storage and free-disk limits.
3. **Queue.** One task in NOCTURNE's document-import queue reads it (``importer.py``). Reading runs in a separate
   low-priority process, a few pages at a time, and the document row remembers the next page to read, so an
   interrupted import continues where it stopped.
4. **Use.** Pages become searchable as they are read, so questions can already use a book that is half imported.
   Answers cite the printed page number. The vault gets one note per book (details, how to cite, contents).

Everything in ``library.db`` is derived from the original files; ``reindex`` rebuilds it.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

from ..config import PRIVACY_ORDER
from ..util import loads, parse_iso, utcnow
from .store import LibraryStore

log = logging.getLogger(__name__)

EXTENSIONS = {".pdf": "pdf", ".epub": "epub"}
BLOCK = 4 * 1024 * 1024
GB = 1024 ** 3
ACTIONS = ("pause", "resume", "cancel", "retry", "run-now", "approve", "reread")
STATE_LABELS = {
    "queued": "Waiting to start", "reading": "Reading pages", "waiting": "Waiting to continue", "paused": "Paused",
    "awaiting-approval": "Needs your approval", "done": "Ready", "failed": "Failed", "cancelled": "Cancelled",
}
PERMANENT = ("encrypted", "drm", "unreadable", "missing", "changed", "not-a-book")


class LibraryError(ValueError):
    """A problem the user can act on (unsupported file, too large, not enough room, unknown document)."""


def human_size(n: float) -> str:
    value = float(n)
    for unit in ("bytes", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"  # pragma: no cover


def human_duration(seconds: float | None) -> str | None:
    if seconds is None:
        return None
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "under a minute"
    minutes = round(seconds / 60)
    if minutes < 90:
        return f"about {minutes} min"
    hours, rest = divmod(minutes, 60)
    return f"about {hours} h {rest:02d} min" if hours < 24 else f"about {hours / 24:.1f} days"


def kind_of(name: str) -> str | None:
    return EXTENSIONS.get(Path(name or "").suffix.lower())


def sniff(path: Path, kind: str) -> bool:
    """Does the start of the file look like what its name says? (A renamed file would only fail later, slowly.)"""
    try:
        with open(path, "rb") as fh:
            head = fh.read(1024)
    except OSError:
        return False
    if kind == "pdf":
        return b"%PDF-" in head
    return head[:4] in (b"PK\x03\x04", b"PK\x05\x06")


def sha256_file(path: Path, *, stop: Callable[[], bool] | None = None) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(BLOCK)
            if not block:
                break
            digest.update(block)
            if stop is not None and stop():
                raise LibraryError("Stopped.")
    return digest.hexdigest()


def copy_with_hash(src: Path, dst: Path) -> str:
    """Copy ``src`` to ``dst`` in blocks and return the SHA-256 of what was copied (one read of the source)."""
    digest = hashlib.sha256()
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        while True:
            block = fin.read(BLOCK)
            if not block:
                break
            digest.update(block)
            fout.write(block)
        fout.flush()
        os.fsync(fout.fileno())
    return digest.hexdigest()


def excerpt(text: str, terms: list[str], width: int = 900) -> str:
    """A window of about ``width`` characters of ``text`` around where the query terms occur (the start of the text
    when none is found), cut at word boundaries, with … where text was left out."""
    text = re.sub(r"[ \t]+", " ", text or "").strip()
    if len(text) <= width:
        return text
    low = text.lower()
    spots = []
    for term in terms:
        term = term.lower().strip("*")
        if len(term) >= 3:
            pos = low.find(term[:max(3, len(term) - 2)])  # a rough stem: "infections" also finds "infection"
            if pos >= 0:
                spots.append(pos)
    centre = sorted(spots)[len(spots) // 2] if spots else 0
    start = max(0, centre - width // 4)
    end = min(len(text), start + width)
    start = max(0, end - width)
    if start > 0:
        gap = text.find(" ", start)
        start = gap + 1 if 0 <= gap < start + 40 else start
    if end < len(text):
        gap = text.rfind(" ", start, end)
        end = gap if gap > start + width // 2 else end
    return ("… " if start > 0 else "") + text[start:end].strip() + (" …" if end < len(text) else "")


class LibraryService:
    def __init__(self, app):
        self.app = app
        self._store: LibraryStore | None = None
        self._lock = threading.Lock()
        self._doc_locks: dict[str, threading.RLock] = {}
        self._last_event: dict[str, float] = {}

    # ================================================================================================ plumbing
    @property
    def cfg(self):
        return self.app.config.library

    @property
    def store(self) -> LibraryStore:
        if self._store is None:
            with self._lock:
                if self._store is None:
                    self.app.paths.library_dir.mkdir(parents=True, exist_ok=True)
                    self._store = LibraryStore(self.app.paths.library_dir / "library.db")
        return self._store

    def close(self) -> None:
        if self._store is not None:
            self._store.close()
            self._store = None

    @contextmanager
    def writing(self, doc_id: str):
        """Held while pages are written or the document is removed, so a removal never races a write."""
        with self._lock:
            lock = self._doc_locks.setdefault(doc_id, threading.RLock())
        with lock:
            yield

    def publish(self, kind: str, data: dict, *, throttle: float = 0.0) -> None:
        key = f"{kind}:{data.get('id')}"
        now = time.monotonic()
        if throttle and now - self._last_event.get(key, 0.0) < throttle:
            return
        self._last_event[key] = now
        events = getattr(self.app, "events", None)
        if events is not None:
            events.publish(kind, data)

    # ================================================================================================ limits
    def space(self) -> dict:
        folder = self.app.paths.library_dir
        folder.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(folder).free
        stored = self.store.db.scalar("SELECT COALESCE(SUM(size), 0) FROM docs WHERE status != 'removed' AND stored "
                                      "LIKE 'library:%'") or 0
        spooled = 0
        spool = self.app.paths.library_spool_dir
        if spool.exists():
            for entry in spool.iterdir():
                try:
                    spooled += entry.stat().st_size
                except OSError:
                    pass
        cfg = self.cfg
        return {"free_bytes": free, "stored_bytes": int(stored), "spool_bytes": spooled,
                "limit_bytes": int(cfg.max_storage_gb * GB), "min_free_bytes": int(cfg.min_free_gb * GB),
                "max_document_bytes": int(cfg.max_document_gb * GB)}

    def check_room(self, size: int, *, adding: bool = True) -> None:
        """Refuse a document that is too large, or that would use more storage than the limits allow."""
        space = self.space()
        if size > space["max_document_bytes"]:
            raise LibraryError(f"This file is {human_size(size)}. The limit is {self.cfg.max_document_gb:g} GB per "
                               "document (Settings → Library).")
        if not adding:
            return
        if space["stored_bytes"] + space["spool_bytes"] + size > space["limit_bytes"]:
            raise LibraryError(f"The library would pass its limit of {self.cfg.max_storage_gb:g} GB "
                               f"({human_size(space['stored_bytes'])} is used). Remove books you no longer need, or "
                               "raise the limit in Settings → Library.")
        if space["free_bytes"] - size < space["min_free_bytes"]:
            raise LibraryError(f"This computer has {human_size(space['free_bytes'])} free; SYNAPSE keeps at least "
                               f"{self.cfg.min_free_gb:g} GB free. Free some disk space first.")

    # ================================================================================================ adding
    def _final_path(self, sha: str, kind: str) -> Path:
        return self.app.paths.library_originals_dir / sha[:2] / f"{sha}.{kind}"

    def duplicate_of(self, sha: str) -> dict | None:
        """The document already holding this exact file, in the library or ingested the ordinary way."""
        doc = self.store.doc_by_sha(sha)
        if doc is not None and doc["status"] != "removed":
            return {"where": "library", "doc": doc, "note_id": doc["note_id"], "title": doc["title"] or
                    doc["original_name"], "when": doc["created"]}
        row = self.app.db.one("SELECT * FROM ingested_files WHERE sha256 = ?", (sha,))
        if row is not None and row["note_id"] and self.app.db.one("SELECT 1 FROM notes WHERE id = ?",
                                                                    (row["note_id"],)):
            note = self.app.notes.get_row(row["note_id"])
            return {"where": "documents", "doc": None, "note_id": row["note_id"], "title": note["title"],
                    "when": row["ingested"]}
        return None

    def add_file(self, path: str | Path, *, filename: str | None = None, mode: str = "copy",
                 privacy: str | None = None, project: str | None = None, title: str | None = None,
                 source: str = "local", origin: str = "user", when: str | None = None, run_now: bool = False,
                 device: str | None = None, index_existing: bool = False) -> dict:
        """Register one PDF or EPUB and queue its import.

        ``mode``: ``copy`` keeps a copy in SYNAPSE's library folder; ``reference`` reads the file where it is (it is
        never moved, changed or deleted); ``adopt`` takes over a file SYNAPSE itself made (a finished upload) by
        renaming it into the library. Returns ``{"duplicate", "doc", "message", "task"}``."""
        from ..ingest.service import clean_filename

        if mode not in ("copy", "reference", "adopt"):
            raise LibraryError(f"Unknown mode {mode!r}.")
        src = Path(path)
        name = clean_filename(filename or src.name)
        kind = kind_of(name)
        if kind is None:
            raise LibraryError(f"{name}: only PDF and EPUB books can be imported into the library "
                               f"(this is a {Path(name).suffix or 'file without an extension'}). Other files go "
                               "through Documents.")
        if privacy is not None and privacy not in PRIVACY_ORDER:
            raise LibraryError(f"Unknown privacy class '{privacy}'. Use one of: {', '.join(PRIVACY_ORDER)}.")
        privacy = privacy or self.app.config.privacy.default_document_privacy
        project_id = self.app.ingest._project(project) if project else None
        try:
            size = src.stat().st_size
        except OSError as exc:
            raise LibraryError(f"{name}: the file cannot be read ({exc.strerror or exc}).") from exc
        if not src.is_file() or size == 0:
            raise LibraryError(f"{name}: the file is empty or is not a regular file.")
        if not sniff(src, kind):
            raise LibraryError(f"{name}: this does not look like a real {kind.upper()} file (its first bytes are "
                               "wrong). Was it renamed or cut off?")
        self.check_room(size, adding=mode == "copy")
        tmp: Path | None = None
        if mode == "copy":
            final_dir = self.app.paths.library_originals_dir
            final_dir.mkdir(parents=True, exist_ok=True)
            tmp = final_dir / f".{uuid.uuid4().hex}.tmp"
            try:
                sha = copy_with_hash(src, tmp)
            except OSError as exc:
                tmp.unlink(missing_ok=True)
                raise LibraryError(f"{name}: could not be copied ({exc.strerror or exc}). Is the disk full?") from exc
        else:
            sha = sha256_file(src)
        dup = self.duplicate_of(sha)
        if dup and dup["where"] == "documents" and index_existing:
            from ..config import privacy_rank

            old_note = self.app.notes.get_row(dup["note_id"])
            privacy = max((privacy, old_note["privacy"]), key=privacy_rank)
            old_projects = loads(old_note["projects"], [])
            if len(old_projects) > 1 or (old_projects and project_id and project_id not in old_projects):
                if tmp is not None:
                    tmp.unlink(missing_ok=True)
                raise LibraryError("The existing note has conflicting project membership. Keep the original import.")
            project_id = project_id or next(iter(old_projects), None)
            dup = None
        if dup is not None:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
            if mode == "adopt":
                src.unlink(missing_ok=True)
            return {"duplicate": True, "doc": self._brief(dup["doc"]) if dup["doc"] else None,
                    "note_id": dup["note_id"], "task": None,
                    "message": f"This book is already in your knowledge base as “{dup['title']}” "
                               f"(added {str(dup['when'])[:10]}), so it was not added again."}
        try:
            if mode == "copy":
                final = self._final_path(sha, kind)
                final.parent.mkdir(parents=True, exist_ok=True)
                os.replace(tmp, final)  # type: ignore[arg-type]
                stored = f"library:originals/{sha[:2]}/{final.name}"
            elif mode == "adopt":
                final = self._final_path(sha, kind)
                final.parent.mkdir(parents=True, exist_ok=True)
                os.replace(src, final)
                stored = f"library:originals/{sha[:2]}/{final.name}"
            else:
                stored = "ref:" + str(src.resolve())
        except OSError as exc:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
            raise LibraryError(f"{name}: could not be stored ({exc.strerror or exc}).") from exc
        doc = self.store.create_doc(kind=kind, original_name=name, stored=stored, size=size, privacy=privacy,
                                    source=source, sha256=sha, project=project_id, title=title)
        try:
            task = self.app.nocturne.submit_import(doc, origin=origin, when=when, run_now=run_now)
        except Exception:
            self.store.delete_doc(doc)
            if mode != "reference":
                self._remove_original(doc, permanent=True)
            raise
        self.store.update_doc(doc["id"], task_id=task["id"])
        self.app.sentinel.audit("user" if origin in ("user", "phone") else "synapse", "library-add", doc["id"],
                                f"{name}, {human_size(size)}, {mode}, {privacy}")
        self.publish("library.added", {"id": doc["id"], "name": name})
        return {"duplicate": False, "doc": self.view(self.store.doc(doc["id"])), "note_id": None, "task": task,
                "message": f"“{name}” ({human_size(size)}) was added to the import queue."}

    def _brief(self, doc: dict) -> dict:
        return {"id": doc["id"], "title": doc["title"] or doc["original_name"], "status": doc["status"],
                "note_id": doc["note_id"]}

    # ================================================================================================ files
    def path_of(self, doc: dict) -> Path:
        """Where a document's file is now. Raises ``ReaderError`` when it is gone or has changed."""
        from .reader import ReaderError

        stored = doc["stored"] or ""
        if stored.startswith("library:"):
            base = self.app.paths.library_dir.resolve()
            path = (base / stored[8:]).resolve()
            try:
                path.relative_to(base)
            except ValueError as exc:
                raise ReaderError("missing", "The stored path is outside the library folder.") from exc
        elif stored.startswith("ref:"):
            path = Path(stored[4:])
        else:
            raise ReaderError("missing", "The document has no stored file.")
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise ReaderError("missing", "The file is no longer there"
                              + (f" ({path})" if stored.startswith("ref:") else "") + ".") from exc
        if size != doc["size"]:
            raise ReaderError("changed", "The file has changed since it was added (its size is different). Add it "
                              "again as a new document.")
        return path

    def _remove_original(self, doc: dict, *, permanent: bool) -> str | None:
        stored = doc.get("stored") or ""
        if not stored.startswith("library:"):
            return None  # a referenced file is the user's own; SYNAPSE never touches it
        base = self.app.paths.library_dir.resolve()
        path = (base / stored[8:]).resolve()
        try:
            path.relative_to(base)
        except ValueError:
            return None
        if not path.exists():
            return None
        try:
            if permanent:
                path.unlink()
                return "original file deleted"
            dest = self.app.paths.trash_dir / "originals" / path.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(dest))
            return "original file moved to SYNAPSE trash"
        except OSError as exc:
            return f"the original file could not be removed ({exc})"

    # ================================================================================================ views
    def _task(self, doc: dict) -> dict | None:
        if not doc.get("task_id"):
            return None
        return self.app.nocturne.store.get(doc["task_id"])

    def reconcile(self, doc: dict, task: dict | None) -> dict:
        """Bring the document's status in line with how its task ended (however the task was stopped or retried)."""
        if task is None or doc["status"] in ("removed", "done"):
            return doc
        status, error = doc["status"], doc["error"]
        if task["terminal"]:
            if task["state"] == "cancelled" and status != "cancelled":
                status = "cancelled"
            elif task["state"] == "failed" and status != "failed":
                status, error = "failed", task.get("last_error") or task.get("message")
            elif task["state"] in ("completed", "flagged") and status not in ("failed", "done"):
                status, error = "failed", "The import ended before the whole document was read."
        elif status in ("cancelled", "failed"):
            status, error = "queued", None  # the task was started again
        if (status, error) != (doc["status"], doc["error"]):
            self.store.update_doc(doc["id"], status=status, error=error)
            doc = {**doc, "status": status, "error": error}
        return doc

    def state_of(self, doc: dict, task: dict | None) -> str:
        if doc["status"] in ("done", "failed", "cancelled"):
            return doc["status"]
        if task is None:
            return "queued"
        state = task["state"]
        if state in ("paused", "awaiting-approval"):
            return state
        if state in ("planning", "retrieving", "processing", "analyzing", "verifying"):
            return "reading"
        # Queued again after part of the book was read (a game started, the disk was nearly full, a retry is
        # scheduled): it continues from the saved page, so it is not "waiting to start".
        return "waiting" if (doc["next_page"] or 0) > 0 else "queued"

    def view(self, doc: dict, *, task: dict | None = None, detail: bool = False) -> dict:
        task = task if task is not None else self._task(doc)
        doc = self.reconcile(doc, task)
        state = self.state_of(doc, task)
        pages, nxt = doc["pages"] or 0, doc["next_page"] or 0
        progress = 1.0 if state == "done" else (round(nxt / pages, 4) if pages else 0.0)
        eta = doc["eta_seconds"] if state == "reading" else None
        out = {
            "id": doc["id"], "kind": doc["kind"], "title": doc["title"] or doc["original_name"],
            "original_name": doc["original_name"], "size": doc["size"], "state": state,
            "state_label": STATE_LABELS.get(state, state), "status": doc["status"], "pages": pages,
            "pages_read": min(nxt, pages) if pages else 0, "progress": progress, "eta_seconds": eta,
            "eta": human_duration(eta), "rate_pages_per_second": doc["rate_pps"],
            "message": (task or {}).get("message") if state not in ("done",) else None,
            "error": doc["error"], "privacy": doc["privacy"], "project": doc["project"], "source": doc["source"],
            "authors": doc["authors"] or [], "year": doc["year"], "publisher": doc["publisher"], "isbn": doc["isbn"],
            "doi": doc["doi"], "license": doc["license"], "language": doc["language"], "citation": doc["citation"],
            "note_id": doc["note_id"], "task_id": doc["task_id"], "pages_empty": doc["pages_empty"],
            "pages_failed": doc["pages_failed"], "pages_ocr": doc["pages_ocr"], "passages": doc["passages"],
            "characters": doc["chars"], "created": doc["created"], "started": doc["started"],
            "finished": doc["finished"], "stored_in": "library" if (doc["stored"] or "").startswith("library:")
            else "its own folder (referenced, not copied)", "queue": (task or {}).get("queue"),
            "sensitive": doc.get("sensitive"),
        }
        if state == "queued":
            ahead = self.store.db.scalar("SELECT COUNT(*) FROM docs WHERE status IN ('queued', 'reading') AND seq < ?",
                                         (doc["seq"],)) or 0
            out["queue_position"] = int(ahead) + 1
        if detail:
            out["details"] = doc.get("details") or {}
            out["sections"] = self.store.sections(doc["seq"])
            out["issues"] = self.store.issues(doc["seq"], limit=100)
        return out

    def get(self, doc_id: str, *, detail: bool = True) -> dict:
        doc = self.store.doc(doc_id)
        if doc is None or doc["status"] == "removed":
            raise LookupError(doc_id)
        return self.view(doc, detail=detail)

    def list(self, *, status: list[str] | None = None, limit: int = 100, offset: int = 0) -> list[dict]:
        docs = self.store.docs(limit=limit, offset=offset)
        out = []
        for doc in docs:
            doc = {**doc, "labels": None}
            view = self.view(doc)
            if status and view["state"] not in status:
                continue
            out.append(view)
        return out

    def status(self) -> dict:
        stats = self.store.stats()
        counts: dict[str, int] = {}
        reading = None
        for doc in self.store.docs(status=["queued", "reading", "failed", "cancelled"], limit=500):
            view = self.view(doc)
            counts[view["state"]] = counts.get(view["state"], 0) + 1
            if view["state"] == "reading" and reading is None:
                reading = view
        counts["done"] = stats["by_status"].get("done", 0)
        return {"documents": stats["docs"], "pages": stats["pages"], "passages": stats["passages"],
                "characters": stats["chars"], "bytes": stats["bytes"], "index_bytes": stats["index_bytes"],
                "by_state": counts, "reading": reading, "space": self.space(),
                "settings": {k: getattr(self.cfg, k) for k in (
                    "large_file_mb", "large_pages", "max_document_gb", "max_storage_gb", "min_free_gb", "chunk_mb",
                    "upload_expiry_days", "worker_memory_mb", "pages_per_step", "ocr_scanned_pages")},
                "import_folders": list(self.cfg.import_folders)}

    # ================================================================================================ actions
    def action(self, doc_id: str, action: str) -> dict:
        doc = self.store.doc(doc_id)
        if doc is None or doc["status"] == "removed":
            raise LookupError(doc_id)
        if action not in ACTIONS:
            raise LibraryError(f"Unknown action {action!r}.")
        if action == "reread":
            return self.reread(doc_id)
        if not doc["task_id"]:
            raise LibraryError("This document has no import task to act on.")
        task = self.app.nocturne.action(doc["task_id"], action)
        return self.view(self.store.doc(doc_id), task=task)

    def reread(self, doc_id: str) -> dict:
        """Read the whole document again (after an extraction improvement, or if pages were unreadable)."""
        doc = self.store.doc(doc_id)
        if doc is None or doc["status"] == "removed":
            raise LookupError(doc_id)
        task = self._task(doc)
        if task is not None and not task["terminal"]:
            raise LibraryError("This document is being imported right now.")
        with self.writing(doc_id):
            self.store.clear_pages(doc)
            self.store.update_doc(doc_id, status="queued", error=None, started=None, finished=None, eta_seconds=None,
                                  rate_pps=None, sensitive=None)
        doc = self.store.doc(doc_id)
        task = self.app.nocturne.submit_import(doc, origin="user", rerun=True)
        self.store.update_doc(doc_id, task_id=task["id"])
        return self.view(self.store.doc(doc_id), task=task)

    def remove(self, doc_id: str, *, permanent: bool = False) -> dict:
        """Remove a book: its pages, its file (if SYNAPSE keeps a copy) and its note, through the usual forget."""
        doc = self.store.doc(doc_id)
        if doc is None or doc["status"] == "removed":
            raise LookupError(doc_id)
        if doc["note_id"]:
            try:
                self.app.notes.get_row(doc["note_id"])
            except LookupError:
                pass
            else:
                report = self.app.memory.forget(doc["note_id"], permanent=permanent)
                return {"removed": report.removed, "notes": report.notes}
        return {"removed": self.forget_document(doc_id, permanent=permanent), "notes": []}

    def forget_document(self, doc_id: str, *, permanent: bool = False) -> list[str]:
        """Remove a document's pages, task, file copy and registration (the note is the caller's business)."""
        doc = self.store.doc(doc_id)
        if doc is None:
            return []
        messages: list[str] = []
        task = self._task(doc)
        if task is not None and not task["terminal"]:
            try:
                self.app.nocturne.store.cancel(task["id"])
            except Exception:  # noqa: BLE001 - it may have just finished
                pass
        with self.writing(doc_id):
            self.store.update_doc(doc_id, status="removed")
            removed = self.store.delete_doc(doc)
            messages.append(f"{removed:,} page passages removed from the library index")
            note = self._remove_original(doc, permanent=permanent)
            if note:
                messages.append(note)
        self.app.db.execute("DELETE FROM ingested_files WHERE stored_path = ?", (f"libdoc:{doc_id}",))
        if task is not None:
            self.app.review.resolve_by_key_prefix(f"approve-task:{task['id']}", "document removed")
        self.publish("library.removed", {"id": doc_id})
        return messages

    # ================================================================================================ recovery
    def recover(self) -> list[str]:
        """After a restart: a document whose import task is missing gets a new one. (A task that was running when
        SYNAPSE stopped is resumed by NOCTURNE itself, from the document's saved next page.)"""
        fixed = []
        for doc in self.store.docs(status=["queued", "reading"], limit=1000):
            task = self._task(doc)
            if task is None:
                new = self.app.nocturne.submit_import(doc, origin="system", rerun=True)
                self.store.update_doc(doc["id"], task_id=new["id"], status="queued")
                fixed.append(doc["id"])
            else:
                self.reconcile(doc, task)
        self.cleanup_spool()
        return fixed

    def cleanup_spool(self) -> int:
        """Remove spool files nothing refers to (a upload that was abandoned long ago)."""
        spool = self.app.paths.library_spool_dir
        if not spool.exists():
            return 0
        known = {u["id"] for u in self.store.uploads(limit=100000)}
        cutoff = time.time() - 24 * 3600
        removed = 0
        for entry in spool.iterdir():
            stem = entry.name.split(".", 1)[0]
            try:
                if stem not in known and entry.stat().st_mtime < cutoff:
                    entry.unlink()
                    removed += 1
            except OSError:
                pass
        return removed

    # ================================================================================================ reading pages
    def labels_of(self, doc: dict) -> list[str] | None:
        return doc.get("labels") if isinstance(doc.get("labels"), list) else None

    def page_info(self, doc: dict, index: int) -> dict:
        """How a page is named in a citation, and where it sits in the book."""
        from .meta import page_name

        labels = self.labels_of(doc) or []
        label = labels[index] if 0 <= index < len(labels) else None
        section = self.store.section_of(doc["seq"], index)
        return {"index": index, "page": index + 1, "label": label, "name": page_name(label, index, doc["kind"]),
                "section": section["title"] if section else None}

    def page(self, doc_id: str, page: int) -> dict:
        """One page's stored text (page numbers here start at 1, as in the PDF)."""
        doc = self.store.doc(doc_id)
        if doc is None or doc["status"] == "removed":
            raise LookupError(doc_id)
        if not 1 <= page <= max(doc["pages"], 1):
            unit = "chapters" if doc["kind"] == "epub" else "pages"
            raise LibraryError(f"This document has {unit} 1 to {doc['pages']}.")
        info = self.page_info(doc, page - 1)
        text = self.store.page_text(doc["seq"], page - 1)
        read = page - 1 < (doc["next_page"] or 0)
        return {**info, "text": text, "read": read, "title": doc["title"] or doc["original_name"],
                "citation": doc["citation"], "privacy": doc["privacy"]}

    # ================================================================================================ search
    def allowed_docs(self, privacy_max: str | None = None) -> dict[int, dict]:
        """Documents whose pages may be searched: anything with pages read (a half-imported book already counts),
        no more private than the caller may see."""
        from ..config import privacy_rank

        limit = privacy_rank(privacy_max) if privacy_max else None
        out = {}
        for row in self.store.db.query("SELECT seq, id, kind, title, original_name, note_id, privacy, pages, "
                                       "citation FROM docs WHERE status IN ('reading', 'queued', 'done') AND "
                                       "passages > 0"):
            if limit is not None and privacy_rank(row["privacy"]) > limit:
                continue
            out[row["seq"]] = dict(row)
        return out

    def search(self, expr: str, *, privacy_max: str | None = None, limit: int = 30) -> list[dict]:
        """Passages matching an FTS5 expression, with the page they are on, best first."""
        docs = self.allowed_docs(privacy_max)
        if not docs:
            return []
        hits = self.store.search(expr, limit=limit, allowed=set(docs))
        full: dict[int, dict] = {}  # the page labels of a book are long: read them only for books that have hits
        out = []
        for hit in hits:
            doc = docs[hit["seq"]]
            if hit["seq"] not in full:
                full[hit["seq"]] = self.store.doc_by_seq(hit["seq"]) or doc
            info = self.page_info(full[hit["seq"]], hit["page"])
            out.append({**hit, "doc_id": doc["id"], "note_id": doc["note_id"], "kind": doc["kind"],
                        "title": doc["title"] or doc["original_name"], "page_name": info["name"],
                        "section": info["section"]})
        return out

    def passages(self, note_id: str, expr: str, *, limit: int = 3, width: int = 900) -> list[dict]:
        """The best pages of the book behind ``note_id`` for a query, each cut to a window around the match (for
        answers that cite pages)."""
        doc = self.store.doc_by_note(note_id)
        return self._passages(doc, expr, limit, width)

    def document_passages(self, doc_id: str, expr: str | None, *, limit: int = 6) -> list[dict]:
        """Retrieve only indexed pages from one explicitly selected document."""
        doc = self.store.doc(doc_id)
        if doc is None or doc["status"] == "removed":
            raise LookupError(f"No imported book with ID {doc_id}.")
        return self._passages(doc, expr, limit, 900)

    def _passages(self, doc: dict | None, expr: str | None, limit: int, width: int) -> list[dict]:
        if not expr or doc is None or doc["status"] not in ("reading", "queued", "done") or not doc["passages"]:
            return []
        terms = re.findall(r'"([^"]+)"', expr or "")
        hits = self.store.search(expr, limit=limit * 6, allowed={doc["seq"]})
        out, seen = [], set()
        for hit in hits:
            if hit["page"] in seen:
                continue
            seen.add(hit["page"])
            info = self.page_info(doc, hit["page"])
            text = self.store.page_text(doc["seq"], hit["page"])
            out.append({"page": hit["page"], "page_name": info["name"], "section": info["section"],
                        "label": info["label"], "kind": doc["kind"], "note_id": doc["note_id"],
                        "text": excerpt(text, terms, width), "doc_id": doc["id"],
                        "title": doc["title"] or doc["original_name"]})
            if len(out) >= limit:
                break
        return out

    # ================================================================================================ times
    def eta_text(self, doc: dict) -> str | None:
        return human_duration(doc.get("eta_seconds"))

    def age_days(self, doc: dict) -> float:
        moment = parse_iso(doc["created"])
        return (utcnow() - moment).total_seconds() / 86400 if moment else 0.0

