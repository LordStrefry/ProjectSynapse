"""Curriculum coverage: how much of each GENESIS outline the vault actually holds.

Everything is measured from the vault's own index, so it can be rebuilt with ``synapse rebuild`` and never claims
more than the notes show. A concept counts as:

- **acquired** when a knowledge note's title or alias is the concept's name or one of its aliases;
- **indexed** when that note is in the search index;
- **synthesized** when the note explains it in at least ``SYNTHESIZED_WORDS`` words;
- **verified** when at least one claim in the note is in the verified layer (its source was found to state it, it
  was computed, or you confirmed it) and no claim in the note was found contradicted;
- **connected** when the note is linked to at least one other note;
- **awaiting review** when the note has open review items, relationships still proposed, or unchecked claims.

These are measurements of notes, not of understanding: a covered concept is not a mastered one.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta

from ..cortex.certainty import knowledge_layer
from ..util import iso
from .catalog import LEVEL_LABELS, LEVELS, Catalog, Concept, Unit, load_catalog

CONCEPT_TYPES = ("concept", "entity", "procedure", "note", "course", "analysis", "question", "hypothesis")
SYNTHESIZED_WORDS = 80
STATES = ("acquired", "indexed", "synthesized", "verified", "connected", "review")
STATE_LABELS = {
    "acquired": "Acquired: a note exists for the concept",
    "indexed": "Indexed: the note is in the search index",
    "synthesized": f"Synthesized: the note explains it in at least {SYNTHESIZED_WORDS} words",
    "verified": "Claims verified: a claim in the note is verified (by its source, a calculation or you) and none is "
                "contradicted",
    "connected": "Connected: the note is linked to at least one other note",
    "review": "Awaiting review: open review items, proposed relationships or unchecked claims",
}
CONTESTED = ("disputed", "retracted-source")  # claim statuses that count as contradicted
COVERED_SHARE = 0.6  # a unit is covered when this share of its concepts is acquired and synthesized


def _chunks(items: list, n: int = 500):
    for i in range(0, len(items), n):
        yield items[i:i + n]


def _blank() -> dict:
    return {"concepts": 0, **{s: 0 for s in STATES}}


def _add(total: dict, status: dict) -> None:
    total["concepts"] += 1
    for s in STATES:
        total[s] += 1 if status.get(s) else 0


class Coverage:
    def __init__(self, app, catalog: Catalog | None = None):
        self.app = app
        self.db = app.db
        self.catalog = catalog or load_catalog()
        self._names: dict[str, str] | None = None
        self._stats: dict[str, dict] = {}

    # ------------------------------------------------------------------ matching concepts to notes
    def names(self) -> dict[str, str]:
        """Normalised title/alias → id of the knowledge note that bears it (titles win over aliases)."""
        if self._names is None:
            rank = {"title": 0, "alias": 1, "file": 2}
            best: dict[str, tuple[int, str]] = {}
            q = ("SELECT nn.name, nn.note_id, nn.kind FROM note_names nn JOIN notes n ON n.id = nn.note_id "
                 f"WHERE n.type IN ({','.join('?' * len(CONCEPT_TYPES))})")
            for r in self.db.query(q, CONCEPT_TYPES):
                r_rank = rank.get(r["kind"], 3)
                if r["name"] not in best or r_rank < best[r["name"]][0]:
                    best[r["name"]] = (r_rank, r["note_id"])
            self._names = {k: v[1] for k, v in best.items()}
        return self._names

    def note_for(self, concept: Concept) -> str | None:
        names = self.names()
        for k in concept.keys:
            if k in names:
                return names[k]
        for k in concept.keys:  # a simple plural ("Mutations" for "Mutation")
            if k + "s" in names:
                return names[k + "s"]
        return None

    # ------------------------------------------------------------------ per-note facts
    def stats(self, note_ids: list[str]) -> dict[str, dict]:
        todo = [n for n in dict.fromkeys(note_ids) if n and n not in self._stats]
        for part in _chunks(todo):
            marks = ",".join("?" * len(part))
            out = {r["id"]: {"title": r["title"], "path": r["path"], "words": r["word_count"] or 0,
                             "created": r["created"], "updated": r["updated"], "indexed": bool(r["indexed_at"]),
                             "chunks": 0, "links": 0, "proposed": 0, "claims": 0, "verified": 0, "contradicted": 0,
                             "unchecked": 0, "review": 0}
                   for r in self.db.query(f"SELECT id, title, path, word_count, created, updated, indexed_at FROM notes "
                                          f"WHERE id IN ({marks})", part)}
            for r in self.db.query(f"SELECT note_id, COUNT(*) AS n FROM chunks WHERE note_id IN ({marks}) "
                                   "GROUP BY note_id", part):
                out[r["note_id"]]["chunks"] = r["n"]
            for r in self.db.query(f"SELECT src_id AS id, COUNT(*) AS n, SUM(CASE WHEN status = 'proposed' THEN 1 "
                                   f"ELSE 0 END) AS proposed FROM links WHERE src_id IN ({marks}) AND dst_id IS NOT "
                                   "NULL AND dst_id != src_id GROUP BY src_id", part):
                out[r["id"]]["links"] += r["n"]
                out[r["id"]]["proposed"] += r["proposed"] or 0
            for r in self.db.query(f"SELECT dst_id AS id, COUNT(*) AS n FROM links WHERE dst_id IN ({marks}) AND "
                                   "src_id != dst_id GROUP BY dst_id", part):
                out[r["id"]]["links"] += r["n"]
            for r in self.db.query(
                    "SELECT c.note_id, c.status, (SELECT COUNT(*) FROM claim_evidence e WHERE e.claim_id = c.id) AS "
                    "lines, (SELECT COUNT(*) FROM claim_evidence e WHERE e.claim_id = c.id AND e.verdict = "
                    f"'contradicts') AS against FROM claims c WHERE c.note_id IN ({marks})", part):
                s = out[r["note_id"]]
                s["claims"] += 1
                layer = knowledge_layer(r["status"])
                if r["against"] or r["status"] in CONTESTED:
                    s["contradicted"] += 1
                elif layer == "verified":
                    s["verified"] += 1
                elif layer == "candidate" and not r["lines"]:
                    s["unchecked"] += 1
            for r in self.db.query(
                    "SELECT json_extract(data, '$.note_id') AS nid, COUNT(*) AS n FROM review_items WHERE status = "
                    f"'open' AND json_extract(data, '$.note_id') IN ({marks}) GROUP BY nid", part):
                out[r["nid"]]["review"] = r["n"]
            self._stats.update(out)
        return {n: self._stats[n] for n in note_ids if n in self._stats}

    def concept_status(self, concept: Concept) -> dict:
        note_id = self.note_for(concept)
        status: dict = {"name": concept.label, "note_id": note_id}
        if not note_id:
            return {**status, **{s: False for s in STATES}}
        s = self.stats([note_id]).get(note_id)
        if not s:
            return {**status, "note_id": None, **{st: False for st in STATES}}
        return {**status, "note_title": s["title"], "acquired": True, "indexed": s["indexed"] and s["chunks"] > 0,
                "synthesized": s["words"] >= SYNTHESIZED_WORDS, "verified": s["verified"] > 0 and not s["contradicted"],
                "connected": s["links"] > 0, "review": bool(s["review"] or s["proposed"] or s["unchecked"]),
                "words": s["words"], "claims": {k: s[k] for k in ("claims", "verified", "contradicted", "unchecked")},
                "acquired_on": (s["created"] or "")[:10] or None}

    # ------------------------------------------------------------------ units and disciplines
    def prefetch(self, units: list[Unit]) -> None:
        ids = [n for u in units for c in u.concepts if (n := self.note_for(c))]
        self.stats(ids)

    def unit(self, unit: Unit) -> dict:
        concepts = [self.concept_status(c) for c in unit.concepts]
        totals = _blank()
        for c in concepts:
            _add(totals, c)
        covered = sum(1 for c in concepts if c["acquired"] and c["synthesized"])
        requires = [{"id": r, "title": self.catalog.units[r].title, "discipline": self.catalog.units[r].discipline}
                    for r in unit.requires if r in self.catalog.units]
        return {**unit.as_dict(), "concepts": concepts, "totals": totals, "requires_units": requires,
                "covered": bool(concepts) and covered / len(concepts) >= COVERED_SHARE}

    def unit_covered(self, unit: Unit) -> bool:
        return self.unit(unit)["covered"]

    def discipline(self, discipline_id: str, *, detail: bool = True) -> dict:
        d = self.catalog.disciplines[discipline_id]
        self.prefetch(d.units)
        units = [self.unit(u) for u in d.units]
        totals, by_level = _blank(), {lvl: _blank() for lvl in LEVELS}
        seen: set[str] = set()
        for u in units:
            for c in u["concepts"]:
                key = c["name"].casefold()
                if key in seen:  # a concept taught in two units counts once
                    continue
                seen.add(key)
                _add(totals, c)
                _add(by_level[u["level"]], c)
        out = {**d.as_dict(), "totals": totals, "by_level": by_level,
               "units_covered": sum(1 for u in units if u["covered"]), "units": len(units)}
        if detail:
            out["unit_list"] = units
            out["links"] = [lk for lk in self.links() if lk["disciplines"] & {discipline_id}]
            for lk in out["links"]:
                lk["disciplines"] = sorted(lk["disciplines"])
        return out

    def links(self) -> list[dict]:
        """The curriculum's cross-disciplinary links, and whether the vault already links the two notes."""
        out = []
        for lk in self.catalog.links:
            ends = []
            disciplines: set[str] = set()
            for name in (lk.src, lk.dst):
                hits = self.catalog.find(name)
                disciplines |= {u.discipline for u, _c in hits}
                ends.append(self.note_for(hits[0][1]) if hits else None)
            linked = False
            if ends[0] and ends[1]:
                linked = bool(self.db.scalar("SELECT COUNT(*) FROM links WHERE (src_id = ? AND dst_id = ?) OR "
                                             "(src_id = ? AND dst_id = ?)", (ends[0], ends[1], ends[1], ends[0])))
            out.append({"from": lk.src, "rel": lk.rel, "to": lk.dst, "why": lk.why, "from_note": ends[0],
                        "to_note": ends[1], "both_acquired": bool(ends[0] and ends[1]), "linked": linked,
                        "disciplines": disciplines})
        return out

    def summary(self) -> dict:
        disciplines = [self.discipline(d, detail=False) for d in self.catalog.disciplines]
        totals = _blank()
        seen: set[str] = set()
        for d in self.catalog.disciplines.values():
            for u in d.units:
                for c in u.concepts:
                    key = c.label.casefold()
                    if key not in seen:
                        seen.add(key)
                        _add(totals, self.concept_status(c))
        links = self.links()
        return {"measured": iso(), "states": STATE_LABELS, "levels": [{"key": k, "label": LEVEL_LABELS[k]} for k in LEVELS],
                "disciplines": disciplines, "totals": totals, "covered_share": COVERED_SHARE,
                "links": {"total": len(links), "both_acquired": sum(1 for x in links if x["both_acquired"]),
                          "linked": sum(1 for x in links if x["linked"])},
                "note": "Coverage counts notes in your vault. It does not measure understanding or mastery."}

    def growth(self, days: int = 90) -> list[dict]:
        """Curriculum concepts acquired per day (by the date their note was created), with a running total."""
        start = date.today() - timedelta(days=max(1, min(days, 3650)) - 1)
        per_day: Counter = Counter()
        before = 0
        seen: set[str] = set()
        for u in self.catalog.units.values():
            for c in u.concepts:
                note_id = self.note_for(c)
                if not note_id or note_id in seen:
                    continue
                seen.add(note_id)
                created = (self.stats([note_id]).get(note_id) or {}).get("created") or ""
                try:
                    day = date.fromisoformat(created[:10])
                except ValueError:
                    continue
                if day < start:
                    before += 1
                else:
                    per_day[day] += 1
        out, running = [], before
        for i in range((date.today() - start).days + 1):
            day = start + timedelta(days=i)
            running += per_day[day]
            out.append({"day": day.isoformat(), "acquired": per_day[day], "total": running})
        return out
