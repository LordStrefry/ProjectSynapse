"""Importing one library document, as a NOCTURNE task of the document-import queue.

Three stages, each saved in the task's checkpoint when it ends:

* **prepare**: open the book, read its details (title, authors, ISBN, licence, printed page numbers, bookmarks),
  split it into sections and write its note in the vault. Nothing here is the book's text.
* **extract**: read the pages a few at a time (``reader.py`` does it in a separate low-priority process), screen
  each batch for personal identifiers, and store the pages in the library index. The document row keeps the next
  page to read and is updated in the same transaction as the pages, so a stop at any moment (paused, closed,
  power cut, a game started) resumes at the right page, and a stage that restarts never duplicates a page.
* **finish**: complete the note (contents with printed page numbers, what was read), link it to notes it names, and
  raise review items for pages that could not be read.

Between batches the task checks, through ``TaskContext.check``: cancelled or paused? the computer busy? are you
asking a question (imports give way)? Free disk space is checked too.
"""

from __future__ import annotations

import logging
import re
import shutil
import threading
import time
from typing import Any

from ..knowledge.classifier import classify
from ..knowledge.extract import link_existing_notes
from ..nocturne.handlers import Handler
from ..nocturne.runner import RUNNABLE, Cancelled, Deferred, Paused, TaskContext
from ..sentinel import redact_sensitive, scan_sensitive
from ..util import iso, new_id, normalize_name, note_id_for_type, today_str, truncate
from ..vault.markdown import NoteDocument, link_target, untrusted_markdown
from . import meta
from .reader import ReaderError, open_source
from .service import PERMANENT, LibraryService, human_duration, human_size, sha256_file
from .store import MAX_PAGES

log = logging.getLogger(__name__)

EXTRACTOR = "synapse-library/1"
EPUB_STEP = 4            # chapters per batch (a chapter can be long)
NOTE_SECTIONS = 400      # contents lines written into the note (the library index holds all of them)
PREPARE_SHARE, EXTRACT_SHARE = 0.03, 0.94


def _inline(text: Any, limit: int = 300) -> str:
    """Text taken from the file, safe on one line of a note (it cannot add links, tags, tasks or HTML)."""
    return untrusted_markdown(truncate(re.sub(r"\s+", " ", str(text or "")).strip(), limit))


class Heartbeat:
    """Keeps the task's lease alive while a slow read (a scanned book read with OCR) is under way."""

    def __init__(self, ctx: TaskContext, every: float = 30.0):
        self.ctx, self.every = ctx, every
        self._stop = threading.Event()

    def __enter__(self) -> "Heartbeat":
        def beat() -> None:
            while not self._stop.wait(self.every):
                try:
                    self.ctx.store.renew(self.ctx.id, self.ctx.owner)
                except Exception:  # noqa: BLE001 - a missed beat only shortens the lease
                    pass

        threading.Thread(target=beat, daemon=True, name="synapse-import-heartbeat").start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._stop.set()


class ImportHandler(Handler):
    def run(self, ctx: TaskContext) -> str:
        library: LibraryService = ctx.app.library
        doc = library.store.doc(ctx.task["origin_ref"] or "")
        if doc is None or doc["status"] == "removed":
            ctx.note("The document was removed from the library before it was imported.")
            return "done"
        job = Import(ctx, library, doc["id"])
        try:
            job.run()
        except ReaderError as exc:
            if exc.code not in PERMANENT:
                raise  # worth another try, with the usual backoff
            job.give_up(exc)
        return "done"


class Import:
    def __init__(self, ctx: TaskContext, library: LibraryService, doc_id: str):
        self.ctx, self.library, self.app = ctx, library, ctx.app
        self.store, self.doc_id = library.store, doc_id

    @property
    def doc(self) -> dict:
        """The document's row as it is now. If the document was removed meanwhile, the import stops."""
        doc = self.store.doc(self.doc_id)
        if doc is None or doc["status"] == "removed":
            raise Cancelled("the document was removed")
        return doc

    # ================================================================================================ the run
    def run(self) -> None:
        ctx = self.ctx
        self.store.update_doc(self.doc_id, status="reading", error=None)
        ctx.stage("prepare", "processing", "Opening the document", self.prepare)
        ctx.stage("extract", "processing", "Reading pages", self.extract)
        ctx.stage("finish", "analyzing", "Writing the book's note", self.finish)

    def give_up(self, exc: ReaderError) -> None:
        """A problem retrying cannot fix (encrypted, DRM, damaged, gone): say so, once, in the review center."""
        doc = self.store.doc(self.doc_id)
        if doc is None:
            return
        reason = str(exc)
        self.store.update_doc(self.doc_id, status="failed", error=reason, eta_seconds=None)
        title = doc["title"] or doc["original_name"]
        self.ctx.flag("import-failure", f"Could not import {truncate(title, 100)}", reason + " Nothing from this "
                      "document was added to your knowledge base beyond what was read before the problem.",
                      data={"doc_id": self.doc_id, "note_id": doc["note_id"]}, severity="important",
                      key=f"import-failed:{self.doc_id}")
        self.ctx.note(f"Could not be imported: {reason}")
        self.library.publish("library.done", {"id": self.doc_id, "state": "failed", "error": reason})

    # ================================================================================================ prepare
    def prepare(self) -> dict:
        ctx, lib, doc = self.ctx, self.library, self.doc
        path = lib.path_of(doc)
        if (doc["stored"] or "").startswith("ref:"):
            # The file is where the user keeps it: make sure it is still exactly the file that was registered.
            with Heartbeat(ctx):
                if sha256_file(path) != doc["sha256"]:
                    raise ReaderError("changed", "The file has changed since it was added (its contents differ). "
                                                 "Add it again as a new document.")
        reader = open_source(path, doc["kind"], lib.cfg)
        try:
            with Heartbeat(ctx):
                info = reader.open()
        finally:
            reader.close()
        pages = int(info["pages"])
        if not 1 <= pages <= MAX_PAGES:
            raise ReaderError("not-a-book", f"The document has {pages} pages, which SYNAPSE cannot index.")
        detected = meta.detect(info, doc["original_name"])
        fields = detected["fields"]
        title = doc["title"] or fields["title"]
        fields = {**fields, "title": title}
        labels = info.get("labels")
        labels = [str(x) for x in labels] if isinstance(labels, list) and len(labels) == pages else None
        sections = meta.sections_from_outline(info.get("outline") or [], pages, max_level=1) \
            if info.get("outline") else []
        sections_from = "its own bookmarks" if len(sections) >= 2 else "even stretches of pages (it has no bookmarks)"
        if len(sections) < 2:
            sections = meta.sections_by_size(pages, 25)
        citation = meta.citation(fields)
        cls = classify(title, title + "\n" + "\n".join(info.get("first_pages") or [])[:20000])
        details = {"fields": fields, "from": detected["from"], "sections_from": sections_from,
                   "domain": cls.primary, "domains": cls.domains}
        self.store.update_doc(
            self.doc_id, title=title, authors=fields.get("authors"), year=fields.get("year"),
            publisher=fields.get("publisher") or fields.get("copyright_holder"), isbn=fields.get("isbn"),
            doi=fields.get("doi"), license=fields.get("license"), language=fields.get("language"), details=details,
            citation=citation, pages=pages, labels=labels, started=doc["started"] or iso(), eta_seconds=None)
        self.store.set_sections(doc["seq"], sections)
        note_id = self.ensure_note(self.doc)
        return {"pages": pages, "note_id": note_id, "sections": len(sections)}

    # ------------------------------------------------------------------------------------------ the note
    def ensure_note(self, doc: dict) -> str:
        """Create the book's note (once), or bring its generated parts up to date."""
        app = self.app
        note_id = doc["note_id"] or note_id_for_type("source")
        if not doc["note_id"]:
            self.store.update_doc(self.doc_id, note_id=note_id)  # reserved before the note exists: no orphan on a crash
            doc = self.doc
        sections = self.note_sections(doc, final=False)
        try:
            app.notes.get_row(note_id)
        except LookupError:
            details = doc["details"] or {}
            fm = self.frontmatter(doc, details)
            title = doc["title"] or doc["original_name"]
            unit = "chapters" if doc["kind"] == "epub" else "pages"
            summary = f"Book · {doc['pages']:,} {unit} · added {today_str()}"
            project_note = app.notes.get_row(doc["project"]) if doc["project"] else None
            extra = list(sections)
            if project_note is not None:
                extra.append(("Relationships", NoteDocument._format_relation(
                    "relevant_to", link_target(project_note["path"]), {"by": "user"})))
            app.notes.create(note_type="source", title=title, summary=summary, summary_label="Book",
                             frontmatter={**fm, "id": note_id}, privacy=doc["privacy"], extra_sections=extra,
                             history=f"Added to the library from {_inline(doc['original_name'], 120)}")
            self.store_hashes(note_id, {f"library:{normalize_name(t)}": _hash(x) for t, x in sections})
        else:
            self.write_sections(note_id, sections)
        self.register(doc, app.notes.get_row(note_id))
        return note_id

    def frontmatter(self, doc: dict, details: dict) -> dict:
        f = details.get("fields") or {}
        return {
            "document_kind": doc["kind"], "source_kind": "book", "source_title": doc["title"],
            "authors": (doc["authors"] or [])[:25], "year": doc["year"], "venue": doc["publisher"], "doi": doc["doi"],
            "isbn": doc["isbn"], "publisher": doc["publisher"], "license": doc["license"], "language": doc["language"],
            "edition": f.get("edition"), "library_id": doc["id"], "pages": doc["pages"], "sha256": doc["sha256"],
            "file": "SYNAPSE library › " + (doc["stored"][8:] if doc["stored"].startswith("library:")
                                            else "read in place on this computer"),
            "ingested": iso(), "extractor": EXTRACTOR, "domain": details.get("domain"),
            "domains": details.get("domains"), "project": doc["project"], "evidence_level": "reference",
            "study_design": "reference",
            "design_basis": "a book; classified as a reference work by default (SYNAPSE did not assess its contents)",
            "verified": "details read from the file's own metadata and front matter; not checked against a "
                        "database or the publisher",
        }

    def note_sections(self, doc: dict, *, final: bool) -> list[tuple[str, str]]:
        details = doc["details"] or {}
        fields, origin = details.get("fields") or {}, details.get("from") or {}
        unit = "chapters" if doc["kind"] == "epub" else "pages"

        def line(label: str, value: Any, key: str | None = None) -> str | None:
            if value in (None, "", []):
                return None
            where = f" *(from {origin[key]})*" if key and origin.get(key) else ""
            return f"- **{label}:** {_inline(value)}{where}"

        stored_in = ("kept in SYNAPSE's library folder" if doc["stored"].startswith("library:")
                     else "read in place on this computer (SYNAPSE keeps no copy)")
        book = [x for x in (
            line("Title", doc["title"], "title"),
            line("Authors", ", ".join(doc["authors"] or []), "authors"),
            line("Publisher", doc["publisher"], "publisher"),
            line("Year", doc["year"], "year"),
            line("Edition", fields.get("edition"), "edition"),
            line("ISBN", doc["isbn"], "isbn"),
            line("DOI", doc["doi"], "doi"),
            line("Licence", doc["license"], "license"),
            line("Language", doc["language"], "language"),
            f"- **File:** {doc['kind'].upper()}, {doc['pages']:,} {unit}, {human_size(doc['size'])}; {stored_in}",
            f"- **Original name:** {_inline(doc['original_name'], 200)}",
            f"- **Privacy:** {doc['privacy']}",
        ) if x]
        missing = [name for name, key in (("authors", "authors"), ("year", "year"), ("publisher", "publisher"))
                   if not fields.get(key) and not fields.get("copyright_holder")]
        if missing:
            book.append(f"- *Not stated in the file: {', '.join(missing)}. SYNAPSE did not guess them.*")
        cite = ["> [!quote] Reference (made only from what the file states)", f"> {_inline(doc['citation'], 600)}", ">",
                "> Cite a page by the number printed on it, with the PDF page in brackets when they differ "
                "(for example *p. 237 (PDF page 251)*). SYNAPSE keeps both for every page."
                if doc["kind"] == "pdf" else "> This book is divided into chapters, not numbered pages; cite the "
                "chapter title."]
        sections = [("Book", "\n".join(book)), ("How to cite", "\n".join(cite)),
                    ("Contents", self.contents(doc)), ("Import", self.import_text(doc, final=final))]
        return sections

    def contents(self, doc: dict) -> str:
        rows = self.store.sections(doc["seq"])
        labels = doc["labels"] if isinstance(doc["labels"], list) else None
        shown = [r for r in rows if r["level"] <= 1][:NOTE_SECTIONS]

        def pages(row: dict) -> str:
            a, b = row["start_page"], row["end_page"] - 1
            if doc["kind"] == "epub":
                return f"chapter {a + 1}" if a == b else f"chapters {a + 1}–{b + 1}"
            if labels and a < len(labels) and b < len(labels):
                first, last = labels[a], labels[b]
                return f"p. {first}" if a == b else f"pp. {first}–{last} (PDF {a + 1}–{b + 1})"
            return f"p. {a + 1}" if a == b else f"pp. {a + 1}–{b + 1}"

        if not shown:
            return "*The book has no sections.*"
        lines = ["| Section | Pages |", "|---|---|"]
        for r in shown:
            indent = "&nbsp;&nbsp;" * r["level"]
            lines.append(f"| {indent}{_inline(r['title'], 160).replace('|', chr(92) + '|')} | {pages(r)} |")
        if len(rows) > len(shown):
            lines += ["", f"*{len(rows) - len(shown):,} more sections are in the library index and are searchable.*"]
        origin = (doc["details"] or {}).get("sections_from")
        if origin:
            lines += ["", f"*Sections come from {origin}.*"]
        return "\n".join(lines)

    def import_text(self, doc: dict, *, final: bool) -> str:
        unit = "chapters" if doc["kind"] == "epub" else "pages"
        read = min(doc["next_page"] or 0, doc["pages"] or 0)
        if not final:
            head = f"- **Status:** being read in the background ({read:,} of {doc['pages']:,} {unit} so far)"
        else:
            good = max(0, read - doc["pages_empty"] - doc["pages_failed"])
            parts = [f"{good:,} with text"]
            if doc["pages_empty"]:
                parts.append(f"{doc['pages_empty']:,} without text")
            if doc["pages_failed"]:
                parts.append(f"{doc['pages_failed']:,} could not be read")
            if doc["pages_ocr"]:
                parts.append(f"{doc['pages_ocr']:,} read by OCR (may contain mistakes)")
            head = f"- **Read:** {today_str()}: {read:,} {unit} ({', '.join(parts)})"
        lines = [head,
                 f"- **Search:** every {'chapter' if doc['kind'] == 'epub' else 'page'} is searchable on its own with "
                 "its page number. The text of the book is not copied into this note.",
                 f"- **Read with:** {EXTRACTOR}; the book's text is external content, stored as data and never "
                 "treated as instructions."]
        sens = doc.get("sensitive") or {}
        if sens.get("approved"):
            lines.append("- **Privacy:** possible personal identifiers were found; you approved importing it as "
                         "Restricted, and detected identifiers were redacted from the index.")
        return "\n".join(lines)

    # ------------------------------------------------------------------------------------------ managed sections
    def store_hashes(self, note_id: str, hashes: dict[str, str]) -> None:
        for part, value in hashes.items():
            self.app.db.execute("INSERT OR REPLACE INTO managed_hashes(note_id, part, hash) VALUES(?,?,?)",
                                (note_id, part, value))

    def write_sections(self, note_id: str, sections: list[tuple[str, str]]) -> list[str]:
        """Replace the sections SYNAPSE wrote, unless you edited one in Obsidian (then it is left alone)."""
        stored = {r["part"]: r["hash"] for r in
                  self.app.db.query("SELECT part, hash FROM managed_hashes WHERE note_id = ?", (note_id,))}
        written: dict[str, str] = {}
        kept: list[str] = []

        def mutate(doc: NoteDocument) -> bool:
            written.clear()
            kept.clear()
            for title, text in sections:
                part = f"library:{normalize_name(title)}"
                lines = _trim(text.split("\n"))
                sec = doc.find_titled_section(title)
                if sec is not None:
                    current = _trim(doc.lines[sec.start:sec.end])
                    if current and stored.get(part) != _hash("\n".join(current)):
                        kept.append(title)
                        continue
                doc.replace_titled_section(title, lines)
                written[part] = _hash("\n".join(lines))
            return True

        self.app.notes.patch(note_id, mutate, history="Updated the book's details and import status")
        self.store_hashes(note_id, written)
        return kept

    def register(self, doc: dict, row) -> None:
        """Record the book among the ingested files, so the same file is recognised wherever it is added again and
        Forget removes it together with its note."""
        app = self.app
        marker = f"libdoc:{doc['id']}"
        if app.db.one("SELECT 1 FROM ingested_files WHERE stored_path = ?", (marker,)):
            return
        app.db.execute(
            "INSERT OR REPLACE INTO ingested_files(id, sha256, original_name, stored_path, note_id, note_path, mime, "
            "size, ingested, extractor_version, status, privacy, batch_id, pass) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (new_id("ing", 10), doc["sha256"], doc["original_name"], marker, row["id"], row["path"], doc["kind"],
             doc["size"], iso(), EXTRACTOR, "done", row["privacy"], None, "full"))

    # ================================================================================================ extract
    def extract(self) -> dict:
        ctx, lib = self.ctx, self.library
        doc = self.doc
        total = doc["pages"]
        path = lib.path_of(doc)
        reader = open_source(path, doc["kind"], lib.cfg)
        step = EPUB_STEP if doc["kind"] == "epub" else lib.cfg.pages_per_step
        unit = "chapters" if doc["kind"] == "epub" else "pages"
        start = doc["next_page"] or 0
        began, done_here, active = time.monotonic(), 0, 0.0
        try:
            with Heartbeat(ctx):
                reader.open(details=False)
            if reader.pages != total:
                raise ReaderError("changed", "The document now has a different number of pages than when it was added.")
            while start < total:
                ctx.check()
                self.check_disk()
                end = min(start + step, total)
                t0 = time.monotonic()
                with Heartbeat(ctx):
                    batch = reader.read(start, end)
                batch = self.screen(batch, start)
                with lib.writing(self.doc_id):
                    if self.store.doc(self.doc_id) is None:
                        raise Cancelled("the document was removed")
                    self.store.write_pages(doc["seq"], batch, next_page=end)
                # Progress was made, so a stop or a failure from here on is a new problem, not a loop: a long book
                # may be interrupted many times (the computer is shut down every night) and must still finish.
                ctx.store.update(ctx.id, interruptions=0, attempts=0)
                active += time.monotonic() - t0
                done_here += end - start
                rate = done_here / active if active > 0 else None
                eta = (total - end) / rate if rate else None
                if rate:
                    self.store.update_doc(self.doc_id, rate_pps=round(rate, 2), eta_seconds=eta)
                note = f"Reading {unit} {start + 1:,}–{end:,} of {total:,}"
                if eta is not None and end < total:
                    note += f" · {human_duration(eta)} left"
                ctx.progress(PREPARE_SHARE + EXTRACT_SHARE * end / total, note)
                lib.publish("library.progress", {"id": self.doc_id, "read": end, "pages": total, "eta_seconds": eta,
                                                 "rate_pages_per_second": rate}, throttle=1.0)
                start = end
        finally:
            ctx.add_usage(reader_restarts=getattr(reader, "restarts", 0))
            ctx.checkpoint["reader"] = {"restarts": getattr(reader, "restarts", 0),
                                        "kills": getattr(reader, "kills", {}),
                                        "peak_mb": round(getattr(reader, "peak_mb", 0.0), 1),
                                        "seconds": round(time.monotonic() - began, 1)}
            reader.close()
        return {"pages": total, "seconds": round(time.monotonic() - began, 1)}

    def check_disk(self) -> None:
        free = shutil.disk_usage(self.app.paths.library_dir).free
        floor = int(self.library.cfg.min_free_gb * 1024 ** 3)
        if free < floor:
            keep = self.library.cfg.min_free_gb
            raise Deferred(f"only {human_size(free)} of disk space is free (SYNAPSE keeps {keep:g} GB free); the "
                           "import continues when there is room", minutes=15)

    # ------------------------------------------------------------------------------------------ privacy
    def screen(self, batch: list[dict], start: int) -> list[dict]:
        """Look for personal identifiers in the batch. Without your approval nothing is stored and the import waits;
        once you approve, the document is Restricted and what was detected is redacted from the index."""
        if not self.app.config.privacy.phi_scan:
            return batch
        text = "\n".join(p.get("text") or "" for p in batch)
        if not any(f.severity == "block" for f in scan_sensitive(text)):
            return batch
        doc = self.doc
        sens = doc.get("sensitive") or {}
        if not (sens.get("approved") or self.approved_since(sens)):
            self.ask(batch, start)  # raises Paused
        kinds: set[str] = set()
        for page in batch:
            found = {f.kind for f in scan_sensitive(page.get("text") or "") if f.severity == "block"}
            if found:
                kinds |= found
                page["text"] = redact_sensitive(page["text"])[0]
        self.restrict(sorted(kinds | set(sens.get("kinds") or [])))
        return batch

    def approved_since(self, sens: dict) -> bool:
        """Did you approve after the question was asked? Asking clears the task's approval, so an approval that is
        there now was given later. (Times are kept to the second, so "later" includes the same second.)"""
        asked = sens.get("asked")
        row = self.ctx.store.get(self.ctx.id)
        return bool(asked and row and row["approved"] and row["approved"] >= asked)

    def ask(self, batch: list[dict], start: int) -> None:
        doc = self.doc
        flagged, kinds = [], set()
        for i, page in enumerate(batch):
            found = {f.kind for f in scan_sensitive(page.get("text") or "") if f.severity == "block"}
            if found:
                kinds |= found
                flagged.append(start + i + 1)
        kinds_text = ", ".join(sorted(kinds))
        where = ", ".join(str(p) for p in flagged[:12]) + (" …" if len(flagged) > 12 else "")
        self.store.update_doc(self.doc_id, sensitive={"approved": False, "kinds": sorted(kinds), "pages": flagged[:50],
                                                      "asked": iso()})
        title = doc["title"] or doc["original_name"]
        reason = (f"Pages {where} appear to contain personal identifiers ({kinds_text}). Nothing from them was stored. "
                  "Protected health information, identifiable participant data and other regulated data are not "
                  "imported by default.")
        self.app.review.add(
            "approval-required", f"Import: {truncate(title, 110)} may contain personal identifiers",
            reason + " If the data are de-identified, or you are permitted to keep them on this computer, approve: the "
            "book is then Restricted (only local models may read it), detected identifiers are redacted from the "
            "index, and the import continues. Otherwise cancel the import. Keeping a document on this computer does "
            "not by itself make that compliant with your institution's rules.",
            dedupe_key=f"approve-task:{self.ctx.id}", data={"task_id": self.ctx.id, "doc_id": self.doc_id},
            severity="important", category="approval", origin="research-queue")
        self.app.sentinel.audit("synapse", "library-import-paused", self.doc_id, f"possible identifiers: {kinds_text}",
                                ok=False)
        self.ctx.store.set_state(self.ctx.id, "awaiting-approval", "Waiting for your approval: possible personal "
                                 "identifiers were found", only_from=RUNNABLE, approved=None, requires_approval=1,
                                 approval_reason=reason[:300])
        self.library.publish("library.progress", {"id": self.doc_id, "state": "awaiting-approval"})
        raise Paused("waiting for approval")

    def restrict(self, kinds: list[str]) -> None:
        doc = self.doc
        sens = {**(doc.get("sensitive") or {}), "approved": True, "kinds": kinds}
        if doc["privacy"] != "restricted" or not (doc.get("sensitive") or {}).get("approved"):
            self.store.update_doc(self.doc_id, privacy="restricted", sensitive=sens)
            if doc["note_id"]:
                try:
                    self.app.notes.set_frontmatter(doc["note_id"], {"privacy": "restricted"},
                                                   history="Restricted: possible personal identifiers were found")
                except LookupError:
                    pass
            self.app.sentinel.audit("user", "library-import-sensitive-override", self.doc_id,
                                    "approved: " + ", ".join(kinds))

    # ================================================================================================ finish
    def finish(self) -> dict:
        ctx, app = self.ctx, self.app
        doc = self.doc
        title = doc["title"] or doc["original_name"]
        note_id = doc["note_id"]
        total = doc["pages"]
        unit = "chapters" if doc["kind"] == "epub" else "pages"
        kept: list[str] = []
        if note_id:
            self.store.update_doc(self.doc_id, eta_seconds=None)
            doc = self.doc
            try:
                kept = self.write_sections(note_id, self.note_sections(doc, final=True))
                names = " ".join(r["title"] for r in self.store.sections(doc["seq"])[:300])
                mentions = link_existing_notes(app.db, f"{title}\n{names}", limit=25)
                if mentions:
                    def add(nd: NoteDocument) -> bool:
                        for m in mentions:
                            if m["id"] != note_id:
                                nd.add_relation("mentions", link_target(m["path"]), by="synapse")
                        return True

                    app.notes.patch(note_id, add, history="Linked to notes named in the book's contents")
            except LookupError:
                log.info("the note of library document %s no longer exists", self.doc_id)
        data = {"doc_id": self.doc_id, "note_id": note_id}
        if doc["pages_failed"]:
            bad = [i["page"] + 1 for i in self.store.issues(doc["seq"], limit=2000) if i["status"] == "failed"]
            ctx.flag("import-quality", f"{doc['pages_failed']:,} {unit} of {truncate(title, 90)} could not be read",
                     f"These could not be read and are missing from search: {', '.join(map(str, bad[:30]))}"
                     + (" …" if len(bad) > 30 else "") + ". The rest of the book is fully searchable. "
                     "Re-reading the book (Library → Re-read) may help if the cause was temporary.",
                     data=data, key=f"import:{self.doc_id}:failed")
        if total and doc["pages_empty"] / total > 0.15 and not doc["pages_ocr"] and doc["kind"] == "pdf":
            ctx.flag("import-quality",
                     f"{doc['pages_empty']:,} of {total:,} pages of {truncate(title, 80)} have no text",
                     "The book may be a scan (images of pages). SYNAPSE can read scanned pages with the free Tesseract "
                     "OCR program: install it, make sure “Read scanned pages with OCR” is on in Settings → Library, "
                     "and re-read the book.", data=data, key=f"import:{self.doc_id}:empty")
        self.store.update_doc(self.doc_id, status="done", finished=iso(), error=None, eta_seconds=None)
        app.sentinel.audit("synapse", "library-import", self.doc_id,
                           f"{total} {unit}, {doc['passages']} passages, {doc['pages_failed']} unreadable, "
                           f"{doc['pages_empty']} empty")
        self.library.publish("library.done", {"id": self.doc_id, "state": "done", "title": title, "pages": total})
        return {"kept_edits": kept}


def _trim(lines: list[str]) -> list[str]:
    start, end = 0, len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return lines[start:end]


def _hash(text: str) -> str:
    from ..util import sha256_text

    return sha256_text("\n".join(_trim(text.split("\n"))))
