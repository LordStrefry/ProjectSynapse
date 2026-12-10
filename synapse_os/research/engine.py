"""The research engine: modes, query planning, parallel source search, merging and ranking."""

from __future__ import annotations

import contextvars
import logging
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable

from ..sentinel import injection_score
from ..util import STOPWORDS, iso, light_stem, new_id, tokenize
from .connectors import CONNECTORS
from .evidence import assess, evidence_label, evidence_rank
from .http import NetworkUnavailable, PoliteClient, SourceHTTPError
from .models import SourceRecord
from .verify import CitationVerifier

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ResearchMode:
    key: str
    label: str
    description: str
    sources: tuple[str, ...]
    per_source: int = 6
    context_sources: int = 8
    tier: str = "standard"
    max_tokens: int = 1800
    full_text: bool = False
    external: bool = True
    instructions: str = ""


SCHOLARLY = ("europepmc", "pubmed", "openalex", "semanticscholar")
MODES: dict[str, ResearchMode] = {m.key: m for m in [
    ResearchMode("quick", "Quick Answer", "A short answer from your knowledge base; looks outside only when it knows nothing.",
                 ("wikipedia", "europepmc"), per_source=3, context_sources=4, tier="light", max_tokens=700,
                 instructions="Answer in one or two short paragraphs. Prefer the user's own notes."),
    ResearchMode("standard", "Standard Research", "Balanced answer with scholarly sources and background references.",
                 SCHOLARLY + ("wikipedia",), per_source=6, context_sources=8,
                 instructions="Give a clear, well-structured explanation of moderate length."),
    ResearchMode("deep", "Deep Research", "Broad search across literature, preprints and trial registries, with open-access full text.",
                 SCHOLARLY + ("crossref", "arxiv", "clinicaltrials", "wikipedia", "openfda", "searxng"), per_source=10,
                 context_sources=14, tier="advanced", max_tokens=3500, full_text=True,
                 instructions="Write a thorough synthesis organised by sub-question. Compare findings across studies, "
                              "note effect sizes only when the sources state them, and end with open questions."),
    ResearchMode("literature-review", "Academic Literature Review", "Structured review: themes, study designs, consistency and gaps.",
                 SCHOLARLY + ("crossref", "clinicaltrials"), per_source=12, context_sources=18, tier="advanced",
                 max_tokens=4000, full_text=True,
                 instructions="Structure: scope; summary table of included studies (design, population, main finding); "
                              "themes; consistency and contradictions; methodological limitations; gaps; conclusion."),
    ResearchMode("critical", "Critical Analysis", "Evaluates evidence quality, biases, confounding and alternative explanations.",
                 SCHOLARLY + ("clinicaltrials",), per_source=8, context_sources=10, tier="advanced", max_tokens=2500,
                 instructions="Act as a rigorous critic: weigh study designs, sample sizes, bias, confounding, "
                              "generalisability and alternative explanations. Separate what is shown from what is assumed."),
    ResearchMode("comparative", "Comparative Analysis", "Systematic comparison of alternatives, with a comparison table.",
                 SCHOLARLY + ("wikipedia",), per_source=6, context_sources=10, max_tokens=2500,
                 instructions="Compare the alternatives along explicit criteria and include a Markdown comparison table."),
    ResearchMode("hypothesis", "Hypothesis Generation", "Proposes testable hypotheses, clearly marked as speculation.",
                 SCHOLARLY + ("arxiv", "wikipedia"), per_source=6, context_sources=10, tier="advanced", max_tokens=2500,
                 instructions="Propose a few testable hypotheses. Label every one as a hypothesis, give the evidence for "
                              "and against, and state what observation would falsify it."),
    ResearchMode("exploration", "Knowledge Exploration", "Explores connections with your existing knowledge across domains.",
                 ("wikipedia", "openalex"), per_source=4, context_sources=6,
                 instructions="Emphasise connections to the user's existing notes and across disciplines; mark "
                              "interdisciplinary links as established or speculative."),
    ResearchMode("current-events", "Current Events Research", "Recent developments; dates every finding.",
                 ("searxng", "europepmc", "wikipedia", "clinicaltrials"), per_source=8, context_sources=10,
                 instructions="Focus on the most recent information. State the date of every finding and warn that "
                              "fast-moving situations may have changed since the sources were published."),
    ResearchMode("technical", "Technical Investigation", "Software, engineering and data questions with technical sources.",
                 ("searxng", "arxiv", "semanticscholar", "wikipedia"), per_source=6, context_sources=8,
                 instructions="Be precise and practical. Include code or formulas only when they are standard and "
                              "verifiable, and mark anything untested."),
    ResearchMode("local", "My knowledge only", "No external research: answers only from your vault.",
                 (), external=False, context_sources=0,
                 instructions="Use only the user's notes. Say clearly what is missing."),
]}

_RECENCY = re.compile(r"\b(latest|current(?:ly)?|recent(?:ly)?|new(?:est)?|today|this (?:year|month|week)|now|update[sd]?|"
                      r"outbreak|news|20[2-9]\d)\b", re.I)
_PERSONAL = re.compile(r"\b(my|mine|i|me|our)\b", re.I)
_QUESTION_WORDS = {"what", "why", "how", "when", "where", "which", "who", "whom", "whose", "does", "do", "did", "is",
                   "are", "was", "were", "can", "could", "would", "should", "will", "explain", "describe", "tell",
                   "makes", "make", "particularly", "significantly", "really", "previously", "learned"}


def content_terms(text: str) -> list[str]:
    words = re.findall(r"[A-Za-z0-9][\w\-]*", text or "")
    out = []
    for w in words:
        lw = w.lower()
        if lw in STOPWORDS or lw in _QUESTION_WORDS or len(lw) < 2:
            continue
        out.append(w if w.isupper() and len(w) <= 6 else lw)  # keep acronyms like ADE, HIV
    return list(dict.fromkeys(out))


def plan_queries(question: str, extra: list[str] | None = None) -> list[str]:
    phrases = re.findall(r'"([^"]+)"', question)
    terms = content_terms(re.sub(r'"[^"]+"', " ", question))
    main = " ".join([f'"{p}"' for p in phrases] + terms[:9]).strip()
    queries = [main] if main else [question.strip()]
    for q in extra or []:
        q = q.strip()
        if q and q.lower() not in {x.lower() for x in queries}:
            queries.append(q)
    return queries[:4]


def needs_external(question: str, bundle: dict | None, mode: str, auto: bool = True) -> tuple[bool, str]:
    m = MODES.get(mode, MODES["standard"])
    if not m.external:
        return False, "this mode uses only your knowledge base"
    if not auto:
        return False, "automatic research is turned off"
    notes = (bundle or {}).get("notes") or []
    claims = (bundle or {}).get("claims") or []
    strong = [n for n in notes if n.get("score", 0) >= 0.6 and n.get("raw_score", 0) >= 0.45]
    supported = [c for c in claims if c.get("status") in ("source-supported", "user-verified", "source-excerpt")]
    if _RECENCY.search(question):
        return True, "the question asks about recent or current information"
    if mode == "quick":
        if strong:
            return False, "your knowledge base already covers this"
        return True, "your knowledge base has little on this"
    if _PERSONAL.search(question) and not content_terms(question):
        return False, "this is a personal question"
    if mode in ("deep", "literature-review", "critical", "comparative", "hypothesis", "current-events", "technical"):
        return True, f"{m.label} always consults external sources"
    if len(strong) >= 2 and len(supported) >= 3:
        return False, "your notes contain several source-supported claims on this"
    return True, "external evidence will strengthen the answer"


@dataclass
class ResearchResult:
    question: str
    mode: str
    queries: list[str]
    records: list[SourceRecord] = field(default_factory=list)
    selected: list[SourceRecord] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    sources_used: list[str] = field(default_factory=list)
    offline: bool = False
    elapsed_ms: int = 0

    def summary(self) -> dict:
        return {"mode": self.mode, "queries": self.queries, "found": len(self.records), "selected": len(self.selected),
                "sources_used": self.sources_used, "errors": self.errors, "offline": self.offline,
                "elapsed_ms": self.elapsed_ms}


class ResearchEngine:
    def __init__(self, app, transport=None):
        self.app = app
        self.client = PoliteClient(app.db, app.sentinel, app.config, transport=transport)
        self.connectors = {k: cls(self.client, app.config, app.secrets.get) for k, cls in CONNECTORS.items()}
        self.verifier = CitationVerifier(self.connectors)

    def reload_config(self, config) -> None:
        self.client.config = config
        for c in self.connectors.values():
            c.config = config

    # ------------------------------------------------------------------ status
    def source_status(self) -> list[dict]:
        enabled = set(self.app.config.research.sources)
        out = []
        for key, conn in self.connectors.items():
            ok, why = conn.available()
            out.append({"key": key, "label": conn.label, "enabled": key in enabled, "available": ok, "detail": why})
        return out

    def modes(self) -> list[dict]:
        return [{"key": m.key, "label": m.label, "description": m.description, "sources": list(m.sources),
                 "external": m.external} for m in MODES.values()]

    # ------------------------------------------------------------------ search
    def search(self, question: str, mode: str = "standard", *, queries: list[str] | None = None,
               sources: list[str] | None = None, on_event: Callable[[str, dict], None] | None = None) -> ResearchResult:
        m = MODES.get(mode, MODES["standard"])
        started = time.perf_counter()
        queries = queries or plan_queries(question)
        result = ResearchResult(question=question, mode=m.key, queries=queries)
        enabled = set(self.app.config.research.sources)
        wanted = [s for s in (sources or m.sources) if s in self.connectors and s in enabled]
        jobs = []
        for key in wanted:
            ok, why = self.connectors[key].available()
            if not ok:
                result.errors[key] = why
                continue
            jobs.append(key)
        emit = on_event or (lambda kind, data: None)
        per_source = min(m.per_source, self.app.config.research.max_results_per_source + 4)
        network_failures = 0

        def run(key: str) -> list[SourceRecord]:
            conn = self.connectors[key]
            found: list[SourceRecord] = []
            for q in queries[:2]:
                found.extend(conn.search(q, per_source))
            return found

        collected: list[SourceRecord] = []
        if jobs:
            with ThreadPoolExecutor(max_workers=min(6, len(jobs))) as pool:
                futures = {}
                for key in jobs:
                    emit("source.start", {"source": key, "label": self.connectors[key].label})
                    futures[pool.submit(contextvars.copy_context().run, run, key)] = key
                for fut in as_completed(futures):
                    key = futures[fut]
                    try:
                        records = fut.result()
                        collected.extend(records)
                        result.sources_used.append(key)
                        emit("source.done", {"source": key, "count": len(records)})
                    except NetworkUnavailable as exc:
                        network_failures += 1
                        result.errors[key] = f"offline or blocked: {exc}"
                        emit("source.error", {"source": key, "error": result.errors[key]})
                    except SourceHTTPError as exc:
                        result.errors[key] = str(exc)
                        emit("source.error", {"source": key, "error": str(exc)})
                    except Exception as exc:  # noqa: BLE001 - a broken connector must not break research
                        log.exception("connector %s failed", key)
                        result.errors[key] = f"{type(exc).__name__}: {exc}"
                        emit("source.error", {"source": key, "error": result.errors[key]})
        result.offline = bool(jobs) and network_failures == len(jobs)
        result.records = self.rank(question, self.merge(collected), recent=m.key == "current-events")
        result.selected = [r for r in result.records if not r.retracted][: m.context_sources]
        result.elapsed_ms = int((time.perf_counter() - started) * 1000)
        return result

    @staticmethod
    def merge(records: list[SourceRecord]) -> list[SourceRecord]:
        by_key: dict[str, SourceRecord] = {}
        merged: list[SourceRecord] = []
        for rec in records:
            target = next((by_key[k] for k in rec.alt_keys() if k in by_key), None)
            if target is None:
                merged.append(rec)
                target = rec
            else:
                target.merge(rec)
            for k in target.alt_keys() | rec.alt_keys():
                by_key[k] = target
        for rec in merged:
            assess(rec)
            score, _ = injection_score(f"{rec.title}\n{rec.abstract or ''}")
            rec.injection_flag = rec.injection_flag or score >= 0.5
        return merged

    @staticmethod
    def rank(question: str, records: list[SourceRecord], recent: bool = False) -> list[SourceRecord]:
        q = {light_stem(t) for t in tokenize(question)}
        if not q:
            return records
        this_year = int(iso()[:4])
        for rec in records:
            title = {light_stem(t) for t in tokenize(rec.title)}
            abstract = [light_stem(t) for t in tokenize(rec.abstract or "")]
            abs_set = set(abstract)
            title_cov = len(q & title) / len(q)
            abs_cov = len(q & abs_set) / len(q)
            score = 0.55 * title_cov + 0.35 * abs_cov
            score += 0.025 * max(evidence_rank(rec), 0)
            if rec.abstract:
                score += 0.04
            if rec.cited_by:
                score += min(0.05, 0.01 * math.log10(1 + rec.cited_by))
            if recent and rec.year:
                score += max(0.0, 0.12 - 0.03 * (this_year - rec.year))
            if rec.retracted:
                score -= 1.0
            if rec.injection_flag:
                score -= 0.2
            rec.relevance = round(score, 4)
        return sorted(records, key=lambda r: -r.relevance)

    # ------------------------------------------------------------------ helpers for the pipeline
    def full_text_sections(self, record: SourceRecord, max_chars: int = 6000) -> str | None:
        """Open-access full text (methods/results/discussion) for deep modes, when Europe PMC has it."""
        if not (record.pmcid and record.open_access and self.app.config.research.full_text_open_access):
            return None
        try:
            sections = self.connectors["europepmc"].full_text(record.pmcid)
        except (NetworkUnavailable, SourceHTTPError, Exception):  # noqa: BLE001
            return None
        if not sections:
            return None
        keep = []
        for name, text in sections.items():
            if re.search(r"method|result|discussion|conclusion|limitation", name, re.I):
                keep.append(f"## {name}\n{text}")
        joined = "\n\n".join(keep)
        return joined[:max_chars] if joined else None

    def record_session(self, question: str, mode: str, *, conversation_id: str | None, private: bool,
                       result: ResearchResult | None, status: str = "done", summary: str | None = None) -> str:
        sid = new_id("rsh")
        data = result.summary() if result else {}
        if result:
            data["selected"] = [{"key": r.key(), "title": r.title, "evidence": evidence_label(r)} for r in result.selected]
        self.app.db.execute(
            """INSERT INTO research_sessions(id, question, mode, status, created, finished, conversation_id, private,
               summary, data) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (sid, question if not private else "(private question)", mode, status, iso(), iso(), conversation_id,
             int(private), summary, __import__("json").dumps(data, default=str)))
        return sid
