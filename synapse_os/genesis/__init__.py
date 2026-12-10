"""GENESIS: structured curricula, measured coverage and curriculum-driven learning.

- ``catalog``: the curriculum outlines (``curricula/*.yaml``): disciplines, units at five levels, prerequisites and
  cross-disciplinary links.
- ``coverage``: how much of each outline the vault holds (acquired, indexed, synthesized, verified, connected,
  awaiting review), measured from the vault's index.
- ``curriculum_plan``: used by NOCTURNE's planner to split "learn X" into questions that follow the curriculum,
  foundations first, skipping what the vault already covers.
"""

from __future__ import annotations

from .catalog import LEVEL_LABELS, LEVELS, Catalog, Concept, Unit, level_rank, load_catalog
from .coverage import STATE_LABELS, STATES, Coverage

MODE_FOR_LEVEL = {"introductory": "quick", "undergraduate": "standard", "advanced-undergraduate": "standard",
                  "graduate": "standard", "research": "deep"}
DEFAULT_LEVEL = "undergraduate"
PREREQUISITE_DEPTH = 2


def _join(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def unit_question(unit: Unit) -> dict:
    """One research question that asks for a unit's concepts (search terms: its first concepts)."""
    names = [c.label for c in unit.concepts]
    shown = names[:6]
    more = " and related ideas" if len(names) > len(shown) else ""
    return {"question": f"{unit.title}: what are {_join(shown)}{more}?", "mode": MODE_FOR_LEVEL[unit.level],
            "queries": names[:3], "unit": unit.id, "level": unit.level}


def plan_units(app, topic: str, level: str | None = None, *, limit: int = 8,
               catalog: Catalog | None = None) -> tuple[str, list[Unit], list[str]] | None:
    """The units to study for a topic: those at or below the level, with their missing prerequisites first.

    Returns (what the topic matched, units to study in order, units skipped because the vault covers them), or None
    when no curriculum covers the topic.
    """
    cat = catalog or load_catalog()
    found = cat.scope(topic)
    if not found:
        return None
    label, unit_ids = found
    lowest = min(level_rank(cat.units[u].level) for u in unit_ids)
    target = max(level_rank(level or DEFAULT_LEVEL), lowest)
    chosen = [u for u in unit_ids if level_rank(cat.units[u].level) <= target]
    # A narrow topic (one area) pulls in foundations two steps back; a whole discipline only its direct prerequisites
    depth = PREREQUISITE_DEPTH if len(unit_ids) <= 3 else 1
    extra: list[str] = []
    for uid in chosen:
        for pre in cat.prerequisites(uid, depth=depth):
            if pre not in chosen and pre not in extra and level_rank(cat.units[pre].level) <= target:
                extra.append(pre)
    cov = Coverage(app, cat)
    cov.prefetch([cat.units[u] for u in chosen + extra])
    todo: list[Unit] = []
    skipped: list[str] = []
    for uid in cat.order(chosen + extra):
        unit = cat.units[uid]
        if cov.unit_covered(unit):
            skipped.append(uid)
            continue
        if len(todo) < limit:
            todo.append(unit)
    return label, todo, skipped


def curriculum_plan(app, topic: str, level: str | None = None, *, limit: int = 8) -> list[dict] | None:
    """Sub-questions for a learning request, following the GENESIS curriculum (None when none covers the topic)."""
    planned = plan_units(app, topic, level, limit=limit)
    if planned is None:
        return None
    _label, units, _skipped = planned
    return [unit_question(u) for u in units]


class Genesis:
    """``app.genesis``: the curricula, their coverage and learning requests based on them."""

    def __init__(self, app):
        self.app = app

    @property
    def catalog(self) -> Catalog:
        return load_catalog()

    def coverage(self) -> Coverage:
        return Coverage(self.app, self.catalog)

    def request_for(self, *, discipline: str | None = None, unit: str | None = None,
                    level: str | None = None) -> tuple[str, str | None]:
        """The text of a learning request for a discipline (at a level) or a unit, and its level."""
        cat = self.catalog
        if unit:
            if unit not in cat.units:
                raise LookupError(f"No curriculum unit {unit!r}")
            u = cat.units[unit]
            return f"Learn {u.title}", u.level
        if not discipline or discipline not in cat.disciplines:
            raise LookupError(f"No curriculum {discipline!r}")
        if level and level not in LEVELS:
            raise ValueError(f"Unknown level {level!r}; use one of: {', '.join(LEVELS)}")
        lvl = level or DEFAULT_LEVEL
        return f"Learn {lvl}-level {cat.disciplines[discipline].title}", lvl

    def learn(self, *, discipline: str | None = None, unit: str | None = None, level: str | None = None,
              when: str | None = "tonight", origin: str = "user", origin_ref: str | None = None) -> dict:
        request, lvl = self.request_for(discipline=discipline, unit=unit, level=level)
        return self.app.nocturne.submit(request, kind="learn", level=lvl, when=when, origin=origin,
                                        origin_ref=origin_ref)


__all__ = ["Catalog", "Concept", "Coverage", "Genesis", "LEVELS", "LEVEL_LABELS", "STATES", "STATE_LABELS", "Unit",
           "curriculum_plan", "load_catalog", "plan_units", "unit_question"]
