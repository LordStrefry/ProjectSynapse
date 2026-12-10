"""Reading a large PDF a few pages at a time, in a separate process.

The SYNAPSE server never parses a large PDF itself. ``reader.py`` starts this module as a child process
(``python -m synapse_os.library.worker``) at low priority and sends it one JSON command per line:

    {"op": "open", "path": "C:/Books/biology.pdf", "ocr": false}
    {"op": "pages", "start": 0, "end": 20}
    {"op": "quit"}

Each command gets exactly one JSON line back. The child keeps the PDF open between commands and reads it from
disk: pypdf loads objects on demand, so the whole file is never in memory. It only reads the file; it writes
nothing. The parent watches the child's memory and time, kills it when it goes over the limits, and starts a fresh
one every few hundred pages so pypdf's object cache cannot grow without bound.

The same ``PdfSession`` class also runs inside the server process when ``library.in_process`` is set (tests, and
computers where starting a process is not possible); then there is no memory limit.

This module imports nothing from the rest of SYNAPSE, so the child starts quickly and small.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from typing import Any

PROTOCOL = 1
FIRST_PAGES = 12          # pages whose text is returned with ``open`` (title page, copyright page, contents)
MAX_OUTLINE = 5000        # bookmarks kept from the PDF outline
MAX_LABELS_PAGES = 200_000
MAX_PAGE_CHARS = 200_000  # one page's text is cut here (a page this long is almost always extraction noise)
OCR_MIN_CHARS = 40        # pages with less text than this are treated as scanned
METADATA_KEYS = (("/Title", "title"), ("/Author", "author"), ("/Subject", "subject"), ("/Keywords", "keywords"),
                 ("/CreationDate", "created"), ("/Creator", "creator"), ("/Producer", "producer"))
# Test-only fault injection: SYNAPSE_TEST_WORKER_FAULTS="hang:5,bloat:7,crash:9" makes the child hang, use memory
# or exit on those (0-based) pages, so the tests can prove the parent's limits work. Never set outside tests.
FAULTS_ENV = "SYNAPSE_TEST_WORKER_FAULTS"


class ReadError(Exception):
    """The document cannot be read at all (``code`` says why: encrypted, unreadable, missing)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def tidy(text: str) -> str:
    """The same clean-up the ingestion extractor applies to PDF text."""
    text = text.replace("\u00ad", "")                     # soft hyphens
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)          # words hyphenated across lines
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = text.replace("\x00", "")
    return text.strip()


def _faults() -> dict[int, str]:
    raw = os.environ.get(FAULTS_ENV, "")
    out: dict[int, str] = {}
    for part in raw.split(","):
        kind, _, page = part.partition(":")
        if kind.strip() and page.strip().isdigit():
            out[int(page)] = kind.strip()
    return out


def ocr_available() -> bool:
    try:
        import pytesseract
        from PIL import Image  # noqa: F401

        pytesseract.get_tesseract_version()
        return True
    except Exception:  # noqa: BLE001 - optional: missing package or program means "no OCR"
        return False


class PdfSession:
    """One open PDF."""

    def __init__(self, path: str, *, ocr: bool = False):
        from pypdf import PdfReader

        self.path = path
        self._fh = None
        try:
            self._fh = open(path, "rb")  # noqa: SIM115 - kept open for the session, closed in close()
        except FileNotFoundError as exc:
            raise ReadError("missing", "The file is no longer there.") from exc
        except OSError as exc:
            raise ReadError("unreadable", f"The file could not be opened ({exc.strerror or exc}).") from exc
        try:
            head = self._fh.read(1024)
            self._fh.seek(0)
            if b"%PDF" not in head:
                raise ReadError("unreadable", "The file does not look like a PDF.")
            self.reader = PdfReader(self._fh, strict=False)
            if self.reader.is_encrypted:
                try:
                    opened = self.reader.decrypt("")
                except Exception as exc:  # noqa: BLE001
                    raise ReadError("encrypted", "The PDF is password-protected; SYNAPSE does not bypass "
                                                 "protection.") from exc
                if not opened:
                    raise ReadError("encrypted", "The PDF is password-protected; SYNAPSE does not bypass protection.")
            self.count = len(self.reader.pages)
        except ReadError:
            self.close()
            raise
        except Exception as exc:  # noqa: BLE001 - any parser failure means the file cannot be read
            self.close()
            raise ReadError("unreadable", f"The PDF could not be read ({type(exc).__name__}: {exc})"[:400]) from exc
        self.ocr = bool(ocr) and ocr_available()
        self.faults = _faults()

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None

    # ------------------------------------------------------------------ the whole document
    def info(self, *, first_pages: bool = True) -> dict[str, Any]:
        """The document's details. ``first_pages`` also reads the text of the first pages; a caller that must
        survive a bad page asks for them separately, page by page (``reader.py`` does)."""
        meta: dict[str, Any] = {}
        try:
            raw = self.reader.metadata or {}
            for key, name in METADATA_KEYS:
                value = raw.get(key)
                if value:
                    meta[name] = re.sub(r"\s+", " ", str(value)).strip()[:500]
        except Exception:  # noqa: BLE001 - damaged metadata must not stop the import
            pass
        labels = None
        try:
            root = self.reader.trailer["/Root"]
            if "/PageLabels" in root and self.count <= MAX_LABELS_PAGES:
                labels = [str(label)[:24] for label in self.reader.page_labels]
        except Exception:  # noqa: BLE001
            labels = None
        outline: list[dict] = []
        try:
            self._outline(self.reader.outline, 0, outline)
        except Exception:  # noqa: BLE001
            outline = outline[:MAX_OUTLINE]
        first = [self.page_text(i)["text"] for i in range(min(self.count, FIRST_PAGES))] if first_pages else []
        return {"pages": self.count, "metadata": meta, "labels": labels, "outline": outline,
                "first_pages": first, "ocr": self.ocr, "protocol": PROTOCOL}

    def _outline(self, items, level: int, out: list[dict]) -> None:
        for item in items:
            if len(out) >= MAX_OUTLINE:
                return
            if isinstance(item, list):
                self._outline(item, level + 1, out)
                continue
            title = re.sub(r"\s+", " ", str(getattr(item, "title", "") or "")).strip()
            try:
                page = self.reader.get_destination_page_number(item)
            except Exception:  # noqa: BLE001 - a bookmark to nowhere is skipped
                page = None
            if title and isinstance(page, int) and 0 <= page < self.count:
                out.append({"title": title[:300], "level": min(level, 9), "page": page})

    # ------------------------------------------------------------------ pages
    def page_text(self, i: int) -> dict[str, Any]:
        fault = self.faults.get(i)
        if fault == "hang":
            time.sleep(3600)
        elif fault == "bloat":
            hog = [bytearray(64 * 1024 * 1024) for _ in range(64)]  # noqa: F841 - deliberately grows memory
            time.sleep(30)
        elif fault == "crash":
            os._exit(3)
        try:
            text = self.reader.pages[i].extract_text() or ""
        except Exception as exc:  # noqa: BLE001 - one bad page must not lose the book
            return {"page": i, "text": "", "status": "failed", "error": f"{type(exc).__name__}: {exc}"[:300]}
        text = tidy(text)[:MAX_PAGE_CHARS]
        if len(text) < OCR_MIN_CHARS and self.ocr:
            recognised = self._ocr(i)
            if recognised:
                return {"page": i, "text": tidy(recognised)[:MAX_PAGE_CHARS], "status": "ocr", "error": None}
        return {"page": i, "text": text, "status": "ok" if text else "empty", "error": None}

    def _ocr(self, i: int) -> str:
        import pytesseract

        try:
            texts = [pytesseract.image_to_string(img.image) for img in self.reader.pages[i].images]
        except Exception:  # noqa: BLE001 - OCR is best effort
            return ""
        return "\n".join(t.strip() for t in texts if t and t.strip())

    def pages(self, start: int, end: int) -> list[dict[str, Any]]:
        start, end = max(0, int(start)), min(self.count, int(end))
        return [self.page_text(i) for i in range(start, end)]


def _rss_mb() -> float | None:
    try:
        import psutil

        return round(psutil.Process().memory_info().rss / (1024 * 1024), 1)
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    # stdout carries the protocol. Anything a library prints must not corrupt it, and pypdf warns about every
    # slightly damaged object, which would only slow the child down.
    out = sys.stdout
    sys.stdout = sys.stderr
    logging.disable(logging.WARNING)
    session: PdfSession | None = None

    def reply(payload: dict) -> None:
        out.write(json.dumps(payload, ensure_ascii=True) + "\n")
        out.flush()

    while True:
        line = sys.stdin.readline()
        if not line:
            break
        try:
            cmd = json.loads(line)
            op = cmd.get("op")
        except (ValueError, AttributeError):
            reply({"ok": False, "code": "protocol", "error": "Unreadable command."})
            continue
        try:
            if op == "open":
                if session is not None:
                    session.close()
                session = PdfSession(str(cmd["path"]), ocr=bool(cmd.get("ocr")))
                if cmd.get("info", True):
                    reply({"ok": True, **session.info(first_pages=bool(cmd.get("first", True))),
                           "rss_mb": _rss_mb()})
                else:  # a fresh process taking over part-way: the document's details are known already
                    reply({"ok": True, "pages": session.count, "ocr": session.ocr, "rss_mb": _rss_mb()})
            elif op == "pages":
                if session is None:
                    reply({"ok": False, "code": "protocol", "error": "No document is open."})
                    continue
                reply({"ok": True, "pages": session.pages(cmd["start"], cmd["end"]), "rss_mb": _rss_mb()})
            elif op == "ping":
                reply({"ok": True, "protocol": PROTOCOL, "rss_mb": _rss_mb()})
            elif op == "quit":
                break
            else:
                reply({"ok": False, "code": "protocol", "error": f"Unknown command {op!r}."})
        except ReadError as exc:
            reply({"ok": False, "code": exc.code, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - report, keep serving
            reply({"ok": False, "code": "error", "error": f"{type(exc).__name__}: {exc}"[:500]})
    if session is not None:
        session.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
