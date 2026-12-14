"""What each kind of research task does, stage by stage.

Every handler is built from the same parts SYNAPSE uses when you ask a question yourself: the research engine,
the answer pipeline (which writes the vault), CORTEX claim verification and the gap tracker. Nothing here invents
results: when a step cannot run (no connection, no source text, no model) the task says so and either waits or
finishes with what it has.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from ..research.engine import MODES
from ..util import iso, normalize_name, truncate, utcnow
from ..cortex.workflow import Investigation
from . import planner
from .runner import Deferred, LimitReached, TaskContext

log = logging.getLogger(__name__)

CONTRADICTION_VERDICTS = {"disputed", "contradicted", "possible-contradiction", "verified-with-doubt"}
FOLLOW_UP_RELEVANCE = 0.45
STEP_STATES = {"retrieve": "retrieving", "research": "retrieving", "synthesize": "analyzing", "verify": "verifying",
               "extract": "processing", "integrate": "processing", "suggest": "analyzing"}


# ---------------------------------------------------------------------------------------------- shared steps
def ensure_conversation(ctx: TaskContext) -> str:
    """The conversation (and so the research note) that records this request: one per top-level task."""
    store = ctx.store
    task = store.require(ctx.id)
    if task["conversation_id"]:
        return task["conversation_id"]
    root = store.require(task["root_id"]) if task["root_id"] != task["id"] else task
    conv_id = root["conversation_id"]
    if not conv_id:
        conv = ctx.app.assistant.conversations.create(title=root["title"], agent=root["agent"] or "scholar",
                                                      mode=root["mode"] or "standard")
        conv_id = conv["id"]
        store.update(root["id"], conversation_id=conv_id)
    if task["id"] != root["id"]:
        store.update(task["id"], conversation_id=conv_id)
    return conv_id


def note_title(ctx: TaskContext) -> str:
    root = ctx.store.require(ctx.task["root_id"])
    return f"{(root['created'] or iso())[:10]} {root['title']}"


def answer_question(ctx: TaskContext, question: str, *, mode: str, agent: str = "scholar",
                    research: bool = True, queries: list[str] | None = None, reasoning: str | None = None) -> dict:
    """Research a question and answer it through the normal pipeline, writing the findings into the vault."""
    app = ctx.app
    task = ctx.task
    mode = mode if mode in MODES else "standard"
    prefetched = None
    if research and MODES[mode].external:
        prefetched = app.research.search(question, mode, queries=[q for q in queries or [] if q][:3] or None)
        if prefetched.offline and ctx.requests.exhausted:
            raise LimitReached(f"it used all {ctx.requests.limit} of its outside requests")
        if prefetched.offline:
            raise Deferred("no research source could be reached (no internet connection, or blocked)", minutes=15)
        ctx.note(f"Found {len(prefetched.records)} source record(s), selected {len(prefetched.selected)} "
                 f"({', '.join(prefetched.sources_used) or 'no source answered'})")
    conv_id = ensure_conversation(ctx)

    def on_event(kind: str, data: dict) -> None:
        if kind == "step" and data.get("status") == "running" and data.get("key") in STEP_STATES:
            ctx.set_state(STEP_STATES[data["key"]], data.get("label") or "")

    options = {"conversation_id": conv_id, "agent": agent, "mode": mode, "research": research,
               "level": _level_key(task["level"]), "project": task["project"], "remember": True,
               "note_type": "research", "note_title": note_title(ctx)}
    investigation = None
    if reasoning:
        # CORTEX: the question is framed and its evidence appraised before the answer is written; the checks
        # after it run as separate checkpointed stages (see QuestionHandler).
        investigation = Investigation.start(app, question, reasoning=reasoning, options=options, on_event=on_event,
                                            task_id=ctx.id)
        res = investigation.answer(prefetched=prefetched)
    else:
        res = app.assistant.ask(question, prefetched=prefetched, on_event=on_event, **options)
    knowledge = res.get("knowledge") or {}
    note = knowledge.get("conversation_note") or {}
    if note.get("id"):
        root_id = task["root_id"]
        if not ctx.store.require(root_id)["note_id"]:
            ctx.store.update(root_id, note_id=note["id"])
        ctx.store.update(task["id"], note_id=note["id"])
    created_sources = sum(1 for s in knowledge.get("sources") or [] if s.get("created"))
    created_concepts = sum(1 for c in knowledge.get("concepts") or [] if c.get("created"))
    ctx.add_usage(sources_added=created_sources, notes_created=created_sources + created_concepts +
                  (1 if note.get("created") else 0))
    touched = [c["id"] for c in knowledge.get("concepts") or [] if c.get("id")]
    return {
        "question": question, "mode": mode, "conversation_id": conv_id, "note": note,
        "provider": (res.get("provider") or {}).get("provider_label"),
        "research": {k: v for k, v in (res.get("research") or {}).items() if k != "queries"},
        "citations": {"sources": (res.get("citations") or {}).get("sources") or [],
                      "removed": (res.get("citations") or {}).get("removed") or []},
        "sources": [{k: s.get(k) for k in ("title", "doi", "pmid", "evidence", "year", "url")}
                    for s in res.get("sources") or []][:30],
        "knowledge": {"sources": [{k: s.get(k) for k in ("id", "title", "path", "created")}
                                  for s in knowledge.get("sources") or []],
                      "concepts": [{k: c.get(k) for k in ("id", "title", "path", "created")}
                                   for c in knowledge.get("concepts") or []],
                      "claims_added": knowledge.get("claims_added", 0), "conversation_note": note},
        "follow_ups": res.get("follow_ups") or [],
        "segment_stats": res.get("segment_stats") or {},
        "touched": touched,
        "warnings": res.get("warnings") or [],
        "cortex": investigation.state if investigation is not None else None,
    }


def _level_key(level: str | None) -> str | None:
    """Curriculum levels to the explanation levels the answer pipeline knows."""
    return {"introductory": "beginner", "undergraduate": "undergraduate", "advanced-undergraduate": "undergraduate",
            "graduate": "graduate", "research": "specialist"}.get(level or "", None)


def verify_notes(ctx: TaskContext, note_ids: list[str]) -> dict:
    """CORTEX: check the claims of the notes this task touched against their sources (and open-access full text)."""
    app = ctx.app
    use_model = app.config.cortex.model_verification in ("background", "always")
    out: dict[str, Any] = {"notes": 0, "claims": 0, "verdicts": {}, "contradictions": []}
    for note_id in list(dict.fromkeys(note_ids))[:25]:
        ctx.check(gate=False)
        try:
            result = app.claims.verify_note(note_id, use_model=use_model, fetch=True, actor="nocturne")
        except LookupError:
            continue
        except Exception as exc:  # noqa: BLE001 - one unreadable note must not fail the task
            ctx.note(f"Could not check the claims of a note: {type(exc).__name__}: {truncate(str(exc), 200)}")
            continue
        out["notes"] += 1
        for claim in result["claims"]:
            if not claim["records"]:
                continue
            out["claims"] += 1
            out["verdicts"][claim["verdict"]] = out["verdicts"].get(claim["verdict"], 0) + 1
            if claim["verdict"] in CONTRADICTION_VERDICTS:
                out["contradictions"].append({"note_id": note_id, "block_id": claim["block_id"],
                                              "claim": truncate(claim["text"], 200), "verdict": claim["verdict"]})
    ctx.add_usage(claims_checked=out["claims"])
    for item in out["contradictions"]:
        ctx.checkpoint["flags"].append({"kind": "contradiction", "title": item["claim"], "severity": "important",
                                        "note_id": item["note_id"], "block_id": item["block_id"]})
    return out


def record_gaps(ctx: TaskContext, answer: dict) -> dict:
    service = ctx.service
    found = service.gaps.from_answer(answer, question=answer["question"], task_id=ctx.id)
    for gap in found["open"]:
        if gap["new"]:
            ev = (gap["evidence"] or [{}])[0]
            ctx.flag("open-question", gap["topic"], f"A source states this is not yet known: {ev.get('source', '')}",
                     data={"gap_id": gap["id"], "source_id": ev.get("source_id"), "quote": ev.get("quote")},
                     key=f"gap:{gap['id']}")
    return {kind: [{"id": g["id"], "topic": g["topic"], "new": g["new"], "relevance": g["relevance"],
                    "status": g["status"]} for g in items]
            for kind, items in found.items()}


def follow_up(ctx: TaskContext, gaps: dict) -> dict:
    """Turn the most relevant new vault gaps into research tasks, within the limits and approval rules."""
    service = ctx.service
    cfg = ctx.cfg
    out: dict[str, Any] = {"queued": [], "awaiting_approval": [], "skipped": []}
    if cfg.autonomy == "off":
        out["skipped"].append("automatic follow-up research is switched off")
        return out
    # Only gaps with enough signal: found by a model, or seen again and again (a single keyphrase is too weak).
    candidates = sorted((g for g in gaps.get("vault", []) if g["relevance"] >= FOLLOW_UP_RELEVANCE and
                         g.get("status", "open") == "open"), key=lambda g: -g["relevance"])[:3]
    for gap in candidates:
        task, reason = service.subtask(ctx.task, f"What is {gap['topic']}?", kind="question", origin="gap",
                                       queue="background", mode="standard", origin_ref=gap["id"])
        if task is None:
            out["skipped"].append(f"{gap['topic']}: {reason}")
            continue
        service.gaps.set_status(gap["id"], "queued", task_id=task["id"])
        (out["awaiting_approval"] if task["state"] == "awaiting-approval" else out["queued"]).append(
            {"id": task["id"], "title": task["title"]})
    return out


# ---------------------------------------------------------------------------------------------- handlers
class Handler:
    def run(self, ctx: TaskContext) -> str:  # pragma: no cover - interface
        raise NotImplementedError

    def finish(self, ctx: TaskContext) -> str:
        return "done"


def critique_answer(ctx: TaskContext, answer: dict) -> dict:
    """CORTEX after the answer: contradicting evidence (CRITIC), the checks of the answer (CRITIC), the numbers
    (FORGE) and the proposed relationships (CARTOGRAPHER). Important findings are flagged for review."""
    if not answer.get("cortex"):
        return {}
    inv = Investigation.restore(ctx.app, answer["cortex"])
    inv.run(["contradictions", "critique", "numbers", "relations"])
    for f in inv.state.get("findings") or []:
        if f["severity"] == "important":
            kind = "contradiction" if "contradict" in f["key"] else \
                "retracted-source" if f["key"] == "retracted" else "methodological-weakness"
            ctx.flag(kind, f["title"], f["detail"], data={"finding": f["key"]}, severity="important",
                     key=f"task:{ctx.id}:cortex:{f['key']}")
    contra = (inv.state.get("contradictions") or {}).get("contradicting") or []
    for c in contra:
        ctx.checkpoint["flags"].append({"kind": "contradiction", "title": truncate(c["claim"], 160),
                                        "severity": "important", "note_id": c.get("note_id")})
    return inv.state


def write_appraisal(ctx: TaskContext, state: dict) -> dict:
    """CORTEX: the final summary and the appraisal section of the research note (ARCHIVIST)."""
    if not state:
        return {}
    inv = Investigation.restore(ctx.app, state)
    inv.record_prerequisites(task_id=ctx.id)
    inv.run(["final", "update"])
    final = inv.state.get("final") or {}
    return {"summary": final.get("summary") or [], "findings": len(inv.state.get("findings") or []),
            "depth": inv.state.get("depth")}


class QuestionHandler(Handler):
    """Answer one question through the CORTEX investigation: research, appraise, check, record what is unknown."""

    def run(self, ctx: TaskContext) -> str:
        task = ctx.task
        mode = task["mode"] or "standard"
        reasoning = ctx.app.config.cortex.reasoning
        answer = ctx.stage("answer", "retrieving", "Searching your notes and the literature",
                           lambda: answer_question(ctx, task["request"], mode=mode, agent=task["agent"] or "scholar",
                                                   queries=ctx.checkpoint.get("queries"),
                                                   reasoning="deep" if reasoning == "auto" else reasoning))
        ctx.progress(0.5)
        critique = ctx.stage("critique", "analyzing", "Challenging the answer and checking its numbers",
                             lambda: critique_answer(ctx, answer))
        ctx.progress(0.65)
        ctx.stage("verify", "verifying", "Checking the new claims against their sources",
                  lambda: verify_notes(ctx, answer["touched"]))
        ctx.progress(0.8)
        gaps = ctx.stage("gaps", "analyzing", "Recording what is still unknown", lambda: record_gaps(ctx, answer))
        ctx.stage("appraisal", "analyzing", "Writing the appraisal", lambda: write_appraisal(ctx, critique))
        ctx.stage("follow-up", "planning", "Deciding what to look into next", lambda: follow_up(ctx, gaps))
        ctx.progress(1.0)
        return "done"


class DecomposeHandler(Handler):
    """Learn a subject or investigate a topic: split it into questions, answer each, then summarize."""

    def run(self, ctx: TaskContext) -> str:
        task = ctx.task

        def make_plan() -> dict:
            budget = task["budget"] or {}
            limit = min(int(budget.get("max_subtasks", ctx.cfg.max_subtasks)), ctx.cfg.max_subtasks)
            p = planner.plan(ctx.app, task["request"], kind=task["kind"], level=task["level"],
                             privacy=task["privacy"], limit=limit)
            return {"topic": p.topic, "level": p.level, "method": p.method, "subquestions": p.subquestions,
                    "notes": p.notes}

        plan = ctx.stage("plan", "planning", "Splitting the request into questions", make_plan)
        if plan["level"] and not task["level"]:
            ctx.store.update(task["id"], level=plan["level"])

        def create() -> dict:
            made, skipped = [], []
            for sub in plan["subquestions"]:
                child, reason = ctx.service.subtask(task, sub["question"], kind="question", origin="subtask",
                                                    queue=task["queue"], mode=sub.get("mode") or "standard",
                                                    level=plan["level"])
                if child is None:
                    skipped.append(f"{truncate(sub['question'], 100)}: {reason}")
                else:
                    if sub.get("queries"):  # search terms chosen by the plan (the question text may search badly)
                        ctx.store.update(child["id"], checkpoint={**child["checkpoint"], "queries": sub["queries"]})
                    made.append(child["id"])
            return {"count": len(made), "ids": made, "skipped": skipped, "method": plan["method"]}

        created = ctx.stage("subtasks", "planning", "Queuing the sub-questions", create)
        ctx.note(f"{created['count']} sub-question(s) queued (planned from {plan['method']})"
                 + (f"; skipped: {'; '.join(created['skipped'])}" if created["skipped"] else ""))
        if created["count"] == 0:
            return QuestionHandler().run(ctx)
        return "waiting"

    def finish(self, ctx: TaskContext) -> str:
        task = ctx.task
        plan = ctx.checkpoint["stages"].get("plan") or {}
        children = ctx.store.children(task["id"])
        answered = [c for c in children if c["state"] in ("completed", "flagged")]
        if not answered:
            ctx.note("None of the sub-questions could be answered, so there is nothing to summarize.")
            return "done"
        topic = plan.get("topic") or task["request"]
        level = f" at {plan['level'].replace('-', ' ')} level" if plan.get("level") else ""

        def synthesize() -> dict:
            question = (f"Summarize what has now been established about {topic}{level}: the key findings, how "
                        "certain each is, and what remains open.")
            return answer_question(ctx, question, mode="local", agent="core", research=False)

        ctx.stage("synthesis", "analyzing", "Summarizing what was learned", synthesize)
        return "done"


class MonitorHandler(Handler):
    """Look for publications on a topic (or in particular journals) that appeared since the last run.

    Each run searches again from 14 days before the previous successful run, because indexes add records some
    days after their publication date; what was already seen is skipped. New records become source notes (at
    most ``MAX_NEW`` a run, newest first; the rest are listed in the report, not added). Notable designs are
    flagged for review."""

    MAX_NEW = 12
    LOOKBACK_DAYS = 14
    FIRST_WINDOW_DAYS = 30
    NOTABLE = {"rct", "meta-analysis", "systematic-review", "guideline"}

    def since(self, last: str | None) -> str:
        from datetime import date, timedelta

        today = utcnow().date()
        if not last:
            return (today - timedelta(days=self.FIRST_WINDOW_DAYS)).isoformat()
        return (date.fromisoformat(last[:10]) - timedelta(days=self.LOOKBACK_DAYS)).isoformat()

    def run(self, ctx: TaskContext) -> str:
        task = ctx.task
        state = ctx.checkpoint.setdefault("monitor", {})
        topic, journals, hint = planner.monitor_target(task["request"])
        if hint and not state.get("hinted"):
            ctx.note(hint)
            state["hinted"] = True
        what = f"“{topic}”" if topic else "every new article"
        where = f" in {', '.join(j.short for j in journals)}" if journals else ""

        def search() -> dict:
            if journals:
                last_ok = state.setdefault("journal_since", {})
                targets = [(j, self.since(last_ok.get(j.id))) for j in journals]
                out = ctx.service.journal_publications(topic, targets)
                return {"since": min(s for _, s in targets), "records": [r.to_dict() for r in out["records"]],
                        "journals": out["journals"], "topic": topic}
            since = self.since(state.get("since"))
            records = ctx.service.recent_publications(topic, since)
            return {"since": since, "records": [r.to_dict() for r in records], "topic": topic}

        found = ctx.stage("search", "retrieving", f"Looking for {what}{where} since "
                          f"{self.since(state.get('since'))}", search)

        def process() -> dict:
            from ..research.models import SourceRecord

            seen = list(state.get("seen") or [])
            known = set(seen)
            new, skipped, integrator = [], [], ctx.app.assistant.integrator
            context = f"Found by monitoring {what}{where}"
            for data in found["records"]:
                rec = SourceRecord.from_dict(data)
                key = (rec.doi or "").lower() or rec.pmid or rec.pmcid or normalize_name(rec.title)
                if not key or key in known:
                    continue
                if len(new) >= self.MAX_NEW:  # listed in the report, not added, and looked at again next run
                    skipped.append({"title": rec.title, "venue": rec.venue, "published": rec.published,
                                    "url": rec.best_url()})
                    continue
                known.add(key)
                seen.append(key)
                change = integrator.ensure_source(rec, context=context, privacy="public",
                                                  history=f"Added by the research queue (monitoring {what}{where})")
                if change.created:
                    ctx.add_usage(sources_added=1, notes_created=1)
                new.append({"note_id": change.id, "title": rec.title, "design": rec.study_design or rec.evidence_level,
                            "year": rec.year, "published": rec.published, "retracted": rec.retracted,
                            "created": change.created, "url": rec.best_url(), "venue": rec.venue,
                            "abstract": bool(rec.abstract), "open_access": bool(rec.open_access)})
            state["seen"] = seen[-3000:]  # oldest first, so the oldest are forgotten first
            return {"new": new, "skipped": skipped[:30], "more": len(skipped)}

        processed = ctx.stage("process", "processing", "Adding new publications to the vault", process)

        def flag() -> dict:
            flagged = 0
            for item in processed["new"]:
                if item["retracted"]:
                    continue  # the integrator already raised a retraction flag
                if item["created"] and (item["design"] or "") in self.NOTABLE:
                    venue = f" in {item['venue']}" if item.get("venue") else ""
                    ctx.flag("emerging-development", item["title"],
                             f"New {item['design']}{venue} on {topic or 'a watched journal'} (published "
                             f"{item['published'] or item['year']}).",
                             data={"note_id": item["note_id"], "url": item["url"]}, key=f"emerging:{item['note_id']}")
                    flagged += 1
            return {"flagged": flagged}

        ctx.stage("flag", "analyzing", "Flagging notable new evidence", flag)
        today = utcnow().date().isoformat()
        if journals:
            last_ok = state.setdefault("journal_since", {})
            for entry in found.get("journals") or []:
                if entry.get("via"):
                    last_ok[entry["journal"]] = today
        state["since"] = today
        missed = [e for e in found.get("journals") or [] if not e.get("via")]
        if missed:
            ctx.note("Not searched this run: " + "; ".join(f"{e['name']} ({'; '.join(e['problems'])})"
                                                          for e in missed) + ". The next run searches again from "
                     "their last successful run.")
        if processed.get("more"):
            ctx.note(f"{processed['more']} more new publication(s) were found than the {self.MAX_NEW} added per run; "
                     "they are listed in the report and looked at again next run.")
        return "done"


class GapsHandler(Handler):
    """Find unanswered questions on a topic: what your vault lacks, and what the literature says is unknown."""

    def run(self, ctx: TaskContext) -> str:
        task = ctx.task
        topic = planner.topic_of(task["request"])
        question = f"What are the major unanswered questions about {topic}?"
        answer = ctx.stage("answer", "retrieving", "Searching the literature for open questions",
                           lambda: answer_question(ctx, question, mode="deep", agent="explorer"))
        gaps = ctx.stage("gaps", "analyzing", "Recording open questions", lambda: record_gaps(ctx, answer))
        ctx.stage("verify", "verifying", "Checking the new claims", lambda: verify_notes(ctx, answer["touched"]))
        ctx.note(f"Recorded {len(gaps.get('open', []))} open question(s) stated by sources, "
                 f"{len(gaps.get('vault', []))} topic(s) SYNAPSE has no note on, "
                 f"{len(gaps.get('literature', []))} literature gap(s)")
        return "done"


class ContradictionsHandler(Handler):
    """Look for conflicting evidence on a topic: re-check your notes' claims, then search for disagreement."""

    def run(self, ctx: TaskContext) -> str:
        task = ctx.task
        topic = planner.topic_of(task["request"])

        def recheck() -> dict:
            hits = ctx.app.search.search(topic, limit=12)
            ids = [h["id"] for h in hits.get("results", []) if h.get("type") in ("concept", "entity", "procedure",
                                                                                    "note")]
            return verify_notes(ctx, ids)

        ctx.stage("recheck", "verifying", "Re-checking the claims in your notes on this topic", recheck)
        question = f"Where does the evidence on {topic} conflict, and what might explain the disagreement?"
        answer = ctx.stage("answer", "retrieving", "Searching for conflicting evidence",
                           lambda: answer_question(ctx, question, mode="critical", agent="critic"))
        ctx.stage("verify", "verifying", "Checking the new claims", lambda: verify_notes(ctx, answer["touched"]))
        ctx.stage("gaps", "analyzing", "Recording what is still unknown", lambda: record_gaps(ctx, answer))
        return "done"


class VerifyHandler(Handler):
    """Check the claims in your notes on a topic (or one note) against their sources."""

    def run(self, ctx: TaskContext) -> str:
        task = ctx.task
        target = task["origin_ref"]

        def find() -> dict:
            if target:
                return {"ids": [target]}
            topic = planner.topic_of(task["request"])
            hits = ctx.app.search.search(topic, limit=20)
            return {"ids": [h["id"] for h in hits.get("results", [])
                            if h.get("type") in ("concept", "entity", "procedure", "note")]}

        found = ctx.stage("find", "planning", "Finding the notes to check", find)
        result = ctx.stage("verify", "verifying", "Checking claims against their sources",
                           lambda: verify_notes(ctx, found["ids"]))
        ctx.note(f"Checked {result['claims']} claim(s) in {result['notes']} note(s)")
        return "done"


class AnalyzeHandler(Handler):
    """The slower pass over documents added quickly (archives, folders): read each one with a model, check its
    metadata online where its privacy allows, and check the claims in its note against their sources.

    Every document is its own checkpointed stage, so a paused or interrupted task resumes with the next document.
    Models are local unless the task's budget allows others; a document whose model call is refused is still
    processed with the local tools and says so in its note.
    """

    def run(self, ctx: TaskContext) -> str:
        from ..ingest import IngestError

        batch = ctx.task["origin_ref"]

        def find() -> dict:
            q = "SELECT id FROM ingested_files WHERE pass = 'quick'" + (" AND batch_id = ?" if batch else "")
            return {"ids": [r["id"] for r in ctx.app.db.query(q + " ORDER BY ingested", (batch,) if batch else ())]}

        ids = ctx.stage("find", "planning", "Finding the documents to analyse", find)["ids"]
        outcome: dict[str, int] = {}
        for n, ingest_id in enumerate(ids):
            def read(ingest_id=ingest_id, n=n) -> dict:
                ctx.progress(n / max(1, len(ids)), f"Analysing document {n + 1} of {len(ids)}")
                row = ctx.app.db.one("SELECT pass, note_id FROM ingested_files WHERE id = ?", (ingest_id,))
                if row is None:
                    return {"status": "gone"}
                if row["pass"] == "full":  # analysed already (by an earlier run that stopped before saving)
                    return {"status": "analysed", "note_id": row["note_id"]}
                if row["pass"] != "quick":
                    return {"status": row["pass"] or "skipped"}
                try:
                    res = ctx.app.ingest.reprocess(ingest_id, use_ai=True, actor="research queue")
                except (IngestError, LookupError) as exc:
                    ctx.app.db.execute("UPDATE ingested_files SET pass = 'failed', error = ? WHERE id = ?",
                                       (str(exc)[:500], ingest_id))
                    return {"status": "failed", "message": str(exc)[:300]}
                return {"status": "analysed", "note_id": (res.note or {}).get("id"),
                        "provider": (res.ai or {}).get("provider")}

            # Two stages per document, each checkpointed: a pause during the claim checks keeps the reading.
            result = ctx.stage(f"doc:{ingest_id}", "analyzing", "Analysing the documents", read)
            outcome[result["status"]] = outcome.get(result["status"], 0) + 1
            if result["status"] == "analysed" and result.get("note_id"):
                ctx.stage(f"claims:{ingest_id}", "verifying", "Checking the claims in the documents",
                          lambda note_id=result["note_id"]: {"claims": verify_notes(ctx, [note_id])["claims"]})
        ctx.progress(1.0)
        ctx.note(f"Analysed {outcome.get('analysed', 0)} of {len(ids)} document(s)"
                 + (f"; {outcome['failed']} could not be analysed" if outcome.get("failed") else ""))
        return "done"


HANDLERS: dict[str, Handler] = {
    "question": QuestionHandler(), "learn": DecomposeHandler(), "investigate": DecomposeHandler(),
    "monitor": MonitorHandler(), "gaps": GapsHandler(), "contradictions": ContradictionsHandler(),
    "verify": VerifyHandler(), "analyze": AnalyzeHandler(),
}


def handler_for(kind: str) -> Handler:
    if kind in ("import", "import-folder"):
        if kind not in HANDLERS:  # loaded on first use: the library package imports this module
            if kind == "import":
                from ..library.importer import ImportHandler

                HANDLERS[kind] = ImportHandler()
            else:
                from ..library.folders import FolderImportHandler

                HANDLERS[kind] = FolderImportHandler()
        return HANDLERS[kind]
    return HANDLERS.get(kind, HANDLERS["question"])


def clean_request(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()
