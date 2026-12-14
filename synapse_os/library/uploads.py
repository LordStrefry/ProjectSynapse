"""Resumable, chunked uploads of large books from a browser (or any HTTP client).

The steps:

1. **create**: the client says what it is going to send (name, size, an optional fingerprint of the file). The
   server checks the file type, the size and storage limits and the free disk space (counting what other unfinished
   uploads still have to send), and answers with an upload id and the size of one piece. An unfinished upload of the
   same file from the same device is resumed instead of started again.
2. **chunk**: pieces are sent in order, each with the offset where it starts. A piece is written to a spool file in
   small blocks, flushed to disk, and only then counted as received. A piece that fails halfway (a dropped
   connection, a phone going to sleep) is simply sent again from the last confirmed offset: nothing is sent twice
   and nothing is lost. An offset that does not match what the server holds is answered with the real one.
3. **complete**: when every byte has arrived the file is hashed (in blocks, never read into memory whole), checked
   against the checksum the client gave (if it gave one) and handed to the library, which stores it and queues its
   import. The upload is "done" when the book is registered; reading its pages is a separate NOCTURNE task.

No request carries more than one piece, so no request limit has to be raised to fit a 2 GB textbook: the ordinary
upload limit stays as it is and only the piece route accepts a body of up to one piece.

Uploads belong to the device that made them (an administrator can see and cancel any). They survive a restart of
SYNAPSE (the spool file plus a row in the library database), and are removed after ``library.upload_expiry_days``
without activity. The file name the client gives is only a label: the spool file is named after the upload id.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable

from ..config import PRIVACY_ORDER
from ..util import iso, utcnow
from .service import BLOCK, LibraryError, human_size, kind_of, sha256_file

log = logging.getLogger(__name__)

MIB = 1024 * 1024
ID_RE = re.compile(r"^upl_[0-9a-z]{6,32}$")
OPEN, VERIFYING, DONE, FAILED = "open", "verifying", "done", "failed"
LIVE = (OPEN, VERIFYING)
KEEP_FINISHED_DAYS = 7  # finished uploads stay listed (so the screen can show the result) this long


class UploadError(ValueError):
    """A problem with an upload that the client can act on. ``status`` is the HTTP status to answer with;
    ``received`` is set when the client should continue from a different offset."""

    def __init__(self, message: str, *, status: int = 400, received: int | None = None):
        super().__init__(message)
        self.status, self.received = status, received


class ChunkWriter:
    """Writes one piece of an upload to the spool file, block by block.

    For plain code, use it as a context manager::

        with uploads.chunk(upload_id, device, offset) as piece:
            for block in blocks:
                piece.write(block)
        piece.result  # {"received", "complete", "size"}

    Leaving the ``with`` block normally confirms the piece; leaving it with an error throws the piece away (the
    confirmed offset does not move, so the client sends it again). The web route calls ``open``, ``write``,
    ``commit`` and ``abort`` itself, each in a worker thread, so a slow disk never blocks the server's event loop."""

    def __init__(self, manager: "UploadManager", row: dict, offset: int, expected_sha256: str | None):
        self.manager, self.row, self.offset = manager, row, offset
        self.expected = (expected_sha256 or "").strip().lower() or None
        self.written = 0
        self.result: dict = {}
        self._digest = hashlib.sha256()
        self._fh: Any = None
        self._lock: threading.Lock | None = None

    def open(self) -> "ChunkWriter":
        lock = self.manager.lock_for(self.row["id"])
        if not lock.acquire(blocking=False):
            raise UploadError("Another piece of this upload is still being written. Wait for it, then continue "
                              "from the offset the server reports.", status=409, received=self.row["received"])
        self._lock = lock
        try:
            path = self.manager.spool_path(self.row["id"])
            actual = path.stat().st_size if path.exists() else 0
            if actual < self.row["received"]:
                # The spool file is shorter than the count says (a crash before the data reached the disk, or the
                # file was removed): trust the file, never leave a hole of zeros in the book.
                self.manager.store.update_upload(self.row["id"], received=actual)
                raise UploadError("The server holds less of this upload than it had counted (it was interrupted). "
                                  f"Continue from {actual}.", status=409, received=actual)
            self._fh = open(path, "r+b" if path.exists() else "w+b")
            self._fh.seek(self.offset)
            self._fh.truncate(self.offset)  # bytes beyond the confirmed offset are left over from a failed piece
        except BaseException:
            self._release()
            raise
        return self

    def write(self, block: bytes) -> None:
        if not block:
            return
        row = self.row
        self.written += len(block)
        if self.written > self.manager.chunk_size:
            raise UploadError(f"A piece may hold at most {human_size(self.manager.chunk_size)}; send the file in "
                              "pieces of the size the server gave.", status=413)
        if self.offset + self.written > row["size"]:
            raise UploadError("More data arrived than the size announced for this file.", status=413)
        self._digest.update(block)
        self._fh.write(block)

    def commit(self) -> dict:
        """Make the piece count: flush it to disk, check its checksum, advance the confirmed offset."""
        try:
            manager, row = self.manager, self.row
            if self.written == 0:
                raise UploadError("The piece was empty.", status=400)
            end = self.offset + self.written
            if self.expected and self._digest.hexdigest() != self.expected:
                raise UploadError("The piece arrived damaged (its checksum does not match). Send it again.",
                                  status=422, received=self.offset)
            self._fh.flush()
            os.fsync(self._fh.fileno())
            manager.store.update_upload(row["id"], received=end, expires=manager.new_expiry())
            self.result = {"received": end, "complete": end >= row["size"], "size": row["size"]}
        except BaseException:
            self._discard()
            raise
        finally:
            self._release()
        self.manager.library.publish("library.upload", {"id": row["id"], "status": OPEN, "received": end,
                                                         "size": row["size"], "name": row["filename"]}, throttle=1.0)
        return self.result

    def abort(self) -> None:
        """Throw the piece away (the connection dropped, or something was wrong with it)."""
        try:
            self._discard()
        finally:
            self._release()

    def __enter__(self) -> "ChunkWriter":
        return self.open()

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc_type is not None:
            self.abort()
        else:
            self.commit()
        return False

    def _discard(self) -> None:
        try:
            if self._fh is not None:
                self._fh.truncate(self.offset)
        except (OSError, ValueError):
            pass

    def _release(self) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None
        if self._lock is not None:
            self._lock.release()
            self._lock = None


class UploadManager:
    def __init__(self, library):
        self.library = library
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    # ================================================================================================ plumbing
    @property
    def app(self):
        return self.library.app

    @property
    def store(self):
        return self.library.store

    @property
    def cfg(self):
        return self.library.cfg

    @property
    def chunk_size(self) -> int:
        return self.cfg.chunk_mb * MIB

    def spool_path(self, upload_id: str) -> Path:
        if not ID_RE.match(upload_id or ""):
            raise UploadError("Unknown upload.", status=404)
        return self.app.paths.library_spool_dir / f"{upload_id}.part"

    def lock_for(self, upload_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(upload_id, threading.Lock())

    def new_expiry(self) -> str:
        return iso(utcnow() + timedelta(days=self.cfg.upload_expiry_days))

    def _view(self, row: dict) -> dict:
        size, received = int(row["size"]), int(row["received"])
        return {"id": row["id"], "name": row["filename"], "size": size, "received": received,
                "chunk_size": int(row["chunk_size"]), "status": row["status"], "doc_id": row["doc_id"],
                "error": row["error"], "created": row["created"], "updated": row["updated"],
                "expires": row["expires"], "fingerprint": row["fingerprint"],
                "progress": round(received / size, 4) if size else 0.0, "options": row.get("options") or {}}

    def _owned(self, upload_id: str, device: str | None, *, admin: bool = False) -> dict:
        self.spool_path(upload_id)  # validates the id's shape
        row = self.store.upload(upload_id)
        if row is None or (not admin and row["device"] != device):
            raise UploadError("Unknown upload.", status=404)  # another device's upload is not revealed
        return row

    # ================================================================================================ create
    def create(self, *, device: str | None, filename: str, size: int, fingerprint: str | None = None,
               sha256: str | None = None, privacy: str | None = None, project: str | None = None,
               title: str | None = None, when: str | None = None, origin: str = "user") -> dict:
        """Start an upload, or continue an unfinished one of the same file from the same device."""
        from ..ingest.service import clean_filename

        self.cleanup()
        name = clean_filename(filename)
        kind = kind_of(name)
        if kind is None:
            raise UploadError(f"{name}: only PDF and EPUB books can be uploaded to the library "
                              f"(this is a {Path(name).suffix or 'file without an extension'}). Other files "
                              "can be added as documents.", status=415)
        size = int(size)
        if size <= 0:
            raise UploadError(f"{name}: the file is empty.", status=400)
        if privacy is not None and privacy not in PRIVACY_ORDER:
            raise UploadError(f"Unknown privacy class '{privacy}'. Use one of: {', '.join(PRIVACY_ORDER)}.")
        fingerprint = (fingerprint or "").strip()[:200] or None
        sha256 = (sha256 or "").strip().lower() or None
        if sha256 and not re.fullmatch(r"[0-9a-f]{64}", sha256):
            raise UploadError("The checksum must be a SHA-256 in hexadecimal (64 characters).")

        if fingerprint:
            for row in self.store.uploads(device=device, status=[OPEN], limit=200):
                if row["fingerprint"] == fingerprint and row["size"] == size:
                    self.store.update_upload(row["id"], expires=self.new_expiry())
                    return {**self._view(self._aligned(self.store.upload(row["id"]))), "resumed": True,
                            "possible_duplicate": None}

        mine = self.store.uploads(device=device, status=list(LIVE), limit=1000)
        if len(mine) >= self.cfg.max_active_uploads:
            raise UploadError(f"{len(mine)} uploads from this device are unfinished (the limit is "
                              f"{self.cfg.max_active_uploads}). Finish or cancel one first.", status=429)
        try:
            self.library.check_room(size, adding=True, reserved=self.reserved())
        except LibraryError as exc:
            raise UploadError(str(exc), status=413 if exc.code == "too-large" else 507) from exc

        if sha256:  # the client already knows the book's hash: a book we hold needs no transfer at all
            dup = self.library.duplicate_of(sha256)
            if dup is not None:
                return {"duplicate": True, "message": f"This book is already in your knowledge base as “{dup['title']}”"
                                                      f" (added {str(dup['when'])[:10]}), so nothing was uploaded.",
                        "doc_id": dup["doc"]["id"] if dup["doc"] else None, "note_id": dup["note_id"],
                        "status": DONE, "resumed": False}
        similar = self.store.doc_by_name_size(name, size)
        options = {"privacy": privacy, "project": project, "title": title, "when": when, "origin": origin}
        row = self.store.create_upload(device=device, filename=name, size=size, chunk_size=self.chunk_size,
                                       fingerprint=fingerprint, sha256=sha256, options=options,
                                       expires=self.new_expiry())
        self.app.paths.library_spool_dir.mkdir(parents=True, exist_ok=True)
        self.library.publish("library.upload", {"id": row["id"], "status": OPEN, "received": 0, "size": size,
                                                 "name": name})
        out = {**self._view(row), "resumed": False, "possible_duplicate": None}
        if similar is not None:
            out["possible_duplicate"] = {"id": similar["id"], "title": similar["title"] or similar["original_name"],
                                         "status": similar["status"], "added": str(similar["created"])[:10]}
        return out

    def reserved(self) -> int:
        """Bytes that unfinished uploads still have to send (their space is already promised to them)."""
        total = 0
        for row in self.store.uploads(status=[OPEN], limit=10000):
            total += max(0, int(row["size"]) - int(row["received"]))
        return total

    def _aligned(self, row: dict) -> dict:
        """The upload row, with ``received`` corrected to what the spool file really holds (never more than what was
        confirmed: bytes beyond the confirmed offset came from a piece that failed)."""
        path = self.spool_path(row["id"])
        actual = path.stat().st_size if path.exists() else 0
        if actual < row["received"]:
            self.store.update_upload(row["id"], received=actual)
            return self.store.upload(row["id"])  # type: ignore[return-value]
        return row

    # ================================================================================================ chunks
    def chunk(self, upload_id: str, device: str | None, offset: int, *, checksum: str | None = None,
              admin: bool = False) -> ChunkWriter:
        row = self._owned(upload_id, device, admin=admin)
        if row["status"] != OPEN:
            raise UploadError(f"This upload is {row['status']}; no more data can be added.", status=409)
        if offset != row["received"]:
            raise UploadError(f"The server holds {row['received']} bytes of this upload but the piece starts at "
                              f"{offset}. Continue from {row['received']}.", status=409, received=row["received"])
        return ChunkWriter(self, row, offset, checksum)

    def write_chunk(self, upload_id: str, device: str | None, offset: int, data: bytes, *,
                    checksum: str | None = None, admin: bool = False) -> dict:
        """The same as :meth:`chunk` for a piece already in memory (small files, tests, the command line)."""
        with self.chunk(upload_id, device, offset, checksum=checksum, admin=admin) as piece:
            for start in range(0, len(data), BLOCK):
                piece.write(data[start:start + BLOCK])
        return piece.result

    # ================================================================================================ reading
    def get(self, upload_id: str, device: str | None, *, admin: bool = False) -> dict:
        row = self._owned(upload_id, device, admin=admin)
        return self._view(self._aligned(row) if row["status"] == OPEN else row)

    def list(self, device: str | None, *, admin: bool = False, include_finished: bool = True) -> list[dict]:
        self.cleanup()
        statuses = None if include_finished else list(LIVE)
        rows = self.store.uploads(device=None if admin else device, status=statuses, limit=200)
        return [self._view(r) for r in rows]

    # ================================================================================================ complete
    def complete(self, upload_id: str, device: str | None, *, admin: bool = False, wait: bool = False) -> dict:
        """All pieces are in: verify the file and register the book. ``wait`` does the work now (tests, the command
        line); otherwise it runs as a background job and the upload shows ``verifying`` until it is finished."""
        row = self._owned(upload_id, device, admin=admin)
        if row["status"] == DONE:
            return self._view(row)
        if row["status"] == VERIFYING:
            return self._view(row)
        if row["status"] not in (OPEN, FAILED):
            raise UploadError("This upload cannot be completed.", status=409)
        path = self.spool_path(upload_id)
        actual = path.stat().st_size if path.exists() else 0
        if actual < row["size"] or row["received"] < row["size"]:
            raise UploadError(f"Only {human_size(min(actual, row['received']))} of {human_size(row['size'])} has "
                              "arrived. Send the rest, then complete the upload.", status=409,
                              received=min(actual, row["received"]))
        self.store.update_upload(upload_id, status=VERIFYING, error=None)
        self.library.publish("library.upload", {"id": upload_id, "status": VERIFYING, "received": row["size"],
                                                 "size": row["size"], "name": row["filename"]})
        if wait:
            self.verify(upload_id)
        else:
            self.app.jobs.submit("library-upload", lambda progress: self.verify(upload_id, progress=progress),
                                 params={"upload": upload_id, "name": row["filename"]},
                                 message=f"Checking {row['filename']}")
        return self._view(self.store.upload(upload_id))  # type: ignore[arg-type]

    def verify(self, upload_id: str, *, progress: Callable[[float, str], None] | None = None) -> dict:
        """Hash the finished file, compare it with the client's checksum, and register it in the library."""
        row = self.store.upload(upload_id)
        if row is None:
            return {}
        path = self.spool_path(upload_id)
        opts = row.get("options") or {}
        try:
            if not path.exists():
                raise UploadError("The uploaded data is no longer on this computer. Upload the file again.")
            with open(path, "r+b") as fh:
                fh.truncate(row["size"])  # nothing beyond the announced size is ever part of the book
            sha = self._hash(path, row["size"], progress)
            if row["sha256"] and sha != row["sha256"]:
                raise UploadError("The file arrived damaged: its checksum is not the one announced. Upload it "
                                  "again.")
            result = self.library.add_file(
                path, filename=row["filename"], mode="adopt", privacy=opts.get("privacy"),
                project=opts.get("project"), title=opts.get("title"), source="upload",
                origin=opts.get("origin") or "user", when=opts.get("when"), device=row["device"],
                known_sha256=sha)
        except (UploadError, LibraryError) as exc:
            return self._fail(row, str(exc), keep=_keep_file(exc))
        except Exception as exc:  # noqa: BLE001 - whatever went wrong, the upload ends with a message, not a hang
            log.exception("upload %s could not be completed", upload_id)
            return self._fail(row, f"Something went wrong while adding the book: {exc}", keep=True)
        doc = result.get("doc") or {}
        self.store.update_upload(upload_id, status=DONE, doc_id=doc.get("id"), error=None,
                                 options={**opts, "duplicate": bool(result.get("duplicate")),
                                          "message": result.get("message")})
        self.library.publish("library.upload", {"id": upload_id, "status": DONE, "doc_id": doc.get("id"),
                                                 "duplicate": bool(result.get("duplicate")),
                                                 "name": row["filename"], "message": result.get("message")})
        self.app.sentinel.audit(row["device"] or "system", "library-upload", doc.get("id") or upload_id,
                                f"{row['filename']}, {human_size(row['size'])}"
                                + (", already in the library" if result.get("duplicate") else ""))
        return self._view(self.store.upload(upload_id))  # type: ignore[arg-type]

    def _hash(self, path: Path, size: int, progress: Callable[[float, str], None] | None) -> str:
        if progress is None:
            return sha256_file(path)
        digest, done = hashlib.sha256(), 0
        last = 0.0
        with open(path, "rb") as fh:
            while True:
                block = fh.read(BLOCK)
                if not block:
                    break
                digest.update(block)
                done += len(block)
                if time.monotonic() - last > 0.5:
                    progress(done / max(1, size), f"Checking the file ({human_size(done)} of {human_size(size)})")
                    last = time.monotonic()
        return digest.hexdigest()

    def _fail(self, row: dict, message: str, *, keep: bool) -> dict:
        """End an upload with a reason. The data is kept when trying again could work (a full disk), and removed when
        it never can (not a book, damaged)."""
        if not keep:
            self.spool_path(row["id"]).unlink(missing_ok=True)
        self.store.update_upload(row["id"], status=FAILED, error=message[:500])
        self.library.publish("library.upload", {"id": row["id"], "status": FAILED, "error": message[:300],
                                                 "name": row["filename"], "can_retry": keep})
        return self._view(self.store.upload(row["id"]))  # type: ignore[arg-type]

    # ================================================================================================ ending
    def cancel(self, upload_id: str, device: str | None, *, admin: bool = False) -> None:
        row = self._owned(upload_id, device, admin=admin)
        if row["status"] == VERIFYING:
            raise UploadError("This upload is being checked and will finish in a moment.", status=409)
        lock = self.lock_for(upload_id)
        if not lock.acquire(blocking=False):
            raise UploadError("A piece of this upload is being written; try again in a moment.", status=409)
        try:
            self._remove(row)
        finally:
            lock.release()
        self.library.publish("library.upload", {"id": upload_id, "status": "cancelled", "name": row["filename"]})

    def cleanup(self) -> int:
        """Remove unfinished uploads that expired, and old finished ones. Returns how many were removed."""
        now, old = iso(), iso(utcnow() - timedelta(days=KEEP_FINISHED_DAYS))
        removed = 0
        for row in self.store.uploads(limit=5000):
            if row["status"] == OPEN and row["expires"] < now:
                lock = self.lock_for(row["id"])
                if not lock.acquire(blocking=False):
                    continue  # a piece is being written right now, so it is not abandoned
                try:
                    self._remove(row)
                    removed += 1
                finally:
                    lock.release()
            elif row["status"] in (DONE, FAILED) and row["updated"] < old:
                self._remove(row)  # a failed upload may still hold its data
                removed += 1
        return removed

    def _remove(self, row: dict) -> None:
        self.spool_path(row["id"]).unlink(missing_ok=True)
        self.store.delete_upload(row["id"])
        with self._guard:
            self._locks.pop(row["id"], None)

    def recover(self) -> list[str]:
        """After a restart: uploads that were being checked are checked again (the file is on disk), and expired
        ones are removed."""
        resumed = []
        for row in self.store.uploads(status=[VERIFYING], limit=1000):
            path = self.spool_path(row["id"])
            if path.exists() and path.stat().st_size >= row["size"]:
                self.app.jobs.submit("library-upload", lambda progress, i=row["id"]: self.verify(i, progress=progress),
                                     params={"upload": row["id"], "name": row["filename"]},
                                     message=f"Checking {row['filename']}")
                resumed.append(row["id"])
            else:
                self._fail(row, "SYNAPSE stopped while this upload was being checked and the data is gone. "
                                "Upload the file again.", keep=False)
        self.cleanup()
        return resumed

    def stats(self) -> dict:
        rows = self.store.uploads(status=[OPEN], limit=1000)
        return {"open": len(rows), "waiting_bytes": self.reserved(),
                "spool_bytes": self.library.space()["spool_bytes"]}


def _keep_file(exc: Exception) -> bool:
    """Is it worth keeping the uploaded data after this failure? Yes when the cause is outside the file (not enough
    room, a limit the user can raise, a file the system would not move just now, such as one an antivirus program
    is scanning); no when the file itself is the problem, or the data is gone or damaged."""
    if isinstance(exc, LibraryError):
        return exc.code != "bad-file"
    return False
