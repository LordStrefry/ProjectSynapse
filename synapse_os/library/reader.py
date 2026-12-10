"""Reading a large document a few pages at a time, without holding it in memory.

``open_source`` gives a reader for a PDF or an EPUB with one interface:

* ``open()`` returns the document's details (page count, metadata, printed page labels, outline, first pages);
* ``read(start, end)`` returns the text of those pages (0-based, end exclusive), one dict per page;
* ``close()``.

PDFs are read by a child process (``worker.py``) that SYNAPSE starts at low priority. The server only exchanges
small JSON messages with it, so a damaged or enormous PDF can crash, hang or eat memory without taking SYNAPSE
down. The parent enforces three limits and recovers from each:

* **memory:** the child's resident memory is checked while it works; above ``memory_mb`` it is killed;
* **time:** a step that takes longer than its timeout is killed;
* **crash:** a child that exits is replaced.

After any of these the range is read again one page at a time in a fresh process, so a single bad page is
recorded as unreadable (with the reason) and the rest of the book is kept. The child is also replaced every
``restart_pages`` pages, so memory that a PDF library caches cannot build up over a 3,000-page book.

EPUBs are ZIP files read in place, one chapter at a time; each chapter is capped, so they are read in this process.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

from .worker import FIRST_PAGES, PdfSession, ReadError

log = logging.getLogger(__name__)

WORKER_FILE = Path(__file__).with_name("worker.py")
PAGE_TIMEOUT_S = 60.0     # longest wait for one page when a range is being re-read page by page
POLL_S = 0.2              # how often a waiting parent checks the child's memory and the clock


class ReaderError(Exception):
    """The document cannot be read (``code``: encrypted, unreadable, missing, unsupported, drm, protocol)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class StepFailure(Exception):
    """A step did not complete (``code``: timeout, memory, crash). The caller re-reads page by page."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _step_timeout(pages: int, cap: float, ocr: bool) -> float:
    """Allowed time for ``pages`` pages: a base for starting up, then per page (scanned pages take much longer)."""
    return min(cap, 30.0 + pages * (60.0 if ocr else 10.0))


# =================================================================================================== the child
class ChildProcess:
    """One reading process, and a thread that collects its replies so waiting never blocks on a hung child."""

    def __init__(self, python: str | None = None):
        flags = 0
        if os.name == "nt":  # pragma: no cover - Windows only
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        # -I: isolated mode. The child runs only this file and the libraries SYNAPSE installed, whatever folder the
        # document came from (a planted module next to a downloaded PDF must never be imported).
        self.proc = subprocess.Popen(
            [python or sys.executable, "-I", str(WORKER_FILE)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1, creationflags=flags,
            cwd=str(WORKER_FILE.parent))
        self._ps = None
        try:
            import psutil

            self._ps = psutil.Process(self.proc.pid)
            if os.name != "nt":
                self._ps.nice(10)  # lower priority; Windows got BELOW_NORMAL above
        except Exception:  # noqa: BLE001 - priority and memory readings are best effort
            pass
        self.lines: queue.Queue[str | None] = queue.Queue()
        self.peak_mb = 0.0
        self._thread = threading.Thread(target=self._pump, name="synapse-library-reader", daemon=True)
        self._thread.start()

    def _pump(self) -> None:
        try:
            for line in self.proc.stdout:  # type: ignore[union-attr]
                self.lines.put(line)
        except (OSError, ValueError):
            pass
        self.lines.put(None)

    def rss_mb(self) -> float | None:
        if self._ps is None:
            return None
        try:
            return self._ps.memory_info().rss / (1024 * 1024)
        except Exception:  # noqa: BLE001 - the process just ended
            return None

    def request(self, payload: dict, *, timeout: float, memory_mb: float) -> dict:
        try:
            assert self.proc.stdin is not None
            self.proc.stdin.write(json.dumps(payload, ensure_ascii=True) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError) as exc:
            self.kill()
            raise StepFailure("crash", "the reading process had stopped") from exc
        deadline = time.monotonic() + timeout
        while True:
            try:
                line = self.lines.get(timeout=POLL_S)
            except queue.Empty:
                rss = self.rss_mb()
                if rss is not None:
                    self.peak_mb = max(self.peak_mb, rss)
                    if rss > memory_mb:
                        self.kill()
                        raise StepFailure("memory", f"it used {rss:.0f} MB, over the {memory_mb:.0f} MB limit")
                if time.monotonic() > deadline:
                    self.kill()
                    raise StepFailure("timeout", f"it took longer than {timeout:.0f} seconds")
                continue
            if line is None:
                code = self.proc.poll()
                raise StepFailure("crash", f"the reading process stopped (exit code {code})")
            try:
                reply = json.loads(line)
            except ValueError as exc:
                self.kill()
                raise StepFailure("crash", "the reading process sent an unreadable reply") from exc
            if isinstance(reply.get("rss_mb"), (int, float)):
                self.peak_mb = max(self.peak_mb, float(reply["rss_mb"]))
            return reply

    def kill(self) -> None:
        try:
            self.proc.kill()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            pass
        for stream in (self.proc.stdin, self.proc.stdout):
            try:
                if stream:
                    stream.close()
            except (OSError, ValueError):
                pass

    def close(self) -> None:
        if self.proc.poll() is None:
            try:
                assert self.proc.stdin is not None
                self.proc.stdin.write('{"op": "quit"}\n')
                self.proc.stdin.flush()
                self.proc.wait(timeout=3)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                pass
        self.kill()


# =================================================================================================== PDF
class PdfPageReader:
    def __init__(self, path: str | Path, *, ocr: bool = False, memory_mb: int = 1024, step_timeout: float = 180.0,
                 restart_pages: int = 400, in_process: bool = False, python: str | None = None):
        self.path = str(path)
        self.ocr = ocr
        self.memory_mb = float(memory_mb)
        self.step_timeout = float(step_timeout)
        self.restart_pages = int(restart_pages)
        self.in_process = in_process
        self.python = python
        self.pages = 0
        self.restarts = 0      # times a child was replaced because it failed
        self.kills = {"timeout": 0, "memory": 0, "crash": 0}
        self.peak_mb = 0.0
        self._session: PdfSession | None = None
        self._child: ChildProcess | None = None
        self._since_start = 0
        self._ocr_on = False

    # ------------------------------------------------------------------ opening
    def open(self, *, details: bool = True) -> dict[str, Any]:
        """Open the document. ``details`` also returns its metadata, printed page labels, bookmarks and first pages
        (needed once, when the book is first registered; resuming a read needs only the page count)."""
        if self.in_process:
            try:
                self._session = PdfSession(self.path, ocr=self.ocr)
            except ReadError as exc:
                raise ReaderError(exc.code, str(exc)) from exc
            info = self._session.info()
            self.pages, self._ocr_on = info["pages"], bool(info.get("ocr"))
            return info
        info = self._start(first=details)
        if details:
            # The first pages (title, copyright, contents) are read like any others, so a page that crashes or hangs
            # the reader costs only that page, never the whole book.
            info["first_pages"] = [p["text"] for p in self.read(0, min(FIRST_PAGES, self.pages))]
        return info

    def _start(self, *, first: bool) -> dict[str, Any]:
        """Start a child and open the document in it. ``first`` asks for the document's details as well."""
        self._stop_child()
        self._child = ChildProcess(self.python)
        try:
            reply = self._child.request({"op": "open", "path": self.path, "ocr": self.ocr, "info": first,
                                         "first": False},
                                        timeout=max(self.step_timeout, 60.0), memory_mb=self.memory_mb)
        except StepFailure as exc:
            self._stop_child()
            raise ReaderError("unreadable", f"The document could not be opened ({exc}).") from exc
        if not reply.get("ok"):
            self._stop_child()
            raise ReaderError(str(reply.get("code") or "unreadable"), str(reply.get("error") or "Could not be opened."))
        self.pages = int(reply["pages"])
        self._ocr_on = bool(reply.get("ocr"))
        self._since_start = 0
        return reply

    def _stop_child(self) -> None:
        if self._child is not None:
            self.peak_mb = max(self.peak_mb, self._child.peak_mb)
            self._child.close()
            self._child = None

    # ------------------------------------------------------------------ reading
    def read(self, start: int, end: int) -> list[dict[str, Any]]:
        """Text of pages ``start`` to ``end`` (exclusive), one dict per page, in order. Never raises for a bad page."""
        end = min(end, self.pages)
        if start >= end:
            return []
        if self.in_process:
            assert self._session is not None
            return self._session.pages(start, end)
        out: list[dict[str, Any]] = []
        self._read_range(start, end, out, single=False)
        return out

    def _read_range(self, start: int, end: int, out: list[dict], *, single: bool) -> None:
        if self._child is None or self._since_start >= self.restart_pages:
            self._start(first=False)
        assert self._child is not None
        count = end - start
        timeout = PAGE_TIMEOUT_S if single else _step_timeout(count, self.step_timeout, self._ocr_on)
        try:
            reply = self._child.request({"op": "pages", "start": start, "end": end}, timeout=timeout,
                                        memory_mb=self.memory_mb)
        except StepFailure as exc:
            self.kills[exc.code] = self.kills.get(exc.code, 0) + 1
            self.restarts += 1
            log.warning("library reader: pages %d-%d: %s", start + 1, end, exc)
            self._stop_child()
            if count == 1:
                out.append({"page": start, "text": "", "status": "failed", "error": f"{exc.code}: {exc}"[:300]})
                return
            # Re-read one page at a time in a fresh process: only the bad page is lost.
            for page in range(start, end):
                self._read_range(page, page + 1, out, single=True)
            return
        if not reply.get("ok"):
            raise ReaderError(str(reply.get("code") or "protocol"), str(reply.get("error") or "The reader failed."))
        out.extend(reply["pages"])
        self._since_start += count
        self.peak_mb = max(self.peak_mb, self._child.peak_mb)

    def close(self) -> None:
        if self._session is not None:
            self._session.close()
            self._session = None
        self._stop_child()


# =================================================================================================== EPUB
_NS_XHTML = "{http://www.w3.org/1999/xhtml}"


class EpubReader:
    """An EPUB book read in place: each spine item (chapter file) is one unit, read when asked for."""

    def __init__(self, path: str | Path, **_ignored: Any):
        self.path = str(path)
        self.pages = 0
        self.restarts = 0
        self.kills: dict[str, int] = {"timeout": 0, "memory": 0, "crash": 0}
        self.peak_mb = 0.0
        self._zf: zipfile.ZipFile | None = None
        self._items: list[str] = []
        self._titles: dict[int, str] = {}

    def open(self, *, details: bool = True) -> dict[str, Any]:
        from ..ingest import extractors as ex

        try:
            self._zf = zipfile.ZipFile(self.path)
        except (zipfile.BadZipFile, OSError) as exc:
            raise ReaderError("unreadable", f"The EPUB could not be opened ({exc}).") from exc
        zf = self._zf
        names = set(zf.namelist())
        try:
            if ex._epub_drm(zf, names):
                raise ReaderError("drm", "This EPUB is protected by DRM. SYNAPSE does not remove DRM; use a DRM-free "
                                         "copy (many open textbooks offer one).")
            if "META-INF/container.xml" not in names:
                raise ReaderError("unreadable", "The file is not an EPUB book (it has no META-INF/container.xml).")
            rootfile = ex._xml(ex.read_member(zf, "META-INF/container.xml", ex.EPUB_MAX_CHAPTER)).find(
                ".//c:rootfile", ex._OPF_NS)
            opf_path = rootfile.get("full-path") if rootfile is not None else None
            if not opf_path or opf_path not in names:
                raise ReaderError("unreadable", "The EPUB does not say where its contents are.")
            opf = ex._xml(ex.read_member(zf, opf_path, ex.EPUB_MAX_CHAPTER))
        except ex.UnsupportedFile as exc:
            raise ReaderError("unreadable", str(exc)) from exc
        base = opf_path.rsplit("/", 1)[0] + "/" if "/" in opf_path else ""
        scratch = ex.Extracted(kind="epub", page_label="chapter")
        meta = ex._epub_metadata(opf, scratch)
        manifest = {i.get("id"): (i.get("href") or "", i.get("media-type") or "", i.get("properties") or "")
                    for i in opf.iterfind("opf:manifest/opf:item", ex._OPF_NS)}
        hrefs: dict[str, int] = {}
        for ref in opf.iterfind("opf:spine/opf:itemref", ex._OPF_NS):
            href, media, _props = manifest.get(ref.get("idref"), ("", "", ""))
            if media not in ("application/xhtml+xml", "text/html") or not href:
                continue
            path = ex._resolve_href(base, href)
            if path in names:
                hrefs[path] = len(self._items)
                self._items.append(path)
        if not self._items:
            raise ReaderError("unreadable", "No readable text was found in the EPUB.")
        self.pages = len(self._items)
        outline = self._table_of_contents(zf, names, manifest, base, opf, hrefs, ex)
        first = [self.read(i, i + 1)[0]["text"] for i in range(min(self.pages, 6))]
        keep = ("title", "publisher", "language", "rights", "published")
        return {"pages": self.pages, "metadata": {k: v for k, v in meta.items() if k in keep},
                "authors": meta.get("authors") or [], "isbn": meta.get("isbn"), "doi": meta.get("doi"),
                "labels": None, "outline": outline, "first_pages": first, "ocr": False}

    def _table_of_contents(self, zf, names, manifest, base, opf, hrefs, ex) -> list[dict]:
        """Chapter titles from the book's navigation file (EPUB 3 nav, or the EPUB 2 NCX), mapped to unit numbers."""
        entries: list[tuple[str, str, int]] = []
        try:
            nav = next((ex._resolve_href(base, h) for h, _m, props in manifest.values()
                        if "nav" in props.split()), None)
            if nav and nav in names:
                root = ex._xml(ex.read_member(zf, nav, ex.EPUB_MAX_CHAPTER))
                toc = next((n for n in root.iter(f"{_NS_XHTML}nav") if "toc" in
                            (n.get("{http://www.idpf.org/2007/ops}type") or n.get("type") or "")), None)
                if toc is not None:
                    self._walk_nav(toc, 0, entries)
            else:
                spine = opf.find("opf:spine", ex._OPF_NS)
                ncx_id = spine.get("toc") if spine is not None else None
                ncx = manifest.get(ncx_id, ("", "", ""))[0] if ncx_id else ""
                path = ex._resolve_href(base, ncx) if ncx else ""
                if path and path in names:
                    root = ex._xml(ex.read_member(zf, path, ex.EPUB_MAX_CHAPTER))
                    self._walk_ncx(root, 0, entries)
        except (ex.UnsupportedFile, KeyError, AttributeError, ValueError):
            entries = []
        outline: list[dict] = []
        for title, href, level in entries[:5000]:
            target = ex._resolve_href(base, href.split("#", 1)[0]) if href else ""
            idx = hrefs.get(target)
            if idx is not None and title:
                outline.append({"title": re.sub(r"\s+", " ", title).strip()[:300], "level": min(level, 9), "page": idx})
                self._titles.setdefault(idx, outline[-1]["title"])
        return outline

    def _walk_nav(self, node, level: int, out: list) -> None:
        for child in node:
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "ol":
                self._walk_nav(child, level, out)
            elif tag == "li":
                link = next((c for c in child if c.tag.rsplit("}", 1)[-1] in ("a", "span")), None)
                if link is not None:
                    out.append(("".join(link.itertext()), link.get("href") or "", level))
                for sub in child:
                    if sub.tag.rsplit("}", 1)[-1] == "ol":
                        self._walk_nav(sub, level + 1, out)

    def _walk_ncx(self, node, level: int, out: list) -> None:
        for child in node:
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "navMap":
                self._walk_ncx(child, level, out)
            elif tag == "navPoint":
                label = next((t for t in child.iter() if t.tag.rsplit("}", 1)[-1] == "text"), None)
                content = next((c for c in child if c.tag.rsplit("}", 1)[-1] == "content"), None)
                out.append(("".join(label.itertext()) if label is not None else "",
                            content.get("src") if content is not None else "", level))
                self._walk_ncx(child, level + 1, out)

    def read(self, start: int, end: int) -> list[dict[str, Any]]:
        from ..ingest import extractors as ex

        assert self._zf is not None
        out = []
        for i in range(max(0, start), min(end, self.pages)):
            try:
                data = ex.read_member(self._zf, self._items[i], ex.EPUB_MAX_CHAPTER)
                text = ex.extract_html(data).text.strip()
                out.append({"page": i, "text": text, "status": "ok" if text else "empty", "error": None,
                            "title": self._titles.get(i)})
            except Exception as exc:  # noqa: BLE001 - one bad chapter must not lose the book
                out.append({"page": i, "text": "", "status": "failed", "error": f"{type(exc).__name__}: {exc}"[:300]})
        return out

    def close(self) -> None:
        if self._zf is not None:
            self._zf.close()
            self._zf = None


def open_source(path: str | Path, kind: str, cfg) -> PdfPageReader | EpubReader:
    """A reader for ``kind`` ("pdf" or "epub") using the library settings ``cfg``."""
    if kind == "epub":
        return EpubReader(path)
    return PdfPageReader(path, ocr=bool(cfg.ocr_scanned_pages), memory_mb=cfg.worker_memory_mb,
                         step_timeout=cfg.step_timeout_s, restart_pages=cfg.restart_worker_pages,
                         in_process=cfg.in_process)
