"""Each specialised agent's own toolkit: a deterministic briefing assembled from SYNAPSE's services.

An agent is more than a persona. Before the model writes, the agent's toolkit looks things up in the vault —
CRITIC the verification status of the claims involved and the evidence level of their sources, CARTOGRAPHER the
typed relationships and paths between the concepts, MENTOR what you have demonstrated you know, STRATEGIST your
projects' deadlines — and hands the result to the model as facts produced by SYNAPSE, not by AI. When no language
model is available the briefing is shown on its own, so every agent still does useful work at no cost.

Briefings only cover notes the current provider may see (``visible``), so they never leak withheld content.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Callable

from ..util import truncate

Visible = Callable[[str | None], bool]
ESTABLISHED = {"accepted", "user", "verified", "source-supported", ""}
WEAK_CLAIMS = {"ai-generated", "unverified", "proposed", "disputed", "retracted", "superseded"}


def briefing(app, agent_key: str, *, question: str, note_ids: list[str], project_id: str | None,
             visible: Visible) -> str | None:
    """The agent's briefing, or None for agents without one (CORE, SCHOLAR's lives in its sources block)."""
    builder = BUILDERS.get(agent_key)
    if builder is None:
        return None
    try:
        lines = builder(app, question=question, note_ids=note_ids, project_id=project_id, visible=visible)
    except Exception:  # noqa: BLE001 - a briefing is a bonus; never let it break answering
        import logging

        logging.getLogger(__name__).exception("briefing for %s failed", agent_key)
        return None
    lines = [line for line in lines if line]
    return "\n".join(lines) if lines else None


# ---------------------------------------------------------------------------------------------- helpers
def _titles(app, ids) -> dict[str, dict]:
    ids = list(dict.fromkeys(ids))
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    return {r["id"]: dict(r) for r in app.db.query(
        f"SELECT id, title, type, privacy, status, updated, domain FROM notes WHERE id IN ({marks})", tuple(ids))}


def _visible_ids(app, ids, visible: Visible) -> list[str]:
    info = _titles(app, ids)
    return [i for i in ids if i in info and visible(info[i]["privacy"])]


# ---------------------------------------------------------------------------------------------- agents
def archivist(app, *, question, note_ids, project_id, visible) -> list[str]:
    ids = _visible_ids(app, note_ids, visible)
    info = _titles(app, ids)
    out = []
    if ids:
        kinds = Counter(info[i]["type"] for i in ids)
        out.append("Notes found on this topic: " + ", ".join(f"{n} {k}" for k, n in kinds.most_common()) + ".")
        dated = sorted(ids, key=lambda i: info[i]["updated"] or "")
        out.append(f"Oldest: “{info[dated[0]]['title']}” (updated {(info[dated[0]]['updated'] or '')[:10]}); newest: "
                   f"“{info[dated[-1]]['title']}” (updated {(info[dated[-1]]['updated'] or '')[:10]}).")
        marks = ",".join("?" * len(ids))
        orphans = [info[r["id"]]["title"] for r in app.db.query(
            f"SELECT n.id FROM notes n WHERE n.id IN ({marks}) AND NOT EXISTS (SELECT 1 FROM links l WHERE "
            f"(l.src_id = n.id OR l.dst_id = n.id) AND l.dst_id IS NOT NULL)", tuple(ids))]
        if orphans:
            out.append("Not linked to anything yet: " + ", ".join(orphans) + ".")
    dups = []
    for item in app.review.list("open", kind="possible-duplicate", limit=300):
        data = item.get("data") if isinstance(item.get("data"), dict) else json.loads(item.get("data") or "{}")
        pair = {data.get("a"), data.get("b")}
        if pair & set(ids) and all(visible(_titles(app, [p]).get(p, {}).get("privacy")) for p in pair if p):
            dups.append(" ≈ ".join(data.get("titles") or []) + f" (score {data.get('score')})")
    if dups:
        out.append("Possible duplicates awaiting review: " + "; ".join(dups[:5]) + ".")
    open_review = app.db.scalar("SELECT COUNT(*) FROM review_items WHERE status = 'open'") or 0
    out.append(f"Review queue: {open_review} open item(s).")
    return out


def cartographer(app, *, question, note_ids, project_id, visible) -> list[str]:
    ids = _visible_ids(app, note_ids, visible)[:8]
    if not ids:
        return []
    graph = app.graph.graph()
    out, seen = [], set()
    for nid in ids:
        for index in graph.adjacency.get(nid, []):
            e = graph.edges[index]
            if e["kind"] != "relation" or index in seen:
                continue
            a, b = graph.nodes.get(e["source"]), graph.nodes.get(e["target"])
            if not a or not b or not (visible(a.get("privacy")) and visible(b.get("privacy"))):
                continue
            seen.add(index)
            state = "established" if (e["status"] or "") in ESTABLISHED else e["status"]
            out.append(f"- {a['title']} —{e['label']}→ {b['title']} [{state}; {e['category']}]")
    lines = ["Typed relationships recorded in the vault:", *out[:25]] if out else \
        ["No typed relationships are recorded between these notes yet (only plain links, if any)."]
    if len(ids) >= 2 and ids[0] in graph.nodes and ids[1] in graph.nodes:
        try:
            paths = app.graph.paths(ids[0], ids[1], k=1)["paths"]
        except KeyError:
            paths = []
        if paths:
            p = paths[0]
            if all(visible(graph.nodes[n["id"]].get("privacy")) for n in p["nodes"]):
                lines.append(f"Shortest meaningful path: {p['text']} ({'established' if p['established'] else 'not all established'}).")
    lines.append("Causal or mechanistic links that are not established are proposals, not facts.")
    return lines


def critic(app, *, question, note_ids, project_id, visible) -> list[str]:
    ids = _visible_ids(app, note_ids, visible)
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    claims = app.db.query(f"SELECT c.text, c.status, c.evidence, c.sources, n.title FROM claims c JOIN notes n "
                          f"ON n.id = c.note_id WHERE c.note_id IN ({marks})", tuple(ids))
    out = []
    if claims:
        counts = Counter((c["status"] or "unverified") for c in claims)
        out.append("Claims in these notes by status: " + ", ".join(f"{k} {v}" for k, v in counts.most_common()) + ".")
        weak = [c for c in claims if (c["status"] or "unverified") in WEAK_CLAIMS][:8]
        for c in weak:
            out.append(f"- [{c['status'] or 'unverified'}] {truncate(c['text'], 180)} (in “{c['title']}”)")
        unsourced = sum(1 for c in claims if c["sources"] in (None, "", "[]"))
        if unsourced:
            out.append(f"{unsourced} claim(s) cite no source at all.")
    contra = app.db.query(
        f"SELECT s.title AS a, d.title AS b, l.status FROM links l JOIN notes s ON s.id = l.src_id JOIN notes d "
        f"ON d.id = l.dst_id WHERE l.rel = 'contradicts' AND (l.src_id IN ({marks}) OR l.dst_id IN ({marks}))",
        (*ids, *ids))
    for r in contra[:5]:
        out.append(f"Recorded contradiction: “{r['a']}” contradicts “{r['b']}” [{r['status'] or 'accepted'}].")
    sources = app.db.query(
        f"SELECT DISTINCT s.title, s.year, s.study_design, s.evidence_level, s.peer_reviewed, s.retracted FROM links l "
        f"JOIN sources s ON s.note_id = l.dst_id WHERE l.src_id IN ({marks}) LIMIT 20", tuple(ids))
    if sources:
        levels = Counter(s["evidence_level"] or s["study_design"] or "unclassified" for s in sources)
        out.append("Evidence behind linked sources: " + ", ".join(f"{k} {v}" for k, v in levels.most_common()) + ".")
        retracted = [s["title"] for s in sources if s["retracted"]]
        if retracted:
            out.append("RETRACTED sources linked from these notes: " + "; ".join(retracted) + ".")
        preprints = sum(1 for s in sources if s["peer_reviewed"] == 0)
        if preprints:
            out.append(f"{preprints} linked source(s) are not peer reviewed.")
    return out


def mentor(app, *, question, note_ids, project_id, visible) -> list[str]:
    ids = [i for i in _visible_ids(app, note_ids, visible)
           if _titles(app, [i])[i]["type"] not in ("conversation", "source", "document", "project", "deck")][:6]
    learning = app.learning
    out = []
    for nid in ids:
        m = learning.mastery_of(nid)
        out.append(f"- {m['title']}: {m['label'] if 'label' in m else m['level']} — {m['basis']}")
    if out:
        out.insert(0, "What the user has demonstrated (quizzes, flashcards, self-assessment; reading never counts):")
    if ids:
        path = learning.learning_path(ids[0])
        before = [s["title"] for s in path["steps"] if not s["is_target"]]
        if before:
            out.append(f"Recorded prerequisites for “{path['target']['title']}”, in order: " + " → ".join(before) + ".")
    due = learning.overview()["cards"]
    out.append(f"Flashcards due now: {due['due']}.")
    out.append("Explain at the requested level, check understanding with a question, and suggest a flashcard or quiz.")
    return out


def strategist(app, *, question, note_ids, project_id, visible) -> list[str]:
    projects = app.projects
    out = []
    if project_id:
        row = app.db.one("SELECT privacy FROM notes WHERE id = ?", (project_id,))
        if row and visible(row["privacy"]):
            out.append("Current project:\n" + projects.brief(project_id, max_chars=1500))
    active = [p for p in projects.list() if p["status"] in ("active", "planning") and visible(p["privacy"])]
    if active:
        out.append("Active projects: " + "; ".join(
            f"{p['title']} ({p['percent']}% done)" if p["percent"] is not None else p["title"] for p in active[:8]) + ".")
        agenda = [t for t in projects.agenda(days=21)["items"]
                  if visible(app.db.scalar("SELECT privacy FROM notes WHERE id = ?", (t["project_id"],)))][:8]
        if agenda:
            out.append("Coming up (next three weeks, overdue first):")
            out += [f"- {t['due'] or 'no date'}: {t['text']} ({t['project_title']})"
                    + (" — OVERDUE" if t["overdue"] else "") + (" — blocked" if t["blocked"] else "") for t in agenda]
    else:
        out.append("No active projects are recorded in the vault.")
    return out


def explorer(app, *, question, note_ids, project_id, visible) -> list[str]:
    ids = set(_visible_ids(app, note_ids, visible))
    out = []
    for item in app.discovery.list(limit=60):
        refs = {v for v in (item.get("data") or {}).values() if isinstance(v, str)}
        if refs & ids:
            infos = _titles(app, refs)
            if all(visible(i["privacy"]) for i in infos.values()):
                out.append(f"- {item['kind_label']}: {item['title']}")
    lines = ["Discovery suggestions SYNAPSE has already found around these notes:", *out[:6]] if out else []
    if ids:
        marks = ",".join("?" * len(ids))
        open_q = app.db.query(f"SELECT q.text, n.title FROM questions q JOIN notes n ON n.id = q.note_id "
                              f"WHERE q.note_id IN ({marks}) AND q.answered = 0 LIMIT 6", tuple(ids))
        if open_q:
            lines.append("Open questions already recorded: " + "; ".join(f"{q['text']} (in “{q['title']}”)"
                                                                       for q in open_q) + ".")
    lines.append("Label each connection you propose as established, plausible or speculative.")
    return lines


def forge(app, *, question, note_ids, project_id, visible) -> list[str]:
    found = app.search.search(question, limit=6, filters={"types": ["procedure"]})["results"]
    procedures = [r for r in found if visible(r.get("privacy"))]
    if not procedures:
        return ["No procedure notes match this question; if the answer is a method worth keeping, it can be saved as "
                "a procedure note."]
    return ["Procedures already written down in the vault:",
            *[f"- {r['title']}: {truncate(r.get('summary') or r.get('snippet') or '', 160)}" for r in procedures]]


def scholar(app, *, question, note_ids, project_id, visible) -> list[str]:
    terms = [w for w in question.lower().split() if len(w) > 4][:4]
    if not terms:
        return []
    clause = " OR ".join("lower(question) LIKE ?" for _ in terms)
    rows = app.db.query(f"SELECT question, mode, created, summary FROM research_sessions WHERE private = 0 AND "
                        f"({clause}) ORDER BY created DESC LIMIT 4", tuple(f"%{t}%" for t in terms))
    if not rows:
        return []
    return ["Earlier research sessions on related questions:",
            *[f"- {r['created'][:10]} ({r['mode']}): {truncate(r['question'], 140)}" for r in rows]]


BUILDERS = {"archivist": archivist, "cartographer": cartographer, "critic": critic, "mentor": mentor,
            "strategist": strategist, "explorer": explorer, "forge": forge, "scholar": scholar}
