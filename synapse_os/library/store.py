"""The library database: large documents, their contents lists and their pages, searchable one by one.

It is a separate SQLite file (``home/library/library.db``), so reading a 1,500-page book into it never competes
with the main database for locks, and it never ends up in a vault backup. Everything in it is derived from the
original files and can be rebuilt (``synapse library reindex``); upload sessions are temporary bookkeeping.

Page text lives in one FTS5 table. Its rowid says where a passage is: ``doc seq * 10^9 + page * 10^3 + part`` (a
page is cut into parts only when it is very long, as an EPUB chapter is). That makes "all passages of pages 40 to
60 of this book" a rowid range, which is how a range is rewritten after an interruption and how a page is read back.
"""

from __future__ import annotations

import logging
import re
from importlib import resources
from pathlib import Path
from typing import Any

from ..db.database import _MIGRATION_RE, Database
from ..util import dumps, iso, loads, new_id

log = logging.getLogger(__name__)

SEQ = 10 ** 9
PAGE = 10 ** 3
MAX_PARTS = PAGE - 1
MAX_PAGES = SEQ // PAGE - 1
PASSAGE_CHARS = 3500
JSON_COLUMNS = ("authors", "labels", "details", "sensitive", "options", "errors")


class LibraryDB(Database):
    """The same SQLite wrapper as the main database, with the library's own migrations."""

    @staticmethod
    def _migrations() -> list[tuple[int, str, str]]:
        found = []
        for entry in (resources.files("synapse_os.library") / "migrations").iterdir():
            match = _MIGRATION_RE.match(entry.name)
            if match:
                found.append((int(match.group(1)), entry.name, entry.read_text(encoding="utf-8")))
        return sorted(found)


def rowid(seq: int, page: int, part: int = 0) -> int:
    return seq * SEQ + page * PAGE + part


def split_rowid(rid: int) -> tuple[int, int, int]:
    return rid // SEQ, (rid % SEQ) // PAGE, rid % PAGE


def split_passages(text: str, limit: int = PASSAGE_CHARS) -> list[str]:
    """A page's text as one passage, or, when it is long (an EPUB chapter), as passages cut at paragraph and
    sentence boundaries."""
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    out: list[str] = []
    current = ""
    for para in re.split(r"\n{2,}", text):
        para = para.strip()
        while len(para) > limit:
            cut = para.rfind(". ", 0, limit)
            cut = cut + 1 if cut > limit // 2 else para.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            if current:
                out.append(current)
                current = ""
            out.append(para[:cut].strip())
            para = para[cut:].strip()
        if not para:
            continue
        if current and len(current) + len(para) + 2 > limit:
            out.append(current)
            current = para
        else:
            current = f"{current}\n\n{para}" if current else para
    if current:
        out.append(current)
    if len(out) > MAX_PARTS:  # absurdly long: the tail becomes one big passage rather than being dropped
        out = out[:MAX_PARTS - 1] + ["\n\n".join(out[MAX_PARTS - 1:])]
    return out


class LibraryStore:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = LibraryDB(self.path)
        self.db.migrate()

    # ================================================================================================ documents
    @staticmethod
    def _view(row, *, full: bool = True) -> dict:
        out = dict(row)
        for key in JSON_COLUMNS:
            if key in out:
                out[key] = loads(out[key]) if (full or key != "labels") else None
        return out

    def create_doc(self, *, kind: str, original_name: str, stored: str, size: int, privacy: str, source: str,
                   sha256: str | None = None, project: str | None = None, title: str | None = None,
                   status: str = "queued") -> dict:
        doc_id, now = new_id("lib", 10), iso()
        self.db.execute(
            "INSERT INTO docs(id, kind, original_name, stored, size, privacy, source, sha256, project, title, status, "
            "created, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (doc_id, kind, original_name, stored, size, privacy, source, sha256, project, title, status, now, now))
        return self.doc(doc_id)  # type: ignore[return-value]

    def doc(self, doc_id: str, *, full: bool = True) -> dict | None:
        row = self.db.one("SELECT * FROM docs WHERE id = ?", (doc_id,))
        return self._view(row, full=full) if row else None

    def doc_by_seq(self, seq: int) -> dict | None:
        row = self.db.one("SELECT * FROM docs WHERE seq = ?", (seq,))
        return self._view(row) if row else None

    def doc_by_sha(self, sha: str) -> dict | None:
        row = self.db.one("SELECT * FROM docs WHERE sha256 = ?", (sha,))
        return self._view(row) if row else None

    def doc_by_note(self, note_id: str) -> dict | None:
        row = self.db.one("SELECT * FROM docs WHERE note_id = ?", (note_id,))
        return self._view(row) if row else None

    def docs(self, *, status: list[str] | None = None, limit: int = 200, offset: int = 0) -> list[dict]:
        sql, params = "SELECT * FROM docs", []
        if status:
            sql += f" WHERE status IN ({','.join('?' * len(status))})"
            params += status
        rows = self.db.query(sql + " ORDER BY created DESC, seq DESC LIMIT ? OFFSET ?", (*params, limit, offset))
        return [self._view(r, full=False) for r in rows]

    def update_doc(self, doc_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields["updated"] = iso()
        cols = ", ".join(f"{k} = ?" for k in fields)
        values = [dumps(v) if k in JSON_COLUMNS and v is not None else v for k, v in fields.items()]
        self.db.execute(f"UPDATE docs SET {cols} WHERE id = ?", (*values, doc_id))

    def delete_doc(self, doc: dict) -> int:
        """Remove a document and every page of it. Returns the number of passages removed."""
        seq = doc["seq"]
        with self.db.transaction() as conn:
            removed = conn.execute("SELECT COUNT(*) FROM passages WHERE rowid BETWEEN ? AND ?",
                                   (rowid(seq, 0), rowid(seq, 0) + SEQ - 1)).fetchone()[0]
            conn.execute("DELETE FROM passages WHERE rowid BETWEEN ? AND ?", (rowid(seq, 0), rowid(seq, 0) + SEQ - 1))
            conn.execute("DELETE FROM docs WHERE seq = ?", (seq,))  # sections and issues follow (ON DELETE CASCADE)
        return removed

    def clear_pages(self, doc: dict) -> None:
        """Forget what was read (a re-read starts from page 1); the document's details and sections stay."""
        seq = doc["seq"]
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM passages WHERE rowid BETWEEN ? AND ?", (rowid(seq, 0), rowid(seq, 0) + SEQ - 1))
            conn.execute("DELETE FROM page_issues WHERE doc_seq = ?", (seq,))
            conn.execute("UPDATE docs SET next_page = 0, chars = 0, passages = 0, pages_empty = 0, pages_failed = 0, "
                         "pages_ocr = 0, updated = ? WHERE seq = ?", (iso(), seq))

    # ================================================================================================ contents
    def set_sections(self, seq: int, sections: list[dict]) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM sections WHERE doc_seq = ?", (seq,))
            conn.executemany(
                "INSERT INTO sections(doc_seq, ord, title, level, start_page, end_page) VALUES(?,?,?,?,?,?)",
                [(seq, s["ord"], s["title"][:300], s["level"], s["start"], s["end"]) for s in sections])

    def sections(self, seq: int) -> list[dict]:
        return [dict(r) for r in self.db.query("SELECT ord, title, level, start_page, end_page FROM sections "
                                               "WHERE doc_seq = ? ORDER BY ord", (seq,))]

    def section_of(self, seq: int, page: int) -> dict | None:
        """The most specific section that contains ``page``."""
        row = self.db.one("SELECT ord, title, level, start_page, end_page FROM sections WHERE doc_seq = ? AND "
                          "start_page <= ? AND end_page > ? ORDER BY level DESC, start_page DESC LIMIT 1",
                          (seq, page, page))
        return dict(row) if row else None

    def issues(self, seq: int, *, limit: int = 200) -> list[dict]:
        return [dict(r) for r in self.db.query("SELECT page, status, detail FROM page_issues WHERE doc_seq = ? "
                                               "ORDER BY page LIMIT ?", (seq, limit))]

    # ================================================================================================ pages
    def write_pages(self, seq: int, pages: list[dict], *, next_page: int | None = None) -> dict:
        """Store pages (replacing any earlier copy of them) and move the checkpoint, in one transaction.

        ``pages`` are the reader's dicts: ``page`` (0-based), ``text``, ``status`` (ok, empty, ocr, failed) and
        ``error``. Returns what changed: ``chars`` and ``passages`` (net), and the document's totals of empty,
        unreadable and OCR pages."""
        chars = passages = 0
        with self.db.transaction() as conn:
            for p in pages:
                idx = int(p["page"])
                if not 0 <= idx <= MAX_PAGES:
                    continue
                lo = rowid(seq, idx)
                before = conn.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(text)), 0) FROM passages WHERE rowid "
                                      "BETWEEN ? AND ?", (lo, lo + MAX_PARTS)).fetchone()
                conn.execute("DELETE FROM passages WHERE rowid BETWEEN ? AND ?", (lo, lo + MAX_PARTS))
                conn.execute("DELETE FROM page_issues WHERE doc_seq = ? AND page = ?", (seq, idx))
                status = p.get("status") or "ok"
                text = p.get("text") or ""
                parts = split_passages(text) if status != "failed" else []
                if status == "failed":
                    conn.execute("INSERT INTO page_issues(doc_seq, page, status, detail) VALUES(?,?,?,?)",
                                 (seq, idx, "failed", (p.get("error") or "could not be read")[:300]))
                elif not parts:
                    conn.execute("INSERT INTO page_issues(doc_seq, page, status, detail) VALUES(?,?,?,?)",
                                 (seq, idx, "empty", "no text found on this page"))
                elif status == "ocr":
                    conn.execute("INSERT INTO page_issues(doc_seq, page, status, detail) VALUES(?,?,?,?)",
                                 (seq, idx, "ocr", "read with OCR; may contain mistakes"))
                for part, chunk in enumerate(parts):
                    conn.execute("INSERT INTO passages(rowid, text) VALUES(?, ?)", (lo + part, chunk))
                chars += sum(len(c) for c in parts) - before[1]
                passages += len(parts) - before[0]
            totals = {r["status"]: r["n"] for r in conn.execute(
                "SELECT status, COUNT(*) AS n FROM page_issues WHERE doc_seq = ? GROUP BY status", (seq,))}
            conn.execute("UPDATE docs SET chars = chars + ?, passages = passages + ?, pages_empty = ?, "
                         "pages_failed = ?, pages_ocr = ?, updated = ?" + (", next_page = ?" if next_page is not None
                                                                           else "") + " WHERE seq = ?",
                         (chars, passages, totals.get("empty", 0), totals.get("failed", 0), totals.get("ocr", 0), iso(),
                          *([next_page] if next_page is not None else []), seq))
        return {"chars": chars, "passages": passages, "empty": totals.get("empty", 0),
                "failed": totals.get("failed", 0), "ocr": totals.get("ocr", 0)}

    def page_text(self, seq: int, page: int) -> str:
        """The text of one page (all its parts)."""
        lo = rowid(seq, page)
        rows = self.db.query("SELECT text FROM passages WHERE rowid BETWEEN ? AND ? ORDER BY rowid",
                             (lo, lo + MAX_PARTS))
        return "\n\n".join(r["text"] for r in rows)

    def pages_text(self, seq: int, start: int, end: int) -> dict[int, str]:
        out: dict[int, list[str]] = {}
        for r in self.db.query("SELECT rowid AS rid, text FROM passages WHERE rowid BETWEEN ? AND ? ORDER BY rowid",
                               (rowid(seq, start), rowid(seq, end - 1) + MAX_PARTS)):
            out.setdefault(split_rowid(r["rid"])[1], []).append(r["text"])
        return {page: "\n\n".join(parts) for page, parts in out.items()}

    # ================================================================================================ search
    def search(self, expr: str, *, limit: int = 40, allowed: set[int] | None = None) -> list[dict]:
        """Best-matching passages for an FTS5 expression, best first. ``allowed`` limits it to those document seqs
        (privacy and status are decided by the caller, who knows the documents)."""
        fetch = limit * (8 if allowed is not None else 1)
        try:
            rows = self.db.query(
                "SELECT rowid AS rid, snippet(passages, 0, char(2), char(3), ' … ', 24) AS snip, bm25(passages) AS bm "
                "FROM passages WHERE passages MATCH ? ORDER BY bm LIMIT ?", (expr, fetch))
        except Exception as exc:  # noqa: BLE001 - a malformed expression finds nothing rather than failing a search
            log.debug("library search failed (%s): %s", expr, exc)
            return []
        out = []
        for r in rows:
            seq, page, part = split_rowid(r["rid"])
            if allowed is not None and seq not in allowed:
                continue
            out.append({"seq": seq, "page": page, "part": part, "snippet": r["snip"], "bm25": r["bm"]})
            if len(out) >= limit:
                break
        return out

    # ================================================================================================ numbers
    def stats(self) -> dict:
        row = self.db.one("SELECT COUNT(*) AS docs, COALESCE(SUM(pages), 0) AS pages, COALESCE(SUM(passages), 0) AS "
                          "passages, COALESCE(SUM(chars), 0) AS chars, COALESCE(SUM(size), 0) AS bytes FROM docs "
                          "WHERE status != 'removed'")
        by_status = {r["status"]: r["n"] for r in
                     self.db.query("SELECT status, COUNT(*) AS n FROM docs GROUP BY status")}
        size = 0
        for suffix in ("", "-wal", "-shm"):
            try:
                size += Path(str(self.path) + suffix).stat().st_size
            except OSError:
                pass
        return {**dict(row), "by_status": by_status, "index_bytes": size}

    # ================================================================================================ uploads
    def create_upload(self, *, device: str | None, filename: str, size: int, chunk_size: int,
                      fingerprint: str | None, sha256: str | None, options: dict, expires: str) -> dict:
        upload_id, now = new_id("upl", 12), iso()
        self.db.execute(
            "INSERT INTO uploads(id, device, filename, size, chunk_size, fingerprint, sha256, status, options, "
            "created, updated, expires) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (upload_id, device, filename, size, chunk_size, fingerprint, sha256, "open", dumps(options), now, now,
             expires))
        return self.upload(upload_id)  # type: ignore[return-value]

    def upload(self, upload_id: str) -> dict | None:
        row = self.db.one("SELECT * FROM uploads WHERE id = ?", (upload_id,))
        return self._view(row) if row else None

    def uploads(self, *, device: str | None = None, status: list[str] | None = None, limit: int = 100) -> list[dict]:
        sql, params = "SELECT * FROM uploads WHERE 1=1", []
        if device is not None:
            sql += " AND device = ?"
            params.append(device)
        if status:
            sql += f" AND status IN ({','.join('?' * len(status))})"
            params += status
        return [self._view(r) for r in self.db.query(sql + " ORDER BY created DESC LIMIT ?", (*params, limit))]

    def update_upload(self, upload_id: str, **fields: Any) -> None:
        fields["updated"] = iso()
        cols = ", ".join(f"{k} = ?" for k in fields)
        values = [dumps(v) if k in JSON_COLUMNS and v is not None else v for k, v in fields.items()]
        self.db.execute(f"UPDATE uploads SET {cols} WHERE id = ?", (*values, upload_id))

    def delete_upload(self, upload_id: str) -> None:
        self.db.execute("DELETE FROM uploads WHERE id = ?", (upload_id,))

    def doc_by_name_size(self, name: str, size: int) -> dict | None:
        """A book already here with this file name and size (a hint that an upload is a second copy)."""
        row = self.db.one("SELECT * FROM docs WHERE original_name = ? AND size = ? AND status != 'removed' "
                          "ORDER BY created DESC LIMIT 1", (name, size))
        return self._view(row, full=False) if row else None

    # ================================================================================================ folders
    def create_folder_import(self, *, path: str, recursive: bool, mode: str, privacy: str | None,
                             project: str | None, origin: str, again: bool) -> dict:
        import_id, now = new_id("fld", 10), iso()
        self.db.execute(
            "INSERT INTO folder_imports(id, path, recursive, mode, privacy, project, origin, again, status, errors, "
            "created, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (import_id, path, int(recursive), mode, privacy, project, origin, int(again), "queued", dumps([]),
             now, now))
        return self.folder_import(import_id)  # type: ignore[return-value]

    def folder_import(self, import_id: str) -> dict | None:
        row = self.db.one("SELECT * FROM folder_imports WHERE id = ?", (import_id,))
        return self._view(row) if row else None

    def folder_imports(self, *, limit: int = 20) -> list[dict]:
        return [self._view(r) for r in self.db.query("SELECT * FROM folder_imports ORDER BY created DESC, id DESC "
                                                     "LIMIT ?", (limit,))]

    def update_folder_import(self, import_id: str, **fields: Any) -> None:
        fields["updated"] = iso()
        cols = ", ".join(f"{k} = ?" for k in fields)
        values = [dumps(v) if k in JSON_COLUMNS and v is not None else v for k, v in fields.items()]
        self.db.execute(f"UPDATE folder_imports SET {cols} WHERE id = ?", (*values, import_id))

    def seen(self, path: str) -> dict | None:
        row = self.db.one("SELECT * FROM seen_files WHERE path = ?", (path,))
        return dict(row) if row else None

    def mark_seen(self, path: str, *, size: int, mtime_ns: int, outcome: str, job: str | None = None,
                  sha256: str | None = None, doc_id: str | None = None, detail: str | None = None) -> None:
        self.db.execute(
            "INSERT INTO seen_files(path, size, mtime_ns, sha256, doc_id, job, outcome, detail, seen) "
            "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET size = excluded.size, "
            "mtime_ns = excluded.mtime_ns, sha256 = excluded.sha256, doc_id = excluded.doc_id, "
            "job = excluded.job, outcome = excluded.outcome, detail = excluded.detail, seen = excluded.seen",
            (path, size, mtime_ns, sha256, doc_id, job, outcome, (detail or "")[:300] or None, iso()))

    def close(self) -> None:
        self.db.close()
