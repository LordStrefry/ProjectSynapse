"""Creating and safely editing notes.

All modifications go through :meth:`NoteService.patch`, which

1. reads the current file and its hash,
2. applies a *declarative* mutation to a structured view (:class:`NoteDocument`),
3. writes atomically only if the file is still identical to what was read,
4. retries from step 1 if someone (Obsidian, a sync client) changed it in between,
5. re-indexes the note.

Because mutations are idempotent ("ensure this claim exists"), retrying after a conflict never
duplicates content and never discards the human's concurrent edit.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Callable

from .. import SCHEMA_NOTE_VERSION
from ..db import Database
from ..knowledge.taxonomy import domain_tag
from ..schema import TYPE_FOLDERS
from ..util import iso, note_id_for_type, safe_filename, utcnow
from .fs import ConflictError, VaultFS
from .indexer import Indexer
from .markdown import NoteDocument, dump_frontmatter, split_frontmatter

log = logging.getLogger(__name__)


class NoteNotFound(LookupError):
    pass


class NoteFormatError(ValueError):
    pass


@dataclass
class NoteRef:
    id: str
    path: str
    title: str
    created: bool = False


@dataclass
class PatchResult:
    id: str
    path: str
    changed: bool
    attempts: int


class NoteService:
    def __init__(self, fs: VaultFS, db: Database, indexer: Indexer, *, assign_ids: str = "lazy",
                 default_privacy: str = "personal"):
        self.fs = fs
        self.db = db
        self.indexer = indexer
        self.assign_ids = assign_ids
        self.default_privacy = default_privacy

    # ------------------------------------------------------------------ lookup
    def get_row(self, ref: str):
        row = self.db.one("SELECT * FROM notes WHERE id = ?", (ref,))
        if row is None:
            row = self.db.one("SELECT * FROM notes WHERE path = ?", (ref,))
        if row is None:
            raise NoteNotFound(ref)
        return row

    def find_by_name(self, name: str, types: tuple[str, ...] | None = None):
        from ..util import normalize_name

        norm = normalize_name(name)
        rows = self.db.query(
            "SELECT n.* FROM note_names nn JOIN notes n ON n.id = nn.note_id WHERE nn.name = ? "
            "ORDER BY CASE nn.kind WHEN 'title' THEN 0 WHEN 'file' THEN 1 ELSE 2 END", (norm,))
        for row in rows:
            if types is None or row["type"] in types:
                return row
        return None

    def read(self, ref: str) -> tuple[Any, str, str]:
        row = self.get_row(ref)
        text, file_hash = self.fs.read_with_hash(row["path"])
        return row, text, file_hash

    def _unique_id(self, note_type: str) -> str:
        for _ in range(20):
            candidate = note_id_for_type(note_type)
            if not self.db.one("SELECT 1 FROM notes WHERE id = ?", (candidate,)):
                return candidate
        raise RuntimeError("could not allocate a unique id")

    # ------------------------------------------------------------------ create
    def create(self, *, note_type: str, title: str, summary: str | None = None,
               sections: dict[str, list[str] | str] | None = None, frontmatter: dict | None = None,
               folder: str | None = None, body_prefix: str | None = None, extra_sections: list[tuple[str, str]] | None = None,
               privacy: str | None = None, history: str | None = None, filename: str | None = None,
               summary_label: str = "Summary") -> NoteRef:
        note_id = (frontmatter or {}).get("id") or self._unique_id(note_type)
        now = iso()
        if folder is None:
            folder = TYPE_FOLDERS.get(note_type, "01 - Knowledge")
            if note_type == "conversation":
                folder = f"{folder}/{utcnow().strftime('%Y')}"
        fm: dict[str, Any] = {"id": note_id, "type": note_type, "title": title}
        extra = dict(frontmatter or {})
        extra.pop("id", None)
        fm.update({k: v for k, v in extra.items() if v not in (None, "", [])})
        domain = fm.get("domain")
        tags = list(fm.get("tags") or [])
        tags.insert(0, f"type/{note_type}")
        if domain and domain_tag(domain):
            tags.append(domain_tag(domain))
        fm["tags"] = list(dict.fromkeys(tags))
        fm.setdefault("privacy", privacy or self.default_privacy)
        fm.setdefault("created", now)
        fm["updated"] = now
        fm["synapse"] = SCHEMA_NOTE_VERSION

        doc = NoteDocument(fm, f"# {title}\n")
        doc._fm_dirty = True
        if body_prefix:
            while doc.lines and doc.lines[-1] == "":
                doc.lines.pop()
            doc.lines.extend(["", *body_prefix.strip("\n").split("\n")])
        if summary:
            doc.set_summary(summary, label=summary_label)
        for key in ("notes", "claims", "relationships", "questions", "sources", "history"):
            content = (sections or {}).get(key)
            if content:
                lines = content if isinstance(content, list) else content.rstrip("\n").split("\n")
                doc.append_to_section(key, list(lines))
        for heading, text in extra_sections or []:
            while doc.lines and doc.lines[-1] == "":
                doc.lines.pop()
            doc.lines.extend(["", f"## {heading}", "", *text.rstrip("\n").split("\n")])
        if history:
            doc.add_history(history)
        rendered = doc.render()
        if not rendered.endswith("\n"):
            rendered += "\n"
        stem = safe_filename(filename or title)
        rel = self.fs.unique_path(folder, stem)
        self.fs.write_text_atomic(rel, rendered, expected_hash="", create_only=True, snapshot=False)
        self.indexer.index_path(rel)
        return NoteRef(note_id, rel, title, created=True)

    # ------------------------------------------------------------------ patch
    def patch(self, ref: str, mutate: Callable[[NoteDocument], bool | None], *, actor: str = "synapse",
              history: str | None = None, max_attempts: int = 4) -> PatchResult:
        row = self.get_row(ref)
        rel = row["path"]
        note_id = row["id"]
        for attempt in range(1, max_attempts + 1):
            text, file_hash = self.fs.read_with_hash(rel)
            fm, raw, body, error = split_frontmatter(text)
            if error:
                raise NoteFormatError(f"{rel}: {error} - fix the frontmatter in Obsidian, then retry")
            doc = NoteDocument(fm, body, raw_frontmatter=raw)
            if not (fm or {}).get("id") and self.assign_ids != "never":
                # Persist the id SYNAPSE already uses for this note so references stay valid.
                doc.set_fm("id", note_id)
            changed = mutate(doc)
            if changed is False or (changed is None and not doc._fm_dirty and doc.render() == text):
                return PatchResult(note_id, rel, False, attempt)
            doc.touch()
            if history:
                doc.add_history(history)
            rendered = doc.render()
            try:
                self.fs.write_text_atomic(rel, rendered, expected_hash=file_hash, actor=actor)
            except ConflictError:
                log.info("Conflict writing %s (attempt %s); re-reading and retrying", rel, attempt)
                continue
            self.indexer.index_path(rel)
            return PatchResult(note_id, rel, True, attempt)
        raise ConflictError(rel, None, None)

    def set_frontmatter(self, ref: str, values: dict[str, Any], *, history: str | None = None) -> PatchResult:
        def mutate(doc: NoteDocument):
            changed = False
            for key, value in values.items():
                if value is None:
                    changed |= doc.del_fm(key)
                else:
                    changed |= doc.set_fm(key, value)
            return changed

        return self.patch(ref, mutate, history=history)

    def write_full(self, ref: str, new_text: str, *, expected_hash: str, actor: str = "user") -> PatchResult:
        """Replace a note's whole text (used by the in-app editor). Requires the hash the editor loaded."""
        row = self.get_row(ref)
        self.fs.write_text_atomic(row["path"], new_text, expected_hash=expected_hash, actor=actor)
        note_id = self.indexer.index_path(row["path"]) or row["id"]
        return PatchResult(note_id, row["path"], True, 1)

    def rename(self, ref: str, new_title: str) -> NoteRef:
        """Rename the file and update the title; rewrites [[wikilinks]] that point at the old name."""
        row = self.get_row(ref)
        old_stem = row["path"].rsplit("/", 1)[-1][:-3]
        folder = row["path"].rsplit("/", 1)[0] if "/" in row["path"] else ""
        new_rel = self.fs.unique_path(folder, safe_filename(new_title))
        self.fs.move(row["path"], new_rel)
        self.indexer.index_path(row["path"])  # removes old path
        self.indexer.index_path(new_rel)
        new_stem = new_rel.rsplit("/", 1)[-1][:-3]

        def retitle(doc: NoteDocument):
            changed = doc.set_fm("title", new_title)
            for i, line in enumerate(doc.lines):
                if line.startswith("# ") and line[2:].strip() == row["title"]:
                    doc.lines[i] = f"# {new_title}"
                    changed = True
                    break
            return changed

        self.patch(new_rel, retitle)
        # Update inbound links in other notes.
        pattern = re.compile(r"\[\[" + re.escape(old_stem) + r"(\]\]|\||#)")
        for linker in self.db.query("SELECT DISTINCT src_id FROM links WHERE dst_id = ?", (row["id"],)):
            def relink(doc: NoteDocument):
                changed = False
                for i, line in enumerate(doc.lines):
                    new_line = pattern.sub(lambda m: f"[[{new_stem}{m.group(1)}", line)
                    if new_line != line:
                        doc.lines[i] = new_line
                        changed = True
                return changed

            try:
                self.patch(linker["src_id"], relink, history=f"Updated link after rename to [[{new_stem}]]")
            except Exception:  # pragma: no cover
                log.exception("failed to update links in %s", linker["src_id"])
        return NoteRef(row["id"], new_rel, new_title)


def render_new_note(fm: dict, body: str) -> str:
    return dump_frontmatter(fm) + body
