"""Memory management: remember, recall, correct, forget, reflect.

Memory lives in the vault (so it is yours, readable and model-independent); the ``memories`` table is
a derived index over it:

* **episodic** – conversation and research notes (summaries, key conclusions)
* **semantic** – concept/entity notes (summaries and claims)
* **procedural** – procedure notes (steps)
* **personal** – lines of ``07 - Personal/Profile.md``; written only with explicit authorisation
* **reflective** – ``Reflection Log``: corrections, changed conclusions, lessons, knowledge gaps
* **working** – the recent turns of the current conversation (not persisted for private ones)

Corrections never erase: the old claim is kept as ``outdated`` and linked to its replacement, and the
Reflection Log records what was believed, what changed, why, and what remains uncertain.
Forgetting removes the note text and every derived record (index rows, vectors, conversation rows,
review items); ``permanent=True`` also removes SYNAPSE's own version history, trash copies and every copy
inside backup snapshots. Without it, copies inside backups age out according to the backup retention policy.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta

from ..sentinel import scan_sensitive
from ..util import iso, new_block_id, normalize_name, truncate, utcnow
from ..vault.markdown import NoteDocument, strip_markdown, wikilink

PROFILE_ID = "per_profile"
REFLECTION_ID = "sys_reflection_log"
PROFILE_SECTIONS = ["Interests", "Preferences", "Learning preferences", "Goals", "Ongoing projects", "Notes to self"]
# "Remember that ...", "Please keep in mind that ...", "Remember: I prefer ...", "Remember my thesis is ..."
_REMEMBER_THAT = re.compile(r"^\s*(?:please\s+)?(?:remember|keep in mind|note)\s*[:,]?\s+that\s+(.{4,400}?)[\s.!]*$", re.I)
_REMEMBER_ME = re.compile(r"^\s*(?:please\s+)?(?:remember|keep in mind)\s*[:,]?\s+((?:i|i'm|i've|i'd|i'll|my|we|we're|our)\b"
                          r".{3,400}?)[\s.!]*$", re.I)
_FIRST_PERSON = re.compile(r"\b(i|i'm|i've|i'd|i'll|me|my|mine|myself|we|our)\b", re.I)


class MemoryError_(RuntimeError):
    pass


@dataclass
class ForgetReport:
    target: str
    kind: str
    removed: list[str]
    notes: list[str]

    def as_dict(self) -> dict:
        return {"target": self.target, "kind": self.kind, "removed": self.removed, "notes": self.notes}


def guess_profile_section(text: str) -> str:
    t = text.lower()
    if not _FIRST_PERSON.search(t):
        return "Notes to self"
    if re.search(r"\b(goals?|aims?|aspir\w*|ambitions?|career|want to (?:become|be|work)|plan to|hope to)\b", t):
        return "Goals"
    if re.search(r"\b(learn\w*|explain\w*|explanations?|stud(?:y|ying)|flashcards?|quiz\w*|level|examples?)\b", t):
        return "Learning preferences"
    if re.search(r"\b(projects?|working on|thesis|dissertation|deck|building|preparing for|capstone)\b", t):
        return "Ongoing projects"
    if re.search(r"\b(interest\w*|fascinat\w*|curious|love|enjoy\w*|hobb(?:y|ies)|passion\w*)\b", t):
        return "Interests"
    return "Preferences"


def detect_memory_request(question: str) -> dict | None:
    """Recognise "remember that ..." so the interface can ask for approval (nothing is saved silently).

    Questions are never treated as memory requests ("remember when we discussed X?").
    """
    q = re.sub(r"\s+", " ", question or "").strip()
    if not q or "?" in q or len(q) > 500:
        return None
    m = _REMEMBER_THAT.match(q) or _REMEMBER_ME.match(q)
    if not m:
        return None
    text = m.group(1).strip().rstrip(".! ")
    text = re.sub(r"^i\b", "I", text)
    text = re.sub(r"\bi\b(?=['\s])", "I", text)
    if len(text) < 4:
        return None
    return {"text": text[0].upper() + text[1:], "section": guess_profile_section(text),
            "personal": bool(_FIRST_PERSON.search(text))}


class MemoryService:
    def __init__(self, app):
        self.app = app

    @property
    def db(self):
        return self.app.db

    # ------------------------------------------------------------------ personal memory
    def _profile_row(self):
        try:
            return self.app.notes.get_row(PROFILE_ID)
        except LookupError:
            self.app.init_vault()
            self.app.refresh_index()
            return self.app.notes.get_row(PROFILE_ID)

    def remember(self, text: str, *, section: str | None = None, allow_sensitive: bool = False) -> dict:
        text = re.sub(r"\s+", " ", (text or "")).strip()
        if not text:
            raise ValueError("Nothing to remember.")
        if len(text) > 600:
            raise ValueError("Personal memories are short statements (at most 600 characters).")
        blocking = [f.kind for f in scan_sensitive(text) if f.severity == "block"]
        if blocking and not allow_sensitive:
            raise MemoryError_("This looks like it contains sensitive identifiers (" + ", ".join(sorted(set(blocking))) +
                               "). SYNAPSE does not store those by default.")
        section = section if section in PROFILE_SECTIONS else guess_profile_section(text)
        row = self._profile_row()
        block = new_block_id("m")
        norm = normalize_name(text)
        state = {"block": block, "created": False}

        def mutate(doc: NoteDocument):
            for line in doc.lines:
                if not re.match(r"^\s*[-*+]\s+", line):
                    continue
                content = re.sub(r"\s\^[A-Za-z0-9-]+\s*$", "", re.sub(r"^\s*[-*+]\s+", "", line))
                if normalize_name(content) == norm:
                    found = re.search(r"\^([A-Za-z0-9-]+)\s*$", line)
                    state["block"] = found.group(1) if found else state["block"]
                    return False
            doc.append_to_titled_section(section, [f"- {text} ^{block}"])
            # The history line and the audit entry deliberately omit the text: forgetting it later leaves no copy.
            doc.add_history(f"Remembered one item in {section} (authorised)")
            state["created"] = True
            return True

        self.app.notes.patch(row["id"], mutate, actor="user")
        if state["created"]:
            self.app.sentinel.audit("user", "remember", row["path"], f"section: {section}")
        return {"id": f"{row['id']}:{state['block']}", "note_id": row["id"], "section": section, "text": text,
                "created": state["created"]}

    # ------------------------------------------------------------------ recall
    def list(self, *, kind: str | None = None, query: str | None = None, limit: int = 100, offset: int = 0,
             privacy_max: str | None = None) -> list[dict]:
        if query:
            results = self.app.search.search_memories(query, limit=limit, kinds=[kind] if kind else None,
                                                      privacy_max=privacy_max)
            return results
        sql = ("SELECT m.*, n.title AS note_title, n.path AS note_path FROM memories m LEFT JOIN notes n ON n.id = m.note_id "
               "WHERE 1=1")
        params: list = []
        if kind:
            sql += " AND m.kind = ?"
            params.append(kind)
        sql += " ORDER BY m.updated DESC, m.id LIMIT ? OFFSET ?"
        params += [limit, offset]
        return [dict(r) for r in self.db.query(sql, params)]

    def timeline(self, *, days: int = 90, limit: int = 200) -> list[dict]:
        """Episodic memory in chronological order: conversations and research sessions."""
        since = iso(utcnow() - timedelta(days=days))
        rows = self.db.query(
            "SELECT id, title, type, path, summary, created, updated, domain FROM notes "
            "WHERE type IN ('conversation', 'research') AND created >= ? ORDER BY created DESC LIMIT ?", (since, limit))
        return [dict(r) for r in rows]

    def stats(self) -> dict:
        rows = self.db.query("SELECT kind, COUNT(*) AS n FROM memories GROUP BY kind")
        return {r["kind"]: r["n"] for r in rows}

    # ------------------------------------------------------------------ correct
    def correct_claim(self, claim_id: str, new_text: str, *, reason: str, evidence: str | None = None,
                      uncertainty: str | None = None, sources: list[str] | None = None) -> dict:
        """Replace a claim with a corrected one; the old one stays visible as ``outdated``."""
        row = self.db.one("SELECT * FROM claims WHERE id = ?", (claim_id,))
        if row is None:
            raise LookupError(claim_id)
        if not row["block_id"]:
            raise MemoryError_("This claim has no block id yet; edit it once in SYNAPSE or Obsidian first.")
        new_text = re.sub(r"\s+", " ", new_text or "").strip()
        if len(new_text) < 5:
            raise ValueError("The corrected statement is empty.")
        if normalize_name(new_text) == normalize_name(row["text"]):
            raise ValueError("The corrected statement is the same as the original; change its status instead.")
        reason = (reason or "").strip() or "Corrected by the user"
        old_block = row["block_id"]
        state: dict = {}

        def mutate(doc: NoteDocument):
            new_block, created = doc.add_claim(new_text, sources=sources or [], status="user-asserted", by="user",
                                               extra={"supersedes": old_block})
            state["new_block"] = new_block
            doc.update_claim(old_block, status="outdated", superseded_by=new_block)
            return True

        result = self.app.notes.patch(row["note_id"], mutate, actor="user",
                                      history=f"Corrected a claim: {truncate(reason, 120)}")
        note = self.app.notes.get_row(row["note_id"])
        self.reflect(
            f"Correction in {wikilink(note['path'], note['title'])}: previously «{truncate(row['text'], 240)}» → now "
            f"«{truncate(new_text, 240)}». Why: {reason}." + (f" New evidence: {evidence}." if evidence else "")
            + (f" Remaining uncertainty: {uncertainty}." if uncertainty else ""), kind="correction")
        self.app.review.resolve_by_key_prefix(f"claim:{row['note_id']}#{old_block}", "corrected by user")
        self.app.sentinel.audit("user", "correct-claim", claim_id, truncate(reason, 300))
        return {"note_id": result.id, "old_claim": claim_id, "new_claim": f"{result.id}#{state['new_block']}"}

    def set_claim_status(self, claim_id: str, status: str, *, reason: str = "") -> dict:
        from ..schema import VERIFICATION_STATUSES

        if status not in VERIFICATION_STATUSES:
            raise ValueError(f"Unknown status {status!r}")
        row = self.db.one("SELECT * FROM claims WHERE id = ?", (claim_id,))
        if row is None or not row["block_id"]:
            raise LookupError(claim_id)
        self.app.notes.patch(row["note_id"], lambda doc: doc.update_claim(row["block_id"], status=status),
                             actor="user", history=f"Claim marked {status}" + (f": {reason}" if reason else ""))
        if status in ("user-verified", "disputed", "outdated"):
            self.app.review.resolve_by_key_prefix(f"claim:{row['note_id']}#{row['block_id']}", f"marked {status}")
        if status == "disputed" and reason:
            note = self.app.notes.get_row(row["note_id"])
            self.reflect(f"Disputed a claim in {wikilink(note['path'], note['title'])}: «{truncate(row['text'], 200)}» "
                         f"— {reason}", kind="dispute")
        return {"claim": claim_id, "status": status}

    # ------------------------------------------------------------------ reflect
    def reflect(self, text: str, *, kind: str = "lesson") -> None:
        text = re.sub(r"\s+", " ", text or "").strip()
        if not text:
            return
        try:
            row = self.app.notes.get_row(REFLECTION_ID)
        except LookupError:
            self.app.init_vault()
            self.app.refresh_index()
            row = self.app.notes.get_row(REFLECTION_ID)
        stamp = utcnow().strftime("%Y-%m-%d")
        line = f"- {stamp} · **{kind}** · {text}"

        def mutate(doc: NoteDocument):
            while doc.lines and doc.lines[-1].strip() == "":
                doc.lines.pop()
            doc.lines.extend([line, ""])
            return True

        self.app.notes.patch(row["id"], mutate)

    # ------------------------------------------------------------------ forget
    def forget(self, target: str, *, permanent: bool = False) -> ForgetReport:
        """Forget something, with every record derived from it.

        ``target`` may be a claim id (``note_id#block``), a memory id (``note_id:ref``, as listed by
        :meth:`list`) or a note id/path. Memory lines (personal, reflective, conclusions) are removed from
        their note; whole-note summaries can only be forgotten together with their note.
        """
        target = (target or "").strip()
        if not target:
            raise ValueError("Nothing to forget.")
        if "#" in target:
            return self._forget_claim(target, permanent=permanent)
        mem = self.db.one("SELECT * FROM memories WHERE id = ?", (target,)) if ":" in target else None
        if mem is not None:
            if mem["kind"] == "semantic" and "#" in (mem["ref"] or ""):
                return self._forget_claim(mem["ref"], permanent=permanent)
            if mem["kind"] in ("personal", "reflective") or target.split(":", 1)[1].startswith("c"):
                return self._forget_line(mem, permanent=permanent)
            raise MemoryError_("That memory is the summary of a note; forget the note itself "
                               f"({mem['note_id']}) or edit its summary.")
        if ":" in target and self.db.one("SELECT 1 FROM notes WHERE id = ? OR path = ?", (target, target)) is None:
            raise LookupError(target)
        return self._forget_note(target, permanent=permanent)

    def _after_partial_forget(self, rel_path: str, permanent: bool) -> list[str]:
        """Earlier versions of the note still contain what was removed: purge them, or say so."""
        if permanent:
            self.app.fs.purge_history_for(rel_path)
            return []
        return ["Earlier versions of this note in SYNAPSE's version history still contain it; forget it "
                "permanently to purge that note's version history."]

    def _forget_line(self, mem, *, permanent: bool = False) -> ForgetReport:
        """Remove one memory line (a Profile entry, a Reflection Log entry or a key conclusion)."""
        ref = mem["ref"] or ""
        norm = normalize_name(mem["text"])

        def mutate(doc: NoteDocument):
            if ref and not re.match(r"^L\d+$", ref) and "_" not in ref:
                for i, line in enumerate(doc.lines):
                    if re.search(r"\^" + re.escape(ref) + r"\s*$", line):
                        del doc.lines[i]
                        return True
            for i, line in enumerate(doc.lines):
                m = re.match(r"^\s*[-*+]\s+(.*)$", line)
                if not m:
                    continue
                content = re.sub(r"\s\^[A-Za-z0-9-]+\s*$", "", m.group(1))
                if normalize_name(strip_markdown(content)) == norm:
                    del doc.lines[i]
                    return True
            return False

        result = self.app.notes.patch(mem["note_id"], mutate, actor="user", history=f"Forgot a {mem['kind']} memory")
        if not result.changed:
            raise LookupError(f"The line for memory {mem['id']} was not found (was it already edited?)")
        self.app.search.vectors.forget_hashes([mem["hash"]] if mem["hash"] else [])
        self.app.sentinel.audit("user", "forget-memory" + ("-permanent" if permanent else ""), mem["id"], "")
        notes = self._after_partial_forget(result.path, permanent)
        removed = ["memory line", "memory index row", "cached vector"] + (["version history"] if permanent else [])
        return ForgetReport(mem["id"], f"{mem['kind']}-memory", removed, notes)

    def _forget_claim(self, claim_id: str, *, permanent: bool = False) -> ForgetReport:
        row = self.db.one("SELECT * FROM claims WHERE id = ?", (claim_id,))
        if row is None or not row["block_id"]:
            raise LookupError(claim_id)

        def mutate(doc: NoteDocument):
            if not doc.remove_claim(row["block_id"]):
                return False
            # Drop footnote definitions that no other line references any more.
            text = "\n".join(doc.lines)
            for label in re.findall(r"^\[\^([^\]\s]+)\]:", text, flags=re.M):
                if not re.search(r"\[\^" + re.escape(label) + r"\](?!:)", text):
                    doc.remove_footnote(label)
            return True

        result = self.app.notes.patch(row["note_id"], mutate, actor="user", history="Removed a claim (forgotten by the user)")
        self.app.search.vectors.forget_hashes([row["hash"]] if row["hash"] else [])
        self.app.review.resolve_by_key_prefix(f"claim:{row['note_id']}#{row['block_id']}", "claim removed")
        self.app.sentinel.audit("user", "forget-claim" + ("-permanent" if permanent else ""), claim_id, "")
        notes = self._after_partial_forget(result.path, permanent)
        removed = ["claim line", "claim index", "cached vector", "review items"] + (["version history"] if permanent else [])
        return ForgetReport(claim_id, "claim", removed, notes)

    def _forget_note(self, note_id: str, *, permanent: bool) -> ForgetReport:
        row = self.app.notes.get_row(note_id)
        if row["type"] == "system":
            raise MemoryError_("System notes cannot be forgotten (they are regenerated).")
        removed = []
        hashes = [r["hash"] for r in self.db.query("SELECT hash FROM chunks WHERE note_id = ?", (row["id"],))]
        hashes += [r["hash"] for r in self.db.query("SELECT hash FROM claims WHERE note_id = ? AND hash IS NOT NULL", (row["id"],))]
        hashes += [r["hash"] for r in self.db.query("SELECT hash FROM memories WHERE note_id = ? AND hash IS NOT NULL", (row["id"],))]
        inbound = [r["src_id"] for r in self.db.query(
            "SELECT DISTINCT src_id FROM links WHERE dst_id = ? AND src_id != ?", (row["id"], row["id"]))]
        conv = self.db.one("SELECT id FROM conversations WHERE note_id = ?", (row["id"],))
        if conv is not None:
            self.app.assistant.conversations.delete(conv["id"], delete_note=True)
            removed += ["conversation messages", "message search index"]
        else:
            self.app.fs.delete_to_trash(row["path"], actor="user")
            self.app.indexer.index_path(row["path"])
        removed += ["note file (moved to SYNAPSE trash)", "search index rows", "graph links", "claims and memories"]
        self.app.search.vectors.forget_hashes(hashes)
        removed.append("cached vectors")
        n = self.app.review.resolve_by_key_prefix(f"claim:{row['id']}#", "note forgotten")
        n += self.db.execute("UPDATE review_items SET status='resolved', resolution='note forgotten', resolved=? "
                             "WHERE status='open' AND data LIKE ?", (iso(), f'%"{row["id"]}"%')).rowcount
        if n:
            removed.append(f"{n} review item(s)")
        self.db.execute("DELETE FROM layout_positions WHERE node_id = ?", (row["id"],))
        for message in self.app.ingest.forget_files(row["id"], permanent=permanent):
            removed.append(message)
        notes = []
        if permanent:
            self.app.fs.purge_history_for(row["path"])
            purged = self.app.fs.purge_trash_for(row["path"])
            removed.append("version history" + (f" and {purged} trash copy(ies)" if purged else ""))
        else:
            notes.append("The note can be restored from SYNAPSE's trash until it is purged "
                         f"(after {self.app.config.vault.trash_days} days), or use permanent deletion.")
        if permanent:
            purge = self.app.backups.purge_note(row["id"], row["path"])
            if purge.get("queued"):
                notes.append("Backups are busy right now; the note will be removed from every backup snapshot "
                             "before the next backup runs.")
            elif purge.get("snapshots_changed"):
                removed.append(f"copies in {purge['snapshots_changed']} backup snapshot(s)")
        elif self.app.backups.list():
            notes.append("Copies inside existing backups remain until those backups rotate out of the retention "
                         "window. Use permanent deletion to remove them from backups as well.")
        if inbound:
            titles = [r["title"] for r in self.db.query(
                f"SELECT title FROM notes WHERE id IN ({','.join('?' * len(inbound))})", inbound)]
            notes.append(f"{len(titles)} note(s) still contain links to it (your text is not edited): "
                         + ", ".join(titles[:8]))
        if permanent:  # keep only the id: the point of permanent deletion is that no copy of the content remains
            self.app.sentinel.audit("user", "forget-note-permanent", row["id"], "")
        else:
            self.app.sentinel.audit("user", "forget-note", row["path"], row["title"])
        return ForgetReport(row["id"], row["type"], removed, notes)
