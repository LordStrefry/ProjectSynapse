"""Incremental indexer: vault Markdown -> derived SQLite tables.

* Unchanged files are skipped by (mtime, size) and then by content hash.
* Renames are detected through the stable ``id`` in frontmatter.
* Two files carrying the same ``id`` (typical of sync conflicts) are flagged for review instead of
  one silently overwriting the other.
* ``rebuild()`` clears every derived table and reconstructs it from the vault alone.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Callable

from ..db import Database
from ..events import EventBus
from ..schema import relation_info, resolve_relation
from ..util import dumps, iso, normalize_name, sha256_text, short_hash, stable_id, utcnow
from .fs import VaultFS
from .markdown import DONE_DATE_RE as _DONE_DATE_RE
from .markdown import ParsedNote, as_list, link_name, parse_note, strip_markdown, task_kind

log = logging.getLogger(__name__)

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{2,63}$")
_CONFLICT_NAME_RE = re.compile(r"(?i)(sync-conflict|conflicted copy|\(conflict\)|\bconflict \d|\.conflict)")
CHUNK_TARGET = 1100
# Bump when the layout of derived tables changes; startup then rebuilds them from the vault.
DERIVED_VERSION = 6


@dataclass
class ScanReport:
    added: int = 0
    updated: int = 0
    removed: int = 0
    unchanged: int = 0
    renamed: int = 0
    errors: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return self.__dict__.copy()


class Indexer:
    def __init__(self, db: Database, fs: VaultFS, events: EventBus | None = None,
                 review_hook: Callable[..., None] | None = None):
        self.db = db
        self.fs = fs
        self.events = events
        self.review_hook = review_hook  # (kind, title, detail, dedupe_key, data) -> None
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ public API
    def full_scan(self, force: bool = False, progress: Callable[[int, int], None] | None = None) -> ScanReport:
        report = ScanReport()
        with self._lock:
            files = self.fs.iter_files((".md",))
            known = {row["path"]: row for row in self.db.query("SELECT id, path, mtime, size, hash FROM notes")}
            seen_paths = set()
            changed_ids: list[str] = []
            total = len(files)
            for index, info in enumerate(sorted(files, key=lambda f: f.rel_path)):
                seen_paths.add(info.rel_path)
                row = known.get(info.rel_path)
                if not force and row and row["size"] == info.size and abs((row["mtime"] or 0) - info.mtime) < 1e-6:
                    report.unchanged += 1
                    continue
                try:
                    outcome, note_id = self._index_file(info.rel_path, info.mtime, info.size, force=force)
                except Exception as exc:  # one bad file must not stop the scan
                    log.exception("Failed to index %s", info.rel_path)
                    report.errors.append(f"{info.rel_path}: {exc}")
                    continue
                if outcome == "added":
                    report.added += 1
                elif outcome == "updated":
                    report.updated += 1
                elif outcome == "renamed":
                    report.renamed += 1
                elif outcome == "unchanged":
                    report.unchanged += 1
                elif outcome == "conflict":
                    report.conflicts.append(info.rel_path)
                    report.added += 1
                if note_id and outcome != "unchanged":
                    changed_ids.append(note_id)
                if progress and index % 50 == 0:
                    progress(index, total)
            for path in known:
                if path not in seen_paths:
                    # Look the path up again: a rename detected above re-used this note's id for the new path.
                    current = self.db.one("SELECT id FROM notes WHERE path = ?", (path,))
                    if current:
                        self._delete_note(current["id"])
                        report.removed += 1
            self.resolve_links()
            if report.added or report.updated or report.removed or report.renamed:
                self.db.bump_epoch()
                if self.events:
                    self.events.publish("index", report.as_dict())
        return report

    def rebuild(self) -> ScanReport:
        """Throw away every derived table and reconstruct it from the vault."""
        with self._lock:
            self.db.clear_derived()
            report = self.full_scan(force=True)
            self.db.set_meta("last_rebuild", iso())
            return report

    def index_path(self, rel_path: str) -> str | None:
        """Index (or remove) a single file. Used by the watcher and after SYNAPSE's own writes."""
        with self._lock:
            try:
                rel = self.fs.validate_rel(rel_path)
            except ValueError:
                return None
            if not rel.lower().endswith(".md") or self.fs.is_ignored(rel):
                return None
            path = self.fs.resolve(rel)
            if not path.exists():
                row = self.db.one("SELECT id FROM notes WHERE path = ?", (rel,))
                if row:
                    self._delete_note(row["id"])
                    self.db.bump_epoch()
                    if self.events:
                        self.events.publish("note.removed", {"id": row["id"], "path": rel})
                return None
            st = path.stat()
            outcome, note_id = self._index_file(rel, st.st_mtime, st.st_size)
            if outcome != "unchanged":
                self.resolve_links()
                self.db.bump_epoch()
                if self.events and note_id:
                    self.events.publish("note.updated" if outcome != "added" else "note.added",
                                        {"id": note_id, "path": rel, "outcome": outcome})
            return note_id

    def remove_path(self, rel_path: str) -> None:
        with self._lock:
            row = self.db.one("SELECT id FROM notes WHERE path = ?", (rel_path,))
            if row:
                self._delete_note(row["id"])
                self.db.bump_epoch()

    # ------------------------------------------------------------------ core
    def _index_file(self, rel: str, mtime: float, size: int, force: bool = False) -> tuple[str, str | None]:
        text, file_hash = self.fs.read_with_hash(rel)
        existing_by_path = self.db.one("SELECT id, hash FROM notes WHERE path = ?", (rel,))
        if existing_by_path and existing_by_path["hash"] == file_hash and not force:
            self.db.execute("UPDATE notes SET mtime = ?, size = ? WHERE id = ?", (mtime, size, existing_by_path["id"]))
            return "unchanged", existing_by_path["id"]

        parsed = parse_note(text, rel)
        fm_id = parsed.note_id if parsed.note_id and _ID_RE.match(parsed.note_id) else None
        outcome = "updated" if existing_by_path else "added"
        note_id = fm_id or (existing_by_path["id"] if existing_by_path else stable_id("nte", rel.casefold()))

        if fm_id:
            other = self.db.one("SELECT id, path FROM notes WHERE id = ? AND path != ?", (fm_id, rel))
            if other:
                if self.fs.exists(other["path"]):
                    # Same id in two files: almost always a sync conflict copy. Keep both, flag it.
                    note_id = f"{fm_id}~{short_hash(rel, 6)}"
                    outcome = "conflict"
                    self._flag("sync-conflict", f"Two notes share the id {fm_id}",
                               f"`{other['path']}` and `{rel}` carry the same id. One is probably a sync "
                               "conflict copy. Compare them and keep one.",
                               dedupe=f"dupid:{fm_id}:{rel}", data={"id": fm_id, "paths": [other["path"], rel]})
                else:
                    self._delete_note(other["id"])  # rename: old path is gone
                    outcome = "renamed"
        if existing_by_path and existing_by_path["id"] != note_id:
            self._delete_note(existing_by_path["id"])

        if _CONFLICT_NAME_RE.search(PurePosixPath(rel).name):
            self._flag("sync-conflict", f"Possible sync conflict file: {PurePosixPath(rel).name}",
                       "A sync service created a conflict copy. Review the differences and merge.",
                       dedupe=f"conflictname:{rel}", data={"path": rel})
        if parsed.parse_error:
            self._flag("malformed-note", f"Unreadable frontmatter in {PurePosixPath(rel).name}",
                       parsed.parse_error, dedupe=f"malformed:{rel}:{file_hash[:8]}", data={"path": rel})

        with self.db.transaction():
            self._delete_derived(note_id)
            self.db.execute("DELETE FROM notes WHERE id = ?", (note_id,))
            self._insert_note(note_id, rel, parsed, file_hash, mtime, size, has_id=bool(fm_id))
        return outcome, note_id

    def _flag(self, kind: str, title: str, detail: str, dedupe: str, data: dict) -> None:
        if self.review_hook:
            try:
                self.review_hook(kind, title, detail, dedupe, data)
            except Exception:  # pragma: no cover - review queue must never break indexing
                log.exception("review hook failed")

    def _delete_derived(self, note_id: str) -> None:
        conn = self.db.connect()
        conn.execute("DELETE FROM notes_fts WHERE note_id = ?", (note_id,))
        conn.execute("DELETE FROM claims_fts WHERE claim_id IN (SELECT id FROM claims WHERE note_id = ?)", (note_id,))
        conn.execute("DELETE FROM memories_fts WHERE memory_id IN (SELECT id FROM memories WHERE note_id = ?)", (note_id,))
        for table in ("note_names", "chunks", "links", "claims", "claim_evidence", "questions", "tasks", "sources",
                      "memories", "flashcards", "projects"):
            conn.execute(f"DELETE FROM {table} WHERE note_id = ?" if table != "links" else
                         "DELETE FROM links WHERE src_id = ?", (note_id,))

    def _delete_note(self, note_id: str) -> None:
        with self.db.transaction():
            self._delete_derived(note_id)
            self.db.execute("DELETE FROM notes WHERE id = ?", (note_id,))
            self.db.execute("UPDATE links SET dst_id = NULL WHERE dst_id = ?", (note_id,))

    def _insert_note(self, note_id: str, rel: str, parsed: ParsedNote, file_hash: str, mtime: float,
                     size: int, has_id: bool) -> None:
        fm = parsed.frontmatter
        conn = self.db.connect()
        note_type = str(fm.get("type") or "note")
        domains = [str(d) for d in as_list(fm.get("domains"))]
        domain = str(fm.get("domain")) if fm.get("domain") else (domains[0] if domains else None)
        if domain and domain not in domains:
            domains.insert(0, domain)
        aliases = [str(a) for a in as_list(fm.get("aliases"))]
        # "project:" (singular) is accepted too: people write it by hand, and older conversation notes used it.
        projects = list(dict.fromkeys(str(p) for p in [*as_list(fm.get("projects")), *as_list(fm.get("project"))]
                                      if str(p).strip()))
        created = fm.get("created") or iso(utcnow())
        updated = fm.get("updated") or created
        word_count = len(parsed.plain_text.split())
        importance = fm.get("importance")
        try:
            importance = int(importance) if importance is not None else None
        except (TypeError, ValueError):
            importance = None
        conn.execute(
            """INSERT INTO notes(id, path, title, type, domain, domains, tags, aliases, status, evidence, privacy,
               importance, summary, origin, projects, created, updated, mtime, size, hash, word_count, has_id,
               managed, frontmatter, parse_error, indexed_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                note_id, rel, parsed.title, note_type, domain, dumps(domains), dumps(parsed.tags), dumps(aliases),
                fm.get("status"), fm.get("evidence"), str(fm.get("privacy") or "personal"), importance,
                parsed.summary, fm.get("origin"), dumps(projects), str(created), str(updated), mtime, size,
                file_hash, word_count, int(has_id), int(bool(fm.get("synapse"))), dumps(fm), parsed.parse_error,
                iso(),
            ),
        )
        # Names for wikilink resolution
        names = {(normalize_name(parsed.title), "title"), (normalize_name(PurePosixPath(rel).stem), "file")}
        for alias in aliases:
            names.add((normalize_name(alias), "alias"))
        conn.executemany("INSERT OR IGNORE INTO note_names(name, note_id, kind) VALUES(?,?,?)",
                         [(n, note_id, k) for n, k in names if n])
        conn.execute("INSERT INTO notes_fts(note_id, title, aliases, tags, body) VALUES(?,?,?,?,?)",
                     (note_id, parsed.title, " ".join(aliases), " ".join(parsed.tags), parsed.plain_text))

        # Chunks for semantic retrieval
        for ord_, (heading, chunk) in enumerate(chunk_note(parsed)):
            conn.execute("INSERT INTO chunks(id, note_id, ord, heading, text, hash) VALUES(?,?,?,?,?,?)",
                         (f"{note_id}:{ord_}", note_id, ord_, heading, chunk, sha256_text(chunk)))

        # Links: wikilinks, typed relations, source references
        seen_links: set[tuple[str, str]] = set()
        for rel_item in parsed.relations:
            key, reversed_ = resolve_relation(rel_item.rel)
            info = relation_info(key)
            attrs = rel_item.attrs
            sources = [s.strip() for s in str(attrs.get("sources", "")).split(",") if s.strip()]
            status = attrs.get("status") or ("user" if not attrs.get("by") else "proposed")
            try:
                confidence = float(attrs["confidence"]) if attrs.get("confidence") else None
            except ValueError:
                confidence = None
            conn.execute(
                """INSERT INTO links(src_id, dst_name, rel, kind, confidence, evidence, status, sources, by, line, attrs,
                                     reversed) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (note_id, rel_item.target, info.key, "relation", confidence, attrs.get("evidence"), status,
                 dumps(sources), attrs.get("by") or "user", rel_item.line, dumps(attrs), int(reversed_)),
            )
            seen_links.add((normalize_name(rel_item.target), ("~" if reversed_ else "") + info.key))
        for wl in parsed.wikilinks:
            name = link_name(wl.target)
            if not name or wl.section == "relationships":
                continue
            rel_key = "supported_by" if wl.section == "sources" else "links_to"
            kind = "source_ref" if wl.section == "sources" else ("embed" if wl.embed else "wikilink")
            key = (normalize_name(name), rel_key)
            if key in seen_links:
                continue
            seen_links.add(key)
            conn.execute(
                "INSERT INTO links(src_id, dst_name, rel, kind, status, by, line) VALUES(?,?,?,?,?,?,?)",
                (note_id, name, rel_key, kind, "user" if rel_key == "links_to" else "accepted", "vault", wl.line),
            )
        for src_id in as_list(fm.get("sources")):
            src_id = str(src_id).strip()
            if src_id.startswith("[["):
                src_id = link_name(src_id.strip("[]"))
            if src_id and (src_id, "supported_by") not in seen_links:
                seen_links.add((src_id, "supported_by"))
                conn.execute(
                    "INSERT INTO links(src_id, dst_id, dst_name, rel, kind, status, by) VALUES(?,?,?,?,?,?,?)",
                    (note_id, src_id, src_id, "supported_by", "frontmatter", "accepted", "vault"),
                )
        origin = fm.get("origin")
        if origin and isinstance(origin, str) and _ID_RE.match(origin):
            conn.execute(
                "INSERT INTO links(src_id, dst_id, dst_name, rel, kind, status, by) VALUES(?,?,?,?,?,?,?)",
                (note_id, origin, origin, "discovered_through", "frontmatter", "accepted", "vault"),
            )
        for project in projects:
            pname = link_name(project.strip("[]")) if project.startswith("[[") else project
            conn.execute(
                "INSERT INTO links(src_id, dst_id, dst_name, rel, kind, status, by) VALUES(?,?,?,?,?,?,?)",
                (note_id, pname if _ID_RE.match(pname) and "_" in pname else None, pname, "relevant_to",
                 "frontmatter", "accepted", "vault"),
            )

        # Claims
        for claim in parsed.claims:
            claim_id = f"{note_id}#{claim.block_id}" if claim.block_id else f"{note_id}#L{claim.line}"
            attrs = claim.attrs
            sources = list(claim.source_refs) + [s.strip() for s in str(attrs.get("sources", "")).split(",") if s.strip()]
            try:
                confidence = float(attrs["confidence"]) if attrs.get("confidence") else None
            except ValueError:
                confidence = None
            conn.execute(
                """INSERT OR REPLACE INTO claims(id, note_id, block_id, text, status, evidence, confidence, sources, by,
                   added, line, attrs, hash, certainty) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (claim_id, note_id, claim.block_id, claim.text, attrs.get("status") or "user-asserted",
                 attrs.get("evidence"), confidence, dumps(_dedupe(sources)), attrs.get("by") or "user",
                 attrs.get("added"), claim.line, dumps(attrs), sha256_text(claim.text), attrs.get("certainty")),
            )
            for ev in claim.evidence:
                try:
                    score = float(ev.attrs["score"]) if ev.attrs.get("score") else None
                except ValueError:
                    score = None
                conn.execute(
                    """INSERT INTO claim_evidence(claim_id, note_id, verdict, dst_name, location, quote, basis, method,
                       score, checked, by, review, note, line) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (claim_id, note_id, ev.verdict, ev.target, ev.location, ev.quote, ev.basis,
                     ev.attrs.get("method") or ("user" if ev.by == "user" else None), score, ev.attrs.get("checked"),
                     ev.by, int(bool(ev.attrs.get("review"))), ev.attrs.get("note"), ev.line))
            conn.execute("INSERT INTO claims_fts(claim_id, text) VALUES(?,?)", (claim_id, claim.text))

        for q in parsed.questions:
            qid = f"{note_id}#{q.block_id}" if q.block_id else f"{note_id}#Q{q.line}"
            conn.execute("INSERT OR REPLACE INTO questions(id, note_id, text, answered, line) VALUES(?,?,?,?,?)",
                         (qid, note_id, q.text, int(q.answered), q.line))
        for t in parsed.tasks:
            done_m = _DONE_DATE_RE.search(t.text)
            conn.execute(
                "INSERT OR REPLACE INTO tasks(id, note_id, text, done, due, line, kind, completed) VALUES(?,?,?,?,?,?,?,?)",
                (f"{note_id}#T{t.line}", note_id, t.text, int(t.done), t.due, t.line,
                 task_kind(parsed.sections, t.line), (done_m.group(1) or done_m.group(2)) if done_m else None))

        if note_type in ("source", "document"):
            self._insert_source(note_id, parsed)
        if note_type == "project":
            objectives = []
            for sec in parsed.sections:
                if sec.title.lower() in ("objectives", "goals"):
                    for line in parsed.body.split("\n")[sec.start : sec.end]:
                        m = re.match(r"^\s*[-*+]\s+(?:\[[ xX]\]\s+)?(.*)$", line)
                        if m and m.group(1).strip():
                            objectives.append(m.group(1).strip())
            conn.execute("INSERT OR REPLACE INTO projects(id, note_id, title, status, objectives, updated) VALUES(?,?,?,?,?,?)",
                         (note_id, note_id, parsed.title, fm.get("project_status") or fm.get("status") or "active",
                          dumps(objectives), str(updated)))
        for card in parsed.flashcards:
            card_id = f"{note_id}:{short_hash(card.front, 10)}"
            conn.execute(
                "INSERT OR REPLACE INTO flashcards(id, note_id, front, back, due, interval, ease, line, source_note) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (card_id, note_id, card.front, card.back, card.due, card.interval, card.ease, card.line,
                 fm.get("source_note")),
            )
        self._insert_memories(note_id, note_type, parsed, str(created), str(updated))

    def _insert_source(self, note_id: str, parsed: ParsedNote) -> None:
        fm = parsed.frontmatter
        abstract = None
        lines = parsed.body.split("\n")
        for sec in parsed.sections:
            if sec.title.lower() in ("abstract", "summary of source"):
                abstract = strip_markdown("\n".join(lines[sec.start : sec.end]))[:6000]
                break

        def _int(value):
            try:
                return int(value) if value not in (None, "") else None
            except (TypeError, ValueError):
                return None

        self.db.execute(
            """INSERT OR REPLACE INTO sources(id, note_id, kind, title, authors, year, venue, doi, pmid, pmcid, arxiv,
               nct, url, study_design, evidence_level, peer_reviewed, retracted, verified, retrieved, provider,
               cited_by, abstract) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                note_id, note_id, fm.get("source_kind") or fm.get("kind"), fm.get("source_title") or parsed.title,
                dumps([str(a) for a in as_list(fm.get("authors"))]), _int(fm.get("year")),
                fm.get("venue") or fm.get("journal"), _norm_doi(fm.get("doi")), _str(fm.get("pmid")),
                _str(fm.get("pmcid")), _str(fm.get("arxiv")), _str(fm.get("nct")), fm.get("url"),
                fm.get("study_design"), fm.get("evidence_level"),
                None if fm.get("peer_reviewed") is None else int(bool(fm.get("peer_reviewed"))),
                int(bool(fm.get("retracted"))), fm.get("verified"), fm.get("retrieved"), fm.get("provider"),
                _int(fm.get("cited_by")), abstract or (parsed.summary or None),
            ),
        )

    def _insert_memories(self, note_id: str, note_type: str, parsed: ParsedNote, created: str, updated: str) -> None:
        fm = parsed.frontmatter
        privacy = str(fm.get("privacy") or "personal")
        rows: list[tuple[str, str, str, str]] = []  # (memory_id, kind, ref, text)
        if note_type in ("conversation", "research"):
            if parsed.summary:
                rows.append((f"{note_id}:summary", "episodic", note_id, f"{parsed.title}: {parsed.summary}"))
            for sec in parsed.sections:
                if sec.title.lower() in ("conclusions", "key conclusions", "decisions"):
                    for i, line in enumerate(parsed.body.split("\n")[sec.start : sec.end]):
                        m = re.match(r"^\s*[-*+]\s+(.*)$", line)
                        if m and m.group(1).strip():
                            rows.append((f"{note_id}:c{sec.start + i}", "episodic", note_id, strip_markdown(m.group(1))))
        elif note_type == "procedure":
            text = parsed.summary or ""
            steps = []
            for sec in parsed.sections:
                if sec.title.lower() in ("steps", "procedure", "how to", "workflow"):
                    steps.extend(l.strip() for l in parsed.body.split("\n")[sec.start : sec.end] if l.strip())
            rows.append((f"{note_id}:procedure", "procedural", note_id,
                         f"{parsed.title}: {text} {' '.join(strip_markdown(s) for s in steps[:12])}".strip()))
        elif note_type == "personal":
            skip = _managed_lines(parsed)
            lines = parsed.body.split("\n")
            for i, line in enumerate(lines):
                if i in skip:
                    continue
                m = re.match(r"^[-*+]\s+(?!\[[ xX]\])(.*?)(?:\s\^([A-Za-z0-9-]+))?\s*$", line)
                if m and m.group(1).strip():
                    ref = m.group(2) or f"L{i}"
                    rows.append((f"{note_id}:{ref}", "personal", ref, strip_markdown(m.group(1))))
        elif note_type == "system" and fm.get("role") == "reflection-log":
            skip = _managed_lines(parsed)
            for i, line in enumerate(parsed.body.split("\n")):
                if i in skip:
                    continue
                m = re.match(r"^[-*+]\s+(.*)$", line)
                if m and m.group(1).strip():
                    rows.append((f"{note_id}:L{i}", "reflective", f"L{i}", strip_markdown(m.group(1))))
        elif note_type in ("concept", "entity", "hypothesis", "question", "note", "source", "document"):
            if parsed.summary:
                rows.append((f"{note_id}:summary", "semantic", note_id, f"{parsed.title}: {parsed.summary}"))
            for claim in parsed.claims[:60]:
                ref = claim.block_id or f"L{claim.line}"
                rows.append((f"{note_id}:{ref}", "semantic", f"{note_id}#{ref}", claim.text))
        conn = self.db.connect()
        for memory_id, kind, ref, text in rows:
            if not text:
                continue
            conn.execute(
                "INSERT OR REPLACE INTO memories(id, kind, note_id, ref, text, created, updated, privacy, hash) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (memory_id, kind, note_id, ref, text[:2000], created, updated, privacy, sha256_text(text[:2000])),
            )
            conn.execute("INSERT INTO memories_fts(memory_id, text) VALUES(?,?)", (memory_id, text[:2000]))

    # ------------------------------------------------------------------ link resolution
    def resolve_links(self) -> int:
        conn = self.db.connect()
        rows = conn.execute("SELECT id, dst_name FROM links WHERE dst_id IS NULL OR dst_id NOT IN (SELECT id FROM notes)").fetchall()
        updates = []
        cache: dict[str, str | None] = {}
        for row in rows:
            name = normalize_name(row["dst_name"])
            if name not in cache:
                hit = conn.execute(
                    "SELECT note_id FROM note_names WHERE name = ? ORDER BY CASE kind WHEN 'title' THEN 0 "
                    "WHEN 'file' THEN 1 ELSE 2 END LIMIT 1", (name,)).fetchone()
                if hit is None:
                    hit = conn.execute("SELECT id AS note_id FROM notes WHERE id = ?", (row["dst_name"],)).fetchone()
                cache[name] = hit["note_id"] if hit else None
            updates.append((cache[name], row["id"]))
        if updates:
            with self.db.transaction():
                conn.executemany("UPDATE links SET dst_id = ? WHERE id = ?", updates)
        self._resolve_evidence(conn, cache)
        return sum(1 for u in updates if u[0])

    def _resolve_evidence(self, conn, cache: dict[str, str | None]) -> None:
        """Point evidence lines at the source notes they name (by title, file name or alias)."""
        rows = conn.execute("SELECT id, dst_name FROM claim_evidence WHERE dst_name IS NOT NULL AND "
                            "(dst_id IS NULL OR dst_id NOT IN (SELECT id FROM notes))").fetchall()
        updates = []
        for row in rows:
            name = normalize_name(row["dst_name"])
            if name not in cache:
                hit = conn.execute(
                    "SELECT note_id FROM note_names WHERE name = ? ORDER BY CASE kind WHEN 'title' THEN 0 "
                    "WHEN 'file' THEN 1 ELSE 2 END LIMIT 1", (name,)).fetchone()
                cache[name] = hit["note_id"] if hit else None
            if cache[name]:
                updates.append((cache[name], row["id"]))
        if updates:
            with self.db.transaction():
                conn.executemany("UPDATE claim_evidence SET dst_id = ? WHERE id = ?", updates)


# ---------------------------------------------------------------------------- chunking

def chunk_note(parsed: ParsedNote, target: int = CHUNK_TARGET) -> list[tuple[str | None, str]]:
    """Split a note into heading-aware chunks prefixed with the note title (better embeddings)."""
    lines = parsed.body.split("\n")
    chunks: list[tuple[str | None, str]] = []
    for sec in parsed.sections:
        if sec.key == "history":
            continue
        if sec.heading_line >= 0 and any(sec.heading_line < s.heading_line < sec.end for s in parsed.sections):
            # Parent section: only take its own lines up to the first subsection.
            first_child = min(s.heading_line for s in parsed.sections if sec.heading_line < s.heading_line < sec.end)
            text_lines = lines[sec.start : first_child]
        else:
            text_lines = lines[sec.start : sec.end]
        text = strip_markdown("\n".join(text_lines))
        if not text.strip():
            continue
        heading = sec.title or None
        prefix = parsed.title + (f" — {heading}" if heading and heading != parsed.title else "")
        for piece in _split_text(text, target):
            chunks.append((heading, f"{prefix}: {piece}"))
    if not chunks and parsed.title:
        chunks.append((None, parsed.title))
    return chunks


def _split_text(text: str, target: int) -> list[str]:
    if len(text) <= target:
        return [text]
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out: list[str] = []
    buf = ""
    for para in paragraphs:
        if len(para) > target:
            from ..util import split_sentences

            for sentence in split_sentences(para):
                if len(buf) + len(sentence) + 1 > target and buf:
                    out.append(buf.strip())
                    buf = ""
                buf += " " + sentence
            continue
        if len(buf) + len(para) + 2 > target and buf:
            out.append(buf.strip())
            buf = ""
        buf += "\n\n" + para
    if buf.strip():
        out.append(buf.strip())
    return out


def _dedupe(items):
    seen = set()
    out = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _str(value) -> str | None:
    if value is None or value == "":
        return None
    return str(value).strip()


def _norm_doi(value) -> str | None:
    if not value:
        return None
    text = str(value).strip()
    text = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", text, flags=re.I)
    return text.lower() or None


def _managed_lines(parsed: ParsedNote) -> set[int]:
    """Body line numbers inside SYNAPSE-managed bookkeeping sections (history, sources) - never memories."""
    out: set[int] = set()
    for sec in parsed.sections:
        if sec.key in ("history", "sources") or sec.title.strip().lower() in ("history", "sources"):
            out.update(range(sec.start, sec.end))
    return out

