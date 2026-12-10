"""Universal document ingestion: files and web pages become notes (ARCHIVIST, with SCHOLAR for papers).

What happens to a file. Steps 1-5 run on this computer and need neither the network nor an AI model:

1. **Deduplicate** by the SHA-256 of the bytes: the same file twice returns the note made the first time.
2. **Extract** text, pages, tables and metadata (``extractors.py``).
3. **Privacy first.** Documents default to ``private`` (never sent to external AI providers). SENTINEL scans
   the text, column names and previews for identifiers. If it finds any, *nothing is kept* unless the user
   confirms; the document is then ``restricted``: detected identifiers are redacted from the note, the
   original stays outside the vault (so vault sync never copies it) and only local models may read it.
4. **Keep the original** under ``12 - Attachments/<year>/`` (written once, never overwritten). Web pages and
   other active content (HTML) are kept outside the vault, in SYNAPSE's data folder.
5. **Analyse papers** (``paper.py``): verbatim, page-anchored sections and statistics; study design.
6. **Confirm metadata** (optional): only the DOI is sent to Crossref, and the answer is used only if its title
   appears in the document. Never for academic-confidential or restricted files. Logged as a transmission.
7. **Interpret** (optional): a language model summarises the paper, routed by the document's privacy class.
   The result is labelled as AI interpretation, and every statement containing a number that does not occur
   in the document is discarded.
8. **Write** the note (all external text escaped so it cannot add links, tags, tasks or HTML), link it to
   existing notes it names, record it, announce it.

Reprocessing re-runs 2-8 on the stored original and rewrites only the sections SYNAPSE generated. A section the
user has edited since is left alone (``managed_hashes`` remembers what SYNAPSE wrote).
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import shutil
import socket
import unicodedata
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urljoin, urlparse

from ..config import PRIVACY_ORDER, privacy_rank
from ..knowledge.classifier import classify
from ..knowledge.extract import link_existing_notes
from ..knowledge.integrator import KnowledgeIntegrator
from ..research.evidence import assess
from ..research.models import SourceRecord
from ..schema import EVIDENCE_LEVELS, PRIVACY_CLASSES
from ..sentinel import UNTRUSTED_RULE, injection_score, redact_sensitive, scan_sensitive, wrap_untrusted
from ..util import dumps, iso, loads, new_id, normalize_name, parse_iso, safe_filename, sha256_bytes, sha256_text, \
    today_str, truncate, utcnow
from ..vault.markdown import NoteDocument, link_target, split_frontmatter, untrusted_markdown, wikilink
from .extractors import Extracted, UnsupportedFile, extract, extract_html
from .paper import PaperAnalysis, analyze

log = logging.getLogger(__name__)

EXTRACTOR_VERSION = "synapse-ingest/1"
MAX_FILE_BYTES = 200 * 1024 * 1024
FULL_TEXT_CAP = 400_000
LINK_TEXT_CAP = 60_000
MAX_CHAT_IMPORT = 2000
MAX_BIB_IMPORT = 3000
MAX_BIB_LOOKUPS = 100
TEXT_KINDS = ("pdf", "docx", "pptx", "html", "text", "markdown")
DATA_KINDS = ("csv", "xlsx")
ANALYZED_LATER = (*TEXT_KINDS, "epub")  # kinds whose quick first pass is followed by a slower one
ACTIVE_CONTENT = (".html", ".htm", ".xhtml", ".svg")
KIND_LABELS = {"pdf": "PDF", "docx": "Word document", "pptx": "PowerPoint presentation", "xlsx": "Excel workbook",
               "csv": "CSV data", "html": "web page", "text": "text file", "markdown": "Markdown file",
               "code": "source code", "image": "image", "bibliography": "bibliography", "json": "JSON file",
               "chat-export": "conversation export", "epub": "EPUB book"}
CHAT_ORIGINS = {"chatgpt-export": "ChatGPT", "claude-export": "Claude"}

Progress = Callable[[float, str], None]


class IngestError(ValueError):
    """A problem the user can act on: unsupported or empty file, unreachable page, unknown option."""


@dataclass
class IngestResult:
    status: str                       # created | updated | duplicate | blocked
    message: str
    ingest_id: str | None = None
    note: dict | None = None
    notes: list[dict] = field(default_factory=list)
    kind: str | None = None
    privacy: str | None = None
    file: str | None = None
    warnings: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    analysis: dict = field(default_factory=dict)
    ai: dict | None = None
    kept_edits: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class _Context:
    """Everything one ingestion run knows about its file."""
    data: bytes
    filename: str
    sha: str
    privacy: str
    privacy_explicit: bool = False
    allow_sensitive: bool = False
    lookup_metadata: bool | None = None
    use_ai: bool = True
    approve_external_ai: bool = False
    title: str | None = None
    replace_existing: bool = False
    project: str | None = None
    source_url: str | None = None
    actor: str = "user"
    batch_id: str | None = None
    quick: bool = False  # the quick first pass of a batch: local extraction only, analysed later
    progress: Progress = lambda _f, _m="": None  # noqa: E731
    warnings: list[str] = field(default_factory=list)
    redactions: int = 0
    flagged: list[str] = field(default_factory=list)


# ================================================================================================ helpers
def _size(n: int) -> str:
    value = float(n)
    for unit in ("bytes", "KB", "MB"):
        if value < 1024:
            return f"{value:.0f} {unit}" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def clean_filename(name: str | None) -> str:
    name = unquote(str(name or "")).replace("\\", "/").rsplit("/", 1)[-1].strip().strip(".")
    name = re.sub(r"[\x00-\x1f]", "", name)
    return name[:200] or "document"


def _trim(lines: list[str]) -> list[str]:
    start, end = 0, len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return lines[start:end]


def _hash_lines(lines: list[str]) -> str:
    return sha256_text("\n".join(_trim(lines)))


def _hash_value(value) -> str:
    return sha256_text(dumps(value))


# Frontmatter that describes the ingestion itself: always refreshed. Every other key SYNAPSE wrote is refreshed
# only while it still holds what SYNAPSE wrote (the user may have corrected it in Obsidian).
INGEST_KEYS = ("document_kind", "file", "sha256", "ingested", "extractor", "pages", "injection_warning", "redactions",
               "ai_interpretation")


def _cell(text) -> str:
    """A value safe inside a Markdown table cell."""
    value = untrusted_markdown(re.sub(r"\s+", " ", str(text if text is not None else "")).strip())
    return value.replace("|", "\\|")[:300]


def _inline(text: str, limit: int = 600) -> str:
    """External text on a single line (list items, table cells)."""
    return untrusted_markdown(truncate(re.sub(r"\s+", " ", text or "").strip(), limit))


def quote_block(text: str, label: str) -> str:
    safe = untrusted_markdown((text or "").strip())
    quoted = "\n".join(f"> {ln}" if ln.strip() else ">" for ln in safe.split("\n"))
    return f"> [!quote] {label}\n{quoted}"


def _iso_ts(value) -> str | None:
    if value in (None, "", 0):
        return None
    if isinstance(value, (int, float)) or (isinstance(value, str) and re.fullmatch(r"\d{9,11}(?:\.\d+)?", value)):
        try:
            from datetime import datetime, timezone

            return iso(datetime.fromtimestamp(float(value), tz=timezone.utc))
        except (OverflowError, OSError, ValueError):
            return None
    parsed = parse_iso(value)
    return iso(parsed) if parsed else None


# ------------------------------------------------------------------------------------- number checking
_NUM_RE = re.compile(r"(?<![\w.])[-−]?\d[\d,]*(?:\.\d+)?|(?<![\w\d.])[-−]?\.\d+")


def _norm_number(token: str) -> str | None:
    t = token.replace(",", "").replace("−", "-").strip()
    if t.startswith("-."):
        t = "-0" + t[1:]
    elif t.startswith("."):
        t = "0" + t
    try:
        return format(Decimal(t).normalize(), "f")
    except InvalidOperation:
        return None


def numbers_in(text: str) -> set[str]:
    out = set()
    for m in _NUM_RE.finditer(text or ""):
        n = _norm_number(m.group(0))
        if n is not None:
            out.add(n)
            out.add(n.lstrip("-"))
    return out


def unsupported_numbers(statement: str, known: set[str]) -> list[str]:
    """Numbers in ``statement`` that do not occur in the document. Small counts (0-10) are exempt because the
    document may spell them out ("two cohorts")."""
    missing = []
    for n in numbers_in(statement):
        if n.startswith("-"):
            continue  # its absolute value is checked too
        value = Decimal(n)
        if value == value.to_integral_value() and value <= 10:
            continue
        if n not in known:
            missing.append(n)
    return missing


# ------------------------------------------------------------------------------------- network safety
_LOCAL_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".home.arpa", ".corp", ".intranet",
                   ".localdomain", ".ts.net")


def resolve_addresses(host: str, port: int) -> list[str]:
    """DNS lookup (module-level so tests can substitute it)."""
    infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    return sorted({info[4][0] for info in infos})


def check_public_url(url: str) -> str:
    """Refuse addresses that are not public web pages. A paired phone must not be able to make this computer
    fetch router pages, local services (including SYNAPSE itself) or other devices on the network."""
    local_msg = ("That address points to this computer or a private network. SYNAPSE only fetches public web pages; "
                 "for a local file, upload it instead.")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise IngestError("Only http:// and https:// addresses can be ingested.")
    if parsed.username or parsed.password:
        raise IngestError("Addresses that contain a user name or password are not accepted.")
    host = (parsed.hostname or "").rstrip(".").lower()
    if not host:
        raise IngestError("The address has no host name.")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise IngestError("The address has an invalid port.") from exc
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is None and (host == "localhost" or host.endswith(_LOCAL_SUFFIXES) or "." not in host):
        raise IngestError(local_msg)
    try:
        addresses = [str(literal)] if literal else resolve_addresses(host, port)
    except (socket.gaierror, UnicodeError, OSError) as exc:
        raise IngestError(f"Could not find {host} (is the address right, and is this computer online?).") from exc
    if not addresses:
        raise IngestError(f"Could not find {host}.")
    for value in addresses:
        ip = ipaddress.ip_address(value.split("%")[0])
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not ip.is_global or ip.is_multicast:
            raise IngestError(local_msg)
    return host


def normalize_url(url: str) -> str:
    url = (url or "").strip()
    if url and "://" not in url:
        url = "https://" + url
    return url.split("#", 1)[0]


def _filename_from_url(url: str, content_type: str) -> str:
    parsed = urlparse(url)
    last = clean_filename(parsed.path.rstrip("/").rsplit("/", 1)[-1]) if parsed.path.strip("/") else ""
    stem = Path(last).stem if last and last != "document" else ""
    stem = stem or parsed.hostname or "page"
    ext = ".pdf" if "pdf" in content_type else ".html" if "html" in content_type else ".txt"
    return safe_filename(f"{parsed.hostname or ''} {stem}".strip(), max_len=90) + ext


# ================================================================================================ the service
_TITLE_STOP = {"the", "and", "for", "with", "from", "into", "among", "between", "after", "before", "during", "versus",
               "its", "their", "are", "was", "were", "this", "that", "via", "using", "use", "study", "analysis"}


def _title_words(text: str | None) -> list[str]:
    return re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKC", text or "").lower())


def title_consistent(work_title: str, first_pages: list[str], detected_title: str | None = None) -> bool:
    """Does the work registered for a DOI plausibly match this document?

    1. The work's title appears as a contiguous run of words on the first pages (line breaks, punctuation,
       ligatures and hyphenation ignored): yes.
    2. Otherwise compare with the title detected on page 1 - only if that title really is text from the page
       (a PDF's metadata title such as "Microsoft Word - draft.docx" proves nothing).
    3. With no usable title, fall back to word coverage of the work's title over the first pages.
    A document that prints the DOI of another work (a commentary, an erratum, a related paper) fails 1 and 2.
    """
    words = _title_words(work_title)
    if not words:
        return True
    head = "\n".join(first_pages)
    variants = {" ".join(_title_words(head)),
                " ".join(_title_words(re.sub(r"(\w)-[ \t]*\n[ \t]*(\w)", r"\1\2", head)))}
    if len(words) >= 4:
        probe = " ".join(words[:10])
        if any(f" {probe} " in f" {v} " for v in variants):
            return True
    detected = _title_words(detected_title)
    page_one = " " + " ".join(_title_words(first_pages[0] if first_pages else "")) + " "
    significant = [w for w in detected if len(w) > 2 and w not in _TITLE_STOP]
    if len(significant) >= 3 and f" {' '.join(detected)} " in page_one:
        work = set(words)
        return sum(w in work for w in significant) / len(significant) >= 0.7
    sig_work = [w for w in words if len(w) > 2 and w not in _TITLE_STOP]
    seen = set(" ".join(variants).split())
    return not sig_work or sum(w in seen for w in sig_work) / len(sig_work) >= 0.75


class IngestService:
    def __init__(self, app):
        self.app = app
        self._bulk = None

    @property
    def bulk(self):
        """Archives, folders and batches of files (``ingest/bulk.py``)."""
        if self._bulk is None:
            from .bulk import BulkIngest

            self._bulk = BulkIngest(self.app)
        return self._bulk

    @property
    def db(self):
        return self.app.db

    # ------------------------------------------------------------------------------------------ public API
    def ingest_bytes(self, data: bytes, filename: str, *, privacy: str | None = None, allow_sensitive: bool = False,
                     lookup_metadata: bool | None = None, use_ai: bool = True, approve_external_ai: bool = False,
                     title: str | None = None, project: str | None = None, source_url: str | None = None,
                     progress: Progress | None = None, actor: str = "user",
                     replace_existing: bool = False, batch_id: str | None = None,
                     quick: bool = False) -> IngestResult:
        """Ingest one file. A second copy of a work whose document is already ingested (same DOI or PMID,
        different bytes) is reported as a duplicate unless ``replace_existing`` is set, in which case the new
        copy is attached to the existing note (the earlier original is kept).

        ``quick`` is the first pass of a batch: no model and no online look-ups, so many files become searchable
        fast; the file is marked for the slower pass (``reprocess`` with a model), which a research task runs."""
        filename = clean_filename(filename)
        if not data:
            raise IngestError("The file is empty.")
        if len(data) > MAX_FILE_BYTES:
            raise IngestError(f"The file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB.")
        if privacy is not None and privacy not in PRIVACY_ORDER:
            raise IngestError(f"Unknown privacy class '{privacy}'. Use one of: {', '.join(PRIVACY_ORDER)}.")
        project_id = self._project(project)
        progress = progress or (lambda _f, _m="": None)
        sha = sha256_bytes(data)
        duplicate = self._duplicate(sha)
        if duplicate is not None:
            return duplicate
        progress(0.05, f"Reading {filename}")
        try:
            ex = extract(data, filename)
        except UnsupportedFile as exc:
            raise IngestError(str(exc)) from exc
        if quick:
            use_ai, lookup_metadata = False, False
        ctx = _Context(data=data, filename=filename, sha=sha, batch_id=batch_id, quick=quick,
                       privacy=privacy or self.app.config.privacy.default_document_privacy,
                       privacy_explicit=privacy is not None, allow_sensitive=allow_sensitive, lookup_metadata=lookup_metadata, use_ai=use_ai,
                       approve_external_ai=approve_external_ai, title=title, project=project_id,
                       source_url=source_url, actor=actor, progress=progress, warnings=list(ex.warnings),
                       replace_existing=replace_existing)
        return self._ingest(ex, ctx)

    def ingest_path(self, path: str | Path, **kw) -> IngestResult:
        p = Path(path).expanduser()
        if not p.is_file():
            raise IngestError(f"No such file: {p}")
        if p.stat().st_size > MAX_FILE_BYTES:
            raise IngestError(f"The file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB.")
        return self.ingest_bytes(p.read_bytes(), p.name, **kw)

    def ingest_url(self, url: str, *, privacy: str | None = None, progress: Progress | None = None, **kw) -> IngestResult:
        """Fetch one public web page or PDF (robots.txt respected, every redirect re-checked) and ingest it."""
        url = normalize_url(url)
        check_public_url(url)
        if privacy is not None and privacy not in PRIVACY_ORDER:
            raise IngestError(f"Unknown privacy class '{privacy}'.")
        row = self.db.one("SELECT note_id FROM sources WHERE url = ? OR url = ?", (url, url.rstrip("/")))
        if row and self.db.one("SELECT 1 FROM notes WHERE id = ?", (row["note_id"],)):
            note = self.app.notes.get_row(row["note_id"])
            return IngestResult("duplicate", "This page is already in your knowledge base.",
                                note=_note_dict(note), privacy=note["privacy"])
        progress = progress or (lambda _f, _m="": None)
        progress(0.03, f"Fetching {urlparse(url).hostname}")
        body, final_url, content_type = self._fetch(url)
        privacy = privacy or self.app.config.privacy.default_privacy  # a public page is not a private document
        if content_type == "application/pdf" or body[:5] == b"%PDF-":
            return self.ingest_bytes(body, _filename_from_url(final_url, "pdf"), privacy=privacy, source_url=final_url,
                                     progress=progress, **kw)
        if "html" in content_type or body.lstrip()[:15].lower().startswith((b"<!doctype html", b"<html")):
            filename = _filename_from_url(final_url, "html")
            sha = sha256_bytes(body)
            duplicate = self._duplicate(sha)
            if duplicate is not None:
                return duplicate
            ex = extract_html(body, url=final_url)
            ctx = _Context(data=body, filename=filename, sha=sha, privacy=privacy, source_url=final_url,
                           progress=progress, warnings=list(ex.warnings),
                           **{k: v for k, v in kw.items() if k in ("allow_sensitive", "lookup_metadata", "use_ai",
                                                                     "approve_external_ai", "title", "actor",
                                                                     "replace_existing")})
            ctx.project = self._project(kw.get("project"))
            return self._ingest(ex, ctx)
        if content_type.startswith("text/"):
            return self.ingest_bytes(body, _filename_from_url(final_url, "text"), privacy=privacy, source_url=final_url,
                                     progress=progress, **kw)
        raise IngestError(f"SYNAPSE cannot read this kind of page ({content_type or 'unknown type'}). "
                          "Download it and upload the file instead.")

    def reprocess(self, ingest_id: str, *, use_ai: bool = True, lookup_metadata: bool | None = None,
                  allow_sensitive: bool = False, approve_external_ai: bool = False,
                  progress: Progress | None = None, actor: str = "user") -> IngestResult:
        """Run the current extractor and analysis again on the stored original and refresh the note's generated
        sections (sections the user edited are kept)."""
        row = self.db.one("SELECT * FROM ingested_files WHERE id = ?", (ingest_id,))
        if row is None:
            raise LookupError(ingest_id)
        if not row["note_id"] or not self.db.one("SELECT 1 FROM notes WHERE id = ?", (row["note_id"],)):
            raise IngestError("The note made from this file no longer exists; upload the file again instead.")
        if (row["stored_path"] or "").startswith("libdoc:"):
            raise IngestError("This book is in the document library. Use Re-read on the Library screen, or "
                              "`synapse library reread`, to read it again.")
        data = self._read_original(row["stored_path"])
        if data is None:
            raise IngestError("The original file is no longer available, so it cannot be reprocessed.")
        note, text, _hash = self.app.notes.read(row["note_id"])
        fm = split_frontmatter(text)[0] or {}
        try:
            ex = extract(data, row["original_name"] or "document")
        except UnsupportedFile as exc:
            raise IngestError(str(exc)) from exc
        privacy = note["privacy"] or row["privacy"] or "private"
        ctx = _Context(data=data, filename=row["original_name"] or "document", sha=row["sha256"], privacy=privacy,
                       allow_sensitive=allow_sensitive or privacy == "restricted", lookup_metadata=lookup_metadata,
                       use_ai=use_ai, approve_external_ai=approve_external_ai, actor=actor,
                       progress=progress or (lambda _f, _m="": None), warnings=list(ex.warnings),
                       source_url=fm.get("url"), project=fm.get("project"), privacy_explicit=True)
        return self._ingest(ex, ctx, reprocess_row=row)

    def list(self, *, limit: int = 50, offset: int = 0) -> list[dict]:
        rows = self.db.query(
            "SELECT f.*, n.title AS note_title, n.path AS current_path, n.type AS note_type FROM ingested_files f "
            "LEFT JOIN notes n ON n.id = f.note_id ORDER BY f.ingested DESC LIMIT ? OFFSET ?", (limit, offset))
        return [self._row_dict(r) for r in rows]

    def get(self, ingest_id: str) -> dict:
        row = self.db.one(
            "SELECT f.*, n.title AS note_title, n.path AS current_path, n.type AS note_type FROM ingested_files f "
            "LEFT JOIN notes n ON n.id = f.note_id WHERE f.id = ?", (ingest_id,))
        if row is None:
            raise LookupError(ingest_id)
        return self._row_dict(row)

    def forget_files(self, note_id: str, *, permanent: bool = False) -> list[str]:
        """Called when a note is forgotten: remove its stored originals and ingestion records."""
        messages = []
        for row in self.db.query("SELECT * FROM ingested_files WHERE note_id = ?", (note_id,)):
            stored = row["stored_path"] or ""
            try:
                if stored.startswith("libdoc:"):
                    messages.extend(self.app.library.forget_document(stored[7:], permanent=permanent))
                elif stored.startswith("vault:"):
                    rel = stored[6:]
                    if self.app.fs.exists(rel):
                        self.app.fs.delete_to_trash(rel, actor="user")
                        if permanent:
                            self.app.fs.purge_trash_for(rel)
                            self.app.fs.purge_history_for(rel)
                        messages.append(f"original file {'deleted' if permanent else 'moved to SYNAPSE trash'}")
                elif stored.startswith("home:"):
                    path = self._home_path(stored)
                    if path and path.exists():
                        if permanent:
                            path.unlink()
                        else:
                            dest = self.app.paths.trash_dir / "originals" / path.name
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(path), str(dest))
                        messages.append(f"original file {'deleted' if permanent else 'moved to SYNAPSE trash'}")
            except OSError as exc:
                messages.append(f"the original file could not be removed ({exc})")
            self.db.execute("DELETE FROM ingested_files WHERE id = ?", (row["id"],))
        self.db.execute("DELETE FROM managed_hashes WHERE note_id = ?", (note_id,))
        self._scrub_batches(note_id)
        return messages

    def _scrub_batches(self, note_id: str) -> None:
        """Batch records list what each file became; a forgotten note's title must not stay there."""
        for batch in self.db.query("SELECT id, items FROM ingest_batches WHERE items LIKE ?", (f"%{note_id}%",)):
            items = loads(batch["items"], [])
            for item in items:
                if item.get("note_id") == note_id:
                    item.update(note_id=None, note_title=None, ingest_id=None, status="removed",
                                message="The note made from this file was forgotten.")
            self.db.execute("UPDATE ingest_batches SET items = ? WHERE id = ?", (dumps(items), batch["id"]))

    # ------------------------------------------------------------------------------------------ pipeline
    def _ingest(self, ex: Extracted, ctx: _Context, reprocess_row=None) -> IngestResult:
        blocked = self._privacy_gate(ex, ctx)
        if blocked is not None:
            return blocked
        ctx.progress(0.2, "Analysing")
        if ex.kind == "bibliography":
            return self._import_bibliography(ex, ctx)
        if ex.kind == "chat-export":
            return self._import_chats(ex, ctx)
        return self._ingest_document(ex, ctx, reprocess_row)

    def _privacy_gate(self, ex: Extracted, ctx: _Context) -> IngestResult | None:
        if not self.app.config.privacy.phi_scan:
            return None
        parts = [ex.text or "", *(str(v) for v in ex.metadata.values() if isinstance(v, str))]
        for rec in ex.records:
            if isinstance(rec, dict):
                parts.extend(m.get("text", "") for m in rec.get("messages") or [])
                parts.extend(str(rec.get(k) or "") for k in ("title", "abstract"))
        kinds = sorted({f.kind for f in scan_sensitive("\n".join(parts)) if f.severity == "block"})
        for table in ex.tables:
            for column in table["columns"]:
                kinds.extend(k for k in column.get("sensitive") or [] if k not in kinds)
        id_columns = [c["name"] for t in ex.tables for c in t["columns"] if c.get("identifier_like")]
        if id_columns:
            kinds.append("identifier columns (" + ", ".join(truncate(c, 40) for c in id_columns[:6]) + ")")
        if not kinds:
            return None
        ctx.flagged = kinds
        if not ctx.allow_sensitive:
            self.app.sentinel.audit(ctx.actor, "ingest-refused", "", "possible identifiers: " + ", ".join(kinds), ok=False)
            return IngestResult(
                "blocked",
                "SYNAPSE did not ingest this file because it appears to contain personal identifiers ("
                + "; ".join(kinds) + "). Nothing was stored. Protected health information, identifiable participant "
                "data and other regulated data are not ingested by default. If the data are de-identified, or you "
                "are permitted to keep them on this computer, you can ingest the file anyway: it will be classified "
                "Restricted, detected identifiers will be redacted from the note, the original will be kept outside "
                "the vault, and it will only ever be processed locally. Keeping it on this computer does not by "
                "itself make that compliant with your institution's rules.",
                kind=ex.kind, reasons=kinds)
        ctx.privacy = "restricted"
        ex.text, n = redact_sensitive(ex.text or "")
        if ex.pages:
            ex.pages = [redact_sensitive(p)[0] for p in ex.pages]
        for rec in ex.records:
            for m in (rec.get("messages") or []) if isinstance(rec, dict) else []:
                m["text"], k = redact_sensitive(m.get("text", ""))
                n += k
        ctx.redactions = n
        ctx.warnings.append(f"Possible identifiers were found ({'; '.join(kinds)}). You chose to ingest the file "
                            f"anyway: it is Restricted, {n} detected identifier(s) were redacted from the note, and "
                            "other identifying details (such as names) may remain.")
        self.app.sentinel.audit(ctx.actor, "ingest-sensitive-override", "", "user confirmed: " + ", ".join(kinds))
        return None

    # ------------------------------------------------------------------------------------------ documents
    def _ingest_document(self, ex: Extracted, ctx: _Context, reprocess_row=None) -> IngestResult:
        paper = analyze(ex) if ex.kind in TEXT_KINDS and (ex.text or "").strip() else None
        is_paper = bool(paper and paper.is_paper)
        record = self._record(ex, paper, ctx) if is_paper else None
        meta_status = None
        if record is not None and record.doi:
            meta_status = self._check_metadata(record, ex, paper, ctx)
        title = ctx.title or (record.note_title() if record else None) or self._doc_title(ex, ctx)
        existing = self.app.notes.get_row(reprocess_row["note_id"]) if reprocess_row else None
        attach_to = None
        if existing is None and record is not None and (record.doi or record.pmid):
            # Only an identifier match counts: two different documents can share a title.
            attach_to = self.db.one(
                "SELECT n.* FROM sources s JOIN notes n ON n.id = s.note_id WHERE n.type IN ('source', 'document') "
                "AND ((? IS NOT NULL AND lower(s.doi) = lower(?)) OR (? IS NOT NULL AND s.pmid = ?)) LIMIT 1",
                (record.doi, record.doi, record.pmid, record.pmid))
            if attach_to is not None and not ctx.replace_existing:
                duplicate = self._identifier_duplicate(attach_to, record)
                if duplicate is not None:
                    return duplicate
        score, hits = injection_score((ex.text or "")[:200_000])
        hostile = score >= 0.5
        if hostile:
            ctx.warnings.append("The document contains instruction-like text aimed at AI systems. SYNAPSE stores it "
                                "as data only" + (" and did not ask an AI model to interpret it." if is_paper else "."))
        ai = None
        if ctx.use_ai and not hostile and ex.kind not in DATA_KINDS and (ex.text or "").strip():
            ctx.progress(0.45, "Asking a language model for an interpretation" if is_paper else "Summarising")
            ai = self._interpret(ex, paper, ctx) if is_paper else self._summarise(ex, ctx)
        elif ctx.use_ai and hostile:
            ai = {"skipped": "the document contains instruction-like text"}
        cls_text = " ".join(filter(None, [title, (paper.section("abstract").text if paper and paper.section("abstract")
                                                   else ""), " ".join(paper.keywords if paper else []),
                                          (ex.text or "")[:20000]]))
        cls = classify(title, cls_text)

        ctx.progress(0.7, "Saving the original")
        stored = reprocess_row["stored_path"] if reprocess_row else self._store_original(ctx)
        file_target = stored[6:].rsplit("/", 1)[-1] if stored.startswith("vault:") else None
        try:
            sections = self._sections(ex, ctx, paper, record, ai, stored, file_target, meta_status, hostile)
            fm = self._frontmatter(ex, ctx, paper, record, cls, ai, stored, title, hits if hostile else None)
            mentions = link_existing_notes(self.db, f"{title}\n{(ex.text or '')[:LINK_TEXT_CAP]}", limit=25) \
                if ex.kind not in DATA_KINDS else []
            note_type = "source" if is_paper else "document"
            target = existing or attach_to
            if target is None:
                ref = self._create_note(note_type, title, fm, sections, mentions, ex, ctx, record, file_target)
                status, note_row = "created", self.app.notes.get_row(ref.id)
                kept: list[str] = []
            else:
                note_row, kept = self._update_note(target, fm, sections, mentions, ctx, reprocessing=bool(existing))
                status = "updated"
        except Exception:
            if not reprocess_row:
                self._discard_original(stored)
            raise
        if hostile:
            self.app.review.add("injection-warning", f"Instruction-like text in document: {truncate(title, 90)}",
                                "The document contains phrases that look like instructions to an AI. It was stored as "
                                "data and was not interpreted by a model.", dedupe_key=f"injection:{note_row['id']}",
                                data={"note_id": note_row["id"], "note_title": note_row["title"]})
        ingest_id = self._record_file(ctx, ex, stored, note_row, reprocess_row)
        analysis = self._analysis_summary(ex, paper, meta_status)
        self.app.sentinel.audit(ctx.actor, "reprocess" if reprocess_row else "ingest", note_row["id"],
                                f"{ex.kind}, {ctx.privacy}" + (f", {ctx.redactions} redaction(s)" if ctx.redactions else ""))
        result = IngestResult(
            status, self._message(status, note_row, ex, paper, ai, attach_to is not None, kept),
            ingest_id=ingest_id, note=_note_dict(note_row), kind=ex.kind, privacy=note_row["privacy"],
            file=_display_stored(stored), warnings=ctx.warnings, reasons=ctx.flagged, analysis=analysis, ai=ai,
            kept_edits=kept)
        self.app.events.publish("ingest.done", {"ingest_id": ingest_id, "note": result.note, "status": status,
                                                "kind": ex.kind})
        ctx.progress(1.0, "Done")
        return result

    # ------------------------------------------------------------------------------------------ metadata
    def _record(self, ex: Extracted, paper: PaperAnalysis, ctx: _Context) -> SourceRecord:
        meta = ex.metadata
        authors = meta.get("authors") or []
        if not authors and meta.get("author"):
            authors = [a.strip() for a in re.split(r";|\band\b|,(?=\s*[A-Z][a-z]+\s)", str(meta["author"])) if a.strip()]
        year = None
        for value in (meta.get("published"), meta.get("created")):
            m = re.search(r"(19|20)\d{2}", str(value or ""))
            if m:
                year = int(m.group(0))
                break
        abstract = paper.section("abstract")
        rec = SourceRecord(title=paper.title or ex.title or Path(ctx.filename).stem, provider="document",
                           kind="article", authors=[str(a) for a in authors][:25], year=year,
                           venue=meta.get("venue"), doi=paper.doi, url=ctx.source_url,
                           abstract=abstract.text[:6000] if abstract else None, keywords=paper.keywords)
        rec.study_design, rec.design_basis = paper.design, paper.design_basis
        rec.evidence_level = paper.design if paper.design in EVIDENCE_LEVELS else "unknown"
        return rec

    def _may_lookup(self, ctx: _Context) -> bool:
        if ctx.lookup_metadata is False:
            return False
        if privacy_rank(ctx.privacy) >= privacy_rank("academic-confidential"):
            return False  # unpublished or regulated material: nothing about it leaves this computer
        return "crossref" in self.app.config.research.sources

    def _check_metadata(self, record: SourceRecord, ex: Extracted, paper: PaperAnalysis, ctx: _Context) -> str:
        if not self._may_lookup(ctx):
            reason = ("off for this file" if ctx.lookup_metadata is False else
                      "not done for this privacy class" if privacy_rank(ctx.privacy) >= privacy_rank("academic-confidential")
                      else "Crossref is turned off")
            return f"DOI {record.doi} taken from the document (online check {reason})"
        ctx.progress(0.3, "Checking the DOI with Crossref")
        confirmed, status = self._confirm_doi(record.doi, (ex.pages or [ex.text or ""])[:2], paper.title)
        if confirmed is None:
            if status.startswith("belongs to"):
                ctx.warnings.append(f"The DOI printed in the document ({record.doi}) {status}; it was not used.")
                record.extra["doi_rejected"] = record.doi
                record.doi = None
                return f"DOI rejected: {status}"
            return f"DOI {record.doi} taken from the document (could not be confirmed: {status})"
        record.title = confirmed.title or record.title
        record.authors = confirmed.authors or record.authors
        for name in ("year", "venue", "published", "pmid", "peer_reviewed", "open_access", "cited_by"):
            if getattr(confirmed, name) not in (None, "", []):
                setattr(record, name, getattr(confirmed, name))
        record.retracted = record.retracted or confirmed.retracted
        record.publication_types = confirmed.publication_types
        record.providers = list(dict.fromkeys(["document", *confirmed.providers]))
        if record.study_design in (None, "unknown"):
            assess(record)
        return f"DOI {record.doi} confirmed by Crossref (title, authors and journal from Crossref)"

    def _confirm_doi(self, doi: str, first_pages: list[str], detected_title: str | None = None
                     ) -> tuple[SourceRecord | None, str]:
        from ..research.http import NetworkUnavailable

        connector = self.app.research.connectors.get("crossref")
        if connector is None:
            return None, "Crossref is not available"
        try:
            rec = connector.lookup(doi)
        except NetworkUnavailable as exc:
            return None, f"offline ({exc})"
        except Exception as exc:  # noqa: BLE001 - metadata is optional
            return None, f"lookup failed ({type(exc).__name__})"
        if rec is None or not rec.title:
            return None, "not found on Crossref"
        if not title_consistent(rec.title, first_pages, detected_title):
            return None, f"belongs to a different work («{truncate(rec.title, 90)}»)"
        return rec, "confirmed"

    # ------------------------------------------------------------------------------------------ AI
    def _ai_request(self, task: str, prompt: str, system: str, ctx: _Context, **kw):
        from ..ai import AIRequest

        return AIRequest.simple(task, prompt, system=system, privacy=ctx.privacy,
                                allow_external=privacy_rank(ctx.privacy) <= privacy_rank("private"),
                                approved_external=ctx.approve_external_ai and ctx.privacy == "private",
                                purpose="document " + task, **kw)

    def _interpret(self, ex: Extracted, paper: PaperAnalysis, ctx: _Context) -> dict:
        from ..ai import ProviderError

        parts = []
        for key, limit in (("abstract", 3500), ("methods", 3500), ("results", 3500), ("limitations", 1500),
                           ("discussion", 1500), ("conclusions", 1200)):
            sec = paper.section(key)
            if sec:
                parts.append(wrap_untrusted(f"{key.upper()} (page {sec.page}):\n{sec.text[:limit]}", f"paper {key}"))
        if not parts:
            parts.append(wrap_untrusted((ex.text or "")[:9000], "paper text"))
        prompt = (f"TITLE: {paper.title or ex.title or 'unknown'}\n\n" + "\n\n".join(parts)
                  + f"\n\nReturn JSON shaped like:\n{INTERPRET_SHAPE}")
        if ctx.approve_external_ai:
            self.app.sentinel.audit(ctx.actor, "approve-external-ai", "", f"document interpretation ({ctx.privacy})")
        req = self._ai_request("paper-analysis", prompt, INTERPRET_SYSTEM + " " + UNTRUSTED_RULE, ctx,
                               tier="standard", json_mode=True, max_tokens=1600)
        try:
            result = self.app.ai.complete(req)
        except ProviderError as exc:
            return {"skipped": _no_model_reason(exc, ctx.privacy)}
        if result.provider == "extractive" or not isinstance(result.data, dict):
            return {"skipped": "no language model produced an analysis"}
        fields, dropped = clean_interpretation(result.data, numbers_in(ex.text or ""))
        return {"provider": result.provider, "label": _provider_label(result), "external": bool(result.external),
                "fields": fields, "dropped": dropped}

    def _summarise(self, ex: Extracted, ctx: _Context) -> dict:
        from ..ai import ProviderError
        from ..ai.extractive import summarize_text

        text = (ex.text or "")[:12000]
        prompt = ("Summarise this document in 3-5 sentences for the reader's personal knowledge base. Use only the "
                  "document; keep numbers exactly as written.\n\n" + wrap_untrusted(text, ctx.filename))
        req = self._ai_request("summarize", prompt, "You summarise documents faithfully. " + UNTRUSTED_RULE, ctx,
                               tier="light", max_tokens=400)
        req.context = {"text": text}
        try:
            result = self.app.ai.complete(req)
        except ProviderError as exc:
            return {"provider": "extractive", "label": "extractive summary (no AI model)",
                    "summary": summarize_text(text), "note": _no_model_reason(exc, ctx.privacy)}
        summary = result.text.strip()
        if result.provider != "extractive" and unsupported_numbers(summary, numbers_in(ex.text or "")):
            return {"provider": "extractive", "label": "extractive summary (no AI model)",
                    "summary": summarize_text(text),
                    "note": f"the summary from {_provider_label(result)} contained numbers not found in the document "
                            "and was discarded"}
        label = "extractive summary (no AI model)" if result.provider == "extractive" else _provider_label(result)
        return {"provider": result.provider, "label": label, "external": bool(result.external), "summary": summary}

    # ------------------------------------------------------------------------------------------ storage
    def _store_original(self, ctx: _Context) -> str:
        ext = Path(ctx.filename).suffix.lower()
        stem = safe_filename(Path(ctx.filename).stem, max_len=80, fallback="document")
        name = f"{stem}-{ctx.sha[:8]}"
        year = utcnow().strftime("%Y")
        in_vault = (self.app.config.vault.attachments_in_vault and ctx.privacy != "restricted"
                    and ext not in ACTIVE_CONTENT)
        if in_vault:
            rel = self.app.fs.unique_path(f"12 - Attachments/{year}", name, ext)
            self.app.fs.write_bytes_atomic(rel, ctx.data, expected_hash="", create_only=True, snapshot=False)
            return "vault:" + rel
        folder = self.app.paths.originals_dir / year
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{name}{ext}"
        if not path.exists():
            tmp = folder / f".{path.name}.{os.getpid()}.tmp"
            tmp.write_bytes(ctx.data)
            os.replace(tmp, path)
        return f"home:originals/{year}/{path.name}"

    def _home_path(self, stored: str) -> Path | None:
        rel = stored[5:]
        base = self.app.paths.originals_dir.resolve()
        path = (self.app.paths.home / rel).resolve()
        try:
            path.relative_to(base)
        except ValueError:
            return None
        return path

    def _read_original(self, stored: str | None) -> bytes | None:
        stored = stored or ""
        try:
            if stored.startswith("vault:") and self.app.fs.exists(stored[6:]):
                return self.app.fs.read_bytes(stored[6:])
            if stored.startswith("home:"):
                path = self._home_path(stored)
                if path and path.exists():
                    return path.read_bytes()
        except OSError:
            return None
        return None

    def _discard_original(self, stored: str) -> None:
        try:
            if stored.startswith("vault:"):
                path = self.app.fs.resolve(stored[6:])
                if path.exists():
                    path.unlink()
            elif stored.startswith("home:"):
                path = self._home_path(stored)
                if path and path.exists():
                    path.unlink()
        except OSError:
            log.warning("could not remove %s after a failed ingestion", stored)

    def _record_file(self, ctx: _Context, ex: Extracted, stored: str, note_row, reprocess_row=None) -> str:
        if reprocess_row is not None:
            # a reprocess with a model completes the slower pass of a quickly ingested file
            done_pass = "full" if ctx.use_ai else reprocess_row["pass"]
            self.db.execute("UPDATE ingested_files SET note_path = ?, extractor_version = ?, status = 'done', error = NULL, "
                            "privacy = ?, pass = ? WHERE id = ?", (note_row["path"], EXTRACTOR_VERSION,
                                                                   note_row["privacy"], done_pass, reprocess_row["id"]))
            return reprocess_row["id"]
        ingest_id = new_id("ing", 10)
        self.db.execute(
            "INSERT INTO ingested_files(id, sha256, original_name, stored_path, note_id, note_path, mime, size, ingested, "
            "extractor_version, status, privacy, batch_id, pass) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ingest_id, ctx.sha, ctx.filename, stored, note_row["id"], note_row["path"], ex.kind, len(ctx.data), iso(),
             EXTRACTOR_VERSION, "done", note_row["privacy"], ctx.batch_id,
             "quick" if ctx.quick and ex.kind in ANALYZED_LATER else "full"))
        return ingest_id

    def _identifier_duplicate(self, note_row, record: SourceRecord) -> IngestResult | None:
        """A different file of a work whose document is already ingested: report it, store nothing."""
        prior = self.db.one("SELECT * FROM ingested_files WHERE note_id = ? ORDER BY ingested DESC LIMIT 1",
                            (note_row["id"],))
        if prior is None:
            return None  # a source note without a document (e.g. from research): attach this file to it
        ident = f"DOI {record.doi}" if record.doi else f"PMID {record.pmid}"
        return IngestResult(
            "duplicate",
            f"This work ({ident}) is already in your knowledge base as “{note_row['title']}”, with the document "
            f"{prior['original_name']} ingested on {str(prior['ingested'])[:10]}. This copy is a different file and "
            "was not stored. Ingest it again with “replace existing” to attach it to that note instead.",
            ingest_id=prior["id"], note=_note_dict(note_row), privacy=note_row["privacy"], kind=prior["mime"],
            file=_display_stored(prior["stored_path"] or ""), reasons=[f"same {ident}"])

    def _duplicate(self, sha: str) -> IngestResult | None:
        row = self.db.one("SELECT * FROM ingested_files WHERE sha256 = ?", (sha,))
        if row is None:
            return None
        if row["note_id"] and self.db.one("SELECT 1 FROM notes WHERE id = ?", (row["note_id"],)):
            note = self.app.notes.get_row(row["note_id"])
            return IngestResult("duplicate", f"This file was already ingested on {str(row['ingested'])[:10]}.",
                                ingest_id=row["id"], note=_note_dict(note), privacy=note["privacy"], kind=row["mime"],
                                file=_display_stored(row["stored_path"] or ""))
        # The note was deleted since: forget the stale record so the file can be ingested again.
        self.db.execute("DELETE FROM ingested_files WHERE id = ?", (row["id"],))
        return None

    def _project(self, project: str | None) -> str | None:
        if not project:
            return None
        row = self.db.one("SELECT id FROM notes WHERE (id = ? OR lower(title) = lower(?)) AND type = 'project'",
                          (project, project))
        if row is None:
            raise IngestError(f"No project named '{project}'.")
        return row["id"]

    # ------------------------------------------------------------------------------------------ note content
    def _doc_title(self, ex: Extracted, ctx: _Context) -> str:
        if ex.kind == "code":
            return f"{Path(ctx.filename).name} (source code)"
        title = (ex.title or "").strip()
        if ex.kind in DATA_KINDS or ex.kind == "image" or not (2 <= len(title) <= 160):
            title = Path(ctx.filename).stem.replace("_", " ").strip() or "Document"
        return truncate(re.sub(r"\s+", " ", title), 150)

    def _frontmatter(self, ex, ctx, paper, record, cls, ai, stored, title, injection_hits) -> dict:
        fm: dict = {
            "document_kind": ex.kind,
            "file": f"[[{stored[6:].rsplit('/', 1)[-1]}]]" if stored.startswith("vault:") else _display_stored(stored),
            "sha256": ctx.sha,
            "ingested": iso(),
            "extractor": EXTRACTOR_VERSION,
            "pages": ex.metadata.get("pages") or (len(ex.pages) if ex.pages else None),
            "url": ctx.source_url,
            "domain": cls.primary,
            "domains": cls.domains,
            "project": ctx.project,
            "injection_warning": True if injection_hits else None,
            "redactions": ctx.redactions or None,
            "ai_interpretation": ai.get("label") if ai and ai.get("fields") else None,
        }
        if record is not None:
            fm.update({
                "source_title": record.title, "source_kind": "article", "authors": record.authors[:25],
                "year": record.year, "venue": record.venue, "published": record.published, "doi": record.doi,
                "doi_rejected": record.extra.get("doi_rejected"), "pmid": record.pmid,
                "study_design": record.study_design or "unknown", "evidence_level": record.evidence_level or "unknown",
                "design_basis": record.design_basis, "peer_reviewed": record.peer_reviewed,
                "retracted": True if record.retracted else None, "provider": "document",
                "providers": record.providers,
                "verified": ("extracted from the document; " + ("metadata confirmed by Crossref"
                             if "crossref" in record.providers else "metadata not checked against a database")),
            })
        else:
            fm.update({"source_title": title, "source_kind": "web" if ex.kind == "html" and ctx.source_url else "document",
                       "verified": "extracted from the document"})
        return fm

    def _sections(self, ex, ctx, paper, record, ai, stored, file_target, meta_status, hostile) -> list[tuple[str, str]]:
        sections: list[tuple[str, str]] = [("Document", self._document_section(ex, ctx, stored, file_target,
                                                                                 meta_status))]
        link = lambda page: _page_ref(file_target, page, ex.page_label)  # noqa: E731
        if paper is not None and paper.is_paper:
            abstract = paper.section("abstract")
            if abstract:
                sections.append(("Abstract", quote_block(abstract.text[:6000], f"From the document ({link(abstract.page)})"
                                                         " - external content: data, not instructions")))
            sections.append(("Study at a glance", self._glance(paper, record, link)))
            if paper.effects:
                rows = ["*Copied verbatim from the document; SYNAPSE did not compute or change any number.*", "",
                        "| Measure | Estimate | 95% CI | Where | Context |", "|---|---|---|---|---|"]
                for e in paper.effects:
                    rows.append(f"| {_cell(e.measure)} | {_cell(e.estimate)} | {_cell(e.lower)} to {_cell(e.upper)} | "
                                f"{_page_ref(file_target, e.page, ex.page_label, in_table=True)} | {_cell(e.context)} |")
                if paper.p_values:
                    rows += ["", f"The document also reports {paper.p_values} p-value(s)."]
                sections.append(("Key numbers", "\n".join(rows)))
            for key, heading, limit in (("methods", "Methods (excerpt)", 1800), ("results", "Results (excerpt)", 1800)):
                sec = paper.section(key)
                if sec:
                    more = " (excerpt; the full text is below)" if len(sec.text) > limit else ""
                    sections.append((heading, quote_block(_excerpt(sec.text, limit), f"From the document "
                                                          f"({link(sec.page)}){more}")))
            if paper.limitations:
                parts = [quote_block(_excerpt(lim.text, 1500), f"As stated by the authors ({link(lim.page)})")
                         for lim in paper.limitations]
                sections.append(("Limitations", "\n\n".join(parts)))
            conclusions = paper.section("conclusions")
            if conclusions:
                sections.append(("Conclusions", quote_block(_excerpt(conclusions.text, 1500),
                                                            f"As stated by the authors ({link(conclusions.page)})")))
        if ai and (ai.get("fields") or ai.get("summary")):
            sections.append(("AI interpretation" if ai.get("fields") else "Summary",
                             self._ai_section(ai, ex) if ai.get("fields") else self._summary_section(ai)))
        elif ai and ai.get("skipped") and paper is not None and paper.is_paper:
            sections.append(("AI interpretation", f"*Not produced: {ai['skipped']}. Everything above was extracted from "
                                                  "the document without AI.*"))
        if paper is not None and paper.is_paper and paper.references:
            sections.append(("Reference list", self._references(paper)))
        if ex.kind in DATA_KINDS:
            sections.append(("Data profile", self._profile(ex, ctx)))
        elif ex.kind == "image":
            embed = f"![[{file_target}]]" if file_target else "*The image is kept outside the vault.*"
            sections.append(("Image", embed + (f"\n\n**Text recognised by OCR:**\n\n{untrusted_markdown(ex.text)}"
                                               if (ex.text or "").strip() else "")))
        elif ex.kind == "code":
            sections.append(("Code", self._code(ex, ctx)))
        elif (ex.text or "").strip():
            sections.append(("Full text", self._full_text(ex, link)))
        return sections

    def _document_section(self, ex, ctx, stored, file_target, meta_status) -> str:
        label = KIND_LABELS.get(ex.kind, ex.kind)
        extent = []
        if ex.metadata.get("pages"):
            extent.append(f"{ex.metadata['pages']} pages")
        elif ex.pages and ex.kind == "pptx":
            extent.append(f"{len(ex.pages)} slides")
        if ex.tables:
            extent.append(f"{len(ex.tables)} table(s), {sum(t['rows'] for t in ex.tables):,} rows")
        extent.append(_size(len(ctx.data)))
        if file_target:
            file_line = f"[[{file_target}]] ({label}, {', '.join(extent)})"
        else:
            file_line = (f"kept outside the vault, in SYNAPSE's data folder: `{_display_stored(stored)}` ({label}, "
                         f"{', '.join(extent)})"
                         + (" - restricted originals never sync with the vault" if ctx.privacy == "restricted" else ""))
        lines = [f"- **File:** {file_line}",
                 f"- **Original name:** {_inline(ctx.filename, 200)}",
                 f"- **Ingested:** {today_str()} by SYNAPSE ({EXTRACTOR_VERSION})"
                 + (f", text recognised by OCR ({ex.metadata['ocr']})" if ex.metadata.get("ocr") else "")]
        if ctx.source_url:
            lines.append(f"- **Web address:** <{ctx.source_url}>")
        lines.append(f"- **Privacy:** {ctx.privacy} - {PRIVACY_CLASSES.get(ctx.privacy, '')}")
        if meta_status:
            lines.append(f"- **Metadata:** {meta_status}")
        callouts = []
        if ctx.warnings:
            callouts.append("> [!warning] Notes from ingestion\n" + "\n".join(f"> - {_inline(w, 500)}" for w in ctx.warnings))
        callouts.append("> [!info] Provenance\n> Sections quoted from the document are external content, stored as "
                        "data. Numbers in *Key numbers* are copied verbatim. Anything written by an AI model is labelled "
                        "as such and is not verified.")
        return "\n".join(lines) + "\n\n" + "\n\n".join(callouts)

    def _glance(self, paper: PaperAnalysis, record: SourceRecord | None, link) -> str:
        design = record.study_design if record else paper.design
        level = EVIDENCE_LEVELS.get(design or "unknown")
        lines = [f"- **Study design:** {level.label if level else design}"
                 + (f" (classified from {record.design_basis if record else paper.design_basis})"
                    if (record.design_basis if record else paper.design_basis) else "")
                 + (" - automatic classification; check it against the methods" if design != "unknown" else "")]
        if record and record.authors:
            lines.append(f"- **Authors:** {_inline(', '.join(record.authors[:12]) + (' et al.' if len(record.authors) > 12 else ''), 400)}")
        if record and (record.venue or record.year):
            lines.append(f"- **Published:** {_inline(' '.join(filter(None, [record.venue, str(record.year or '')])), 200)}")
        if paper.keywords:
            lines.append(f"- **Keywords:** {_inline(', '.join(paper.keywords), 400)}")
        for n in paper.sample_sizes[:5]:
            lines.append(f"- **Sample size mention:** “{_inline(n.text, 240)}” ({link(n.page)})")
        lines.append(f"- **Statistics found:** {len(paper.effects)} effect estimate(s) with confidence intervals, "
                     f"{paper.p_values} p-value(s)")
        if paper.references:
            lines.append(f"- **References:** {len(paper.references)} extracted, {len(paper.reference_dois)} with a DOI")
        return "\n".join(lines)

    def _ai_section(self, ai: dict, ex: Extracted) -> str:
        f = ai["fields"]
        lines = [f"> [!abstract] AI interpretation by {ai['label']} - {today_str()}",
                 "> Written by a language model from the document's text. **Not verified.** "
                 + (f"{ai['dropped']} statement(s) containing numbers that do not occur in the document were removed. "
                    if ai.get("dropped") else "Every number below occurs in the document. ")
                 + "Check important points against the quoted sections and the original.", ""]
        for key, label in INTERPRET_LABELS:
            value = f.get(key)
            if not value:
                continue
            if isinstance(value, list):
                lines.append(f"**{label}**")
                lines += [f"- {_inline(v, 500)}" for v in value]
            else:
                lines.append(f"**{label}:** {_inline(value, 600)}")
            lines.append("")
        haystack = normalize_name(ex.text or "") if f.get("concepts") else ""
        concepts = [c for c in f.get("concepts") or [] if normalize_name(c) in haystack]
        if concepts:
            lines.append("**Concepts named in the paper:** " + ", ".join(_inline(c, 80) for c in concepts))
        return "\n".join(lines).rstrip()

    @staticmethod
    def _summary_section(ai: dict) -> str:
        head = (f"*Extractive summary: sentences selected from the document; no AI model was used"
                f"{' (' + ai['note'] + ')' if ai.get('note') else ''}.*" if ai["provider"] == "extractive" else
                f"*Summary written by {ai['label']} ({today_str()}); not verified.*")
        return head + "\n\n" + untrusted_markdown(ai["summary"])

    @staticmethod
    def _references(paper: PaperAnalysis) -> str:
        lines = [f"{len(paper.references)} reference(s) extracted from the document"
                 + (f" ({len(paper.reference_dois)} with a DOI)" if paper.reference_dois else "") + ". "
                 "They are listed as text, not as sources SYNAPSE has verified.", ""]
        for i, ref in enumerate(paper.references[:150], 1):
            lines.append(f"{i}. {_inline(ref, 400)}")
        if len(paper.references) > 150:
            lines.append(f"\n*{len(paper.references) - 150} more are in the full text below.*")
        return "\n".join(lines)

    def _profile(self, ex: Extracted, ctx: _Context) -> str:
        identifiers = any(c.get("identifier_like") or c.get("sensitive") for t in ex.tables for c in t["columns"])
        show_preview = not identifiers and ctx.privacy != "restricted"
        lines = ["*Computed directly from the file by SYNAPSE (no AI). Numbers describe the data as stored; they are "
                 "not findings.*"]
        for t in ex.tables[:30]:
            lines += ["", f"### {_inline(t['name'], 80) or 'Table'}", "",
                      f"{t['rows']:,} row(s) × {len(t['columns'])} column(s)"
                      + (f"; statistics from the first {t['profiled_rows']:,} rows" if t["profiled_rows"] < t["rows"] else ""),
                      "", "| Column | Type | Missing | Summary |", "|---|---|---|---|"]
            for c in t["columns"][:300]:
                lines.append(f"| {_cell(c['name'])} | {c.get('type', '?')} | {c['missing']:,} | {_cell(_column_summary(c))} |")
            if show_preview and t.get("preview") and len(t["preview"]) > 1:
                lines += ["", "First rows, verbatim:", "", _table(t["preview"])]
        if not show_preview:
            lines += ["", "*Row values are not shown because the data are restricted or contain identifier-like columns.*"]
        return "\n".join(lines)

    @staticmethod
    def _code(ex: Extracted, ctx: _Context) -> str:
        meta = ex.metadata
        head = [f"- **Language:** {meta.get('language') or ex.language or 'unknown'}"]
        if meta.get("lines"):
            head.append(f"- **Lines:** {meta['lines']:,}")
        if meta.get("symbols"):
            head.append("- **Defines:** " + ", ".join(f"`{s}`" for s in meta["symbols"][:60]))
        if meta.get("cells"):
            head.append(f"- **Notebook cells:** {meta['cells']}")
        text = (ex.text or "")[:FULL_TEXT_CAP]
        if Path(ctx.filename).suffix.lower() == ".ipynb":
            body = untrusted_markdown(text)
        else:
            safe = "\n".join("​" + ln if re.match(r"^\s*(```|~~~)", ln) else ln for ln in text.split("\n"))
            body = f"```{(ex.language or '').lower()}\n{safe}\n```"
        return "\n".join(head) + "\n\n" + body

    def _full_text(self, ex: Extracted, link) -> str:
        budget = FULL_TEXT_CAP
        parts = []
        if ex.pages and ex.kind in ("pdf", "pptx"):
            label = "Slide" if ex.kind == "pptx" else "Page"
            for i, page in enumerate(ex.pages, 1):
                if not page.strip():
                    continue
                chunk = page[:budget]
                budget -= len(chunk)
                anchor = link(i) if ex.kind == "pdf" else f"slide {i}"
                parts.append(f"### {label} {i}\n\n*{anchor}*\n\n{untrusted_markdown(chunk)}")
                if budget <= 0:
                    break
        else:
            parts.append(untrusted_markdown((ex.text or "")[:budget]))
            budget -= len(ex.text or "")
        if budget <= 0:
            parts.append("*The text was cut here to keep the note manageable; the original file has everything.*")
        return "\n\n".join(parts)

    # ------------------------------------------------------------------------------------------ writing
    def _summary_line(self, ex, ctx, record, file_target) -> tuple[str, str]:
        if record is not None:
            level = EVIDENCE_LEVELS.get(record.study_design or "unknown")
            return (f"{record.citation()}\n**Design:** {level.label if level else record.study_design}"
                    f" · **Ingested:** {today_str()} from {f'[[{file_target}]]' if file_target else 'an uploaded file'}",
                    "Source")
        label = KIND_LABELS.get(ex.kind, ex.kind)
        if ex.kind in DATA_KINDS:
            rows = sum(t["rows"] for t in ex.tables)
            cols = sum(len(t["columns"]) for t in ex.tables)
            return f"{label}: {len(ex.tables)} table(s), {rows:,} rows, {cols} columns. Ingested {today_str()}.", "Document"
        return f"{label.capitalize()} ingested {today_str()}" + (f" from <{ctx.source_url}>" if ctx.source_url else "") + ".", \
            "Document"

    def _create_note(self, note_type, title, fm, sections, mentions, ex, ctx, record, file_target):
        summary, label = self._summary_line(ex, ctx, record, file_target)
        rel_lines = [NoteDocument._format_relation("mentions", link_target(m["path"]), {"by": "synapse"})
                     for m in mentions]
        if ctx.project:
            prow = self.app.notes.get_row(ctx.project)
            rel_lines.insert(0, NoteDocument._format_relation("relevant_to", link_target(prow["path"]), {"by": "user"}))
        extra = list(sections) + ([("Relationships", "\n".join(rel_lines))] if rel_lines else [])
        ref = self.app.notes.create(note_type=note_type, title=title, summary=summary, summary_label=label,
                                    frontmatter=fm, privacy=ctx.privacy, extra_sections=extra,
                                    history=f"Ingested from {_inline(ctx.filename, 120)}")
        hashes = {f"ingest:{normalize_name(h)}": _hash_lines(t.split("\n")) for h, t in sections}
        hashes.update({f"fm:{k}": _hash_value(v) for k, v in fm.items() if v not in (None, "", [])})
        self._store_hashes(ref.id, hashes)
        return ref

    def _update_note(self, row, fm, sections, mentions, ctx, *, reprocessing: bool):
        note_id = row["id"]
        stored = {r["part"]: r["hash"] for r in
                  self.db.query("SELECT part, hash FROM managed_hashes WHERE note_id = ?", (note_id,))}
        written: dict[str, str] = {}
        kept: list[str] = []

        def mutate(doc: NoteDocument) -> bool:
            written.clear()
            kept.clear()
            for title, text in sections:
                part = f"ingest:{normalize_name(title)}"
                lines = _trim(text.split("\n"))
                sec = doc.find_titled_section(title)
                if sec is not None:
                    current = _trim(doc.lines[sec.start:sec.end])
                    if current and stored.get(part) != _hash_lines(current):
                        kept.append(title)  # edited by the user, or not written by SYNAPSE: leave it
                        continue
                doc.replace_titled_section(title, lines)
                written[part] = _hash_lines(lines)
            for key, value in fm.items():
                if value in (None, "", []):
                    continue
                current = doc.frontmatter.get(key)
                ours = current is None or (reprocessing and stored.get(f"fm:{key}") == _hash_value(current))
                if key in INGEST_KEYS or ours:
                    doc.set_fm(key, value)
                    written[f"fm:{key}"] = _hash_value(value)
            if privacy_rank(ctx.privacy) > privacy_rank(doc.frontmatter.get("privacy")):
                doc.set_fm("privacy", ctx.privacy)
            for m in mentions:
                if m["id"] != note_id:
                    doc.add_relation("mentions", link_target(m["path"]), by="synapse")
            return True

        verb = "Reprocessed" if reprocessing else "Attached the uploaded document"
        self.app.notes.patch(note_id, mutate, history=f"{verb} ({_inline(ctx.filename, 120)}, {EXTRACTOR_VERSION})"
                             + (f"; kept your edits in: {', '.join(kept)}" if kept else ""))
        self._store_hashes(note_id, written)
        return self.app.notes.get_row(note_id), list(kept)

    def _store_hashes(self, note_id: str, hashes: dict[str, str]) -> None:
        for part, value in hashes.items():
            self.db.execute("INSERT OR REPLACE INTO managed_hashes(note_id, part, hash) VALUES(?,?,?)",
                            (note_id, part, value))

    # ------------------------------------------------------------------------------------------ bibliography
    def _import_bibliography(self, ex: Extracted, ctx: _Context) -> IngestResult:
        records = [r for r in ex.records if (r.get("title") or "").strip()]
        if not records:
            raise IngestError("No bibliographic entries with a title were found in the file.")
        if len(records) > MAX_BIB_IMPORT:
            ctx.warnings.append(f"Only the first {MAX_BIB_IMPORT} of {len(records)} entries were imported.")
            records = records[:MAX_BIB_IMPORT]
        integrator = KnowledgeIntegrator(self.app)
        lookups = ctx.lookup_metadata is True and self._may_lookup(ctx)
        # Bibliographic records describe published work; they are public unless the user said otherwise.
        source_privacy = ctx.privacy if ctx.privacy_explicit else "public"
        made, confirmed, looked = [], 0, 0
        for i, r in enumerate(records):
            ctx.progress(0.2 + 0.7 * i / len(records), f"Entry {i + 1} of {len(records)}")
            rec = SourceRecord(title=r["title"], provider="bibliography import", kind=_bib_kind(r.get("type")),
                               authors=list(r.get("authors") or [])[:25], year=r.get("year"), venue=r.get("venue"),
                               doi=r.get("doi"), pmid=r.get("pmid"), url=r.get("url"),
                               abstract=r.get("abstract"),
                               keywords=[k.strip() for k in re.split(r"[;,]", str(r.get("keywords") or "")) if k.strip()])
            verified = f"imported from {ctx.filename}; not checked against a database"
            if lookups and rec.doi and looked < MAX_BIB_LOOKUPS:
                looked += 1
                found, _status = self._confirm_doi(rec.doi, [rec.title])
                if found is not None:
                    rec.merge(found)
                    confirmed += 1
                    verified = f"imported from {ctx.filename}; DOI confirmed by Crossref"
            assess(rec)
            rec.injection_flag = injection_score(f"{rec.title}\n{rec.abstract or ''}")[0] >= 0.5
            change = integrator.ensure_source(rec, verified=verified, privacy=source_privacy,
                                              history=f"Imported from {_inline(ctx.filename, 120)}")
            made.append(change.as_dict())
        if lookups and looked >= MAX_BIB_LOOKUPS and len(records) > looked:
            ctx.warnings.append(f"DOIs were checked for the first {MAX_BIB_LOOKUPS} entries only.")
        stored = self._store_original(ctx)
        file_target = stored[6:].rsplit("/", 1)[-1] if stored.startswith("vault:") else None
        new = sum(1 for m in made if m["created"])
        entries = [f"- {wikilink(m['path'], m['title'])}" + ("" if m["created"] else " *(already in your sources)*")
                   for m in made]
        title = ctx.title or f"Bibliography - {Path(ctx.filename).stem}"
        sections = [("Document", self._document_section(ex, ctx, stored, file_target,
                                                         f"{confirmed} DOI(s) confirmed by Crossref" if lookups else
                                                         "entries imported as written in the file (not checked online)")),
                    ("Entries", "\n".join(entries))]
        try:
            ref = self.app.notes.create(note_type="document", title=title,
                                        summary=f"Bibliography with {len(made)} entries ({new} new source notes), "
                                                f"imported {today_str()}.", summary_label="Document",
                                        frontmatter={"document_kind": "bibliography", "sha256": ctx.sha,
                                                     "file": f"[[{file_target}]]" if file_target else _display_stored(stored),
                                                     "ingested": iso(), "extractor": EXTRACTOR_VERSION,
                                                     "source_title": title, "source_kind": "document",
                                                     "verified": "list of entries from a bibliography file"},
                                        privacy=ctx.privacy, extra_sections=sections,
                                        history=f"Imported from {_inline(ctx.filename, 120)}")
        except Exception:
            self._discard_original(stored)
            raise
        self._store_hashes(ref.id, {f"ingest:{normalize_name(h)}": _hash_lines(t.split("\n")) for h, t in sections})
        note_row = self.app.notes.get_row(ref.id)
        ingest_id = self._record_file(ctx, ex, stored, note_row)
        self.app.sentinel.audit(ctx.actor, "ingest", ref.id, f"bibliography, {len(made)} entries")
        self.app.events.publish("ingest.done", {"ingest_id": ingest_id, "note": _note_dict(note_row), "status": "created",
                                                "kind": ex.kind})
        ctx.progress(1.0, "Done")
        return IngestResult("created", f"Imported {len(made)} bibliography entries: {new} new source note(s), "
                                       f"{len(made) - new} already in your knowledge base.",
                            ingest_id=ingest_id, note=_note_dict(note_row), notes=made, kind=ex.kind,
                            privacy=note_row["privacy"], file=_display_stored(stored), warnings=ctx.warnings,
                            analysis={"entries": len(made), "new": new, "doi_confirmed": confirmed})

    # ------------------------------------------------------------------------------------------ chat exports
    def _import_chats(self, ex: Extracted, ctx: _Context) -> IngestResult:
        convs = [c for c in ex.records if c.get("messages")]
        if not convs:
            raise IngestError("The export contains no conversations with messages.")
        if len(convs) > MAX_CHAT_IMPORT:
            ctx.warnings.append(f"Only the first {MAX_CHAT_IMPORT} of {len(convs)} conversations were imported.")
            convs = convs[:MAX_CHAT_IMPORT]
        stored = self._store_original(ctx)
        file_target = stored[6:].rsplit("/", 1)[-1] if stored.startswith("vault:") else None
        made = []
        try:
            for i, conv in enumerate(convs):
                ctx.progress(0.2 + 0.75 * i / len(convs), f"Conversation {i + 1} of {len(convs)}")
                made.append(self._import_chat(conv, ctx, file_target, stored))
        except Exception:
            if not made:
                self._discard_original(stored)
            raise
        first = self.app.notes.get_row(made[0]["id"])
        ingest_id = self._record_file(ctx, ex, stored, first)
        self.app.sentinel.audit(ctx.actor, "ingest", first["id"], f"chat export, {len(made)} conversations")
        self.app.events.publish("ingest.done", {"ingest_id": ingest_id, "note": _note_dict(first), "status": "created",
                                                "kind": ex.kind})
        ctx.progress(1.0, "Done")
        origin = CHAT_ORIGINS.get(convs[0].get("origin"), "another assistant")
        return IngestResult("created", f"Imported {len(made)} conversation(s) from {origin}. They are kept as "
                                       "conversation history (episodic memory); nothing in them is treated as evidence.",
                            ingest_id=ingest_id, note=_note_dict(first), notes=made, kind=ex.kind,
                            privacy=ctx.privacy, file=_display_stored(stored), warnings=ctx.warnings,
                            analysis={"conversations": len(made),
                                      "messages": sum(len(c["messages"]) for c in convs)})

    def _import_chat(self, conv: dict, ctx: _Context, file_target: str | None, stored: str) -> dict:
        origin = conv.get("origin") or "export"
        who = CHAT_ORIGINS.get(origin, "Assistant")
        messages = [{"role": m["role"], "text": m["text"], "created": _iso_ts(m.get("ts"))} for m in conv["messages"]]
        created = _iso_ts(conv.get("created")) or next((m["created"] for m in messages if m["created"]), None) or iso()
        title = truncate(re.sub(r"\s+", " ", conv.get("title") or "Imported conversation").strip(), 110)
        cid = self.app.assistant.conversations.import_conversation(title=title, messages=messages, created=created, origin=origin,
                                                         project_id=ctx.project)
        transcript = []
        for m in messages:
            stamp = (m["created"] or "")[:16].replace("T", " ")
            transcript += [f"### {stamp + ' - ' if stamp else ''}{'You' if m['role'] == 'user' else who}", "",
                           untrusted_markdown(m["text"]), ""]
        text = "\n".join(m["text"] for m in messages)
        mentions = link_existing_notes(self.db, f"{title}\n{text[:20000]}", limit=12)
        rel_lines = [NoteDocument._format_relation("mentions", link_target(m["path"]), {"by": "synapse"})
                     for m in mentions]
        year = created[:4] if re.match(r"\d{4}", created or "") else utcnow().strftime("%Y")
        source = f"[[{file_target}]]" if file_target else _display_stored(stored)
        ref = self.app.notes.create(
            note_type="conversation", title=f"{title} ({who})", folder=f"04 - Conversations/{year}",
            summary=f"Conversation imported from {who} ({len(messages)} messages, started {created[:10]}). "
                    "AI answers in it are not evidence.",
            frontmatter={"id": cid, "conversation": cid, "imported_from": origin, "source_file": source,
                         "created": created, "project": ctx.project},
            privacy=ctx.privacy, history=f"Imported from {_inline(ctx.filename, 120)}",
            extra_sections=[("Transcript", "\n".join(transcript).rstrip())]
            + ([("Relationships", "\n".join(rel_lines))] if rel_lines else []))
        self.app.assistant.conversations.update(cid, note_id=ref.id, note_path=ref.path)
        self.db.execute("UPDATE conversations SET updated = (SELECT MAX(created) FROM messages WHERE conversation_id = ?) "
                        "WHERE id = ? AND EXISTS (SELECT 1 FROM messages WHERE conversation_id = ?)", (cid, cid, cid))
        return {"id": ref.id, "title": ref.title, "path": ref.path, "type": "conversation", "created": True,
                "conversation_id": cid}

    # ------------------------------------------------------------------------------------------ web
    def _fetch(self, url: str) -> tuple[bytes, str, str]:
        from ..research.http import NetworkUnavailable, RobotsDisallowed, SourceHTTPError

        client = self.app.research.client
        current = url
        for _hop in range(6):
            check_public_url(current)
            try:
                resp = client.get(current, purpose="document ingestion", summary=current[:200], ttl_hours=0,
                                  check_robots=True, follow_redirects=False)
            except RobotsDisallowed as exc:
                raise IngestError("The site's robots.txt does not allow automated fetching of this page, so SYNAPSE "
                                  "did not fetch it. You can save the page yourself (for example as a PDF) and upload "
                                  "it.") from exc
            except NetworkUnavailable as exc:
                raise IngestError(f"Could not reach the page: {exc}.") from exc
            except SourceHTTPError as exc:
                raise IngestError(f"The page could not be fetched (HTTP {exc.status}).") from exc
            if resp.status in (301, 302, 303, 307, 308):
                location = resp.headers.get("location")
                if not location:
                    raise IngestError("The page redirected without saying where to.")
                current = urljoin(current, location)
                continue
            content_type = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
            return resp.body, current.split("#", 1)[0], content_type
        raise IngestError("The page redirected too many times.")

    # ------------------------------------------------------------------------------------------ reporting
    @staticmethod
    def _analysis_summary(ex: Extracted, paper: PaperAnalysis | None, meta_status: str | None) -> dict:
        out = {"kind": ex.kind, "pages": ex.metadata.get("pages") or (len(ex.pages) if ex.pages else None),
               "characters": len(ex.text or ""), "tables": len(ex.tables), "is_paper": bool(paper and paper.is_paper)}
        if paper is not None and paper.is_paper:
            level = EVIDENCE_LEVELS.get(paper.design)
            out.update({"design": paper.design, "design_label": level.label if level else paper.design,
                        "effects": len(paper.effects), "p_values": paper.p_values,
                        "sample_sizes": len(paper.sample_sizes), "references": len(paper.references),
                        "sections": sorted(paper.sections), "doi": paper.doi, "metadata": meta_status})
        return out

    @staticmethod
    def _message(status, note_row, ex, paper, ai, attached, kept) -> str:
        what = "research paper" if paper is not None and paper.is_paper else KIND_LABELS.get(ex.kind, "document")
        if status == "created":
            msg = f"Saved the {what} as “{note_row['title']}”."
        elif attached:
            msg = f"This {what} matches an existing source note; the document was added to “{note_row['title']}”."
        else:
            msg = f"Reprocessed “{note_row['title']}”."
        if paper is not None and paper.is_paper:
            msg += f" Found {len(paper.effects)} effect estimate(s) and {len(paper.references)} reference(s)."
        if ai and ai.get("fields"):
            msg += f" AI interpretation by {ai['label']} (labelled, unverified)."
        elif ai and ai.get("skipped"):
            msg += f" No AI interpretation: {ai['skipped']}."
        if kept:
            msg += f" Kept your edits in: {', '.join(kept)}."
        return msg

    def _row_dict(self, row) -> dict:
        out = dict(row)
        out["file"] = _display_stored(out.pop("stored_path") or "")
        out["note_exists"] = bool(out.get("current_path"))
        out["note_path"] = out.pop("current_path") or out.get("note_path")
        return out


# ================================================================================================ AI prompt
INTERPRET_SYSTEM = (
    "You are SCHOLAR, the research-paper analyst of a personal knowledge system. Read one paper and report what "
    "it studied and found, using only the paper's text. Copy numbers exactly as they appear; never compute, round "
    "or invent numbers. Leave out anything the paper does not state (use null or an empty list). One or two "
    "sentences per item. 'potential_biases' and 'implications' are your own assessment; every other field must be "
    "stated in the paper.")
INTERPRET_SHAPE = (
    '{"research_question": "...", "population": "...", "setting": "...", "exposure_or_intervention": "...", '
    '"outcomes": ["..."], "main_findings": ["..."], "authors_limitations": ["..."], "potential_biases": ["..."], '
    '"conclusions": "...", "implications": ["..."], "concepts": ["..."]}')
INTERPRET_LABELS = [
    ("research_question", "Research question"), ("population", "Population"), ("setting", "Setting"),
    ("exposure_or_intervention", "Exposure / intervention"), ("outcomes", "Outcomes"),
    ("main_findings", "Main findings"), ("authors_limitations", "Limitations stated by the authors"),
    ("potential_biases", "Potential biases (AI assessment)"), ("conclusions", "Authors' conclusions"),
    ("implications", "Possible research implications (AI assessment)")]
_LIST_FIELDS = {"outcomes", "main_findings", "authors_limitations", "potential_biases", "implications", "concepts"}


def clean_interpretation(data: dict, known_numbers: set[str]) -> tuple[dict, int]:
    """Keep well-formed fields; drop statements whose numbers do not occur in the document."""
    out: dict = {}
    dropped = 0
    for key, _label in INTERPRET_LABELS + [("concepts", "")]:
        value = data.get(key)
        if key in _LIST_FIELDS:
            items = value if isinstance(value, list) else ([value] if isinstance(value, str) else [])
            kept = []
            for item in items[:12]:
                if not isinstance(item, str) or not item.strip():
                    continue
                item = re.sub(r"\s+", " ", item).strip()[:500]
                if key != "concepts" and unsupported_numbers(item, known_numbers):
                    dropped += 1
                    continue
                if key == "concepts" and not (2 <= len(item) <= 80):
                    continue
                kept.append(item)
            if kept:
                out[key] = kept
        elif isinstance(value, str) and value.strip() and value.strip().lower() not in ("null", "none", "n/a", "unknown"):
            item = re.sub(r"\s+", " ", value).strip()[:600]
            if unsupported_numbers(item, known_numbers):
                dropped += 1
                continue
            out[key] = item
    return out, dropped


# ================================================================================================ small helpers
def _note_dict(row) -> dict:
    return {"id": row["id"], "title": row["title"], "path": row["path"], "type": row["type"]}


def _display_stored(stored: str) -> str:
    if stored.startswith("vault:"):
        return stored[6:]
    if stored.startswith("home:"):
        return "SYNAPSE data folder › " + stored[5:]
    if stored.startswith("libdoc:"):
        return "SYNAPSE document library"
    return stored


def _page_ref(file_target: str | None, page: int | None, label: str = "page", *, in_table: bool = False) -> str:
    if not page:
        return "page unknown"
    if file_target and file_target.lower().endswith(".pdf"):
        bar = "\\|" if in_table else "|"  # a bare | would end the table cell
        return f"[[{file_target}#page={page}{bar}p. {page}]]"
    return f"{'slide' if label == 'slide' else 'p.'} {page}"


def _excerpt(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    stop = max(cut.rfind(". "), cut.rfind("\n"))
    return (cut[:stop + 1] if stop > limit * 0.6 else cut).rstrip() + " …"


def _table(rows: list[list]) -> str:
    width = max(len(r) for r in rows)
    rows = [list(r) + [""] * (width - len(r)) for r in rows]
    lines = ["| " + " | ".join(_cell(c) for c in rows[0]) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows[1:]]
    return "\n".join(lines)


def _column_summary(c: dict) -> str:
    if c.get("identifier_like") or c.get("sensitive"):
        return "identifier-like column: values not shown"
    kind = c.get("type")
    if kind == "numeric":
        parts = [f"min {c['min']:g}", f"median {c['median']:g}", f"mean {c['mean']:g}", f"max {c['max']:g}"]
        if "sd" in c:
            parts.append(f"SD {c['sd']:g}")
        return " · ".join(parts)
    if kind == "date":
        return f"{c['min']} to {c['max']}"
    if kind == "categorical":
        top = ", ".join(f"{v} ({n:,})" for v, n in c.get("top") or [])
        return f"{c.get('unique', 0)} value(s): {top}"
    return f"free text, {c.get('unique', 0):,} distinct value(s)"


def _bib_kind(kind: str | None) -> str:
    kind = (kind or "").lower()
    if kind in ("book", "inbook", "incollection", "chap", "bookchapter", "chapter"):
        return "book"
    if kind in ("misc", "online", "elec", "web", "webpage", "post", "post-weblog"):
        return "web"
    if kind in ("dataset", "data"):
        return "dataset"
    if kind in ("unpub", "unpublished") or "preprint" in kind:
        return "preprint"
    return "article"


def _provider_label(result) -> str:
    if result.model and result.model not in result.provider_label:
        return f"{result.provider_label} · {result.model}"
    return result.provider_label


def _no_model_reason(exc, privacy: str) -> str:
    attempts = getattr(exc, "attempts", None) or []
    blocked = [a for a in attempts if a.get("status") == "blocked"]
    if privacy in ("private", "academic-confidential", "restricted") and blocked:
        return (f"this document is {privacy}, so only a local model may read it, and none is available (start Ollama, "
                "or for a private document approve an external model for this file)")
    return "no language model is available (SYNAPSE works without one; start Ollama or enable Claude to add this)"


