"""GENESIS curricula: outlines of what to learn in each discipline, loaded from the YAML files in ``curricula/``.

A curriculum is a list of units, each at one of five levels, with the concepts it covers and the units that should
come before it (possibly from another discipline). The outlines are teaching structure, not knowledge: nothing in
them is stored as a fact. Coverage (``coverage.py``) measures how much of each outline the vault holds, and
planning (``plan.py``) turns uncovered units into research questions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

from ..util import normalize_name

CURRICULA_DIR = Path(__file__).with_name("curricula")
LEVELS = ("introductory", "undergraduate", "advanced-undergraduate", "graduate", "research")
LEVEL_LABELS = {"introductory": "Introductory foundations", "undergraduate": "Undergraduate",
                "advanced-undergraduate": "Advanced undergraduate", "graduate": "Graduate",
                "research": "Research specialization"}
LINK_RELS = {"prerequisite_for", "application_of", "analogous_to", "relevant_to"}  # never causal
TRACKS = {  # combined files: names that select part of a discipline by unit-id prefix
    "astronomy": {"astronomy": ("astro.",), "astrobiology": ("astrobio.", "astro.research"),
                  "exobiology": ("astrobio.", "astro.research")},
    "computing": {"computer science": ("cs.", "computing."), "artificial intelligence": ("ai.", "computing."),
                  "ai": ("ai.",)},
    "earth-environment": {"earth science": ("earth.",), "geology": ("earth.",),
                          "environmental science": ("env.",), "ecology": ("env.",)},
    "energy-engineering": {"energy science": ("energy.", "energy-engineering."), "energy": ("energy.",),
                           "engineering": ("eng.", "energy-engineering.")},
}
TRACK_LABELS = {"ai": "Artificial intelligence", "exobiology": "Astrobiology"}


def level_rank(level: str | None) -> int:
    return LEVELS.index(level) if level in LEVELS else 1


@dataclass(frozen=True)
class Concept:
    name: str
    aliases: tuple[str, ...] = ()

    @classmethod
    def parse(cls, text: str) -> Concept:
        parts = [p.strip() for p in str(text).split("|") if p.strip()]
        return cls(parts[0], tuple(parts[1:]))

    @property
    def keys(self) -> list[str]:
        """Normalised names that count as this concept (the name, its aliases, without a parenthesised qualifier)."""
        out: list[str] = []
        for n in (self.name, *self.aliases):
            for variant in (n, re.sub(r"\s*\([^)]*\)\s*$", "", n)):
                k = normalize_name(variant)
                if k and k not in out:
                    out.append(k)
        return out

    @property
    def label(self) -> str:
        """The name to show and to write as a note title: the first alias for a Wikipedia-style qualified name."""
        if "(" in self.name and self.aliases:
            return self.aliases[0]
        return self.name


@dataclass
class Unit:
    id: str
    title: str
    level: str
    area: str
    discipline: str
    concepts: list[Concept]
    equations: list[str] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)
    open: list[str] = field(default_factory=list)
    requires: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)  # other names that select this unit ("disease transmission")
    order: int = 0

    def as_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "level": self.level, "level_label": LEVEL_LABELS[self.level],
                "area": self.area, "topics": self.topics, "discipline": self.discipline, "requires": self.requires,
                "concepts": [{"name": c.label, "aliases": [a for a in (c.name, *c.aliases) if a != c.label]}
                             for c in self.concepts],
                "equations": self.equations, "terms": self.terms, "open": self.open}


@dataclass
class Discipline:
    id: str
    title: str
    summary: str
    aliases: list[str]
    domains: list[str]
    references: list[dict]
    units: list[Unit]

    def as_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "summary": self.summary, "aliases": self.aliases,
                "domains": self.domains, "references": self.references,
                "areas": sorted({u.area for u in self.units}), "tracks": sorted(TRACKS.get(self.id, {}))}


@dataclass(frozen=True)
class Link:
    src: str
    rel: str
    dst: str
    why: str


class Catalog:
    def __init__(self, disciplines: list[Discipline], links: list[Link]):
        self.disciplines = {d.id: d for d in disciplines}
        self.units: dict[str, Unit] = {}
        for d in disciplines:
            for u in d.units:
                self.units[u.id] = u
        self.links = links
        self.concepts: dict[str, list[tuple[Unit, Concept]]] = {}
        for u in self.units.values():
            for c in u.concepts:
                for k in c.keys:
                    self.concepts.setdefault(k, []).append((u, c))

    # ------------------------------------------------------------------ checks
    def problems(self) -> list[str]:
        """Inconsistencies in the curriculum files (the tests require none)."""
        out: list[str] = []
        seen: dict[str, str] = {}
        for d in self.disciplines.values():
            for u in d.units:
                if u.id in seen and seen[u.id] != d.id:
                    out.append(f"unit {u.id} is defined in both {seen[u.id]} and {d.id}")
                seen[u.id] = d.id
                if u.level not in LEVELS:
                    out.append(f"{u.id}: unknown level {u.level!r}")
                if not u.concepts:
                    out.append(f"{u.id}: no concepts")
                for r in u.requires:
                    if r not in self.units:
                        out.append(f"{u.id}: requires unknown unit {r}")
                    elif r == u.id:
                        out.append(f"{u.id}: requires itself")
            levels = {u.level for u in d.units}
            missing = [lvl for lvl in LEVELS if lvl not in levels]
            if missing:
                out.append(f"{d.id}: no unit at level(s) {', '.join(missing)}")
        try:
            self.order(list(self.units))
        except ValueError as exc:
            out.append(str(exc))
        for link in self.links:
            if link.rel not in LINK_RELS:
                out.append(f"link {link.src} → {link.dst}: relation {link.rel!r} is not allowed in curricula")
            for end in (link.src, link.dst):
                if not self.find(end):
                    out.append(f"link {link.src} → {link.dst}: no curriculum concept named {end!r}")
        return out

    # ------------------------------------------------------------------ lookups
    def find(self, name: str) -> list[tuple[Unit, Concept]]:
        key = normalize_name(name)
        return self.concepts.get(key) or self.concepts.get(normalize_name(re.sub(r"\s*\([^)]*\)\s*$", "", name))) or []

    def prerequisites(self, unit_id: str, depth: int = 99) -> list[str]:
        """Units that should come before ``unit_id`` (transitively, up to ``depth`` steps), nearest first."""
        out: list[str] = []
        frontier = [unit_id]
        for _ in range(depth):
            nxt: list[str] = []
            for uid in frontier:
                for r in self.units[uid].requires:
                    if r not in out and r != unit_id:
                        out.append(r)
                        nxt.append(r)
            if not nxt:
                break
            frontier = nxt
        return out

    def order(self, unit_ids: list[str]) -> list[str]:
        """``unit_ids`` with prerequisites before the units that need them (a stable topological order)."""
        wanted = set(unit_ids)
        position = {uid: i for i, uid in enumerate(unit_ids)}
        out: list[str] = []
        state: dict[str, int] = {}

        def visit(uid: str, path: tuple[str, ...]) -> None:
            if state.get(uid) == 2:
                return
            if state.get(uid) == 1:
                raise ValueError("prerequisite cycle: " + " → ".join((*path, uid)))
            state[uid] = 1
            for r in sorted(self.units[uid].requires, key=lambda x: position.get(x, 1 << 30)):
                if r in wanted:
                    visit(r, (*path, uid))
            state[uid] = 2
            out.append(uid)

        for uid in sorted(unit_ids, key=lambda x: (level_rank(self.units[x].level), position[x])):
            visit(uid, ())
        return out

    def scope(self, topic: str) -> tuple[str, list[str]] | None:
        """The units a topic names, most specific match first.

        Checked in order: a track of a combined file ("astrobiology"), a discipline's id or title ("epidemiology"),
        an area ("biochemistry"), a unit's topics ("disease transmission"), another name for a discipline ("public
        health"), a unit title, and finally the units that teach a concept of that name ("SIR model").
        """
        key = normalize_name(re.sub(r"[\s.,;:!?]+$", "", topic or ""))
        key = re.sub(r"^(the )?(science|study|field) of ", "", key)
        if not key:
            return None
        for did, tracks in TRACKS.items():
            for name, prefixes in tracks.items():
                if key == name:
                    units = [u.id for u in self.disciplines[did].units if u.id.startswith(prefixes)]
                    return TRACK_LABELS.get(name, name.capitalize()), units
        for d in self.disciplines.values():
            if key in {normalize_name(d.id), normalize_name(d.title)}:
                return d.title, [u.id for u in d.units]
        areas: dict[str, list[str]] = {}
        topics: dict[str, list[str]] = {}
        for u in self.units.values():
            areas.setdefault(normalize_name(u.area), []).append(u.id)
            for t in u.topics:
                topics.setdefault(normalize_name(t), []).append(u.id)
        for k in dict.fromkeys((key, key[:-1] if key.endswith("s") else key)):  # "polymer" finds "Polymers"
            if k in areas and k != "research":
                return self.units[areas[k][0]].area, areas[k]
        if key in topics:
            typed = topic.strip().rstrip(".,;:!?")
            return typed[:1].upper() + typed[1:], topics[key]
        for d in self.disciplines.values():
            if key in {normalize_name(x) for x in d.aliases}:
                return d.title, [u.id for u in d.units]
        for u in self.units.values():
            if key == normalize_name(u.title):
                return u.title, [u.id]
        hits = self.find(key) or (self.find(key[:-1]) if key.endswith("s") else [])
        if hits:
            return hits[0][1].label, sorted({u.id for u, _c in hits}, key=lambda x: self.units[x].order)
        return None

def _load_file(path: Path, order_start: int) -> Discipline:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    units = []
    for i, u in enumerate(raw.get("units") or []):
        units.append(Unit(
            id=str(u["id"]), title=str(u["title"]), level=str(u["level"]), area=str(u.get("area") or raw["title"]),
            discipline=str(raw["id"]), concepts=[Concept.parse(c) for c in u.get("concepts") or []],
            equations=[str(x) for x in u.get("equations") or []], terms=[str(x) for x in u.get("terms") or []],
            open=[str(x) for x in u.get("open") or []], requires=[str(x) for x in u.get("requires") or []],
            topics=[str(x) for x in u.get("topics") or []], order=order_start + i))
    return Discipline(id=str(raw["id"]), title=str(raw["title"]), summary=" ".join(str(raw.get("summary", "")).split()),
                      aliases=[str(a) for a in raw.get("aliases") or []], domains=[str(d) for d in raw.get("domains") or []],
                      references=[dict(r) for r in raw.get("references") or []], units=units)


@lru_cache(maxsize=4)
def load_catalog(directory: str | None = None) -> Catalog:
    folder = Path(directory) if directory else CURRICULA_DIR
    disciplines, links = [], []
    order = 0
    for path in sorted(folder.glob("*.yaml")):
        if path.name == "links.yaml":
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            links = [Link(str(x["from"]), str(x["rel"]), str(x["to"]), str(x.get("why", ""))) for x in raw.get("links") or []]
            continue
        d = _load_file(path, order)
        order += len(d.units)
        disciplines.append(d)
    return Catalog(disciplines, links)
