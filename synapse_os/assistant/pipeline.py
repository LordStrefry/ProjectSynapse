"""The question pipeline (SYNAPSE CORE and every specialised agent).

    interpret → retrieve → decide → research → synthesise → verify → extract → integrate → suggest

Each step is traced (status, detail, duration) and streamed to the caller as events, so the interface
can show exactly what happened: which notes were used, whether and where research went, which
provider wrote the answer (and which were skipped, and why), which citations were removed, and what
was written to the vault.

Integrity rules implemented here:

* Retrieved text (abstracts and notes) is wrapped as untrusted data; numbered references in the
  answer are checked against what was actually provided.
* Earlier AI-generated claims are shown to the model labelled as such and are never offered as
  numbered evidence.
* When the planned provider is external, notes above the external-AI privacy ceiling are not put in
  the prompt; the answer says so.
* Private conversations never touch the vault, the database or the HTTP cache, and do not trigger
  automatic external research.
* Questions containing likely identifiers (SSNs, MRNs, ...) are not sent to external research
  services, and external AI providers are blocked by SENTINEL unless the user authorises it.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable

from ..agents.registry import get_agent
from ..ai import AIRequest, AIResult, ChatMessage
from ..ai.extractive import ExtractiveProvider
from ..config import PRIVACY_ORDER, privacy_rank
from ..knowledge.classifier import classify
from ..knowledge.extract import heuristic_extract, keyphrases, link_existing_notes, model_extract
from ..knowledge.integrator import KnowledgeIntegrator, NoteChange, clean_title
from ..knowledge.memory import PROFILE_ID, detect_memory_request
from ..research.engine import MODES, content_terms, needs_external
from ..research.http import private_scope
from ..search.query import fts_expression, parse_query
from ..sentinel import scan_sensitive
from ..util import dumps, iso, normalize_name, stable_id, truncate, utcnow
from ..vault.markdown import NoteDocument, embeddable_markdown, link_target, wikilink
from . import prompts
from .citations import CitationReport, check_citations, segment, to_vault_markdown
from .conversations import ConversationService

log = logging.getLogger(__name__)

STEPS = [
    ("interpret", "Interpret the question"),
    ("retrieve", "Search your knowledge"),
    ("decide", "Decide whether to research"),
    ("research", "Search external sources"),
    ("synthesize", "Write the answer"),
    ("verify", "Check citations"),
    ("extract", "Extract durable knowledge"),
    ("integrate", "Update the vault and graph"),
    ("suggest", "Suggest follow-ups"),
]
NOTE_BUDGET = {"quick": 3500, "local": 9000, "deep": 8000, "literature-review": 8000}
SOURCE_BUDGET = {"quick": 3500, "deep": 22000, "literature-review": 26000, "critical": 16000}
MAX_NEW_CONCEPTS = {"deep": 6, "literature-review": 6}
Emit = Callable[[str, dict], None]


@dataclass
class AskOptions:
    question: str
    conversation_id: str | None = None
    book_id: str | None = None
    agent: str = "core"
    mode: str | None = None
    private: bool = False
    research: bool | None = None          # None: decide automatically
    provider: str | None = None           # preferred provider for this request
    level: str | None = None
    project: str | None = None
    remember: bool = True                 # integrate durable knowledge into the vault
    allow_external_ai: bool | None = None  # per-request approval for private content (never academic/restricted)
    sensitive_ok: bool = False
    # Used by the research queue (NOCTURNE): results it already retrieved, and the kind and title of the note that
    # records the work ("research" notes go to 02 - Research; questions you ask go to 04 - Conversations).
    prefetched: object | None = None
    note_type: str = "conversation"
    note_title: str | None = None
    # Used by CORTEX: called after retrieval and research, before the answer is written, with the sources and notes
    # found. It may return an evidence appraisal (computed by SYNAPSE) that is shown to the model with the sources.
    before_synthesis: Callable[[dict], str | None] | None = None


@dataclass
class Step:
    key: str
    label: str
    status: str = "pending"
    detail: str = ""
    ms: int = 0
    started: float = 0.0

    def as_dict(self) -> dict:
        return {"key": self.key, "label": self.label, "status": self.status, "detail": self.detail, "ms": self.ms}


class Assistant:
    """Entry point used by the API, the CLI and the MCP server."""

    def __init__(self, app):
        self.app = app
        self.conversations = ConversationService(app)
        self.integrator = KnowledgeIntegrator(app)

    def ask(self, question: str, *, on_event: Emit | None = None, **options) -> dict:
        return _Run(self, AskOptions(question=question, **options), on_event).execute()


class _Run:
    def __init__(self, assistant: Assistant, opts: AskOptions, on_event: Emit | None):
        self.a = assistant
        self.app = assistant.app
        self.o = opts
        self.emit_cb = on_event
        self.steps = {k: Step(k, label) for k, label in STEPS}
        self.warnings: list[str] = []
        self.started = time.perf_counter()
        self.research_result = None
        self.research_reason = ""
        self.entries: list[dict] = []
        self.note_items: list[dict] = []
        self.knowledge: dict = {"conversation_note": None, "sources": [], "concepts": [], "claims_added": 0,
                                "claims": [], "relations": [], "mentions": [], "review_items": 0, "extraction": None,
                                "dropped": []}
        self.follow_ups: list[dict] = []
        self.memory_suggestions: list[dict] = []
        self.withheld_private = 0
        self.project: dict | None = None
        self.briefing: str | None = None
        self.calculators: list[dict] = []
        self.book: dict | None = None

    # ------------------------------------------------------------------ events & tracing
    def emit(self, kind: str, data: dict) -> None:
        if self.emit_cb:
            try:
                self.emit_cb(kind, data)
            except Exception:  # noqa: BLE001 - a broken listener must not break answering
                log.exception("event listener failed")

    def begin(self, key: str) -> None:
        step = self.steps[key]
        step.status, step.started = "running", time.perf_counter()
        self.emit("step", step.as_dict())

    def end(self, key: str, status: str = "done", detail: str = "") -> None:
        step = self.steps[key]
        step.status, step.detail = status, detail
        step.ms = int((time.perf_counter() - step.started) * 1000) if step.started else 0
        self.emit("step", step.as_dict())

    def skip(self, key: str, detail: str) -> None:
        self.end(key, "skipped", detail)

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)
            self.emit("warning", {"text": text})

    # ------------------------------------------------------------------ main
    def execute(self) -> dict:
        self._interpret()
        self._conversation()
        if self.memory_request is not None:
            return self._memory_request_reply()
        self._plan_provider()
        self._retrieve()
        self._decide()
        if self.do_research:
            self._research()
        else:
            self.skip("research", self.research_reason)
        self._synthesize()
        self._verify()
        if self.will_remember:
            self._integrate()
        else:
            reason = ("private conversation: nothing is saved" if self.private else
                      "saving was turned off for this question" if not self.o.remember else
                      f"{self.agent.name} does not write to the vault" if not self.agent.writes_knowledge else
                      "nothing durable to keep")
            self.skip("extract", reason)
            self.skip("integrate", reason)
        if self.book:
            self.skip("suggest", "Question limited to the selected book")
        else:
            self._suggest()
        self._record()
        result = self._result()
        self.emit("done", result)
        return result

    # ------------------------------------------------------------------ 1. interpret
    def _interpret(self) -> None:
        self.begin("interpret")
        q = (self.o.question or "").strip()
        if not q:
            raise ValueError("The question is empty.")
        if len(q) > 8000:
            raise ValueError("The question is longer than 8,000 characters; add long text as a document instead.")
        self.q = q
        if self.o.book_id:
            if not (self.app.paths.library_dir / "library.db").is_file():
                raise LookupError("There are no imported books.")
            self.book = self.app.library.get(self.o.book_id, detail=False)
        self.agent = get_agent("core" if self.book else self.o.agent)
        mode_key = self.o.mode or self.agent.default_mode or self.app.config.research.default_mode
        if mode_key == "auto":
            mode_key = self.agent.default_mode
        if mode_key not in MODES:
            mode_key = "standard"
        if self.book or not self.agent.research:
            mode_key = "local"
        self.mode = MODES[mode_key]
        self.level = self.o.level or self.app.config.learning.default_level
        findings = scan_sensitive(q)
        blocking = sorted({f.kind for f in findings if f.severity == "block"})
        self.sensitive = bool(blocking)
        detail = f"{self.agent.name} · {self.mode.label} · {self.level} level"
        if blocking:
            detail += " · possible sensitive identifiers: " + ", ".join(blocking)
            self.warn("Your question appears to contain sensitive identifiers (" + ", ".join(blocking) + "). It was not "
                      "sent to external research services, and external AI providers are blocked unless you authorise it.")
        self.terms = content_terms(q)
        self.memory_request = None if self.book else detect_memory_request(q)
        if self.memory_request is not None:
            detail += " · personal-memory request"
        self.end("interpret", "done", detail)

    def _resolve_project(self, ref: str | None) -> None:
        if not ref:
            return
        row = self.app.projects.resolve(ref)
        if row is None:
            self.warn(f"There is no project called “{ref}”, so this question was asked without a project.")
            return
        self.project = {"id": row["id"], "title": row["title"], "path": row["path"], "privacy": row["privacy"],
                        "link": f"[[{link_target(row['path'])}]]"}

    def _conversation(self) -> None:
        conv_svc = self.a.conversations
        if self.book:
            # Keep selected book excerpts out of durable memory and out of later unscoped prompts.
            self.conv = conv_svc.create(title=truncate(self.q, 80), agent=self.agent.key, mode=self.mode.key,
                                        private=True)
        elif self.o.conversation_id:
            self.conv = conv_svc.get(self.o.conversation_id)
            # A follow-up stays in the conversation's project unless another one is named.
            self._resolve_project(self.o.project or self.conv.get("project_id"))
            if self.project and self.conv.get("project_id") != self.project["id"]:
                conv_svc.update(self.conv["id"], project_id=self.project["id"])
                self.conv = conv_svc.get(self.conv["id"])
        else:
            self._resolve_project(self.o.project)
            self.conv = conv_svc.create(title=truncate(self.q, 80), agent=self.agent.key, mode=self.mode.key,
                                        private=self.o.private, project_id=self.project["id"] if self.project else None)
        self.cid = self.conv["id"]
        self.private = bool(self.conv["private"])
        self.history = conv_svc.recent_turns(self.cid, 6)
        self.user_message_id = conv_svc.add_message(self.cid, "user", self.q, agent=self.agent.key,
                                                    meta={"mode": self.mode.key, "level": self.level})
        self.emit("conversation", {"conversation": self.conv, "message_id": self.user_message_id})

    # ------------------------------------------------------------------ "remember that ..."
    def _memory_request_reply(self) -> dict:
        """Personal memory is written only with explicit approval: propose it, save nothing yet."""
        req = self.memory_request
        reason = "personal-memory request: nothing is researched or saved until you approve"
        for key in ("retrieve", "decide", "research", "synthesize", "verify", "extract", "integrate", "suggest"):
            self.skip(key, reason)
        self.do_research, self.research_reason = False, reason
        try:
            where = self.app.notes.get_row(PROFILE_ID)["path"]
        except LookupError:
            where = "07 - Personal/Profile.md"
        if self.sensitive:
            text = ("This looks like it contains sensitive identifiers, so SYNAPSE will not store it in personal "
                    "memory. If it is not sensitive, rephrase it without the identifier.")
        else:
            self.memory_suggestions = [{**req, "note": where}]
            text = (f"I can remember this in your Profile (`{where}`), under **{req['section']}**:\n\n"
                    f"> {req['text']}\n\n"
                    "Nothing has been saved yet: approve it to save it (you can edit the wording first). The Profile is "
                    "a `private` note, so it stays on this computer and is not sent to external AI providers unless "
                    "you change that. You can remove it at any time from Memory, or by deleting the line in Obsidian.")
            if self.private:
                text += ("\n\nThis is a private conversation: approving saves only this statement, nothing else "
                         "from the conversation.")
        self.ai_result = AIResult(text=text, provider="synapse", provider_label="SYNAPSE (no AI model involved)")
        self.raw_answer = text
        self.report = CitationReport(text=text, segments=segment(text))
        self._record()
        result = self._result()
        self.emit("done", result)
        return result

    # ------------------------------------------------------------------ provider planning
    def _plan_provider(self) -> None:
        cfg = self.app.config
        self.tier = self.agent.tier or self.mode.tier
        self.allow_external = not self.book and self.agent.external_ai and self.o.allow_external_ai is not False and (
            not self.private or self.o.allow_external_ai is True)
        self.base_privacy = "private" if self.private else cfg.privacy.default_privacy
        probe = AIRequest.simple("answer", "", tier=self.tier, privacy=self.base_privacy, preferred=self.o.provider,
                                 allow_external=self.allow_external, approved_external=bool(self.o.allow_external_ai))
        self.plan = self.app.ai.plan(probe)
        planned = next((p for p in self.plan if p["allowed"] and p["available"]), None)
        self.planned = planned["provider"] if planned else "extractive"
        provider = self.app.ai.providers.get(self.planned)
        self.planned_external = bool(provider and provider.external)
        ceiling = None
        if self.planned_external:
            allowed = [p for p in PRIVACY_ORDER if p in cfg.privacy.external_ai_allowed]
            ceiling = allowed[-1] if allowed else "public"
            if self.o.allow_external_ai and privacy_rank(ceiling) < privacy_rank("private"):
                ceiling = "private"
        self.privacy_max = ceiling

    # ------------------------------------------------------------------ 2. retrieve
    def _retrieve(self) -> None:
        self.begin("retrieve")
        if self.book:
            self._retrieve_book()
            return
        if self.agent.key == "sentinel":
            # SENTINEL reports only on the deterministic system status, never on note contents.
            self.bundle = {"notes": [], "claims": [], "memories": [], "conversations": []}
            self.note_items, self.context_privacy = [], self.base_privacy
            self.end("retrieve", "skipped", "SENTINEL answers from the system status report only")
            return
        search = self.app.search
        project_id = self.project["id"] if self.project else None
        # Notes that belong only to *other* isolated projects never reach the AI's context.
        hidden, hidden_conversations = self.app.projects.hidden_scope(project_id)
        bundle = search.retrieve(self.q, privacy_max=self.privacy_max, exclude_conversation=self.cid,
                                 project=project_id, hidden_ids=hidden, hidden_conversations=hidden_conversations)
        if self.privacy_max:
            full = search.search(self.q, limit=6)
            withheld = [r for r in full["results"] if privacy_rank(r.get("privacy")) > privacy_rank(self.privacy_max)]
            self.withheld_private = len(withheld)
        self.bundle = bundle
        items: dict[str, dict] = {}
        order: list[str] = []

        def item_for(note_id: str, title: str, ntype: str, path: str | None, privacy: str | None, status: str | None):
            if note_id not in items:
                items[note_id] = {"id": note_id, "title": title, "type": ntype, "path": path, "privacy": privacy or "personal",
                                  "status": status, "parts": [], "why": []}
                order.append(note_id)
            return items[note_id]

        if self.project:
            p = self.project
            if self.privacy_max and privacy_rank(p["privacy"]) > privacy_rank(self.privacy_max):
                self.withheld_private += 1
            else:
                it = item_for(p["id"], p["title"], "project", p["path"], p["privacy"], None)
                it["parts"].append(self.app.projects.brief(p["id"]))
                it["why"] = ["project"]
        for note in bundle["notes"]:
            it = item_for(note["id"], note["title"], note["type"], note["path"], note.get("privacy"), note.get("status"))
            found = note.get("passages") or []
            plain = [p["text"] for p in found if not p.get("page_name")]
            if not found:
                plain = [note.get("snippet") or note.get("summary") or ""]
            it["parts"].extend(truncate(t, 900) for t in plain if t)
            for page in (p for p in found if p.get("page_name")):  # pages of an imported book, named as printed
                where = page["page_name"] + (f", {page['section']}" if page.get("section") else "")
                text = truncate(page["text"], 900)
                it["parts"].append(f"From {where}: {text}")
                it.setdefault("page_parts", []).append(it["parts"][-1])
                it.setdefault("page_passages", []).append({"page_name": page["page_name"], "text": text})
            it["why"] = list(dict.fromkeys([*it["why"], *(r.get("kind") for r in note.get("reasons", []))]))
        for claim in bundle["claims"]:
            if self.privacy_max and privacy_rank(claim.get("privacy")) > privacy_rank(self.privacy_max):
                continue
            it = item_for(claim["note_id"], claim["note_title"], "note", claim.get("note_path"), claim.get("privacy"), None)
            label = claim.get("status") or "unverified"
            it["parts"].append(f"Claim [{label}]: {claim['text']}")
        for mem in bundle["memories"]:
            if not mem.get("note_id"):
                continue
            it = item_for(mem["note_id"], mem.get("note_title") or "memory", f"memory:{mem['kind']}", mem.get("note_path"),
                          mem.get("privacy"), None)
            it["parts"].append(f"Memory ({mem['kind']}): {mem['text']}")
        for hit in bundle["conversations"]:
            row = self.app.db.one("SELECT c.note_id, n.title, n.path, n.privacy FROM conversations c "
                                  "LEFT JOIN notes n ON n.id = c.note_id WHERE c.id = ?", (hit["conversation_id"],))
            if not row or not row["note_id"]:
                continue
            if self.privacy_max and privacy_rank(row["privacy"]) > privacy_rank(self.privacy_max):
                continue
            it = item_for(row["note_id"], row["title"] or hit["conversation_title"], "conversation", row["path"],
                          row["privacy"], None)
            it["parts"].append(f"Earlier conversation ({(hit.get('created') or '')[:10]}), {hit['role']}: {hit['snippet']}")

        note_items = []
        for n, nid in enumerate(order[:12], start=1):
            it = items[nid]
            parts = list(dict.fromkeys(p for p in it["parts"] if p))
            if not parts:
                continue
            plain = [p for p in parts if p not in it.get("page_parts", [])]
            note_items.append({**it, "n": len(note_items) + 1, "text": "\n".join(parts),
                               "plain_text": "\n".join(plain)})
        self.note_items = note_items
        self.context_privacy = self.base_privacy
        for it in note_items:
            if privacy_rank(it["privacy"]) > privacy_rank(self.context_privacy):
                self.context_privacy = it["privacy"]
        detail = (f"{len(bundle['notes'])} notes, {len(bundle['claims'])} claims, {len(bundle['memories'])} memories, "
                  f"{len(bundle['conversations'])} earlier messages")
        if self.withheld_private:
            detail += f" · {self.withheld_private} note(s) above your external-AI privacy level withheld"
            self.warn(f"{self.withheld_private} relevant note(s) are above the privacy level you allow external AI "
                      f"providers to see, so they were not shared with {self.app.ai.providers[self.planned].label}.")
        self.end("retrieve", "done", detail)

    def _retrieve_book(self) -> None:
        expr = fts_expression(parse_query(self.q))
        passages = self.app.library.document_passages(self.book["id"], expr, limit=5)
        self.context_privacy = max(self.base_privacy, self.book["privacy"], key=privacy_rank)
        self.note_items = [
            {"n": n, "id": page["note_id"], "title": page["title"], "type": "book passage",
             "path": None, "status": None, "text": page["text"], "book_passage": page}
            for n, page in enumerate(passages, 1)
        ]
        detail = f"{len(passages)} matching page(s) from the selected book"
        self.end("retrieve", "done" if passages else "warning", detail)

    # ------------------------------------------------------------------ 3. decide
    def _decide(self) -> None:
        self.begin("decide")
        o = self.o
        if self.book:
            self.do_research, self.research_reason = False, "question limited to the selected book"
        elif not self.agent.research or not self.mode.external:
            self.do_research, self.research_reason = False, f"{self.mode.label} uses only your knowledge base"
        elif self.sensitive and not o.sensitive_ok:
            self.do_research, self.research_reason = False, "the question may contain sensitive identifiers"
        elif o.research is False:
            self.do_research, self.research_reason = False, "you turned research off for this question"
        elif o.research is True:
            self.do_research, self.research_reason = True, "you asked for research"
        elif self.private:
            self.do_research, self.research_reason = False, "private conversation: external research runs only when you ask"
        else:
            self.do_research, self.research_reason = needs_external(self.q, self.bundle, self.mode.key,
                                                                    auto=self.app.config.research.auto_research)
        self.end("decide", "done", ("Research: " if self.do_research else "No research: ") + self.research_reason)

    # ------------------------------------------------------------------ 4. research
    def _research(self) -> None:
        self.begin("research")
        with private_scope(self.private):
            if self.o.prefetched is not None:
                result = self.o.prefetched
            else:
                result = self.app.research.search(self.q, self.mode.key,
                                                  on_event=lambda kind, data: self.emit("research",
                                                                                        {"event": kind, **data}))
            self.research_result = result
            for n, rec in enumerate(result.selected, start=1):
                entry = self.a.integrator.source_entry(rec, None, n)
                entry["record"] = rec
                self.entries.append(entry)
            if self.mode.full_text:
                fetched = 0
                for entry in self.entries[:6]:
                    if fetched >= 3:
                        break
                    text = self.app.research.full_text_sections(entry["record"])
                    if text:
                        entry["full_text"] = text
                        fetched += 1
        if result.offline:
            self.warn("No external source could be reached (offline, or blocked by the network). The answer uses only "
                      "your knowledge base.")
            self.end("research", "failed", "offline: " + "; ".join(f"{k}: {v}" for k, v in list(result.errors.items())[:4]))
            return
        detail = f"{len(result.records)} found, {len(result.selected)} selected from {', '.join(result.sources_used) or 'no source'}"
        if result.errors:
            detail += " · unavailable: " + ", ".join(sorted(result.errors))
        self.end("research", "done" if result.selected else "warning", detail)

    # ------------------------------------------------------------------ 5. synthesise
    def _status_report(self) -> str:
        app = self.app
        cfg = app.config
        lines = [f"Zero-cost mode: {'ON' if cfg.cost.zero_cost_mode else 'OFF'}",
                 f"Content classes allowed to external AI: {', '.join(cfg.privacy.external_ai_allowed)}"]
        for p in app.ai.status():
            lines.append(f"Provider {p['label']}: enabled={p['enabled']}, available={p['available']}, "
                         f"external={p['external']}, metered={p['metered']}, policy={p['policy']}")
        usage = app.sentinel.usage_summary()
        lines.append("Usage this month: " + dumps(usage))
        since = iso(utcnow() - __import__("datetime").timedelta(days=1))
        rows = app.db.query("SELECT channel, destination, COUNT(*) AS n, SUM(allowed) AS ok FROM transmissions "
                            "WHERE ts >= ? GROUP BY channel, destination ORDER BY n DESC LIMIT 20", (since,))
        lines.append("External transmissions in the last 24 hours: " +
                     ("; ".join(f"{r['channel']} → {r['destination']}: {r['n']} ({r['ok']} allowed)" for r in rows) or "none"))
        counts = app.review.counts()
        lines.append("Open review items: " + (", ".join(f"{k}: {v}" for k, v in counts.items()) or "none"))
        return "\n".join(lines)

    def _agent_briefing(self) -> str | None:
        """The agent's deterministic toolkit output (see agents/briefings.py), limited to what this provider may see."""
        from ..agents.briefings import briefing

        ceiling = self.privacy_max

        def visible(privacy: str | None) -> bool:
            return not ceiling or privacy_rank(privacy) <= privacy_rank(ceiling)

        text = briefing(self.app, self.agent.key, question=self.q, note_ids=[it["id"] for it in self.note_items],
                        project_id=self.project["id"] if self.project else None, visible=visible)
        if text:
            self.emit("briefing", {"agent": self.agent.key, "text": text})
        return text

    def _calculators(self) -> list:
        """Deterministic calculators that fit the question: suggested to the model and shown to the user."""
        if self.agent.key == "sentinel":
            return []
        from ..analysis.match import match

        found = match(self.q)
        self.calculators = [{"key": c.key, "title": c.title, "summary": c.summary} for c in found]
        if found:
            self.emit("calculators", {"calculators": self.calculators})
        return found

    def _synthesize(self) -> None:
        self.begin("synthesize")
        notes_budget = 10_000 if self.book else NOTE_BUDGET.get(self.mode.key, 6000)
        notes_text = prompts.notes_block(self.note_items, notes_budget)
        per_source = 2600 if self.mode.full_text else 1400
        sources_text = prompts.sources_block(self.entries, SOURCE_BUDGET.get(self.mode.key, 12000), per_source)
        missing = []
        if self.research_result and self.research_result.errors:
            missing.append("Some sources could not be searched: " + ", ".join(sorted(self.research_result.errors)))
        if self.withheld_private:
            missing.append(f"{self.withheld_private} relevant private note(s) were withheld from this provider.")
        if not self.do_research and self.mode.external:
            missing.append(f"No external research was done ({self.research_reason}).")
        status_report = self._status_report() if self.agent.key == "sentinel" else None
        if not self.book:
            self.briefing = self._agent_briefing()
        calculators = [] if self.book else self._calculators()
        appraisal = None
        if not self.book and self.o.before_synthesis is not None:
            try:
                appraisal = self.o.before_synthesis({
                    "entries": self.entries, "notes": self.note_items, "research": self.research_result,
                    "do_research": self.do_research, "research_reason": self.research_reason, "private": self.private,
                    "mode": self.mode.key, "agent": self.agent.key})
            except Exception:  # noqa: BLE001 - an appraisal problem must not stop the answer
                log.exception("evidence appraisal failed")
        system = prompts.system_prompt(self.agent, self.mode, self.level, has_sources=bool(self.entries),
                                       has_notes=bool(self.note_items), book_only=bool(self.book))
        user = prompts.user_prompt(self.q, notes=notes_text, sources=sources_text,
                                   history="" if self.book else prompts.history_block(self.history),
                                   status_report=status_report, missing=missing,
                                   briefing=(self.agent.name, self.briefing) if self.briefing else None,
                                   calculators=prompts.calculators_block(calculators) if calculators else None,
                                   appraisal=appraisal)
        passages = []
        for it in self.note_items:
            if it.get("page_passages"):  # an imported book: each quoted passage names its page
                passages += [{"text": pp["text"], "ref": f"[N{it['n']}] ({pp['page_name']})"}
                             for pp in it["page_passages"]]
                if it.get("plain_text"):
                    passages.append({"text": it["plain_text"], "ref": f"[N{it['n']}]"})
            else:
                where = f" ({it['book_passage']['page_name']})" if it.get("book_passage") else ""
                passages.append({"text": it["text"], "ref": f"[N{it['n']}]{where}"})
        passages += [{"text": f"{e['title']}. {e.get('abstract') or ''}", "ref": f"[{e['n']}]"} for e in self.entries]
        if status_report:
            passages.append({"text": status_report.replace("\n", ". "), "ref": ""})
        req = AIRequest(task="answer", messages=[ChatMessage("user", user)], system=system, tier=self.tier,
                        max_tokens=self.mode.max_tokens, privacy=self.context_privacy, sensitive_ok=self.o.sensitive_ok,
                        preferred=self.o.provider, allow_external=self.allow_external,
                        approved_external=bool(self.o.allow_external_ai), purpose=f"{self.agent.key} answer",
                        context={"question": self.q, "passages": passages})
        self.emit("provider", {"planned": self.planned, "plan": self.plan})
        if self.book:
            self.book_request = req
        if self.book and not passages:
            result = AIResult(text="I found no matching passages in the selected book.",
                              provider="synapse", provider_label="SYNAPSE (book search)")
        else:
            on_text = None if self.book else lambda t: self.emit("token", {"text": t})
            result = self.app.ai.complete(req, on_text=on_text, on_reset=lambda: self.emit("reset", {}))
        self.ai_result = result
        self.raw_answer = result.text.strip()
        if status_report and result.provider == "extractive":
            self.raw_answer = ("**System status report** (generated by SYNAPSE from its own logs; no AI involved):\n\n"
                               + "\n".join(f"- {line}" for line in status_report.split("\n")))
        elif self.briefing and result.provider == "extractive":
            # No language model: the agent's own findings are still worth showing, clearly labelled.
            self.raw_answer = (f"**{self.agent.name} briefing** (looked up by SYNAPSE in your vault; no AI involved):"
                               f"\n\n{self.briefing}\n\n{self.raw_answer}")
        if self.calculators and result.provider == "extractive" and not status_report:
            self.raw_answer = ("**Calculators for this question** (deterministic formulas with reproducible code; no AI "
                               "involved):\n\n" + "\n".join(f"- {c['title']}: open Calculators in SYNAPSE, or run "
                                                             f"`synapse calc {c['key']}`" for c in self.calculators)
                               + f"\n\n{self.raw_answer}")
        if result.provider == "extractive":
            self.warn("No language model was available, so SYNAPSE quoted the most relevant passages instead of "
                      "writing an answer (extractive mode). Install Ollama or enable Claude Code for full answers.")
        skipped = [a for a in result.attempts if a["status"] != "used"]
        detail = result.provider_label + (f" · {result.model}" if result.model else "")
        if skipped:
            detail += " · skipped: " + "; ".join(f"{a['provider']} ({a['reason']})" for a in skipped[:4])
        self.end("synthesize", "done", detail)

    # ------------------------------------------------------------------ 6. verify
    def _verify(self) -> None:
        self.begin("verify")
        known = set()
        for e in self.entries:
            for kind in ("doi", "pmid", "arxiv", "nct"):
                if e.get(kind):
                    known.add(f"{kind}:{str(e[kind]).lower()}")
            rec = e.get("record")
            if rec is not None and rec.arxiv:
                known.add(f"arxiv:{rec.arxiv.lower()}")
            if rec is not None and rec.nct:
                known.add(f"nct:{rec.nct.lower()}")
        report = check_citations(self.raw_answer, source_numbers={e["n"] for e in self.entries},
                                 note_numbers={i["n"] for i in self.note_items}, known_identifiers=known)
        if report.removed:
            self.warn(f"Removed {len(report.removed)} citation(s) that pointed to nothing that was retrieved: "
                      + ", ".join(report.removed[:6]))
        if self.book and self.ai_result.provider not in ("extractive", "synapse") and (
            report.removed or not report.used_notes
        ):
            self.warn("The model did not reliably cite the selected book. Showing retrieved quotations instead.")
            self.ai_result = ExtractiveProvider().complete(self.book_request)
            report = check_citations(self.ai_result.text, source_numbers=set(),
                                     note_numbers={i["n"] for i in self.note_items}, known_identifiers=set())
        if report.unknown_identifiers and not self.private and not self.sensitive:
            verifier = self.app.research.verifier
            for item in report.unknown_identifiers[:3]:
                try:
                    res = verifier.verify(item["kind"], item["value"])
                    item["status"] = res["status"]
                    item["registered_title"] = res.get("registered_title")
                except Exception as exc:  # noqa: BLE001
                    item["status"] = f"unverifiable ({type(exc).__name__})"
            bad = [i for i in report.unknown_identifiers if i["status"] not in ("exists", "verified")]
            if bad:
                self.warn("The answer mentions identifier(s) that are not among the retrieved sources and could not be "
                          "confirmed: " + ", ".join(f"{i['kind'].upper()} {i['value']} ({i['status']})" for i in bad[:4]))
        if self.entries and not report.used_sources and self.ai_result.provider != "extractive":
            self.warn("The answer does not cite any of the retrieved sources; treat it as unsupported synthesis.")
        self.report = report
        stats = report.stats()
        self.end("verify", "done", f"{len(report.used_sources)} source(s) and {len(report.used_notes)} note(s) cited · "
                                   f"{stats.get('cited', 0)} cited, {stats.get('synthesis', 0)} synthesis, "
                                   f"{stats.get('speculation', 0)} speculation paragraph(s)")

    # ------------------------------------------------------------------ 7-8. extract & integrate
    @property
    def will_remember(self) -> bool:
        return (self.o.remember and not self.private and self.agent.writes_knowledge and bool(self.terms))

    def _conversation_note_title(self) -> str:
        if self.conv.get("note_id"):
            try:
                return self.app.notes.get_row(self.conv["note_id"])["title"]
            except LookupError:
                pass
        if self.o.note_title:
            return clean_title(self.o.note_title)
        return f"{utcnow().strftime('%Y-%m-%d')} {clean_title(self.extraction.title or ' '.join(self.terms[:8]))}"

    def _extract(self) -> None:
        self.begin("extract")
        cited = [e for e in self.entries if e["n"] in self.report.used_sources] or self.entries[:6]
        known = [it["title"] for it in self.note_items if it["type"] in ("concept", "entity", "procedure", "note")]
        extraction = None
        if self.ai_result.provider != "extractive":
            for tier in ("light", "standard"):
                extraction = model_extract(
                    self.app.ai, question=self.q, answer=self.report.text,
                    sources=[{"n": e["n"], "citation": e["citation"], "abstract": e.get("abstract")} for e in cited],
                    known_names=known, privacy=self.context_privacy, allow_external=self.allow_external,
                    preferred=None, tier=tier)
                if extraction is not None:
                    break
        if extraction is None:
            extraction = heuristic_extract(self.q, self.report.text)
        self.extraction = extraction
        self.knowledge["extraction"] = extraction.method + (f" ({extraction.provider_label})" if extraction.provider_label else "")
        self.knowledge["dropped"] = extraction.dropped[:20]
        if extraction.method == "heuristic":
            self.end("extract", "done", "no model available for extraction: saving the conversation, cited sources and "
                                        "links to existing notes only")
        else:
            self.end("extract", "done", f"{len(extraction.concepts)} concepts, {len(extraction.claims)} claims, "
                                        f"{len(extraction.relations)} relationships, {len(extraction.questions)} questions "
                                        f"({extraction.provider_label})" + (f" · {len(extraction.dropped)} item(s) rejected"
                                                                            if extraction.dropped else ""))

    def _integrate(self) -> None:
        self._extract()
        self.begin("integrate")
        integ = self.a.integrator
        provider = self.ai_result.provider
        by = f"ai/{provider}" if provider != "extractive" else "extractive"
        provider_label = self.provider_label
        default_privacy = self.app.config.privacy.default_privacy
        note_privacy = (self.context_privacy if privacy_rank(self.context_privacy) > privacy_rank(default_privacy)
                        else default_privacy)
        try:
            # The conversation note comes first: it is the episodic record and everything else links to it.
            conv_ref = self._ensure_conversation_note(self._conversation_note_title(), note_privacy)
            conv_link = wikilink(conv_ref["path"], conv_ref["title"])

            # Sources actually cited in the answer become source notes (deduplicated).
            for e in self.entries:
                if e["n"] not in self.report.used_sources:
                    continue
                change = integ.ensure_source(e["record"], context=conv_link)
                e.update({"note_id": change.id, "note_title": change.title, "note_path": change.path})
                self.knowledge["sources"].append(change.as_dict())
            by_n = {e["n"]: e for e in self.entries}

            # Concepts → notes (reuse existing ones; cap new notes per exchange).
            ex = self.extraction
            name_map: dict[str, dict] = {}
            changes: dict[str, NoteChange] = {}
            claim_counts: dict[str, int] = {}
            for c in ex.claims:
                claim_counts[normalize_name(c.concept)] = claim_counts.get(normalize_name(c.concept), 0) + 1
            endpoints = {normalize_name(r.source) for r in ex.relations} | {normalize_name(r.target) for r in ex.relations}
            ranked = sorted(ex.concepts, key=lambda c: (not c.central, -claim_counts.get(normalize_name(c.name), 0),
                                                        normalize_name(c.name) not in endpoints))
            budget = MAX_NEW_CONCEPTS.get(self.mode.key, 4)
            for spec in ranked:
                names = [spec.name, *spec.aliases]
                keys = {normalize_name(n) for n in names}
                if integ.find_concept(spec.name, spec.aliases) is None:
                    worth = spec.central or any(claim_counts.get(k) for k in keys) or bool(keys & endpoints)
                    if budget <= 0 or not worth:
                        self.follow_ups.append({"kind": "gap", "title": f"Explore: {spec.name}",
                                                "detail": spec.summary or "Mentioned in this answer; no note yet."})
                        continue
                    budget -= 1
                cited_ids = [by_n[n]["note_id"] for c in ex.claims if normalize_name(c.concept) in keys
                             for n in c.sources if n in by_n and by_n[n].get("note_id")]
                change = integ.ensure_concept(spec, origin=conv_ref["id"], origin_link=conv_link, by=by,
                                              provider_label=provider_label, privacy=note_privacy,
                                              source_ids=list(dict.fromkeys(cited_ids)) or None,
                                              projects=[self.project["link"]] if self.project else None)
                changes[change.id] = change
                for key in keys:
                    name_map[key] = {"id": change.id, "title": change.title, "path": change.path, "names": names}
            # Existing notes that were part of the context can be targets too.
            for it in self.note_items:
                key = normalize_name(it["title"])
                if key not in name_map and it["type"] in ("concept", "entity", "procedure", "note", "hypothesis"):
                    name_map[key] = {"id": it["id"], "title": it["title"], "path": it["path"], "names": [it["title"]]}

            # Claims → their concept's note.
            grouped: dict[str, list] = {}
            for c in ex.claims:
                target = name_map.get(normalize_name(c.concept))
                if not target:
                    continue
                if not c.sources and c.confidence is not None and c.confidence < 0.6:
                    continue  # uncited and low-confidence: not worth keeping
                grouped.setdefault(target["id"], []).append(c)
            for note_id, claims in grouped.items():
                rep = integ.add_claims(note_id, claims, sources_by_n=by_n, by=by, origin_link=conv_link)
                self.knowledge["claims_added"] += len(rep["added"])
                for entry in rep["added"]:
                    self.knowledge["claims"].append({"note_id": note_id, "block_id": entry["block_id"],
                                                     "text": entry["text"], "verdict": entry["verdict"],
                                                     "status": entry["status"], "sources": entry["sources"],
                                                     "certainty": entry.get("certainty")})
                self.knowledge["review_items"] += len(rep["review"])
                if not rep["added"]:
                    continue
                if note_id in changes:
                    changes[note_id].detail.append(f"+{len(rep['added'])} claims")
                else:
                    row = self.app.notes.get_row(note_id)
                    changes[note_id] = NoteChange(note_id, row["title"], row["path"], row["type"], False,
                                                  [f"+{len(rep['added'])} claims"])

            # Typed relationships between saved concepts (links use file names so they resolve in Obsidian).
            for r in ex.relations:
                src, dst = name_map.get(normalize_name(r.source)), name_map.get(normalize_name(r.target))
                if not src or not dst or src["id"] == dst["id"] or not dst.get("path"):
                    continue
                out = integ.add_relation(src["id"], r, target_title=link_target(dst["path"]), sources_by_n=by_n, by=by,
                                         src_names=src["names"], dst_names=dst["names"])
                out["source_title"] = src["title"]
                out["target_title"] = dst["title"]
                self.knowledge["relations"].append(out)
                if out["changed"] and out["status"] == "proposed":
                    self.knowledge["review_items"] += 1
            self.knowledge["concepts"] = [c.as_dict() for c in changes.values()]

            # Mentions: existing notes named in the exchange (model-free entity linking).
            exclude = set(changes) | {conv_ref["id"]}
            mentions = link_existing_notes(self.app.db, f"{self.q}\n{self.report.text}", exclude=exclude, limit=12)
            self.knowledge["mentions"] = [{"id": m["id"], "title": m["title"], "type": m["type"]} for m in mentions]
            linked = [(c.path, c.title) for c in changes.values()] + [(m["path"], m["title"]) for m in mentions]
            self._update_conversation_note(conv_ref, note_privacy, linked)
        except Exception as exc:  # noqa: BLE001 - the answer must still be returned
            log.exception("knowledge integration failed")
            self.warn(f"The answer was produced, but updating the vault failed: {type(exc).__name__}: {exc}")
            self.end("integrate", "failed", str(exc))
            return
        k = self.knowledge
        created = sum(1 for c in k["concepts"] if c["created"])
        self.end("integrate", "done",
                 f"conversation note saved · {len(k['sources'])} source note(s) · {created} new / "
                 f"{len(k['concepts']) - created} updated concept note(s) · {k['claims_added']} claim(s) · "
                 f"{len(k['relations'])} relationship(s) · {len(k['mentions'])} link(s) to existing notes"
                 + (f" · {k['review_items']} item(s) for review" if k["review_items"] else ""))

    @property
    def provider_label(self) -> str:
        r = self.ai_result
        if r.model and r.model not in r.provider_label:
            return f"{r.provider_label} · {r.model}"
        return r.provider_label

    def _ensure_conversation_note(self, title: str, privacy: str) -> dict:
        notes = self.app.notes
        note_id = self.conv.get("note_id")
        if note_id:
            try:
                row = notes.get_row(note_id)
                return {"id": row["id"], "title": row["title"], "path": row["path"], "created": False}
            except LookupError:
                pass
        summary = self.extraction.summary or f"Asked: {truncate(self.q, 220)}"
        note_type = "research" if self.o.note_type == "research" else "conversation"
        ref = notes.create(note_type=note_type, title=title, summary=summary,
                           frontmatter={"id": self.cid, "agent": self.agent.key, "mode": self.mode.key,
                                        "conversation": self.cid,
                                        "projects": [self.project["link"]] if self.project else None},
                           privacy=privacy, history="Conversation started")
        self.a.conversations.update(self.cid, note_id=ref.id, note_path=ref.path, title=title.split(" ", 1)[-1],
                                    summary=summary)
        self.conv = self.a.conversations.get(self.cid)
        return {"id": ref.id, "title": ref.title, "path": ref.path, "created": True}

    def _update_conversation_note(self, conv_ref: dict, privacy: str, linked: list[tuple[str, str]]) -> None:
        notes = self.app.notes
        provider_label = self.provider_label
        sources_by_n = {e["n"]: e for e in self.entries}
        notes_by_n = {it["n"]: it for it in self.note_items}
        answer_md = embeddable_markdown(to_vault_markdown(self.report.text, sources=sources_by_n, notes=notes_by_n))
        stamp = utcnow().strftime("%Y-%m-%d %H:%M UTC")
        research = self.research_result
        research_line = (f"research: {', '.join(research.sources_used) or 'none reachable'}, {len(research.selected)} "
                         f"selected, {len(self.report.used_sources)} cited" if research else f"no research ({self.research_reason})")
        stats = self.report.stats()
        meta_line = (f"*{self.agent.name} · {provider_label} · {self.mode.label} · {research_line} · "
                     f"{stats.get('cited', 0)} cited / {stats.get('synthesis', 0)} synthesis / "
                     f"{stats.get('speculation', 0)} speculation paragraph(s)*")
        exchange = [f"### {stamp} — You", "", embeddable_markdown(self.q), "", f"### {self.agent.name}", "", answer_md,
                    "", meta_line]
        cited_sources = [e for e in self.entries if e["n"] in self.report.used_sources and e.get("note_id")]
        ex = self.extraction
        conclusions = ex.conclusions if ex.method != "heuristic" else []
        domain = classify(self.q, self.report.text)

        def apply(doc: NoteDocument) -> bool:
            doc.append_to_titled_section("Transcript", list(exchange))
            if conclusions:
                sec = doc.ensure_titled_section("Key Conclusions")
                existing = "\n".join(doc.lines[sec.start:sec.end])
                lines = [f"- {c} *(AI synthesis by {provider_label})*" for c in conclusions if c not in existing]
                if lines:
                    doc.append_to_titled_section("Key Conclusions", lines)
            for path, _title in linked:
                doc.add_relation("mentions", link_target(path), by="synapse")
            for e in cited_sources:
                doc.ensure_footnote(e["note_id"], wikilink(e.get("note_path") or e["note_title"], e["note_title"]))
            for q in ex.questions:
                doc.add_question(q)
            doc.add_fm_list("sources", [e["note_id"] for e in cited_sources])
            doc.add_fm_list("providers", [provider_label])
            doc.set_fm("agent", self.agent.key)
            doc.set_fm("mode", self.mode.key)
            if domain.primary and not doc.frontmatter.get("domain"):
                doc.set_fm("domain", domain.primary)
            if domain.domains:
                doc.add_fm_list("domains", domain.domains[:4])
            return True

        result = notes.patch(conv_ref["id"], apply)
        row = notes.get_row(conv_ref["id"])
        if privacy_rank(privacy) > privacy_rank(row["privacy"]):
            notes.set_frontmatter(conv_ref["id"], {"privacy": privacy},
                                  history=f"Privacy raised to {privacy} (private notes were part of the context)")
        self.knowledge["conversation_note"] = {"id": conv_ref["id"], "title": row["title"], "path": row["path"],
                                               "created": conv_ref["created"], "changed": result.changed}

    # ------------------------------------------------------------------ 9. suggest
    def _suggest(self) -> None:
        self.begin("suggest")
        ex = getattr(self, "extraction", None)
        for q in (ex.questions if ex else []):
            self.follow_ups.append({"kind": "question", "title": q, "detail": ""})
        if not (ex and ex.questions):
            # Model-free suggestions: prominent phrases in the answer that have no note yet.
            known = {normalize_name(it["title"]) for it in self.note_items}
            for phrase, _score in keyphrases(self.report.text, k=10):
                if len([f for f in self.follow_ups if f["kind"] == "gap"]) >= 3:
                    break
                key = normalize_name(phrase)
                words = phrase.split()
                if key in known or not (2 <= len(words) <= 4) or words[-1].lower().endswith(("ed", "ing", "ly")):
                    continue
                if self.app.notes.find_by_name(phrase) is None:
                    self.follow_ups.append({"kind": "gap", "title": f"Explore: {phrase}",
                                            "detail": "Appears in this answer; you have no note about it yet."})
        if not self.private:
            for f in self.follow_ups[:8]:
                key = f"{f['kind']}:{normalize_name(f['title'])}"
                self.app.db.execute(
                    "INSERT OR IGNORE INTO discoveries(id, kind, title, description, score, status, created, dedupe_key, data) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (stable_id("dsc", key), "follow-up" if f["kind"] == "question" else "gap", f["title"],
                     f.get("detail"), 0.5, "new", iso(), key,
                     dumps({"conversation_id": self.cid, "question": self.q[:300]})))
        self.end("suggest", "done", f"{len(self.follow_ups)} suggestion(s)")

    # ------------------------------------------------------------------ record & result
    def _record(self) -> None:
        r = self.ai_result
        meta = {
            "mode": self.mode.key, "level": self.level, "steps": [s.as_dict() for s in self.steps.values()],
            "attribution": r.attribution(), "warnings": self.warnings,
            "sources": [{k: v for k, v in e.items() if k not in ("record", "abstract", "full_text")} for e in self.entries],
            "notes_used": [{**{k: it[k] for k in ("n", "id", "title", "type", "path", "status")},
                            **({"pages": [pp["page_name"] for pp in it["page_passages"]]}
                               if it.get("page_passages") else {})} for it in self.note_items],
            "citations": {"sources": self.report.used_sources, "notes": self.report.used_notes,
                          "removed": self.report.removed, "unknown_identifiers": self.report.unknown_identifiers},
            "segments": self.report.stats(), "knowledge": self.knowledge, "follow_ups": self.follow_ups,
            "memory_suggestions": self.memory_suggestions,
        }
        if self.book:
            meta["book"] = {k: self.book[k] for k in ("id", "title")}
            meta["book_passages"] = [{"n": it["n"], **it["book_passage"]} for it in self.note_items
                                     if it["n"] in self.report.used_notes]
        self.meta = meta
        self.assistant_message_id = self.a.conversations.add_message(
            self.cid, "assistant", self.report.text, agent=self.agent.key, provider=r.provider, model=r.model, meta=meta)
        if self.do_research and not self.private:
            self.app.research.record_session(self.q, self.mode.key, conversation_id=self.cid, private=False,
                                             result=self.research_result,
                                             summary=truncate(getattr(self, "extraction", None).summary
                                                              if getattr(self, "extraction", None) else "", 300))

    def _result(self) -> dict:
        r = self.ai_result
        attribution = r.attribution()
        return {
            "conversation": self.a.conversations.get(self.cid),
            "message_id": self.assistant_message_id,
            "question": self.q,
            "answer": self.report.text,
            "agent": {"key": self.agent.key, "name": self.agent.name},
            "mode": {"key": self.mode.key, "label": self.mode.label},
            "level": self.level,
            "private": self.private,
            "project": {"id": self.project["id"], "title": self.project["title"]} if self.project else None,
            "briefing": self.briefing,
            "calculators": self.calculators,
            "provider": attribution,
            "sources": self.meta["sources"],
            "notes_used": self.meta["notes_used"],
            **({k: self.meta[k] for k in ("book", "book_passages")} if self.book else {}),
            "citations": self.meta["citations"],
            "segments": self.report.segments,
            "segment_stats": self.report.stats(),
            "research": {"performed": bool(self.research_result), "reason": self.research_reason,
                         **(self.research_result.summary() if self.research_result else {})},
            "knowledge": self.knowledge,
            "follow_ups": self.follow_ups,
            "memory_suggestions": self.memory_suggestions,
            "steps": [s.as_dict() for s in self.steps.values()],
            "warnings": self.warnings,
            "elapsed_ms": int((time.perf_counter() - self.started) * 1000),
        }

