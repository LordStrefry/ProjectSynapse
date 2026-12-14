"""Importing a folder of books from this computer, with no browser upload.

A folder import is a NOCTURNE task of the document-import queue (``import-folder``). It looks through the folder,
and for each PDF or EPUB it has not seen before it registers the book in the library (``LibraryService.add_file``:
hash it in blocks, report a duplicate, queue the book's own import task). The books are then read one after another
by their own tasks, so a folder of a thousand textbooks is a thousand small tasks, not one that must finish whole.

* **Where it reads.** From the command line the person at this computer may import any folder (not SYNAPSE's own data
  folder). A paired device may only import from the folders listed in ``library.import_folders``, which can be changed
  only on this computer (``synapse library folders add``); the setting is not editable through the settings API.
  Without that list, a stolen phone with the "admin" scope could have this computer read any PDF on it.
* **What it never does.** It never follows a symbolic link or a Windows junction, so a link inside an allowed folder
  cannot lead out of it; it never reads outside the folder it was given; in the default ``reference`` mode it never
  moves, changes or deletes your files (the book is read where it lies).
* **Interrupted.** ``seen_files`` remembers each file (path, size, modified time) once it was dealt with, so after a
  shutdown, a pause, or a second run on the same folder, finished files are skipped without reading them again.
"""

from __future__ import annotations

import logging
import os
import stat as stat_module
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..ingest.bulk import IGNORED_DIRS, IGNORED_FILES, MAX_SCANNED
from ..nocturne.handlers import Handler
from ..nocturne.runner import Cancelled, Deferred, Paused, TaskContext
from ..util import iso, truncate
from .importer import Heartbeat
from .service import LibraryError, LibraryService, kind_of

log = logging.getLogger(__name__)

MAX_BOOKS_PER_RUN = 5000   # books registered by one folder import; run it again for the rest
MAX_ERRORS_KEPT = 25
WINDOWS_SKIP = {"$recycle.bin", "system volume information", "recovery", "windows"}
MODES = ("reference", "copy")
REPARSE_POINT = 0x400  # Windows file attribute: a symbolic link, a junction or another redirect


class FolderError(ValueError):
    """A folder that cannot be imported (missing, not allowed, part of SYNAPSE's own data)."""


@dataclass
class Candidate:
    path: str
    size: int
    mtime_ns: int
    kind: str


@dataclass
class Scan:
    books: list[Candidate] = field(default_factory=list)
    others: int = 0           # files that are not PDF or EPUB books
    links: int = 0            # symbolic links and junctions, never followed
    unreadable: int = 0
    entries: int = 0
    truncated: bool = False   # too many entries or books: a smaller folder, or run the import again


def _is_link(entry: os.DirEntry) -> bool:
    try:
        if entry.is_symlink():
            return True
        is_junction = getattr(entry, "is_junction", None)
        if is_junction is not None and is_junction():
            return True
        attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
        return bool(attrs & REPARSE_POINT)
    except OSError:
        return True  # cannot tell: treat as unsafe


def scan_folder(root: Path, *, recursive: bool = True, skip: Path | None = None, max_books: int = MAX_BOOKS_PER_RUN,
                max_entries: int = MAX_SCANNED) -> Scan:
    """Find the PDF and EPUB books under ``root``. Nothing is read, only directory listings and file sizes, and no
    link is followed. ``skip`` is a folder (SYNAPSE's own data) that is left out."""
    out = Scan()
    stack = [root]
    while stack:
        directory = stack.pop()
        try:
            with os.scandir(directory) as it:
                entries = sorted(it, key=lambda e: e.name.lower())
        except OSError:
            out.unreadable += 1
            continue
        subdirs: list[Path] = []
        for entry in entries:
            out.entries += 1
            if out.entries > max_entries:
                out.truncated = True
                return out
            name = entry.name
            low = name.lower()
            if _is_link(entry):
                out.links += 1
                continue
            try:
                is_dir, is_file = entry.is_dir(follow_symlinks=False), entry.is_file(follow_symlinks=False)
            except OSError:
                out.unreadable += 1
                continue
            if is_dir:
                if recursive and not name.startswith(".") and low not in IGNORED_DIRS and low not in WINDOWS_SKIP:
                    path = Path(entry.path)
                    if skip is None or path != skip:
                        subdirs.append(path)
                continue
            if not is_file or name.startswith(".") or low in IGNORED_FILES:
                continue
            kind = kind_of(name)
            if kind is None:
                out.others += 1
                continue
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                out.unreadable += 1
                continue
            if not stat_module.S_ISREG(st.st_mode):
                continue
            if len(out.books) >= max_books:
                out.truncated = True
                return out
            out.books.append(Candidate(entry.path, st.st_size, st.st_mtime_ns, kind))
        stack.extend(reversed(subdirs))  # depth first, in name order
    return out


# ==================================================================================================== which folders
def allowed_roots(app) -> list[Path]:
    """The folders that paired devices may import from (``library.import_folders``), as real paths."""
    roots = []
    for raw in app.config.library.import_folders:
        try:
            roots.append(Path(raw).expanduser().resolve(strict=True))
        except (OSError, RuntimeError):
            continue  # a folder that no longer exists allows nothing
    return roots


def _within(child: Path, parent: Path) -> bool:
    return child == parent or parent in child.parents


def resolve_folder(app, raw: str, *, trusted: bool) -> Path:
    """The real path of a folder to import, or ``FolderError`` saying why it cannot be. ``trusted``: the request
    comes from the command line on this computer. Otherwise the folder must be inside an allowed folder."""
    if not str(raw or "").strip():
        raise FolderError("Choose a folder.")
    try:
        root = Path(str(raw).strip()).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise FolderError(f"{raw}: this folder does not exist or cannot be read.") from exc
    if not root.is_dir():
        raise FolderError(f"{raw}: this is not a folder. To import one book, use its file name.")
    home = app.paths.home.resolve()
    if _within(root, home):
        raise FolderError("This folder is part of SYNAPSE's own data (its library, backups or settings). Import "
                          "from the folder where you keep your books instead.")
    if not trusted:
        roots = allowed_roots(app)
        if not roots:
            raise FolderError("No folder is set up for importing from other devices. On the computer that runs "
                              "SYNAPSE, run: synapse library folders add <folder>")
        if not any(_within(root, r) for r in roots):
            raise FolderError("This folder is not one that other devices may import from. On the computer that runs "
                              "SYNAPSE, run: synapse library folders add <folder>")
        vault = app.config.vault_path
        try:
            if _within(root, vault.resolve()):
                raise FolderError("The vault itself cannot be imported from by other devices.")
        except OSError:
            pass
    return root


def check_allowed_folder(app, raw: str) -> Path:
    """Validate a folder to be added to ``library.import_folders``: it must exist, must not be a whole drive or the
    home folder, and must not be SYNAPSE's own data."""
    root = resolve_folder(app, raw, trusted=True)
    if root.parent == root:
        raise FolderError("A whole drive is too broad. Choose the folder that holds your books.")
    if root == Path.home().resolve():
        raise FolderError("Your whole home folder is too broad. Choose the folder that holds your books.")
    return root


# ==================================================================================================== starting
def start_folder_import(library: LibraryService, path: str, *, recursive: bool = True, mode: str = "reference",
                        privacy: str | None = None, project: str | None = None, origin: str = "cli",
                        again: bool = False, run_now: bool = False) -> dict:
    """Queue the import of every book in a folder. ``origin`` is ``cli`` (this computer's owner: any folder) or
    ``api`` (a paired device: only the allowed folders)."""
    from ..config import PRIVACY_ORDER

    if mode not in MODES:
        raise FolderError(f"Unknown mode {mode!r}. Use one of: {', '.join(MODES)}.")
    if privacy is not None and privacy not in PRIVACY_ORDER:
        raise FolderError(f"Unknown privacy class '{privacy}'. Use one of: {', '.join(PRIVACY_ORDER)}.")
    if origin not in ("cli", "api"):
        raise FolderError(f"Unknown origin {origin!r}.")
    root = resolve_folder(library.app, path, trusted=origin == "cli")
    project_id = library.app.ingest._project(project) if project else None
    job = library.store.create_folder_import(path=str(root), recursive=recursive, mode=mode, privacy=privacy,
                                             project=project_id, origin=origin, again=again)
    try:
        task = library.app.nocturne.submit_folder_import(job, run_now=run_now)
    except Exception:
        library.store.db.execute("DELETE FROM folder_imports WHERE id = ?", (job["id"],))
        raise
    library.store.update_folder_import(job["id"], task_id=task["id"])
    library.app.sentinel.audit("user", "library-folder-import", job["id"],
                               f"{root}, {'with' if recursive else 'without'} subfolders, {mode}")
    library.publish("library.folder", {"id": job["id"], "status": "queued"})
    return folder_view(library, library.store.folder_import(job["id"]))


def folder_view(library: LibraryService, job: dict) -> dict:
    """A folder import as the interface shows it."""
    task = library.app.nocturne.store.get(job["task_id"]) if job.get("task_id") else None
    state = job["status"]
    if state not in ("done", "failed", "cancelled") and task is not None:
        state = {"paused": "paused", "failed": "failed", "cancelled": "cancelled"}.get(task["state"], state)
    total = job["found"] or 0
    handled = job["added"] + job["duplicates"] + job["failed"] + job["skipped"]
    return {"id": job["id"], "path": job["path"], "state": state, "recursive": bool(job["recursive"]),
            "mode": job["mode"], "found": total, "added": job["added"], "duplicates": job["duplicates"],
            "skipped": job["skipped"], "failed": job["failed"], "errors": job["errors"] or [],
            "message": job["message"], "task_id": job["task_id"], "created": job["created"],
            "updated": job["updated"], "finished": job["finished"], "origin": job["origin"],
            "progress": round(min(1.0, handled / total), 3) if total else (1.0 if state == "done" else 0.0)}


# ==================================================================================================== the task
class FolderImportHandler(Handler):
    """The NOCTURNE handler of ``import-folder`` tasks."""

    def run(self, ctx: TaskContext) -> str:
        library: LibraryService = ctx.app.library
        job = library.store.folder_import(ctx.task["origin_ref"] or "")
        if job is None:
            ctx.note("The folder import was removed before it ran.")
            return "done"
        run = FolderRun(ctx, library, job)
        try:
            run.run()
        except Cancelled:
            library.store.update_folder_import(job["id"], status="cancelled", message="Cancelled",
                                               finished=iso())
            library.publish("library.folder", {"id": job["id"], "status": "cancelled"})
            raise
        except Paused:
            library.store.update_folder_import(job["id"], message="Paused")
            raise
        except Deferred as exc:
            library.store.update_folder_import(job["id"], message=f"Waiting: {exc}")
            raise
        return "done"


class FolderRun:
    def __init__(self, ctx: TaskContext, library: LibraryService, job: dict):
        self.ctx, self.library, self.store, self.job = ctx, library, library.store, job
        self.counts = {k: int(job[k]) for k in ("added", "duplicates", "skipped", "failed")}
        self.errors: list[dict] = list(job["errors"] or [])
        self.stopped: str | None = None

    def save(self, **extra: Any) -> None:
        self.store.update_folder_import(self.job["id"], errors=self.errors[:MAX_ERRORS_KEPT], **self.counts, **extra)
        self.library.publish("library.folder", {"id": self.job["id"], "status": "scanning", **self.counts},
                             throttle=1.0)

    def run(self) -> None:
        ctx, job, store = self.ctx, self.job, self.store
        trusted = job["origin"] == "cli"
        try:
            root = resolve_folder(ctx.app, job["path"], trusted=trusted)
        except FolderError as exc:
            self._fail(str(exc))
            return
        store.update_folder_import(job["id"], status="scanning", message="Looking through the folder")
        ctx.check()
        scan = scan_folder(root, recursive=bool(job["recursive"]), skip=ctx.app.paths.home.resolve())
        store.update_folder_import(job["id"], found=len(scan.books))
        total = len(scan.books)
        ctx.note(f"Found {total} book(s) in {root}" + (f"; {scan.others} other file(s) ignored" if scan.others else "")
                 + (f"; {scan.links} link(s) not followed" if scan.links else ""))
        for index, book in enumerate(scan.books):
            ctx.check()
            self._one(root, book, trusted)
            if self.stopped:
                break
            ctx.progress((index + 1) / max(1, total), f"{index + 1} of {total} books checked")
            if (index + 1) % 10 == 0:
                self.save()
        self._finish(scan, total)

    # ------------------------------------------------------------------------------------------ one file
    def _one(self, root: Path, book: Candidate, trusted: bool) -> None:
        job, store, library = self.job, self.store, self.library
        seen = store.seen(book.path)
        if (seen and not job["again"] and seen["size"] == book.size and seen["mtime_ns"] == book.mtime_ns
                and seen["outcome"] in ("added", "duplicate")):
            if seen["job"] != job["id"]:  # dealt with by an earlier import (not by this one before a restart)
                self.counts["skipped"] += 1
            return
        path = Path(book.path)
        if not trusted:
            try:
                if not _within(path.resolve(strict=True), root):  # a last check, in case something moved meanwhile
                    raise FolderError("outside the folder")
            except (OSError, FolderError):
                self._failed(book, "The file is not inside the folder that was chosen.")
                return
        try:
            with Heartbeat(self.ctx):
                result = library.add_file(path, filename=path.name, mode=job["mode"], privacy=job["privacy"],
                                          project=job["project"], source="folder", origin="user")
        except LibraryError as exc:
            if getattr(exc, "code", None) in ("storage-limit", "disk-space"):
                self.stopped = str(exc)
                return
            self._failed(book, str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - one bad file must not stop the rest of the folder
            log.exception("could not add %s", book.path)
            self._failed(book, f"Could not be added: {exc}")
            return
        doc = result.get("doc") or {}
        if result.get("duplicate"):
            self.counts["duplicates"] += 1
            store.mark_seen(book.path, size=book.size, mtime_ns=book.mtime_ns, outcome="duplicate",
                            job=job["id"], doc_id=doc.get("id"))
        else:
            self.counts["added"] += 1
            store.mark_seen(book.path, size=book.size, mtime_ns=book.mtime_ns, outcome="added",
                            job=job["id"], doc_id=doc.get("id"))

    def _failed(self, book: Candidate, reason: str) -> None:
        self.counts["failed"] += 1
        name = Path(book.path).name
        if len(self.errors) < MAX_ERRORS_KEPT:
            self.errors.append({"file": name, "error": truncate(reason, 300)})
        self.store.mark_seen(book.path, size=book.size, mtime_ns=book.mtime_ns, outcome="failed",
                             job=self.job["id"], detail=truncate(reason, 300))

    # ------------------------------------------------------------------------------------------ the end
    def _fail(self, reason: str) -> None:
        self.store.update_folder_import(self.job["id"], status="failed", message=reason, finished=iso())
        self.ctx.flag("import-failure", f"Folder import failed: {truncate(self.job['path'], 80)}", reason,
                      data={"folder_import": self.job["id"]}, severity="important",
                      key=f"folder-import:{self.job['id']}")
        self.library.publish("library.folder", {"id": self.job["id"], "status": "failed", "error": reason})

    def _finish(self, scan: Scan, total: int) -> None:
        c = self.counts
        parts = [f"{c['added']} added", f"{c['duplicates']} already in SYNAPSE"]
        if c["skipped"]:
            parts.append(f"{c['skipped']} skipped (imported earlier)")
        if c["failed"]:
            parts.append(f"{c['failed']} could not be added")
        message = f"{total} book(s) found: " + ", ".join(parts) + "."
        if self.stopped:
            message += f" Stopped early: {self.stopped}"
        if scan.truncated:
            message += (" The folder holds more books than one import handles; run the import again to continue "
                        "(books already added are skipped).")
        self.save()
        self.store.update_folder_import(self.job["id"], status="done", message=message, finished=iso(), found=total)
        self.ctx.note(message)
        if c["failed"] or self.stopped:
            sample = "; ".join(f"{e['file']}: {e['error']}" for e in self.errors[:5])
            self.ctx.flag("import-failure", f"{c['failed']} file(s) in {truncate(self.job['path'], 80)} could not "
                          "be added" if c["failed"] else "A folder import stopped early",
                          (sample or (self.stopped or "")) + " The other books were added.",
                          data={"folder_import": self.job["id"]}, severity="important",
                          key=f"folder-import:{self.job['id']}")
        self.library.publish("library.folder", {"id": self.job["id"], "status": "done", **c})


__all__ = ["FolderError", "FolderImportHandler", "allowed_roots", "check_allowed_folder", "folder_view",
           "resolve_folder", "scan_folder", "start_folder_import"]
