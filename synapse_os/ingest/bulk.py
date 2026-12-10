"""Bulk ingestion: ZIP archives, folders and batches of files, within limits, with a slower analysis pass later.

The quick first pass reads every file with local tools only (no model, no online look-ups), so a library of
hundreds of papers becomes searchable in minutes. Each file still goes through every check a single upload gets
(sensitive data, hidden instructions, duplicates, privacy). Documents are then marked for the slower pass, which
one background research task runs within the research queue's schedule and limits: a model reads each document (a
local one unless you allow another), metadata is checked online where the file's privacy allows, and claims are
checked against their sources.

Archives are never unpacked to disk. Each member is read into memory with a size cap, so a member named
"../../somewhere" cannot write anywhere. Members that are links, encrypted, programs, archives, unsupported, too
large or suspiciously compressed are skipped and listed with the reason; system clutter (``__MACOSX``,
``.DS_Store``) is ignored silently.
"""

from __future__ import annotations

import io
import logging
import os
import re
import shutil
import stat
import zipfile
import zlib
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

from ..util import dumps, iso, loads, new_id
from .extractors import SUPPORTED, UnsupportedFile, read_member
from .service import IngestError, Progress, clean_filename

log = logging.getLogger(__name__)

MB = 1024 * 1024
IGNORED_FILES = {".ds_store", "thumbs.db", "desktop.ini", "icon\r", ".localized"}
IGNORED_DIRS = {"__macosx", ".git", ".obsidian", ".trash", ".svn", ".hg", "node_modules", "__pycache__", ".venv",
                "venv", "$recycle.bin", "system volume information"}
ARCHIVE_EXTS = {".zip", ".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst"}
PROGRAM_EXTS = {".exe", ".dll", ".msi", ".bat", ".cmd", ".com", ".scr", ".vbs", ".vbe", ".jar", ".app", ".dmg", ".lnk",
                ".pif", ".cpl", ".hta", ".reg", ".apk", ".deb", ".rpm", ".so", ".dylib", ".sys", ".url"}
MAX_SCANNED = 50_000  # directory entries looked at when scanning a folder, before giving up
MAX_RATIO_MIN_BYTES = 1 * MB  # small members may compress well (text); the ratio check is for big ones
ITEM_LABELS = {"created": "Added", "updated": "Updated", "duplicate": "Already in SYNAPSE",
               "removed": "Forgotten since", "blocked": "Held back for you to decide", "skipped": "Skipped",
               "failed": "Could not be read"}


class BulkRefused(IngestError):
    """The whole archive, folder or batch was refused: too many files, too large, or not enough disk space."""


@dataclass
class Limits:
    max_files: int
    max_total: int
    max_file: int
    max_ratio: float
    min_free: int

    @classmethod
    def from_config(cls, cfg) -> Limits:
        from .service import MAX_FILE_BYTES

        c = cfg.ingest
        return cls(max_files=c.max_files, max_total=c.max_total_mb * MB, max_file=MAX_FILE_BYTES,
                   max_ratio=c.max_compression_ratio, min_free=c.min_free_mb * MB)


@dataclass
class Item:
    name: str
    status: str  # created | updated | duplicate | blocked | skipped | failed
    message: str
    size: int = 0
    kind: str | None = None
    ingest_id: str | None = None
    note_id: str | None = None
    note_title: str | None = None


def safe_name(name: str) -> str | None:
    """A member's path as a clean relative path, or None when it tries to leave the archive or is unreadable."""
    if not name or "\x00" in name or any(ord(ch) < 32 for ch in name):
        return None
    n = name.replace("\\", "/")
    if n.startswith("/") or re.match(r"^[A-Za-z]:", n):
        return None
    parts = [p for p in n.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return "/".join(parts)


def screen(name: str, size: int, limits: Limits) -> str | None:
    """Why a file is skipped, "ignore" for system clutter, or None when it should be ingested."""
    parts = name.split("/")
    base = parts[-1]
    if (base.casefold() in IGNORED_FILES or base.startswith(("._", "~$")) or base.startswith(".")
            or any(p.casefold() in IGNORED_DIRS or p.startswith(".") for p in parts[:-1])):
        return "ignore"
    ext = PurePosixPath(base).suffix.lower()
    if ext in PROGRAM_EXTS:
        return "Programs and shortcuts are never opened."
    if ext in ARCHIVE_EXTS:
        return "Archives inside an archive or folder are not opened. Add them on their own."
    if ext not in SUPPORTED:
        return f"'{ext or base}' files are not supported."
    if size > limits.max_file:
        return f"Larger than the {limits.max_file // MB} MB limit for one file."
    if size == 0:
        return "The file is empty."
    return None


class BulkIngest:
    """``app.ingest.bulk``: archives, folders and batches of uploaded files."""

    def __init__(self, app):
        self.app = app
        self.db = app.db

    @property
    def limits(self) -> Limits:
        return Limits.from_config(self.app.config)

    # ------------------------------------------------------------------------------------------ batches
    def start(self, source: str, kind: str, *, actor: str = "user", privacy: str | None = None,
              files: int | None = None, size: int | None = None) -> str:
        """Open a batch. ``files`` and ``size`` (when known in advance) are checked against the limits."""
        limits = self.limits
        if files is not None and files > limits.max_files:
            raise BulkRefused(f"That is {files} files; the limit for one batch is {limits.max_files} "
                              "(Settings: ingest.max_files).")
        if size is not None:
            self._check_size(size, limits)
        batch_id = new_id("bat", 10)
        self.db.execute("INSERT INTO ingest_batches(id, source, kind, status, created, actor, privacy) "
                        "VALUES(?,?,?,?,?,?,?)", (batch_id, source[:300], kind, "open", iso(), actor, privacy))
        return batch_id

    def _check_size(self, total: int, limits: Limits) -> None:
        if total > limits.max_total:
            raise BulkRefused(f"The files add up to {total / MB:,.0f} MB; the limit for one batch is "
                              f"{limits.max_total // MB:,} MB (Settings: ingest.max_total_mb).")
        free = shutil.disk_usage(self.app.paths.home).free
        if free - 2 * total < limits.min_free:  # originals are kept, and notes are written as well
            raise BulkRefused(f"Not enough free disk space: {free / MB:,.0f} MB free, and SYNAPSE keeps at least "
                              f"{limits.min_free // MB:,} MB free (Settings: ingest.min_free_mb).")

    def _row(self, batch_id: str):
        row = self.db.one("SELECT * FROM ingest_batches WHERE id = ?", (batch_id,))
        if row is None:
            raise LookupError(batch_id)
        return row

    def _append(self, batch_id: str, item: Item) -> None:
        self.db.execute("UPDATE ingest_batches SET items = json_insert(items, '$[#]', json(?)) WHERE id = ?",
                        (dumps(asdict(item)), batch_id))

    def add_file(self, batch_id: str, data: bytes, filename: str, *, privacy: str | None = None,
                 project: str | None = None, actor: str = "user", allow_sensitive: bool = False,
                 progress: Progress | None = None) -> Item:
        """Ingest one file of an open batch (the web app uploads a folder this way, one file at a time)."""
        row = self._row(batch_id)
        if row["status"] != "open":
            raise IngestError("This batch is finished; start a new one to add more files.")
        limits = self.limits
        done = len(loads(row["items"], []))
        if done >= limits.max_files:
            raise BulkRefused(f"The batch already has {done} files, the limit (Settings: ingest.max_files).")
        name = safe_name(filename) or clean_filename(filename)
        reason = screen(name, len(data), limits)
        if reason == "ignore":
            item = Item(name, "skipped", "System file, ignored.", size=len(data))
        elif reason:
            item = Item(name, "skipped", reason, size=len(data))
        else:
            if shutil.disk_usage(self.app.paths.home).free - 2 * len(data) < limits.min_free:
                raise BulkRefused("Not enough free disk space to add more files.")
            item = self._ingest_one(batch_id, data, name, privacy=privacy or row["privacy"], project=project,
                                    actor=actor, allow_sensitive=allow_sensitive, progress=progress)
        self._append(batch_id, item)
        return item

    def _ingest_one(self, batch_id: str, data: bytes, name: str, *, privacy: str | None, project: str | None,
                    actor: str, allow_sensitive: bool, progress: Progress | None = None) -> Item:
        base = clean_filename(PurePosixPath(name).name)
        try:
            r = self.app.ingest.ingest_bytes(data, base, privacy=privacy, project=project, actor=actor,
                                             allow_sensitive=allow_sensitive, batch_id=batch_id, quick=True,
                                             progress=progress)
        except IngestError as exc:
            return Item(name, "failed", str(exc), size=len(data))
        except Exception as exc:  # noqa: BLE001 - one unreadable file must not stop the batch
            log.exception("bulk ingestion of %s failed", name)
            return Item(name, "failed", f"SYNAPSE could not read this file ({type(exc).__name__}).", size=len(data))
        return Item(name, r.status, r.message, size=len(data), kind=r.kind, ingest_id=r.ingest_id,
                    note_id=(r.note or {}).get("id"), note_title=(r.note or {}).get("title"))

    def finish(self, batch_id: str, *, analyze: bool | None = None, when: str = "tonight") -> dict:
        """Close a batch and, when documents were added quickly, queue the slower pass as one research task."""
        row = self._row(batch_id)
        if row["status"] == "open":
            analyze = self.app.config.ingest.analyze_later if analyze is None else analyze
            quick = self.db.scalar("SELECT COUNT(*) FROM ingested_files WHERE batch_id = ? AND pass = 'quick'",
                                   (batch_id,)) or 0
            task_id = None
            if analyze and quick:
                from ..nocturne.store import TaskError

                try:
                    out = self.app.nocturne.submit(
                        f"Analyse in depth the {quick} document(s) added from {PurePosixPath(row['source']).name}",
                        kind="analyze", queue="background", when=when, origin="user", origin_ref=batch_id,
                        privacy=row["privacy"] or "personal")
                    task_id = out["task"]["id"]
                except TaskError as exc:
                    log.warning("the analysis of batch %s was not queued: %s", batch_id, exc)
            items = loads(row["items"], [])
            counts = dict(Counter(i["status"] for i in items))
            self.db.execute("UPDATE ingest_batches SET status = 'done', finished = ?, counts = ?, task_id = ? "
                            "WHERE id = ?", (iso(), dumps(counts), task_id, batch_id))
            self.app.events.publish("ingest.done", {"batch": batch_id, "counts": counts})
        return self.get(batch_id)

    def get(self, batch_id: str) -> dict:
        row = self._row(batch_id)
        items = loads(row["items"], [])
        counts = dict(Counter(i["status"] for i in items))
        pending = self.db.scalar("SELECT COUNT(*) FROM ingested_files WHERE batch_id = ? AND pass = 'quick'",
                                 (batch_id,)) or 0
        task = self.app.nocturne.store.get(row["task_id"]) if row["task_id"] else None
        parts = [f"{n} {ITEM_LABELS.get(k, k).lower()}" for k, n in sorted(counts.items(), key=lambda kv: -kv[1])]
        message = (f"{row['source']}: " + (", ".join(parts) if parts else "no files") + ".")
        if task:
            message += (" The slower analysis of the new documents is queued in the research queue "
                        f"({task['state_label'].lower()}).")
        return {"id": row["id"], "status": "batch", "batch_status": row["status"], "source": row["source"],
                "kind": row["kind"], "created": row["created"], "finished": row["finished"], "actor": row["actor"],
                "privacy": row["privacy"], "counts": counts, "files": len(items), "awaiting_analysis": pending,
                "task": ({"id": task["id"], "title": task["title"], "state": task["state"],
                          "state_label": task["state_label"]} if task else None),
                "items": items, "labels": ITEM_LABELS, "message": message}

    def list(self, limit: int = 20) -> list[dict]:
        rows = self.db.query("SELECT id FROM ingest_batches ORDER BY created DESC LIMIT ?", (max(1, min(limit, 200)),))
        out = []
        for r in rows:
            b = self.get(r["id"])
            b.pop("items")
            out.append(b)
        return out

    # ------------------------------------------------------------------------------------------ archives
    def ingest_archive(self, data: bytes, filename: str, *, privacy: str | None = None, project: str | None = None,
                       actor: str = "user", allow_sensitive: bool = False, analyze: bool | None = None,
                       when: str = "tonight", progress: Progress | None = None) -> dict:
        progress = progress or (lambda _f, _m="": None)
        limits = self.limits
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as exc:
            raise IngestError("The archive is damaged or is not a ZIP file.") from exc
        with zf:
            members = [i for i in zf.infolist() if not i.is_dir()]
            if len(members) > limits.max_files:
                raise BulkRefused(f"The archive holds {len(members)} files; the limit for one batch is "
                                  f"{limits.max_files} (Settings: ingest.max_files).")
            self._check_size(sum(i.file_size for i in members), limits)
            batch_id = self.start(clean_filename(filename), "archive", actor=actor, privacy=privacy)
            for n, info in enumerate(members):
                progress(0.02 + 0.96 * n / max(1, len(members)), f"{n + 1} of {len(members)}: {info.filename[:120]}")
                item = self._archive_member(zf, info, limits, batch_id, privacy=privacy, project=project, actor=actor,
                                            allow_sensitive=allow_sensitive)
                if item is not None:
                    self._append(batch_id, item)
        return self.finish(batch_id, analyze=analyze, when=when)

    def _archive_member(self, zf: zipfile.ZipFile, info: zipfile.ZipInfo, limits: Limits, batch_id: str,
                        **kw) -> Item | None:
        name = safe_name(info.filename)
        if name is None:
            return Item(info.filename[:300], "skipped", "Its name points outside the archive, so it was not read.")
        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode):
            return Item(name, "skipped", "Links are not followed.")
        if info.flag_bits & 0x1:
            return Item(name, "skipped", "The file is password-protected.", size=info.file_size)
        reason = screen(name, info.file_size, limits)
        if reason == "ignore":
            return None
        if reason:
            return Item(name, "skipped", reason, size=info.file_size)
        if (info.file_size > MAX_RATIO_MIN_BYTES and info.compress_size
                and info.file_size / info.compress_size > limits.max_ratio):
            return Item(name, "skipped", "It expands to an unusually large size (a possible zip bomb), so it was "
                                         "not read.", size=info.file_size)
        try:
            content = read_member(zf, info, min(limits.max_file, info.file_size))
        except (UnsupportedFile, zipfile.BadZipFile, RuntimeError, NotImplementedError, zlib.error, OSError) as exc:
            return Item(name, "failed", f"It could not be read from the archive ({exc}).", size=info.file_size)
        return self._ingest_one(batch_id, content, name, **kw)

    # ------------------------------------------------------------------------------------------ folders
    def ingest_folder(self, path: str | Path, *, recursive: bool = True, privacy: str | None = None,
                      project: str | None = None, actor: str = "user", allow_sensitive: bool = False,
                      analyze: bool | None = None, when: str = "tonight", progress: Progress | None = None) -> dict:
        """Ingest the supported files in a folder on this computer. The folder itself is only read, never changed."""
        progress = progress or (lambda _f, _m="": None)
        limits = self.limits
        root = Path(path).expanduser().resolve()
        if not root.is_dir():
            raise IngestError(f"No such folder: {root}")
        vault = self.app.config.vault_path.expanduser().resolve()
        home = self.app.paths.home.resolve()
        for own, label in ((vault, "your SYNAPSE vault"), (home, "SYNAPSE's own data folder")):
            if root == own or own in root.parents:
                raise IngestError(f"That folder is inside {label}; its contents are already part of SYNAPSE.")
        progress(0.01, f"Looking through {root.name}")
        found: list[tuple[str, Path, int]] = []
        skipped: list[Item] = []
        scanned = 0
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            here = Path(dirpath)
            dirnames[:] = sorted(d for d in dirnames if recursive and not d.startswith(".")
                                 and d.casefold() not in IGNORED_DIRS and (here / d).resolve() not in (vault, home)
                                 and not (here / d).is_symlink())
            for fname in sorted(filenames):
                scanned += 1
                if scanned > MAX_SCANNED:
                    raise BulkRefused(f"The folder holds more than {MAX_SCANNED:,} files. Choose a smaller folder.")
                p = here / fname
                rel = p.relative_to(root).as_posix()
                if p.is_symlink():
                    skipped.append(Item(rel, "skipped", "Links are not followed."))
                    continue
                try:
                    size = p.stat().st_size
                except OSError as exc:
                    skipped.append(Item(rel, "failed", f"It could not be read ({exc.strerror or exc})."))
                    continue
                reason = screen(rel, size, limits)
                if reason == "ignore":
                    continue
                if reason:
                    skipped.append(Item(rel, "skipped", reason, size=size))
                    continue
                found.append((rel, p, size))
                if len(found) > limits.max_files:
                    raise BulkRefused(f"The folder holds more than {limits.max_files} files SYNAPSE could read; the "
                                      "limit for one batch is that many (Settings: ingest.max_files).")
        self._check_size(sum(s for _r, _p, s in found), limits)
        batch_id = self.start(str(root), "folder", actor=actor, privacy=privacy)
        for item in skipped:
            self._append(batch_id, item)
        for n, (rel, p, size) in enumerate(found):
            progress(0.02 + 0.96 * n / max(1, len(found)), f"{n + 1} of {len(found)}: {rel[:120]}")
            try:
                data = p.read_bytes()
            except OSError as exc:
                self._append(batch_id, Item(rel, "failed", f"It could not be read ({exc.strerror or exc}).", size=size))
                continue
            self._append(batch_id, self._ingest_one(batch_id, data, rel, privacy=privacy, project=project, actor=actor,
                                                    allow_sensitive=allow_sensitive))
        return self.finish(batch_id, analyze=analyze, when=when)
