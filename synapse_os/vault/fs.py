"""Safe file access for the Obsidian vault.

Guarantees implemented here (and tested in tests/test_vault_fs.py):

* **Confinement** - every path is validated and resolved inside the vault root; absolute paths,
  ``..``, NUL bytes, Windows-reserved names/characters and symlink escapes are rejected.
* **Atomic writes** - content is written to a hidden temporary file in the same directory,
  fsync'd, then swapped in with ``os.replace``. A crash leaves either the old or the new file,
  never a truncated one. Stale temporary files are cleaned up on startup.
* **Optimistic concurrency** - callers pass the hash of the version they read; if the file
  changed on disk in the meantime (Obsidian edit, sync client), the write is refused with
  :class:`ConflictError` instead of overwriting the human's work.
* **History** - the previous version of a file is snapshotted before every overwrite or delete.
* **Trash** - deletions move files to SYNAPSE's trash (outside the vault) for recovery.
"""

from __future__ import annotations

import os
import re
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ..util import WINDOWS_RESERVED, iso, sha256_bytes, short_hash, utcnow

TMP_MARKER = ".synapse-tmp-"
_BAD_COMPONENT_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')
_TRASH_BATCH = re.compile(r"^\d{8}T\d{6}Z$")


class VaultPathError(ValueError):
    """Raised when a path is unsafe or outside the vault."""


class ConflictError(RuntimeError):
    """Raised when a file changed on disk since the caller read it."""

    def __init__(self, rel_path: str, expected: str | None, actual: str | None):
        super().__init__(f"{rel_path} changed on disk (expected {expected and expected[:12]}, found {actual and actual[:12]})")
        self.rel_path = rel_path
        self.expected = expected
        self.actual = actual


@dataclass
class FileInfo:
    rel_path: str
    size: int
    mtime: float


class VaultFS:
    def __init__(self, root: Path | str, history_dir: Path | str, trash_dir: Path | str,
                 *, history_versions: int = 50, ignore: list[str] | None = None):
        self.root = Path(root).expanduser().resolve()
        self.history_dir = Path(history_dir)
        self.trash_dir = Path(trash_dir)
        self.history_versions = history_versions
        self.ignore = set(ignore or [".obsidian", ".trash", ".git", ".synapse"])
        self._recent_writes: dict[str, tuple[str, float]] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ validation
    def validate_rel(self, rel_path: str) -> str:
        if not isinstance(rel_path, str) or not rel_path.strip():
            raise VaultPathError("empty path")
        if "\x00" in rel_path:
            raise VaultPathError("NUL byte in path")
        text = rel_path.replace("\\", "/").strip()
        if text.startswith("/") or re.match(r"^[A-Za-z]:", text) or text.startswith("//"):
            raise VaultPathError("absolute paths are not allowed")
        parts = [p for p in text.split("/") if p != ""]
        if not parts:
            raise VaultPathError("empty path")
        for part in parts:
            if part in (".", ".."):
                raise VaultPathError("relative traversal is not allowed")
            if _BAD_COMPONENT_CHARS.search(part):
                raise VaultPathError(f"invalid character in {part!r}")
            if part != part.rstrip(" .") and part not in (".obsidian",):
                raise VaultPathError(f"component may not end with a space or dot: {part!r}")
            if part.split(".")[0].lower() in WINDOWS_RESERVED:
                raise VaultPathError(f"reserved name: {part!r}")
            if len(part) > 240:
                raise VaultPathError("path component too long")
        return "/".join(parts)

    def resolve(self, rel_path: str) -> Path:
        rel = self.validate_rel(rel_path)
        candidate = (self.root / PurePosixPath(rel)).resolve()
        try:
            common = os.path.commonpath([str(self.root), str(candidate)])
        except ValueError as exc:  # different drives on Windows
            raise VaultPathError("path escapes the vault") from exc
        if common != str(self.root):
            raise VaultPathError("path escapes the vault")
        return candidate

    def rel(self, path: Path | str) -> str:
        resolved = Path(path).resolve()
        rel = resolved.relative_to(self.root)
        return rel.as_posix()

    # ------------------------------------------------------------------ reading
    def exists(self, rel_path: str) -> bool:
        return self.resolve(rel_path).exists()

    def read_bytes(self, rel_path: str) -> bytes:
        return self.resolve(rel_path).read_bytes()

    def read_text(self, rel_path: str) -> str:
        data = self.read_bytes(rel_path)
        text = data.decode("utf-8", errors="replace")
        return text[1:] if text.startswith("﻿") else text

    def read_with_hash(self, rel_path: str) -> tuple[str, str]:
        data = self.read_bytes(rel_path)
        text = data.decode("utf-8", errors="replace")
        if text.startswith("﻿"):
            text = text[1:]
        return text, sha256_bytes(data)

    def file_hash(self, rel_path: str) -> str | None:
        path = self.resolve(rel_path)
        if not path.exists():
            return None
        return sha256_bytes(path.read_bytes())

    def stat(self, rel_path: str) -> FileInfo:
        st = self.resolve(rel_path).stat()
        return FileInfo(self.validate_rel(rel_path), st.st_size, st.st_mtime)

    def is_ignored(self, rel_path: str) -> bool:
        parts = rel_path.replace("\\", "/").split("/")
        return any(p in self.ignore or p.startswith(".") for p in parts[:-1]) or parts[-1].startswith(TMP_MARKER) \
            or parts[-1].startswith(".")

    def iter_files(self, suffixes: tuple[str, ...] = (".md",)) -> list[FileInfo]:
        out: list[FileInfo] = []
        if not self.root.exists():
            return out
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if d not in self.ignore and not d.startswith(".")]
            for name in filenames:
                if name.startswith(".") or TMP_MARKER in name:
                    continue
                if suffixes and not name.lower().endswith(suffixes):
                    continue
                full = Path(dirpath) / name
                try:
                    st = full.stat()
                except OSError:
                    continue
                out.append(FileInfo(full.relative_to(self.root).as_posix(), st.st_size, st.st_mtime))
        return out

    # ------------------------------------------------------------------ writing
    def write_text_atomic(self, rel_path: str, text: str, *, expected_hash: str | None = None,
                          create_only: bool = False, snapshot: bool = True, actor: str = "synapse") -> str:
        """Atomically write ``text``; returns the new content hash.

        ``expected_hash`` - hash of the version the caller based its edit on. ``""`` means the
        caller expects the file not to exist. ``None`` skips the check (only for new files we own).
        """
        data = text.encode("utf-8")
        return self.write_bytes_atomic(rel_path, data, expected_hash=expected_hash,
                                       create_only=create_only, snapshot=snapshot, actor=actor)

    def write_bytes_atomic(self, rel_path: str, data: bytes, *, expected_hash: str | None = None,
                           create_only: bool = False, snapshot: bool = True, actor: str = "synapse") -> str:
        target = self.resolve(rel_path)
        rel = self.rel(target)
        with self._lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            current_bytes = target.read_bytes() if target.exists() else None
            current_hash = sha256_bytes(current_bytes) if current_bytes is not None else ""
            if create_only and current_bytes is not None:
                raise ConflictError(rel, "", current_hash)
            if expected_hash is not None and expected_hash != current_hash:
                raise ConflictError(rel, expected_hash, current_hash)
            new_hash = sha256_bytes(data)
            if current_bytes is not None and current_hash == new_hash:
                return new_hash  # nothing to do
            tmp = target.parent / f"{TMP_MARKER}{target.name}.{os.getpid()}.{int(time.time() * 1000)}"
            with open(tmp, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                # Re-check right before the swap to keep the race window as small as possible.
                if expected_hash is not None:
                    latest = sha256_bytes(target.read_bytes()) if target.exists() else ""
                    if latest != current_hash:
                        raise ConflictError(rel, expected_hash, latest)
                if snapshot and current_bytes is not None:
                    self.snapshot(rel, current_bytes, reason=f"before write by {actor}")
                self._replace_with_retry(tmp, target)
            finally:
                if tmp.exists():
                    tmp.unlink()
            _fsync_dir(target.parent)
            self._recent_writes[rel] = (new_hash, time.time())
            return new_hash

    @staticmethod
    def _replace_with_retry(src: Path, dst: Path, attempts: int = 12) -> None:
        # On Windows, os.replace fails while another process (antivirus, sync client, an editor)
        # holds the file open without FILE_SHARE_DELETE. Retry briefly instead of failing.
        delay = 0.05
        for attempt in range(attempts):
            try:
                os.replace(src, dst)
                return
            except PermissionError:
                if attempt == attempts - 1:
                    raise
                time.sleep(delay)
                delay = min(delay * 2, 0.5)

    def was_recent_self_write(self, rel_path: str, content_hash: str, window: float = 10.0) -> bool:
        entry = self._recent_writes.get(rel_path)
        return bool(entry and entry[0] == content_hash and time.time() - entry[1] < window)

    def unique_path(self, folder: str, filename_stem: str, suffix: str = ".md") -> str:
        """A vault-relative path whose filename is unique across the whole vault (case-insensitive),
        because Obsidian resolves ``[[wikilinks]]`` by filename regardless of folder."""
        existing = {Path(f.rel_path).stem.casefold() for f in self.iter_files((suffix,))}
        stem = filename_stem
        counter = 2
        while stem.casefold() in existing or self.exists(f"{folder}/{stem}{suffix}" if folder else f"{stem}{suffix}"):
            stem = f"{filename_stem} {counter}"
            counter += 1
        rel = f"{folder}/{stem}{suffix}" if folder else f"{stem}{suffix}"
        return self.validate_rel(rel)

    def move(self, src_rel: str, dst_rel: str) -> str:
        src = self.resolve(src_rel)
        dst = self.resolve(dst_rel)
        if dst.exists():
            raise ConflictError(self.rel(dst), "", self.file_hash(self.rel(dst)))
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.replace(src, dst)
        return self.rel(dst)

    def delete_to_trash(self, rel_path: str, actor: str = "synapse") -> Path:
        src = self.resolve(rel_path)
        rel = self.rel(src)
        data = src.read_bytes()
        self.snapshot(rel, data, reason=f"deleted by {actor}")
        stamp = utcnow().strftime("%Y%m%dT%H%M%SZ")
        dest = self.trash_dir / stamp / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest))
        (dest.parent / (dest.name + ".origin")).write_text(rel, encoding="utf-8")
        return dest

    # ------------------------------------------------------------------ history
    def _history_key(self, rel_path: str) -> Path:
        return self.history_dir / short_hash(rel_path.casefold(), 16)

    def snapshot(self, rel_path: str, data: bytes, reason: str = "") -> Path:
        folder = self._history_key(rel_path)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "path.txt").write_text(rel_path, encoding="utf-8")
        stamp = utcnow().strftime("%Y%m%dT%H%M%SZ")
        digest = sha256_bytes(data)[:12]
        target = folder / f"{stamp}__{digest}.md"
        if not target.exists():
            target.write_bytes(data)
            if reason:
                (folder / f"{stamp}__{digest}.reason").write_text(reason, encoding="utf-8")
        self._prune_history(folder)
        return target

    def _prune_history(self, folder: Path) -> None:
        versions = sorted(folder.glob("*.md"))
        excess = len(versions) - self.history_versions
        for old in versions[: max(0, excess)]:
            old.unlink(missing_ok=True)
            old.with_suffix(".reason").unlink(missing_ok=True)

    def history(self, rel_path: str) -> list[dict]:
        folder = self._history_key(self.validate_rel(rel_path))
        out = []
        for item in sorted(folder.glob("*.md"), reverse=True):
            stamp, _, digest = item.stem.partition("__")
            reason_file = item.with_suffix(".reason")
            out.append({
                "version": item.name,
                "timestamp": stamp,
                "hash": digest,
                "size": item.stat().st_size,
                "reason": reason_file.read_text(encoding="utf-8") if reason_file.exists() else "",
            })
        return out

    def read_version(self, rel_path: str, version: str) -> str:
        if "/" in version or "\\" in version or not version.endswith(".md"):
            raise VaultPathError("invalid version identifier")
        item = self._history_key(self.validate_rel(rel_path)) / version
        if not item.exists():
            raise FileNotFoundError(version)
        return item.read_text(encoding="utf-8", errors="replace")

    def prune_history_older_than(self, days: int) -> int:
        cutoff = time.time() - days * 86400
        removed = 0
        if not self.history_dir.exists():
            return 0
        for item in self.history_dir.glob("*/*.md"):
            if item.stat().st_mtime < cutoff:
                item.unlink(missing_ok=True)
                item.with_suffix(".reason").unlink(missing_ok=True)
                removed += 1
        return removed

    def purge_trash_older_than(self, days: int) -> int:
        cutoff = time.time() - days * 86400
        removed = 0
        if not self.trash_dir.exists():
            return 0
        for folder in self.trash_dir.iterdir():
            if folder.is_dir() and folder.stat().st_mtime < cutoff:
                shutil.rmtree(folder, ignore_errors=True)
                removed += 1
        return removed

    def list_trash(self, limit: int = 500) -> list[dict]:
        """Files in SYNAPSE's trash, most recently deleted first."""
        out: list[dict] = []
        if not self.trash_dir.exists():
            return out
        batches = sorted((p for p in self.trash_dir.iterdir() if p.is_dir() and _TRASH_BATCH.match(p.name)),
                         key=lambda p: p.name, reverse=True)
        for batch in batches:
            deleted = f"{batch.name[:4]}-{batch.name[4:6]}-{batch.name[6:8]}T{batch.name[9:11]}:{batch.name[11:13]}:" \
                      f"{batch.name[13:15]}Z"
            for origin in sorted(batch.rglob("*.origin")):
                item = origin.with_name(origin.name[: -len(".origin")])
                if not item.is_file():
                    continue
                try:
                    original = origin.read_text(encoding="utf-8").strip()
                except OSError:
                    continue
                out.append({"id": f"{batch.name}/{item.relative_to(batch).as_posix()}", "path": original,
                            "deleted": deleted, "size": item.stat().st_size})
                if len(out) >= limit:
                    return out
        return out

    def restore_from_trash(self, entry_id: str, actor: str = "user") -> str:
        """Put a trashed file back (under a new name if its place is taken). Returns its vault path."""
        batch, _, inner = (entry_id or "").partition("/")
        if not _TRASH_BATCH.match(batch) or not inner:
            raise VaultPathError("invalid trash entry")
        inner = self.validate_rel(inner)
        item = self.trash_dir / batch / inner
        origin = item.with_name(item.name + ".origin")
        if not item.is_file():
            raise FileNotFoundError(entry_id)
        rel = self.validate_rel(origin.read_text(encoding="utf-8").strip() if origin.exists() else inner)
        folder, _, name = rel.rpartition("/")
        stem, dot, suffix = name.rpartition(".")
        if self.exists(rel) or (dot and any(Path(f.rel_path).stem.casefold() == stem.casefold()
                                            for f in self.iter_files((f".{suffix}",)))):
            rel = self.unique_path(folder, f"{stem} (restored)", f".{suffix}" if dot else "")
        self.write_bytes_atomic(rel, item.read_bytes(), expected_hash="", actor=actor)
        item.unlink()
        origin.unlink(missing_ok=True)
        stop = self.trash_dir
        parent = item.parent
        while parent != stop and parent.exists() and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent
        return rel

    def purge_history_for(self, rel_path: str) -> None:
        shutil.rmtree(self._history_key(self.validate_rel(rel_path)), ignore_errors=True)

    def purge_trash_for(self, rel_path: str) -> int:
        """Permanently remove trashed copies of one note (used by "forget permanently")."""
        rel = self.validate_rel(rel_path)
        removed = 0
        if not self.trash_dir.exists():
            return 0
        for stamp in list(self.trash_dir.iterdir()):
            target = stamp / rel
            if target.is_file():
                target.unlink()
                origin = target.parent / (target.name + ".origin")
                if origin.exists():
                    origin.unlink()
                removed += 1
                # Remove now-empty folders inside this trash batch.
                folder = target.parent
                while folder != stamp.parent and folder.exists() and not any(folder.iterdir()):
                    folder.rmdir()
                    folder = folder.parent
        return removed

    # ------------------------------------------------------------------ maintenance
    def cleanup_temp_files(self, older_than_seconds: float = 300) -> int:
        removed = 0
        if not self.root.exists():
            return 0
        now = time.time()
        for dirpath, _dirnames, filenames in os.walk(self.root):
            for name in filenames:
                if name.startswith(TMP_MARKER):
                    full = Path(dirpath) / name
                    try:
                        if now - full.stat().st_mtime > older_than_seconds:
                            full.unlink()
                            removed += 1
                    except OSError:
                        pass
        return removed


def _fsync_dir(path: Path) -> None:
    if os.name != "posix":
        return
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def now_stamp() -> str:
    return iso()
