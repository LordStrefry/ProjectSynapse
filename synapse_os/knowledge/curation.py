"""Curation: acting on the review queue, finding duplicate notes and merging them without losing anything.

Review decisions are written into the notes themselves (a relationship marked accepted or rejected, a claim
marked verified or disputed), so they survive a rebuild of the index and stay visible in Obsidian.

Duplicate detection runs locally and errs on the side of caution. It compares names (titles, aliases, file names,
abbreviations) and, when the semantic model is available, what the notes say. It only proposes: notes that you
have related to each other with a typed relationship (for example "is a type of") are taken to be different
things, and merging is always your decision, made after seeing what will change.

A merge keeps everything:

* the kept note gains the other note's title, aliases and file name as aliases (so searches and old links still
  find it), and its tags, disciplines and projects; the stricter privacy class of the two applies;
* relationships, claims (with their sources, statuses and confidence), open questions and footnotes are merged
  into the matching sections, and any other text is appended under "From “<title>”", headings one level down;
* links to the merged note anywhere in the vault are rewritten to the kept note, keeping the text they showed,
  and references to its id (in ``sources::`` fields and frontmatter) now name the kept note;
* the merged note's file goes to the SYNAPSE trash, where it can be restored, and the merge is recorded in the
  kept note's history, the audit log and the reflection log.
"""

from __future__ import annotations

import difflib
import re
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any

from ..config import privacy_rank
from ..util import iso, loads, new_block_id, normalize_name, truncate
from ..vault.markdown import (
    NoteDocument,
    as_list,
    compute_sections,
    link_name,
    link_target,
    parse_note,
    split_frontmatter,
    split_wikilink,
    strip_markdown,
    wikilink,
)

_WIKILINK = re.compile(r"(!?)\[\[([^\[\]\n]+?)\]\]")
_FOOTNOTE_REF = re.compile(r"\[\^([^\]\s]+)\](?!:)")
_FOOTNOTE_DEF = re.compile(r"^\[\^([^\]\s]+)\]:\s*(.*)$")
_BLOCK_ID = re.compile(r"\s\^([A-Za-z0-9][A-Za-z0-9-]*)\s*$")
_HEADING = re.compile(r"^(#{1,6})(\s+.*)$")

STRUCTURED = ("claims", "relationships", "questions", "sources", "history")
NOT_DUPLICATED = ("system", "conversation", "research", "deck")  # episodic records and decks are not merged
STOP_WORDS = {"the", "and", "for", "with", "from", "into", "of", "in", "on", "a", "an", "to", "by", "vs", "via",
              "or", "at", "as", "its", "their", "de", "la", "le", "et"}
RESERVED_FM = {"id", "title", "type", "created", "updated", "aliases", "tags", "domain", "domains", "projects",
               "privacy", "importance", "merged_from", "synapse"}
DISTINCT_RELATIONS_EXCEPT = {"same_as", "related_to", "mentions", "links_to"}

REVIEW_ACTIONS = {
    "proposed-relation": {"accept": "Accept the relationship", "reject": "Reject the relationship"},
    "low-confidence-claim": {"accept": "I checked it: mark it verified", "reject": "Dispute it"},
    "possible-duplicate": {"reject": "They are different: keep both"},
    "contradiction": {"accept": "I checked: the claim stands (verified)", "reject": "Mark the claim disputed"},
    "unsupported-claim": {"accept": "I checked: it is right (verified)", "reject": "Dispute it"},
    "weak-support": {"accept": "I checked: it is right (verified)", "reject": "Dispute it"},
    "approval-required": {"accept": "Approve and run it", "reject": "Cancel it"},
    "research-failure": {"accept": "Try again"},
    "open-question": {"accept": "Research this"},
    "missing-foundation": {"accept": "Research this"},
}
CLAIM_REVIEW_KINDS = {"low-confidence-claim", "contradiction", "unsupported-claim", "weak-support"}
TASK_REVIEW_KINDS = {"approval-required", "research-failure"}
GAP_REVIEW_KINDS = {"open-question", "missing-foundation"}


class CurationError(ValueError):
    """A curation request that cannot be carried out as asked (explained in the message)."""


@dataclass
class _Pair:
    a: str
    b: str
    score: float = 0.0
    reasons: list[str] = field(default_factory=list)

    def add(self, score: float, reason: str) -> None:
        self.score = max(self.score, score)
        if reason not in self.reasons:
            self.reasons.append(reason)


def _key(title: str) -> str:
    """A comparison key: no case, punctuation, parenthetical abbreviations or simple plurals."""
    text = re.sub(r"\([^)]*\)", " ", normalize_name(title))
    words = re.sub(r"[^\w\s]", " ", text).split()
    return " ".join(w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith(("ss", "us", "is")) else w
                    for w in words)


def _parenthetical(title: str) -> list[str]:
    """Abbreviations given in brackets, as in "Antibody-dependent enhancement (ADE)"; not "(planet)" or "(2019)"."""
    return [normalize_name(p) for p in re.findall(r"\(([A-Z][A-Z0-9-]{1,9})\)", title or "")]


def _distinct_variants(ka: str, kb: str) -> bool:
    """Titles that differ only in a number or a letter name different things: Hepatitis A/B, IL-6/IL-8, Type 1/2."""
    if re.findall(r"\d+", ka) != re.findall(r"\d+", kb):
        return True
    return any(len(t) <= 2 for t in set(ka.split()) ^ set(kb.split()))


def _acronym(title: str) -> str:
    words = [w for w in re.split(r"[\s\-/]+", re.sub(r"\([^)]*\)", " ", normalize_name(title)))
             if w and w not in STOP_WORDS and w[0].isalpha()]
    return "".join(w[0] for w in words) if len(words) >= 2 else ""


class CurationService:
    def __init__(self, app):
        self.app = app
        self.db = app.db
        self._scan_lock = threading.Lock()
        self._merge_lock = threading.Lock()

    # ================================================================================== review queue
    def actions_for(self, kind: str) -> dict[str, str]:
        return {**REVIEW_ACTIONS.get(kind, {}), "done": "Mark as handled", "dismiss": "Dismiss"}

    def actions_for_item(self, item: dict) -> dict[str, str]:
        """The decisions that apply to this item (a contradiction about no saved claim has no claim to verify)."""
        data = item.get("data") or {}
        kind = item["kind"]
        if (kind in CLAIM_REVIEW_KINDS and not (data.get("note_id") and data.get("block_id"))) or \
                (kind in TASK_REVIEW_KINDS and not data.get("task_id")) or \
                (kind in GAP_REVIEW_KINDS and not data.get("gap_id")):
            return {"done": "Mark as handled", "dismiss": "Dismiss"}
        return self.actions_for(kind)

    def apply_review(self, item: dict, action: str, *, note: str = "", actor: str = "user") -> dict:
        """Carry out a decision on a review item; the decision is written into the note it concerns."""
        if item["status"] != "open":
            raise CurationError(f"This item is already {item['status']}.")
        kind, data, note = item["kind"], item.get("data") or {}, (note or "").strip()[:1000]
        result: dict[str, Any] = {}
        if action in ("done", "dismiss"):
            self.app.review.resolve(item["id"], note or action, status="resolved" if action == "done" else "dismissed")
        elif action not in self.actions_for_item(item):
            if kind == "possible-duplicate" and action == "accept":
                raise CurationError("Merging changes notes, so it is done with Merge, which shows what will change "
                                    "first (POST /api/notes/merge, or `synapse merge`).")
            raise CurationError(f"“{action}” does not apply to this kind of item; mark it done or dismiss it.")
        elif kind == "proposed-relation":
            result = self._decide_relation(item, data, accepted=action == "accept", note=note)
        elif kind in CLAIM_REVIEW_KINDS:
            claim_id = f"{data.get('note_id')}#{data.get('block_id')}"
            status = "user-verified" if action == "accept" else "disputed"
            try:
                result = self.app.memory.set_claim_status(claim_id, status, reason=note or "decided in the review queue")
            except LookupError:
                result = {"gone": True}
            self.app.review.resolve(item["id"], f"marked {status}" if not result.get("gone") else
                                    "the claim is no longer in the note")
        elif kind == "possible-duplicate":
            self.app.review.resolve(item["id"], note or "not duplicates: both kept", status="resolved")
            result = {"kept_both": True}
        elif kind in TASK_REVIEW_KINDS:
            from ..nocturne.store import TaskError

            verb = {"approval-required": {"accept": "approve", "reject": "cancel"},
                    "research-failure": {"accept": "retry"}}[kind][action]
            try:
                task = self.app.nocturne.action(data["task_id"], verb)
            except LookupError as exc:
                raise CurationError("That research task no longer exists.") from exc
            except TaskError as exc:
                raise CurationError(str(exc)) from exc
            self.app.review.resolve(item["id"], note or {"approve": "approved", "cancel": "cancelled",
                                                          "retry": "retried"}[verb])
            result = {"task": {k: task.get(k) for k in ("id", "title", "state")}}
        elif kind in GAP_REVIEW_KINDS:
            from ..nocturne.store import TaskError

            try:
                out = self.app.nocturne.research_gap(data["gap_id"])
            except LookupError as exc:
                raise CurationError("That knowledge gap no longer exists.") from exc
            except TaskError as exc:
                raise CurationError(str(exc)) from exc
            self.app.review.resolve(item["id"], note or "research queued")
            result = {"task": {k: out["task"].get(k) for k in ("id", "title", "state")}, "duplicate": out["duplicate"]}
        self.app.sentinel.audit(actor, f"review-{action}", item["id"], truncate(f"{kind}: {item['title']}", 200))
        return {"item": self.app.review.get(item["id"]), "result": result}

    def _decide_relation(self, item: dict, data: dict, *, accepted: bool, note: str) -> dict:
        status = "accepted" if accepted else "rejected"
        rel, target = data.get("relation"), data.get("target")
        changed = False
        try:
            changed = self.app.notes.patch(
                data["note_id"], lambda doc: doc.update_relation(rel, target, status=status,
                                                                 reviewed=iso()[:10]),
                actor="user", history=f"Relationship “{rel} → {target}” {status} in the review queue"
                + (f": {truncate(note, 120)}" if note else "")).changed
        except LookupError:
            pass
        if not changed:
            # Edited or removed in Obsidian meanwhile: nothing to decide any more.
            row = self.db.one("SELECT 1 FROM links WHERE src_id = ? AND rel = ? AND lower(dst_name) = lower(?) "
                              "AND status = ?", (data.get("note_id"), rel, target or "", status))
            if row is None:
                self.app.review.resolve(item["id"], "the relationship is no longer in the note")
                return {"gone": True}
        self.app.review.resolve(item["id"], f"{status}" + (f": {note}" if note else ""))
        if not accepted and note:
            self.app.memory.reflect(f"Rejected a proposed relationship: {data.get('note_title')} — {rel} → {target}. "
                                    f"Why: {note}", kind="decision")
        return {"relation": rel, "target": target, "status": status}

    # ================================================================================== duplicates
    def find_duplicates(self, *, flag: bool = True, min_score: float = 0.7, limit: int = 200) -> list[dict]:
        """Pairs of notes that may describe the same thing, most likely first. ``flag`` adds them to the review queue."""
        with self._scan_lock:
            return self._find_duplicates(flag=flag, min_score=min_score, limit=limit)

    def _find_duplicates(self, *, flag: bool, min_score: float, limit: int) -> list[dict]:
        marks = ",".join("?" * len(NOT_DUPLICATED))
        rows = self.db.query(f"SELECT id, title, type, path, aliases, word_count, domain FROM notes "
                             f"WHERE type NOT IN ({marks})", NOT_DUPLICATED)
        notes = {r["id"]: r for r in rows}
        if len(notes) < 2:
            return []
        names: dict[str, set[str]] = defaultdict(set)
        keys: dict[str, str] = {}
        tokens: dict[str, set[str]] = defaultdict(set)
        for nid, r in notes.items():
            own = {normalize_name(r["title"]), normalize_name(link_target(r["path"]))}
            own |= {normalize_name(a) for a in loads(r["aliases"], [])}
            own |= set(_parenthetical(r["title"]))
            for n in own - {""}:
                names[n].add(nid)
            keys[nid] = _key(r["title"])
            for tok in set(keys[nid].split()):
                if len(tok) >= 3 and tok not in STOP_WORDS:
                    tokens[tok].add(nid)
        pairs: dict[tuple[str, str], _Pair] = {}

        def pair(a: str, b: str) -> _Pair:
            a, b = sorted((a, b))
            return pairs.setdefault((a, b), _Pair(a, b))

        for name, ids in names.items():
            if 1 < len(ids) <= 25:
                for a, b in combinations(sorted(ids), 2):
                    pair(a, b).add(0.95, f"both are called “{name}”")
        for nid, r in notes.items():
            acronym = _acronym(r["title"])
            if len(acronym) >= 3:
                for other in names.get(acronym, ()):
                    if other != nid and len(keys[other].replace(" ", "")) <= 8:
                        pair(nid, other).add(0.75, f"“{notes[other]['title']}” may abbreviate “{r['title']}”")
        candidates: set[tuple[str, str]] = set()
        for ids in tokens.values():
            if 1 < len(ids) <= 150:
                candidates.update(tuple(sorted(p)) for p in combinations(ids, 2))
        for a, b in candidates:
            ka, kb = keys[a], keys[b]
            if not ka or not kb:
                continue
            if ka == kb:
                pair(a, b).add(0.9, "the same title apart from case, punctuation or plural")
                continue
            if _distinct_variants(ka, kb):
                continue
            ratio = difflib.SequenceMatcher(None, ka, kb).ratio()
            if ratio >= 0.88:
                pair(a, b).add(round(0.85 * ratio, 3), f"very similar titles ({ratio:.0%} alike)")
        self._semantic_evidence(pairs, notes)

        # Notes you have related with a typed relationship are different things (unless you said "same as").
        related: dict[tuple[str, str], set[str]] = defaultdict(set)
        for r in self.db.query("SELECT src_id, dst_id, rel FROM links WHERE kind = 'relation' AND dst_id IS NOT NULL "
                               "AND COALESCE(status, '') != 'rejected'"):
            related[tuple(sorted((r["src_id"], r["dst_id"])))].add(r["rel"])
        inbound = {r["dst_id"]: r["n"] for r in self.db.query(
            "SELECT dst_id, COUNT(*) AS n FROM links WHERE dst_id IS NOT NULL GROUP BY dst_id")}
        out = []
        for (a, b), p in pairs.items():
            rels = related.get((a, b), set())
            if "same_as" in rels:
                p.add(0.97, "you marked them as the same")
            elif rels - DISTINCT_RELATIONS_EXCEPT:
                continue
            ta, tb = notes[a]["type"], notes[b]["type"]
            score = p.score - (0.25 if ta != tb and "note" not in (ta, tb) else 0.0)
            if score < min_score:
                continue

            def weight(nid: str) -> float:
                return inbound.get(nid, 0) * 3 + (notes[nid]["word_count"] or 0) / 100 + (notes[nid]["type"] != "note")

            keep, other = (a, b) if weight(a) >= weight(b) else (b, a)
            out.append({"a": self._brief(notes[a]), "b": self._brief(notes[b]), "score": round(score, 3),
                        "reasons": p.reasons, "suggested_keep": keep, "suggested_merge": other,
                        "review_id": None})
        out.sort(key=lambda d: -d["score"])
        out = out[:limit]
        if flag:
            for d in out:
                a, b = d["a"], d["b"]
                key = f"dup:{min(a['id'], b['id'])}:{max(a['id'], b['id'])}"
                d["review_id"] = self.app.review.add(
                    "possible-duplicate", f"“{a['title']}” and “{b['title']}” may be the same",
                    "; ".join(d["reasons"]).capitalize() + ". Merge them, or keep both if they are different.",
                    dedupe_key=key, data={"a": a["id"], "b": b["id"], "titles": [a["title"], b["title"]],
                                          "score": d["score"], "reasons": d["reasons"],
                                          "suggested_keep": d["suggested_keep"], "note_title": a["title"]})
                if d["review_id"] is None:
                    existing = self.db.one("SELECT id, status FROM review_items WHERE dedupe_key = ?", (key,))
                    d["review_id"], d["review_status"] = (existing["id"], existing["status"]) if existing else (None, None)
        return out

    def _semantic_evidence(self, pairs: dict, notes: dict) -> None:
        """Add what the semantic model says about the candidate pairs (only with a real embedding model)."""
        try:
            vectors = self.app.graph.note_vectors()
        except Exception:  # noqa: BLE001 - similarity is optional evidence
            return
        if not vectors or not vectors[3]:
            return
        ids, matrix, _model, _semantic = vectors
        index = {nid: i for i, nid in enumerate(ids)}
        for (a, b), p in pairs.items():
            if a in index and b in index:
                cosine = float(matrix[index[a]] @ matrix[index[b]])
                if cosine >= 0.9:
                    p.add(min(0.99, p.score + 0.05), f"their content is very similar ({cosine:.2f})")
                elif cosine < 0.5 and p.score < 0.95:
                    p.score -= 0.15  # similar names, different subjects

    @staticmethod
    def _brief(row) -> dict:
        return {"id": row["id"], "title": row["title"], "type": row["type"], "path": row["path"],
                "domain": row["domain"], "words": row["word_count"]}

    # ================================================================================== merge
    def _names_resolving_to(self, note_id: str) -> set[str]:
        out = set()
        for r in self.db.query("SELECT name FROM note_names WHERE note_id = ?", (note_id,)):
            hit = self.db.one("SELECT note_id FROM note_names WHERE name = ? ORDER BY CASE kind WHEN 'title' THEN 0 "
                              "WHEN 'file' THEN 1 ELSE 2 END, note_id LIMIT 1", (r["name"],))
            if hit and hit["note_id"] == note_id:
                out.add(r["name"])
        return out

    def _id_referrers(self, note_id: str) -> set[str]:
        like = f"%{note_id}%"
        found = {r["note_id"] for r in self.db.query("SELECT DISTINCT note_id FROM claims WHERE sources LIKE ?", (like,))}
        found |= {r["src_id"] for r in self.db.query("SELECT DISTINCT src_id FROM links WHERE sources LIKE ?", (like,))}
        found |= {r["id"] for r in self.db.query("SELECT id FROM notes WHERE frontmatter LIKE ? AND id != ?",
                                                 (like, note_id))}
        return found

    def merge_plan(self, keep_id: str, merge_id: str) -> dict:
        """What merging ``merge_id`` into ``keep_id`` would do. Changes nothing."""
        keep, other = self.app.notes.get_row(keep_id), self.app.notes.get_row(merge_id)
        if keep["id"] == other["id"]:
            raise CurationError("A note cannot be merged into itself.")
        for row in (keep, other):
            if row["type"] in ("system", "conversation"):
                raise CurationError(f"“{row['title']}” is a {row['type']} note; those are not merged.")
            if row["parse_error"]:
                raise CurationError(f"“{row['title']}” has unreadable frontmatter; fix it in Obsidian first.")
        parsed = parse_note(self.app.fs.read_text(other["path"]), other["path"])
        linkers = [r["src_id"] for r in self.db.query(
            "SELECT DISTINCT src_id FROM links WHERE dst_id = ? AND src_id NOT IN (?, ?)",
            (other["id"], keep["id"], other["id"]))]
        id_refs = self._id_referrers(other["id"]) - {keep["id"], other["id"]}
        touched = sorted(set(linkers) | id_refs)
        titles = [r["title"] for r in self.db.query(
            f"SELECT title FROM notes WHERE id IN ({','.join('?' * len(touched))}) ORDER BY title LIMIT 12",
            touched)] if touched else []
        privacy = max((keep["privacy"] or "personal", other["privacy"] or "personal"), key=privacy_rank)
        free = [s.title for s in compute_sections(parsed.body.split("\n"))
                if s.level >= 2 and s.key not in STRUCTURED and s.title]
        words = len(re.findall(r"\w[\w'’-]*", strip_markdown("\n".join(_free_text(parsed, other["title"])))))
        aliases = [a for a in dict.fromkeys([other["title"], link_target(other["path"]),
                                             *loads(other["aliases"], [])])
                   if normalize_name(a) not in (normalize_name(keep["title"]), normalize_name(link_target(keep["path"])))]
        return {
            "keep": {"id": keep["id"], "title": keep["title"], "path": keep["path"], "type": keep["type"]},
            "merge": {"id": other["id"], "title": other["title"], "path": other["path"], "type": other["type"],
                      "words": other["word_count"]},
            "moves": {"claims": len(parsed.claims), "relationships": len(parsed.relations),
                      "questions": len(parsed.questions), "footnotes": len(parsed.footnotes), "sections": free,
                      "words_of_text": words},
            "new_aliases": aliases,
            "rewrites": {"notes": len(touched), "examples": titles},
            "privacy": {"result": privacy, "changes": privacy != (keep["privacy"] or "personal")},
            "afterwards": f"“{other['title']}” goes to the SYNAPSE trash, where it can be restored. Links that were "
                          f"rewritten keep pointing to “{keep['title']}”.",
        }

    def merge(self, keep_id: str, merge_id: str, *, actor: str = "user") -> dict:
        with self._merge_lock:
            return self._merge(keep_id, merge_id, actor=actor)

    def _merge(self, keep_id: str, merge_id: str, *, actor: str) -> dict:
        plan = self.merge_plan(keep_id, merge_id)
        keep, other = self.app.notes.get_row(keep_id), self.app.notes.get_row(merge_id)
        text = self.app.fs.read_text(other["path"])
        fm, _raw, body, error = split_frontmatter(text)
        if error:
            raise CurationError(f"“{other['title']}” has unreadable frontmatter; fix it in Obsidian first.")
        fm = fm or {}
        parsed = parse_note(text, other["path"])
        other_names = self._names_resolving_to(other["id"]) | {normalize_name(other["title"]),
                                                               normalize_name(link_target(other["path"]))}
        keep_names = {normalize_name(keep["title"]), normalize_name(link_target(keep["path"]))}
        keep_stem = link_target(keep["path"])
        report: dict[str, Any] = {"kept": plan["keep"], "merged": plan["merge"], "claims_added": 0,
                                  "claims_already_there": 0, "relationships": 0, "questions": 0, "footnotes": 0,
                                  "self_relations_removed": [], "sections": plan["moves"]["sections"]}
        block_map: dict[str, str] = {}

        def is_merged(target: str) -> bool:
            return normalize_name(link_name(target)) in other_names

        def is_self(target: str) -> bool:
            name = normalize_name(link_name(target))
            return name in other_names or name in keep_names

        def unlink(line: str, test) -> str:
            """Replace links that would point at the note itself with the text they showed."""
            def plain(m: re.Match) -> str:
                target, _heading, alias = split_wikilink(m.group(2))
                return (alias or link_name(target)) if test(target) else m.group(0)
            return _WIKILINK.sub(plain, line)

        def mutate(doc: NoteDocument) -> bool:
            block_map.clear()
            report.update(claims_added=0, claims_already_there=0, relationships=0, questions=0, footnotes=0,
                          self_relations_removed=[])
            # The kept note's own links to the merged one would point at itself after the merge.
            doc.lines[:] = [unlink(line, is_merged) for line in doc.lines]
            existing_blocks = {m.group(1) for line in doc.lines if (m := _BLOCK_ID.search(line))}
            own = parse_note(doc.render(), keep["path"])
            # Footnotes: reuse an identical one, keep the label when it is free, otherwise rename.
            labels: dict[str, str] = {}
            by_text = {normalize_name(t): label for label, t in own.footnotes.items()}
            for label, note_text in parsed.footnotes.items():
                if normalize_name(note_text) in by_text:
                    labels[label] = by_text[normalize_name(note_text)]
                    continue
                new_label, n = label, 2
                while new_label in own.footnotes or new_label in labels.values():
                    new_label, n = f"{label}-{n}", n + 1
                labels[label] = new_label
                doc.ensure_footnote(new_label, note_text)
                report["footnotes"] += 1

            def relabel(line: str) -> str:
                return _FOOTNOTE_REF.sub(lambda m: f"[^{labels.get(m.group(1), m.group(1))}]", line)

            for claim in parsed.claims:
                if claim.block_id:
                    block_map[claim.block_id] = (claim.block_id if claim.block_id not in existing_blocks
                                                 else new_block_id("c"))
            for claim in parsed.claims:
                attrs = dict(claim.attrs)
                for ref_key in ("supersedes", "superseded_by", "contradicts"):
                    if attrs.get(ref_key) in block_map:
                        attrs[ref_key] = block_map[attrs[ref_key]]
                block, created = doc.add_claim(
                    claim.text, sources=[labels.get(s, s) for s in claim.source_refs],
                    status=attrs.pop("status", None) or "unverified", evidence=attrs.pop("evidence", None),
                    confidence=attrs.pop("confidence", None), by=attrs.pop("by", None),
                    block_id=block_map.get(claim.block_id) if claim.block_id else None, extra=attrs)
                if claim.block_id:
                    block_map[claim.block_id] = block
                report["claims_added" if created else "claims_already_there"] += 1
            for rel in parsed.relations:
                if is_self(rel.raw_target or rel.target):
                    report["self_relations_removed"].append(f"{rel.rel} → {rel.target}")
                    continue
                attrs = dict(rel.attrs)
                if attrs.get("sources"):
                    attrs["sources"] = [s.strip() for s in str(attrs["sources"]).split(",") if s.strip()]
                report["relationships"] += int(doc.add_relation(rel.rel, rel.target, **attrs))
            for line_no, rel_name, target, _attrs in list(reversed(doc._relation_lines())):
                if is_merged(target):
                    del doc.lines[line_no]
                    report["self_relations_removed"].append(f"{rel_name} → {target}")
            for q in parsed.questions:
                qid, created = doc.add_question(q.text)
                if q.answered and qid:
                    doc.set_question_answered(qid, True)
                if q.block_id and qid:
                    block_map[q.block_id] = qid
                report["questions"] += int(created)

            # Everything else the merged note says, headings one level down, under its own section.
            free = [unlink(relabel(line), is_self) for line in _free_text(parsed, other["title"])]
            if free:
                doc.append_to_titled_section(f"From “{other['title']}”", ["", *free])
            lines = parsed.body.split("\n")
            for line in lines[slice(*_section_range(compute_sections(lines), "history"))]:
                if line.strip().startswith(("-", "*")):
                    doc.append_to_section("history", [f"{line.rstrip()} (in “{other['title']}”)"])

            # Frontmatter: names, tags, disciplines, projects, provenance; the stricter privacy wins.
            for key, values in (("aliases", plan["new_aliases"]), ("tags", as_list(fm.get("tags"))),
                                ("projects", as_list(fm.get("projects")))):
                if values:
                    doc.add_fm_list(key, values)
            other_domains = [d for d in [fm.get("domain"), *as_list(fm.get("domains"))] if d]
            if other_domains and not doc.frontmatter.get("domain"):
                doc.set_fm("domain", other_domains[0])
            extra_domains = [d for d in other_domains if d != doc.frontmatter.get("domain")]
            if extra_domains:
                doc.add_fm_list("domains", extra_domains)
            doc.add_fm_list("merged_from", [other["id"]])
            if plan["privacy"]["changes"]:
                doc.set_fm("privacy", plan["privacy"]["result"])
            if fm.get("importance") is not None:
                try:
                    if int(fm["importance"]) > int(doc.frontmatter.get("importance") or 0):
                        doc.set_fm("importance", int(fm["importance"]))
                except (TypeError, ValueError):
                    pass
            created_other, created_keep = str(fm.get("created") or ""), str(doc.frontmatter.get("created") or "")
            if created_other and created_keep and created_other < created_keep:
                doc.set_fm("created", fm["created"])
            for key, value in fm.items():
                if key in RESERVED_FM or key in doc.frontmatter:
                    if key not in RESERVED_FM and isinstance(value, list) and isinstance(doc.frontmatter.get(key), list):
                        doc.add_fm_list(key, value)
                    continue
                doc.set_fm(key, value)
            history = f"Merged “{other['title']}” into this note ({actor})"
            if report["self_relations_removed"]:
                history += "; relationships between the two notes removed: " + ", ".join(report["self_relations_removed"])
            doc.add_history(truncate(history, 400))
            return True

        self.app.notes.patch(keep["id"], mutate, actor=actor)

        # Links elsewhere now point to the kept note, keeping the text they showed (and block references).
        def relink(doc: NoteDocument) -> bool:
            changed = False

            def swap(m: re.Match) -> str:
                bang, inner = m.group(1), m.group(2)
                target, heading, alias = split_wikilink(inner)
                if not is_merged(target):
                    return m.group(0)
                if heading and heading.startswith("^"):
                    heading = "^" + block_map.get(heading[1:], heading[1:])
                new = keep_stem + (f"#{heading}" if heading else "")
                if bang:
                    return f"![[{new}]]"
                shown = alias or link_name(target)
                return f"[[{new}|{shown}]]" if normalize_name(shown) != normalize_name(keep_stem) else f"[[{new}]]"

            for i, line in enumerate(doc.lines):
                new_line = _WIKILINK.sub(swap, line)
                new_line = _replace_id(new_line, other["id"], keep["id"])
                if new_line != line:
                    doc.lines[i] = new_line
                    changed = True
            for key, value in list(doc.frontmatter.items()):
                new_value = _rewrite_value(value, lambda s: _replace_id(_WIKILINK.sub(swap, s), other["id"],
                                                                         keep["id"]))
                if new_value != value:
                    doc.set_fm(key, new_value)
                    changed = True
            return changed

        rewritten = 0
        touched = {r["src_id"] for r in self.db.query("SELECT DISTINCT src_id FROM links WHERE dst_id = ?",
                                                      (other["id"],))} | self._id_referrers(other["id"])
        for note_id in sorted(touched - {keep["id"], other["id"]}):
            try:
                rewritten += int(self.app.notes.patch(note_id, relink, actor=actor).changed)
            except Exception as exc:  # noqa: BLE001 - reported; the merged note's title is an alias, so links resolve
                report.setdefault("relink_errors", []).append(f"{note_id}: {type(exc).__name__}")

        trash = self.app.fs.delete_to_trash(other["path"], actor=actor)
        self.app.indexer.index_path(other["path"])
        self.app.indexer.resolve_links()
        self.db.execute("DELETE FROM layout_positions WHERE node_id = ?", (other["id"],))
        resolved = self.app.review.resolve_for_claim(other["id"], "", "note merged")
        resolved += self.app.review.resolve_by_key_prefix(f"rel:{other['id']}:", "note merged")
        resolved += self.db.execute(
            "UPDATE review_items SET status = 'resolved', resolution = 'merged', resolved = ? WHERE status = 'open' "
            "AND kind = 'possible-duplicate' AND (data LIKE ? OR data LIKE ?)",
            (iso(), f'%"{other["id"]}"%', f'%"{keep["id"]}"%')).rowcount
        self.app.sentinel.audit(actor, "notes-merged", f"{other['id']}->{keep['id']}",
                                truncate(f"“{other['title']}” into “{keep['title']}”", 300))
        keep_row = self.app.notes.get_row(keep["id"])
        self.app.memory.reflect(f"Merged the duplicate note “{other['title']}” into "
                                f"{wikilink(keep_row['path'], keep_row['title'])}.", kind="decision")
        report.update(notes_relinked=rewritten, review_items_closed=resolved,
                      trash=str(trash.relative_to(self.app.fs.trash_dir)).replace("\\", "/"))
        return report


def _free_text(parsed, title: str) -> list[str]:
    """The merged note's text outside the structured sections, headings one level down, without footnote lines."""
    lines = parsed.body.split("\n")
    sections = compute_sections(lines)
    skip: set[int] = set()
    for sec in sections:
        if sec.key in STRUCTURED and 2 <= sec.level <= 3:
            skip.update(range(sec.heading_line, sec.end))
        elif sec.level == 1:
            skip.add(sec.heading_line)
    named = {s.heading_line for s in sections if s.key}
    headings = {s.heading_line for s in sections if s.heading_line >= 0}
    out: list[str] = []
    for i, line in enumerate(lines):
        if i in skip or _FOOTNOTE_DEF.match(line):
            continue
        if i in headings and (m := _HEADING.match(line)):
            level = min(6, len(m.group(1)) + 1)
            text = m.group(2).strip()
            if level <= 3 and i in named:  # would otherwise be read as one of SYNAPSE's own sections
                text += f" (from {title})"
            line = "#" * level + " " + text
        if line.strip() or (out and out[-1].strip()):
            out.append(line)
    while out and not out[-1].strip():
        out.pop()
    return out


def _section_range(sections, key: str) -> tuple[int, int]:
    for sec in sections:
        if sec.key == key and 2 <= sec.level <= 3:
            return sec.start, sec.end
    return 0, 0


def _replace_id(text: str, old: str, new: str) -> str:
    if old not in text:
        return text
    return re.sub(r"(?<![\w-])" + re.escape(old) + r"(?![\w-])", new, text)


def _rewrite_value(value: Any, func) -> Any:
    if isinstance(value, str):
        return func(value)
    if isinstance(value, list):
        return [_rewrite_value(v, func) for v in value]
    if isinstance(value, dict):
        return {k: _rewrite_value(v, func) for k, v in value.items()}
    return value
