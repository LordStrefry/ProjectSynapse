"""Local backups, restore, and archives for moving SYNAPSE to another computer.

A snapshot holds everything SYNAPSE cannot rebuild:

* ``vault/…``     every file in the vault (notes, attachments, templates, Obsidian settings) except ``.trash``,
                  ``.git``, ``node_modules``, Obsidian's volatile workspace files and SYNAPSE's temporary files;
* ``history/…``   note version history;  ``originals/…``  ingested originals kept outside the vault;
* ``config/config.json``  settings (never secrets: API keys stay in the operating-system keyring);
* ``state/<table>/<n>.jsonl``  records that exist only in the database (conversations, research sessions,
                  the ingestion log, review queue, learning history, audit and usage logs …) as JSON Lines.

Deliberately not included: the search index and graph tables (rebuilt from the vault after a restore),
embedding and HTTP caches (recomputed locally), device authorisations and pairing codes (a phone revoked after
a backup must stay revoked; pair devices again after moving to a new computer), and jobs.

Storage is content-addressed (``objects/ab/<sha256>``, zlib-compressed where that helps), so a daily snapshot
only stores what changed; database tables are split into fixed row ranges for the same reason. Objects are
written before the manifest that refers to them, each through a temporary file and an atomic rename, so an
interrupted backup never leaves a snapshot pointing at missing data.

Retention keeps every snapshot from the last ``keep_recent_hours`` and then the newest snapshot per day, ISO week
and month (``backup.keep_daily/weekly/monthly``); snapshots marked *keep* are never pruned. Objects that no
snapshot references are deleted afterwards. Permanently forgetting a note also removes it from every snapshot
(``purge_note``); ordinary forgetting leaves copies in backups until they age out.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
import zipfile
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable, Iterator

from . import __version__
from .util import iso, parse_iso, short_hash, utcnow
from .vault.fs import TMP_MARKER

log = logging.getLogger(__name__)

FORMAT = "synapse-backup/1"
ARCHIVE_MANIFEST = "synapse-backup.json"
CHUNK_ROWS = 2000
BLOCK = 1 << 20
LOCK_STALE_SECONDS = 6 * 3600
SNAPSHOT_ID = re.compile(r"^\d{8}T\d{9}Z-[0-9a-f]{4}$")  # UTC time with milliseconds: ids sort chronologically
SHA256 = re.compile(r"^[0-9a-f]{64}$")
AREAS = ("vault", "history", "originals", "config", "state")

# Database tables that hold records found nowhere else, in restore order (parents before children).
#   restore - replaced by the snapshot's rows on restore
#   log     - append-only security/accounting logs: restored only into an empty installation, otherwise the
#             current log is kept (restoring an old usage log would reset spending counters)
STATE_TABLES: dict[str, str] = {
    "conversations": "restore", "messages": "restore", "research_sessions": "restore", "discoveries": "restore",
    "interest_weights": "restore", "review_items": "restore", "ingested_files": "restore",
    "managed_hashes": "restore", "learning_events": "restore", "layout_positions": "restore",
    "ui_state": "restore", "offline_queue": "restore", "quizzes": "restore",
    "research_tasks": "restore", "research_task_deps": "restore", "research_task_events": "restore",
    "knowledge_gaps": "restore", "ingest_batches": "restore",
    "audit_log": "log", "transmissions": "log", "provider_usage": "log",
}
# Stored without compression: formats that are already compressed.
RAW_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".heif", ".avif", ".zip", ".gz", ".7z",
                ".rar", ".xz", ".bz2", ".docx", ".xlsx", ".xlsm", ".pptx", ".odt", ".ods", ".odp", ".epub", ".mp3",
                ".m4a", ".aac", ".ogg", ".opus", ".flac", ".mp4", ".m4v", ".mov", ".webm", ".mkv", ".woff", ".woff2"}
VAULT_SKIP_DIRS = {".trash", ".git", "node_modules", ".synapse"}
VAULT_SKIP_FILES = {".obsidian/workspace.json", ".obsidian/workspace-mobile.json", ".obsidian/workspaces.json"}
JUNK_FILES = {".DS_Store", "Thumbs.db", "desktop.ini"}

Progress = Callable[..., None]

ARCHIVE_README = """SYNAPSE backup archive
=====================

This archive holds one SYNAPSE snapshot. It is an ordinary ZIP file:

  vault/       your Obsidian vault exactly as it was (Markdown notes, attachments, settings)
  history/     earlier versions of notes
  originals/   ingested documents kept outside the vault (e.g. restricted files)
  config/      SYNAPSE settings (no passwords or API keys)
  state/       database records that are not in the vault, as JSON Lines (one JSON object per line)
  synapse-backup.json   the manifest: every file with its SHA-256 checksum

To restore on another computer: install SYNAPSE, then run
    synapse backup import <this file>
    synapse backup restore <snapshot id>
Devices (phones, tablets) must be paired again after a restore on a new computer.

The archive is NOT encrypted. It can contain private and restricted material: store it accordingly.
"""


def _flatten(data: dict, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in data.items():
        dotted = f"{prefix}{key}"
        if isinstance(value, dict) and value:
            out.update(_flatten(value, dotted + "."))
        else:
            out[dotted] = value
    return out


def _get_dotted(data: dict, key: str) -> Any:
    node: Any = data
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            raise KeyError(key)
        node = node[part]
    return node


def _set_dotted(data: dict, key: str, value: Any) -> None:
    *parents, last = key.split(".")
    node = data
    for part in parents:
        node = node[part]
    node[last] = value


class BackupError(RuntimeError):
    """A backup, restore or archive operation failed; the message is meant for the user."""


class BackupBusy(BackupError):
    """Another backup, restore or purge is running."""


def _new_snapshot_id(after: str | None = None) -> str:
    """UTC time to the millisecond plus a random suffix; always sorts after ``after`` (the newest snapshot)."""
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%S") + f"{now.microsecond // 1000:03d}"
    if after and stamp <= after[:18]:
        last = datetime.strptime(after[:18], "%Y%m%dT%H%M%S%f").replace(tzinfo=timezone.utc)
        bumped = last + timedelta(milliseconds=1)
        stamp = bumped.strftime("%Y%m%dT%H%M%S") + f"{bumped.microsecond // 1000:03d}"
    return f"{stamp}Z-{os.urandom(2).hex()}"


def _compressible(path: str) -> bool:
    return PurePosixPath(path).suffix.lower() not in RAW_SUFFIXES


def _encode_value(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"$base64": base64.b64encode(bytes(value)).decode("ascii")}
    return value


def _decode_value(value: Any) -> Any:
    if isinstance(value, dict) and set(value) == {"$base64"}:
        return base64.b64decode(value["$base64"])
    return value


def _process_alive(pid: int) -> bool | None:
    """True/False on POSIX; None where it cannot be checked safely (on Windows ``os.kill`` terminates)."""
    if sys.platform.startswith("win"):
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None
    return True


def _fsync_dir(path: Path) -> None:
    if sys.platform.startswith("win"):
        return
    with contextlib.suppress(OSError):
        fd = os.open(str(path), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class BackupService:
    def __init__(self, app):
        self.app = app
        self._lock = threading.Lock()
        self._busy: str | None = None
        self._last_error: str | None = None
        self._summaries: dict[str, tuple[float, dict]] = {}
        self._size_cache: tuple[float, int] | None = None

    # ------------------------------------------------------------------------------------------ locations
    @property
    def root(self) -> Path:
        configured = self.app.config.backup.directory
        return Path(configured).expanduser() if configured else self.app.paths.backups_dir

    @property
    def objects(self) -> Path:
        return self.root / "objects"

    @property
    def snapshots(self) -> Path:
        return self.root / "snapshots"

    def inside_vault(self) -> bool:
        try:
            self.root.resolve().relative_to(self.app.fs.root)
            return True
        except ValueError:
            return False

    # ------------------------------------------------------------------------------------------ locking
    @contextlib.contextmanager
    def _exclusive(self, what: str, wait: float = 0.0):
        acquired = self._lock.acquire(timeout=wait) if wait > 0 else self._lock.acquire(blocking=False)
        if not acquired:
            raise BackupBusy(f"Another backup operation is running ({self._busy or 'starting'}). Try again shortly.")
        lock_path = self.root / ".lock"
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            for attempt in (1, 2):
                try:
                    fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                except FileExistsError:
                    if attempt == 1 and self._lock_is_stale(lock_path):
                        lock_path.unlink(missing_ok=True)
                        continue
                    raise BackupBusy("Another SYNAPSE process is using the backup folder (for example the CLI "
                                     "while the server runs). Try again when it has finished.") from None
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(json.dumps({"pid": os.getpid(), "what": what, "since": iso()}))
                break
            self._busy = what
            try:
                yield
            finally:
                self._busy = None
                lock_path.unlink(missing_ok=True)
        finally:
            self._lock.release()

    @staticmethod
    def _lock_is_stale(lock_path: Path) -> bool:
        try:
            info = json.loads(lock_path.read_text(encoding="utf-8"))
            age = time.time() - lock_path.stat().st_mtime
        except (OSError, ValueError):
            return True
        alive = _process_alive(int(info.get("pid") or 0)) if info.get("pid") else False
        return alive is False or age > LOCK_STALE_SECONDS

    # ------------------------------------------------------------------------------------------ object store
    def _object_path(self, sha: str) -> Path | None:
        base = self.objects / sha[:2] / sha
        for candidate in (base.with_name(sha + ".z"), base):
            if candidate.exists():
                return candidate
        return None

    def has_object(self, sha: str) -> bool:
        return self._object_path(sha) is not None

    def _put_stream(self, reader, *, compress: bool) -> tuple[str, int, int]:
        """Copy a binary stream into the store. Returns (sha256, size, bytes added to the store)."""
        tmp_dir = self.root / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(tmp_dir), prefix="obj-")
        digest, size = hashlib.sha256(), 0
        packer = zlib.compressobj(6) if compress else None
        try:
            with os.fdopen(fd, "wb") as out:
                while True:
                    block = reader.read(BLOCK)
                    if not block:
                        break
                    digest.update(block)
                    size += len(block)
                    out.write(packer.compress(block) if packer else block)
                if packer:
                    out.write(packer.flush())
                out.flush()
                os.fsync(out.fileno())
            sha = digest.hexdigest()
            if self.has_object(sha):
                os.unlink(tmp)
                return sha, size, 0
            dest = self.objects / sha[:2] / (sha + (".z" if compress else ""))
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(tmp, dest)
            return sha, size, dest.stat().st_size
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def _put_bytes(self, data: bytes, *, compress: bool) -> tuple[str, int, int]:
        import io

        return self._put_stream(io.BytesIO(data), compress=compress)

    def _iter_object(self, sha: str) -> Iterator[bytes]:
        path = self._object_path(sha)
        if path is None:
            raise BackupError(f"A file is missing from the backup store (object {sha[:12]}…).")
        unpacker = zlib.decompressobj() if path.suffix == ".z" else None
        with open(path, "rb") as handle:
            while True:
                block = handle.read(BLOCK)
                if not block:
                    break
                if unpacker is None:
                    yield block
                    continue
                out = unpacker.decompress(block, BLOCK * 4)
                while True:
                    if out:
                        yield out
                    if not unpacker.unconsumed_tail:
                        break
                    out = unpacker.decompress(unpacker.unconsumed_tail, BLOCK * 4)
            if unpacker is not None:
                tail = unpacker.flush()
                if tail:
                    yield tail

    def read_object(self, sha: str) -> bytes:
        data = b"".join(self._iter_object(sha))
        if hashlib.sha256(data).hexdigest() != sha:
            raise BackupError(f"A file in the backup store is damaged (object {sha[:12]}…).")
        return data

    def _write_object_to(self, sha: str, target: Path) -> None:
        """Write an object to ``target`` atomically, checking its checksum on the way."""
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=TMP_MARKER + "restore-")
        digest = hashlib.sha256()
        try:
            with os.fdopen(fd, "wb") as out:
                for block in self._iter_object(sha):
                    digest.update(block)
                    out.write(block)
                out.flush()
                os.fsync(out.fileno())
            if digest.hexdigest() != sha:
                raise BackupError(f"A file in the backup store is damaged (object {sha[:12]}…).")
            os.replace(tmp, target)
            _fsync_dir(target.parent)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    # ------------------------------------------------------------------------------------------ manifests
    def _manifest_path(self, snapshot_id: str) -> Path:
        if not SNAPSHOT_ID.match(snapshot_id or ""):
            raise LookupError(f"No backup snapshot '{snapshot_id}'.")
        return self.snapshots / f"{snapshot_id}.json"

    def get(self, snapshot_id: str) -> dict:
        path = self._manifest_path(snapshot_id)
        if not path.exists():
            raise LookupError(f"No backup snapshot '{snapshot_id}'.")
        return json.loads(path.read_text(encoding="utf-8"))

    def _write_manifest(self, manifest: dict) -> None:
        self.snapshots.mkdir(parents=True, exist_ok=True)
        path = self._manifest_path(manifest["id"])
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(manifest, ensure_ascii=False, separators=(",", ":")))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        _fsync_dir(path.parent)
        self._summaries.pop(manifest["id"], None)

    def _manifest_ids(self) -> list[str]:
        if not self.snapshots.exists():
            return []
        ids = [p.stem for p in self.snapshots.glob("*.json") if SNAPSHOT_ID.match(p.stem)]
        return sorted(ids, reverse=True)

    @staticmethod
    def summarize(manifest: dict) -> dict:
        return {key: manifest.get(key) for key in ("id", "created", "reason", "label", "keep", "stats", "tables",
                                                   "skipped", "app", "imported")}

    def list(self) -> list[dict]:
        out = []
        for sid in self._manifest_ids():
            path = self.snapshots / f"{sid}.json"
            try:
                mtime = path.stat().st_mtime
                cached = self._summaries.get(sid)
                if cached is None or cached[0] != mtime:
                    cached = (mtime, self.summarize(json.loads(path.read_text(encoding="utf-8"))))
                    self._summaries[sid] = cached
                out.append(cached[1])
            except (OSError, ValueError) as exc:
                log.warning("unreadable backup manifest %s: %s", path, exc)
        return out

    # ------------------------------------------------------------------------------------------ creating
    def create(self, reason: str = "manual", *, label: str | None = None, keep: bool = False,
               progress: Progress | None = None) -> dict:
        with self._exclusive("backup"):
            self._apply_pending_purges()
            return self._create(reason, label=label, keep=keep, progress=progress)

    def _iter_sources(self, skipped: list[str]) -> Iterator[tuple[str, Path, os.stat_result]]:
        vault = self.app.fs.root
        backup_root = self.root.resolve()
        yield from self._walk("vault", vault, skipped, skip_dirs=VAULT_SKIP_DIRS, skip_files=VAULT_SKIP_FILES,
                              exclude=backup_root)
        yield from self._walk("history", self.app.paths.history_dir, skipped)
        yield from self._walk("originals", self.app.paths.originals_dir, skipped)

    @staticmethod
    def _walk(area: str, root: Path, skipped: list[str], *, skip_dirs: Iterable[str] = (),
              skip_files: Iterable[str] = (), exclude: Path | None = None
              ) -> Iterator[tuple[str, Path, os.stat_result]]:
        """Regular files under ``root``. Symbolic links are never followed or copied."""
        if not root.is_dir():
            return
        skip_dirs, skip_files = set(skip_dirs), set(skip_files)
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            base = Path(dirpath)
            kept = []
            for name in dirnames:
                full = base / name
                if name in skip_dirs or full.is_symlink():
                    continue
                if exclude is not None and full.resolve() == exclude:
                    continue
                kept.append(name)
            dirnames[:] = sorted(kept)
            for name in sorted(filenames):
                if name in JUNK_FILES or name.startswith(TMP_MARKER):
                    continue
                full = base / name
                rel = full.relative_to(root).as_posix()
                if rel in skip_files:
                    continue
                try:
                    st = full.lstat()
                except OSError:
                    skipped.append(f"{area}/{rel}")
                    continue
                if stat.S_ISREG(st.st_mode):
                    yield f"{area}/{rel}", full, st

    def _create(self, reason: str, *, label: str | None = None, keep: bool = False,
                progress: Progress | None = None) -> dict:
        progress = progress or (lambda *_a, **_k: None)
        started = time.monotonic()
        previous = self._latest_manifest()
        cache = {e["path"]: e for e in (previous or {}).get("entries", []) if e.get("mtime_ns") is not None}
        entries: list[dict] = []
        skipped: list[str] = []
        stats = {"files": 0, "bytes": 0, "new_objects": 0, "stored_bytes": 0}
        progress(0.05, "Copying changed files")
        for path, full, st in self._iter_sources(skipped):
            hit = cache.get(path)
            if hit and hit["size"] == st.st_size and hit["mtime_ns"] == st.st_mtime_ns and self.has_object(hit["sha256"]):
                sha, size = hit["sha256"], hit["size"]
            else:
                try:
                    with open(full, "rb") as handle:
                        sha, size, added = self._put_stream(handle, compress=_compressible(path))
                except OSError as exc:  # locked by another program, permissions …: recorded, never restored over
                    log.warning("backup skipped %s: %s", full, exc)
                    skipped.append(path)
                    continue
                if added:
                    stats["new_objects"] += 1
                    stats["stored_bytes"] += added
            entries.append({"path": path, "sha256": sha, "size": size, "mtime_ns": st.st_mtime_ns})
            stats["files"] += 1
            stats["bytes"] += size
        # The settings in effect (they hold the names of secrets in the keyring, never their values).
        settings = json.dumps(self.app.config.model_dump(mode="json"), ensure_ascii=False, indent=1).encode("utf-8")
        sha, size, added = self._put_bytes(settings, compress=True)
        stats["new_objects"] += 1 if added else 0
        stats["stored_bytes"] += added
        entries.append({"path": "config/config.json", "sha256": sha, "size": size})
        progress(0.7, "Copying database records")
        state_entries, tables = self._dump_state(stats)
        entries.extend(state_entries)
        stats["seconds"] = round(time.monotonic() - started, 2)
        manifest = {
            "format": FORMAT, "id": _new_snapshot_id(previous["id"] if previous else None),
            "created": iso(), "reason": reason,
            "label": (label or "").strip()[:200] or None, "keep": bool(keep),
            "app": {"version": __version__, "schema_version": self.app.db.schema_version()},
            "vault": {"name": self.app.fs.root.name},
            "stats": stats, "tables": tables, "skipped": skipped, "entries": entries,
        }
        self._write_manifest(manifest)
        self._size_cache = None
        self._last_error = None
        progress(1.0, "Backup complete")
        self.app.events.publish("backup.created", self.summarize(manifest))
        return self.summarize(manifest)

    def _latest_manifest(self) -> dict | None:
        for sid in self._manifest_ids():
            try:
                return self.get(sid)
            except (OSError, ValueError, LookupError):
                continue
        return None

    def _dump_state(self, stats: dict) -> tuple[list[dict], dict[str, int]]:
        entries: list[dict] = []
        tables: dict[str, int] = {}
        conn = self.app.db.connect()
        conn.execute("BEGIN")  # one read transaction: every table from the same moment
        try:
            for table in STATE_TABLES:
                if not self._table_exists(conn, table):
                    continue
                columns = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
                chunk, lines, count = None, [], 0
                for row in conn.execute(f"SELECT rowid, * FROM {table} ORDER BY rowid"):
                    number = row[0] // CHUNK_ROWS
                    if chunk is not None and number != chunk:
                        entries.append(self._put_chunk(table, chunk, lines, stats))
                        lines = []
                    chunk = number
                    lines.append(json.dumps({c: _encode_value(v) for c, v in zip(columns, tuple(row)[1:])},
                                            ensure_ascii=False, separators=(",", ":")))
                    count += 1
                if lines:
                    entries.append(self._put_chunk(table, chunk, lines, stats))
                tables[table] = count
        finally:
            conn.execute("COMMIT")
        return entries, tables

    def _put_chunk(self, table: str, number: int, lines: list[str], stats: dict) -> dict:
        data = ("\n".join(lines) + "\n").encode("utf-8")
        sha, size, added = self._put_bytes(data, compress=True)
        if added:
            stats["new_objects"] += 1
            stats["stored_bytes"] += added
        return {"path": f"state/{table}/{number:06d}.jsonl", "sha256": sha, "size": size, "rows": len(lines)}

    @staticmethod
    def _table_exists(conn, table: str) -> bool:
        return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() \
            is not None

    # ------------------------------------------------------------------------------------------ checking
    def verify(self, snapshot_id: str, *, deep: bool = False) -> dict:
        """Check that every file of a snapshot is in the store (``deep``: also re-read and checksum each one)."""
        manifest = self.get(snapshot_id)
        missing, damaged, checked = [], [], set()
        for entry in manifest["entries"]:
            sha = entry["sha256"]
            if sha in checked:
                continue
            checked.add(sha)
            if not self.has_object(sha):
                missing.append(entry["path"])
            elif deep:
                digest = hashlib.sha256()
                try:
                    for block in self._iter_object(sha):
                        digest.update(block)
                except (OSError, zlib.error):
                    damaged.append(entry["path"])
                    continue
                if digest.hexdigest() != sha:
                    damaged.append(entry["path"])
        return {"id": snapshot_id, "ok": not missing and not damaged, "objects_checked": len(checked),
                "missing": missing[:50], "damaged": damaged[:50], "deep": deep}

    # ------------------------------------------------------------------------------------------ retention
    def retained_ids(self, summaries: list[dict] | None = None) -> set[str]:
        cfg = self.app.config.backup
        summaries = summaries if summaries is not None else self.list()
        now = utcnow()
        keep: set[str] = set()
        buckets = {"day": set(), "week": set(), "month": set()}
        limits = {"day": cfg.keep_daily, "week": cfg.keep_weekly, "month": cfg.keep_monthly}
        for index, snap in enumerate(sorted(summaries, key=lambda s: s["created"] or "", reverse=True)):
            created = parse_iso(snap.get("created"))
            if created is None:
                keep.add(snap["id"])  # undated: never prune what we cannot place
                continue
            if index == 0 or snap.get("keep") or now - created <= timedelta(hours=cfg.keep_recent_hours):
                keep.add(snap["id"])
            year, week, _ = created.isocalendar()
            keys = {"day": created.date().isoformat(), "week": f"{year}-W{week:02d}", "month": created.strftime("%Y-%m")}
            for bucket, key in keys.items():
                if key not in buckets[bucket] and len(buckets[bucket]) < limits[bucket]:
                    buckets[bucket].add(key)
                    keep.add(snap["id"])
        return keep

    def prune(self) -> dict:
        with self._exclusive("prune"):
            return self._prune()

    def _prune(self) -> dict:
        summaries = self.list()
        keep = self.retained_ids(summaries)
        removed = []
        for snap in summaries:
            if snap["id"] not in keep:
                self._manifest_path(snap["id"]).unlink(missing_ok=True)
                self._summaries.pop(snap["id"], None)
                removed.append(snap["id"])
        objects, freed = self._gc()
        return {"removed": removed, "kept": len(keep), "objects_removed": objects, "bytes_freed": freed}

    def _referenced(self) -> set[str]:
        refs: set[str] = set()
        for sid in self._manifest_ids():
            try:
                refs.update(e["sha256"] for e in self.get(sid)["entries"])
            except (OSError, ValueError, KeyError) as exc:
                # An unreadable manifest might reference anything: never delete objects on a partial view.
                raise BackupError(f"Backup manifest {sid} is unreadable ({exc}); nothing was deleted.") from exc
        return refs

    def _gc(self) -> tuple[int, int]:
        refs = self._referenced()
        removed = freed = 0
        if self.objects.exists():
            for folder in self.objects.iterdir():
                if not folder.is_dir():
                    continue
                for obj in folder.iterdir():
                    if obj.name.split(".")[0] not in refs:
                        freed += obj.stat().st_size
                        obj.unlink()
                        removed += 1
                with contextlib.suppress(OSError):
                    folder.rmdir()  # only succeeds when empty
        tmp = self.root / "tmp"
        if tmp.exists():
            for stale in tmp.iterdir():
                if time.time() - stale.stat().st_mtime > 3600:
                    stale.unlink(missing_ok=True)
        self._size_cache = None
        return removed, freed

    def delete(self, snapshot_id: str) -> dict:
        with self._exclusive("delete"):
            path = self._manifest_path(snapshot_id)
            if not path.exists():
                raise LookupError(f"No backup snapshot '{snapshot_id}'.")
            path.unlink()
            self._summaries.pop(snapshot_id, None)
            objects, freed = self._gc()
        return {"deleted": snapshot_id, "objects_removed": objects, "bytes_freed": freed}

    # ------------------------------------------------------------------------------------------ status
    def stored_bytes(self) -> int:
        if self._size_cache and time.monotonic() - self._size_cache[0] < 600:
            return self._size_cache[1]
        total = 0
        for base in (self.objects, self.snapshots):
            if base.exists():
                for dirpath, _dirs, files in os.walk(base):
                    for name in files:
                        with contextlib.suppress(OSError):
                            total += os.stat(os.path.join(dirpath, name)).st_size
        self._size_cache = (time.monotonic(), total)
        return total

    def status(self) -> dict:
        cfg = self.app.config.backup
        snaps = self.list()
        latest = snaps[0] if snaps else None
        last_time = parse_iso(latest["created"]) if latest else None
        due = (last_time + timedelta(hours=cfg.interval_hours)) if last_time else None
        return {
            "enabled": cfg.enabled, "directory": str(self.root), "inside_vault": self.inside_vault(),
            "snapshots": len(snaps), "latest": latest, "next_due": iso(due) if (cfg.enabled and due) else None,
            "stored_bytes": self.stored_bytes(), "busy": self._busy, "last_error": self._last_error,
            "retention": {"recent_hours": cfg.keep_recent_hours, "daily": cfg.keep_daily, "weekly": cfg.keep_weekly,
                          "monthly": cfg.keep_monthly},
            "pending_purges": len(self._pending_purges()),
            "note": "Backups are stored on this computer. Copy archives to another drive to survive a disk failure.",
        }

    def maybe_scheduled_backup(self) -> dict | None:
        """Called by the maintenance worker: back up when the interval has passed, then apply retention."""
        cfg = self.app.config.backup
        if not cfg.enabled:
            return None
        snaps = self.list()
        if snaps:
            last = parse_iso(snaps[0]["created"])
            if last and utcnow() - last < timedelta(hours=cfg.interval_hours):
                return None
        try:
            with self._exclusive("scheduled backup"):
                self._apply_pending_purges()
                summary = self._create("scheduled")
                self._prune()
            return summary
        except BackupBusy:
            return None
        except Exception as exc:  # noqa: BLE001 - reported in status, retried at the next interval
            self._last_error = f"{type(exc).__name__}: {exc}"
            log.exception("scheduled backup failed")
            return None

    # ------------------------------------------------------------------------------------------ restoring
    def _has_content(self) -> bool:
        if any(True for _ in self._walk("vault", self.app.fs.root, [], skip_dirs=VAULT_SKIP_DIRS)):
            return True
        conn = self.app.db.connect()
        return any(conn.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() for t in STATE_TABLES
                   if self._table_exists(conn, t) and STATE_TABLES[t] == "restore")

    def _target(self, area: str, rel: str) -> Path:
        """Absolute destination for a manifest path, refusing anything that would escape its folder."""
        if area == "vault":
            return self.app.fs.resolve(rel)
        roots = {"history": self.app.paths.history_dir, "originals": self.app.paths.originals_dir}
        if area not in roots:
            raise BackupError(f"Unexpected backup path area '{area}'.")
        root = roots[area].resolve()
        candidate = (root / PurePosixPath(self.app.fs.validate_rel(rel))).resolve()
        if os.path.commonpath([str(root), str(candidate)]) != str(root):
            raise BackupError(f"Backup path escapes its folder: {area}/{rel}")
        return candidate

    def restore(self, snapshot_id: str, *, actor: str = "user", progress: Progress | None = None) -> dict:
        """Make this installation match a snapshot.

        Files that differ or are absent from the snapshot are moved to SYNAPSE's trash (never deleted), a safety
        snapshot of the current state is taken first, current device authorisations and non-empty security logs
        are kept, and the search index and graph are rebuilt from the restored vault.
        """
        progress = progress or (lambda *_a, **_k: None)
        manifest = self.get(snapshot_id)
        self.validate_manifest(manifest)
        if manifest["app"]["schema_version"] > self.app.db.schema_version():
            raise BackupError("This backup was made by a newer version of SYNAPSE. Update SYNAPSE before restoring it.")
        with self._exclusive("restore"):
            missing = sorted({e["path"] for e in manifest["entries"] if not self.has_object(e["sha256"])})
            if missing:
                raise BackupError(f"This backup is incomplete: {len(missing)} file(s) are missing from the backup "
                                  f"store (e.g. {missing[0]}). Nothing was changed.")
            safety = None
            if self._has_content():
                progress(0.05, "Saving the current state first")
                safety = self._create("before-restore", label=f"state before restoring {snapshot_id}")
            with self.app.paused_watcher():
                progress(0.2, "Restoring files")
                files = self._restore_files(manifest)
                progress(0.6, "Restoring settings and records")
                config = self._restore_config(manifest)
                rows = self._restore_state(manifest)
                progress(0.8, "Rebuilding the search index and graph from the restored vault")
                from .vault.indexer import DERIVED_VERSION

                report = self.app.indexer.rebuild()
                self.app.db.set_meta("derived_version", str(DERIVED_VERSION))
            self.app.sentinel.audit(actor, "backup-restore", snapshot_id,
                                    f"safety snapshot {safety['id'] if safety else 'not needed'}")
        notes = []
        moved = files["replaced"] + files["moved_to_trash"]
        if moved:
            notes.append(f"{moved} file(s) that differed from the backup or were not in it were moved to SYNAPSE's "
                         "trash.")
        if safety:
            notes.append(f"To undo the whole restore, restore snapshot {safety['id']}.")
        has_devices = self.app.db.scalar("SELECT COUNT(*) FROM devices WHERE revoked = 0")
        notes.append("Device pairings were not changed by the restore." if has_devices else
                     "No devices are paired with this installation, and pairings are never restored from a backup: "
                     "pair your phone and other browsers here if you use them.")
        result = {
            "restored": snapshot_id, "safety_snapshot": safety["id"] if safety else None, "files": files,
            "config": config, "records": rows, "index": report.as_dict(), "notes": notes,
        }
        self.app.events.publish("backup.restored", {"id": snapshot_id, "safety_snapshot": result["safety_snapshot"]})
        progress(1.0, "Restore complete")
        return result

    def _to_trash(self, rel: str) -> None:
        if rel.lower().endswith(".md"):
            self.app.fs.delete_to_trash(rel, actor="restore")  # also kept in the note's version history
            return
        src = self.app.fs.resolve(rel)
        dest = self.app.paths.trash_dir / utcnow().strftime("%Y%m%dT%H%M%SZ") / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest))
        (dest.parent / (dest.name + ".origin")).write_text(rel, encoding="utf-8")

    def _restore_files(self, manifest: dict) -> dict:
        wanted = {e["path"]: e for e in manifest["entries"] if e["path"].split("/", 1)[0] in ("vault", "history",
                                                                                              "originals")}
        skipped = set(manifest.get("skipped") or [])
        plan = []  # resolve and check every destination before the first write
        for path, entry in wanted.items():
            area, rel = path.split("/", 1)
            try:
                target = self._target(area, rel)
            except ValueError as exc:
                raise BackupError(f"Cannot restore {path}: {exc}. Nothing was changed.") from exc
            if target.is_dir():
                raise BackupError(f"Cannot restore {path}: a folder of that name exists. Nothing was changed.")
            plan.append((area, rel, target, entry))
        written = unchanged = replaced = 0
        for area, rel, target, entry in plan:
            if target.is_file() and target.stat().st_size == entry["size"] and self._file_sha(target) == entry["sha256"]:
                unchanged += 1
                continue
            if area == "vault" and target.exists():
                self._to_trash(rel)
                replaced += 1
            self._write_object_to(entry["sha256"], target)
            written += 1
        trashed = 0
        for path, _full, _st in list(self._walk("vault", self.app.fs.root, [], skip_dirs=VAULT_SKIP_DIRS,
                                                skip_files=VAULT_SKIP_FILES, exclude=self.root.resolve())):
            if path not in wanted and path not in skipped:
                self._to_trash(path.split("/", 1)[1])
                trashed += 1
        return {"written": written, "unchanged": unchanged, "replaced": replaced, "moved_to_trash": trashed}

    @staticmethod
    def _file_sha(path: Path) -> str:
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for block in iter(lambda: handle.read(BLOCK), b""):
                digest.update(block)
        return digest.hexdigest()

    def _restore_config(self, manifest: dict) -> dict:
        """Restore settings, except machine-specific ones and any change that would need the user's explicit
        confirmation (costs, wider data sharing, server exposure): those keep their current value."""
        from .config import SynapseConfig
        from .settings import review_change

        entry = next((e for e in manifest["entries"] if e["path"] == "config/config.json"), None)
        if entry is None:
            return {"restored": False, "reason": "no settings in the backup; current settings kept"}
        try:
            saved = json.loads(self.read_object(entry["sha256"]).decode("utf-8"))
            SynapseConfig.model_validate(saved)
        except (ValueError, KeyError) as exc:
            return {"restored": False, "reason": f"the saved settings could not be read ({exc})"}
        current = self.app.config.model_dump(mode="json")
        merged = json.loads(json.dumps(current))
        kept: list[dict] = []
        for key, value in _flatten(saved).items():
            if key.startswith(("server.", "vault.path", "backup.directory", "version")):
                continue
            try:
                old = _get_dotted(current, key)
            except KeyError:
                continue  # a setting this version no longer has
            if value == old:
                continue
            try:
                warning = review_change(key, old, value)
            except ValueError as exc:
                warning = str(exc)
            if warning:
                kept.append({"setting": key, "reason": warning})
                continue
            _set_dotted(merged, key, value)
        self.app.apply_config(SynapseConfig.model_validate(merged))
        return {"restored": True, "kept_current": kept,
                "note": "The vault location, backup folder and server address stay as they are on this computer."}

    def _iter_rows(self, manifest: dict, table: str) -> Iterator[dict]:
        prefix = f"state/{table}/"
        for entry in manifest["entries"]:
            if entry["path"].startswith(prefix):
                for line in self.read_object(entry["sha256"]).decode("utf-8").splitlines():
                    if line.strip():
                        yield {k: _decode_value(v) for k, v in json.loads(line).items()}

    def _restore_state(self, manifest: dict) -> dict:
        conn = self.app.db.connect()
        result: dict[str, Any] = {}
        conn.execute("PRAGMA foreign_keys = OFF")
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for table, policy in STATE_TABLES.items():
                    if not self._table_exists(conn, table):
                        continue
                    current = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    if policy == "log" and current:
                        result[table] = f"kept ({current} current entries)"
                        continue
                    columns = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
                    conn.execute(f"DELETE FROM {table}")
                    count = 0
                    for row in self._iter_rows(manifest, table):
                        cols = [c for c in row if c in columns]
                        conn.execute(f"INSERT INTO {table}({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})",
                                     [row[c] for c in cols])
                        count += 1
                    result[table] = count
                conn.execute("DELETE FROM messages_fts")
                conn.execute("INSERT INTO messages_fts(message_id, conversation_id, content) "
                             "SELECT id, conversation_id, content FROM messages")
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.execute("PRAGMA foreign_keys = ON")
        return result

    # ------------------------------------------------------------------------------------------ archives
    def validate_manifest(self, manifest: Any) -> None:
        if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
            raise BackupError("This is not a SYNAPSE backup (unknown format).")
        if not SNAPSHOT_ID.match(str(manifest.get("id") or "")):
            raise BackupError("The backup has an invalid snapshot id.")
        if not isinstance(manifest.get("entries"), list) or not isinstance(manifest.get("app"), dict) \
                or not isinstance(manifest["app"].get("schema_version"), int):
            raise BackupError("The backup manifest is incomplete.")
        seen = set()
        for entry in manifest["entries"]:
            if not isinstance(entry, dict) or not SHA256.match(str(entry.get("sha256") or "")) \
                    or not isinstance(entry.get("size"), int) or entry["size"] < 0:
                raise BackupError("The backup manifest contains an invalid entry.")
            path = str(entry.get("path") or "")
            area, _, rel = path.partition("/")
            if area not in AREAS or not rel or path in seen:
                raise BackupError(f"The backup manifest contains an invalid path: {path[:120]}")
            try:
                self.app.fs.validate_rel(rel)
            except ValueError as exc:
                raise BackupError(f"The backup manifest contains an unsafe path: {path[:120]}") from exc
            if area == "state" and not re.match(r"^[a-z_]+/\d{6}\.jsonl$", rel):
                raise BackupError(f"The backup manifest contains an invalid record path: {path[:120]}")
            if area == "config" and rel != "config.json":
                raise BackupError(f"The backup manifest contains an invalid settings path: {path[:120]}")
            seen.add(path)

    def archive(self, snapshot_id: str, dest: Path | str, *, progress: Progress | None = None) -> dict:
        """Write one snapshot as a self-contained ZIP (readable without SYNAPSE: files under their own names)."""
        progress = progress or (lambda *_a, **_k: None)
        manifest = self.get(snapshot_id)
        dest = Path(dest).expanduser()
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        total = max(1, len(manifest["entries"]))
        try:
            with zipfile.ZipFile(tmp, "w", allowZip64=True) as zf:
                zf.writestr(ARCHIVE_MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=1))
                zf.writestr("README.txt", ARCHIVE_README)
                for index, entry in enumerate(manifest["entries"]):
                    stamp = time.localtime((entry.get("mtime_ns") or time.time_ns()) / 1e9)
                    info = zipfile.ZipInfo(entry["path"], date_time=(max(1980, stamp.tm_year),) + tuple(stamp[1:6]))
                    info.compress_type = zipfile.ZIP_DEFLATED if _compressible(entry["path"]) else zipfile.ZIP_STORED
                    with zf.open(info, "w", force_zip64=entry["size"] > 2 ** 31) as out:
                        for block in self._iter_object(entry["sha256"]):
                            out.write(block)
                    if index % 200 == 0:
                        progress(index / total, f"Writing {entry['path'][:80]}")
            os.replace(tmp, dest)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        progress(1.0, "Archive written")
        return {"id": snapshot_id, "path": str(dest), "bytes": dest.stat().st_size,
                "warning": "The archive is not encrypted and may contain private material."}

    def import_archive(self, src: Path | str, *, progress: Progress | None = None) -> dict:
        """Add the snapshot inside an archive to this computer's backup store (restore it afterwards)."""
        progress = progress or (lambda *_a, **_k: None)
        src = Path(src).expanduser()
        try:
            zf = zipfile.ZipFile(src)
        except (OSError, zipfile.BadZipFile) as exc:
            raise BackupError(f"Cannot read the archive: {exc}") from exc
        with zf, self._exclusive("import"):
            try:
                manifest = json.loads(zf.read(ARCHIVE_MANIFEST).decode("utf-8"))
            except KeyError as exc:
                raise BackupError("This file is not a SYNAPSE backup archive (no synapse-backup.json).") from exc
            except ValueError as exc:
                raise BackupError(f"The archive's manifest is unreadable: {exc}") from exc
            self.validate_manifest(manifest)
            total = max(1, len(manifest["entries"]))
            for index, entry in enumerate(manifest["entries"]):
                if self.has_object(entry["sha256"]):
                    continue
                try:
                    info = zf.getinfo(entry["path"])
                except KeyError as exc:
                    raise BackupError(f"The archive is missing {entry['path']}.") from exc
                if info.file_size != entry["size"]:
                    raise BackupError(f"The archive is damaged ({entry['path']} has the wrong size).")
                with zf.open(info) as handle:
                    sha, _size, _added = self._put_stream(handle, compress=_compressible(entry["path"]))
                if sha != entry["sha256"]:
                    raise BackupError(f"The archive is damaged ({entry['path']} fails its checksum).")
                if index % 200 == 0:
                    progress(index / total, f"Importing {entry['path'][:80]}")
            manifest["imported"] = iso()
            exists = self._manifest_path(manifest["id"]).exists()
            if not exists:
                self._write_manifest(manifest)
        progress(1.0, "Archive imported")
        return {**self.summarize(manifest), "already_present": exists}

    # ------------------------------------------------------------------------------------------ purging
    def _pending_purges(self) -> list[dict]:
        try:
            return json.loads(self.app.db.get_meta("backup_pending_purges") or "[]")
        except ValueError:
            return []

    def purge_note(self, note_id: str, note_path: str, *, wait: float = 120.0) -> dict:
        """Remove a permanently forgotten note from every snapshot: its file, attachments, version history and
        the database records that refer to it. Queued and applied before the next backup if the store is busy."""
        try:
            with self._exclusive("purge", wait=wait):
                return self._purge(note_id, note_path)
        except BackupBusy:
            pending = self._pending_purges()
            pending.append({"note_id": note_id, "note_path": note_path})
            self.app.db.set_meta("backup_pending_purges", json.dumps(pending))
            return {"queued": True, "snapshots_changed": 0}

    def _apply_pending_purges(self) -> None:
        pending = self._pending_purges()
        for item in pending:
            self._purge(item["note_id"], item["note_path"])
        if pending:
            self.app.db.set_meta("backup_pending_purges", "[]")

    def _purge(self, note_id: str, note_path: str) -> dict:
        history_prefix = f"history/{short_hash(note_path.casefold(), 16)}/"
        needle = json.dumps(note_id)  # the id as it appears inside a JSON record, quotes included
        cache: dict[tuple, tuple[dict | None, set[str], set[str]]] = {}

        def filter_chunk(entry: dict, table: str, conversations: frozenset) -> tuple[dict | None, set[str], set[str]]:
            """(replacement entry, None = drop the chunk, or the entry itself if unchanged; files; conversations)"""
            key = (entry["sha256"], table, conversations if table == "messages" else None)
            if key in cache:
                return cache[key]
            lines = self.read_object(entry["sha256"]).decode("utf-8").splitlines()
            kept, files, convs = [], set(), set()
            for line in lines:
                if table == "messages":
                    if needle in line or json.loads(line).get("conversation_id") in conversations:
                        continue
                elif needle in line:
                    record = json.loads(line)
                    if table == "conversations":
                        convs.add(record.get("id"))
                    if table == "ingested_files":
                        stored = str(record.get("stored_path") or "")
                        if stored.startswith("vault:"):
                            files.add("vault/" + stored[len("vault:"):])
                        elif stored.startswith("home:originals/"):
                            files.add("originals/" + stored[len("home:originals/"):])
                    continue
                kept.append(line)
            if len(kept) == len(lines):
                result = (entry, files, convs)
            elif not kept:
                result = (None, files, convs)
            else:
                sha, size, _ = self._put_bytes(("\n".join(kept) + "\n").encode("utf-8"), compress=True)
                result = ({**entry, "sha256": sha, "size": size, "rows": len(kept)}, files, convs)
            cache[key] = result
            return result

        changed_snapshots = 0
        for sid in self._manifest_ids():
            manifest = self.get(sid)
            drop = {f"vault/{note_path}"}
            conversations: set[str] = set()
            entries = []
            for entry in manifest["entries"]:  # state chunks come in STATE_TABLES order: parents before children
                path = entry["path"]
                table = path.split("/")[1] if path.startswith("state/") else None
                if table is None or STATE_TABLES.get(table) != "restore":
                    entries.append(entry)
                    continue
                replacement, files, convs = filter_chunk(entry, table, frozenset(conversations))
                drop |= files
                conversations |= convs
                if replacement is not None:
                    entries.append(replacement)
            entries = [e for e in entries if e["path"] not in drop and not e["path"].startswith(history_prefix)]
            if entries != manifest["entries"]:
                manifest["entries"] = entries
                manifest.setdefault("purged", []).append(iso())
                self._write_manifest(manifest)
                changed_snapshots += 1
        objects, freed = self._gc()
        return {"queued": False, "snapshots_changed": changed_snapshots, "objects_removed": objects,
                "bytes_freed": freed}
