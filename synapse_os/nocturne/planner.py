"""STRATEGIST: what a research request asks for, and how a broad request is split into manageable sub-questions.

Classification is deterministic (patterns on the request). Splitting a broad request uses, in order:

1. a GENESIS curriculum for the subject, when one exists (see ``synapse_os.genesis``);
2. a model, when one is available under the task's privacy and cost rules (the model only proposes questions;
   it never answers them here);
3. fixed question templates, so planning works with no model at all.

The sub-questions are shown on the task before they run, and each is an ordinary research question.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from ..util import normalize_name, truncate

log = logging.getLogger(__name__)

LEVELS = ("introductory", "undergraduate", "advanced-undergraduate", "graduate", "research")
LEVEL_WORDS = {
    "introductory": "introductory", "intro": "introductory", "beginner": "introductory", "basic": "introductory",
    "foundational": "introductory", "undergraduate": "undergraduate", "college": "undergraduate",
    "advanced undergraduate": "advanced-undergraduate", "advanced-undergraduate": "advanced-undergraduate",
    "graduate": "graduate", "postgraduate": "graduate", "masters": "graduate", "phd": "research",
    "research": "research", "specialist": "research", "expert": "research",
}
_LEVEL_RE = re.compile(r"\b(advanced[- ]undergraduate|introductory|intro|beginner|basic|foundational|undergraduate|"
                       r"college|postgraduate|graduate|masters|phd|research|specialist|expert)[- ]level\b|"
                       r"\bat (an? )?(introductory|undergraduate|graduate|research) level\b", re.I)
# "please", "I want to", "can you", "help me" before the verb that says what kind of task it is
_ASK = r"^\s*(?:please\s+|i\s+(?:want|would like|'d like|need)\s+(?:you\s+)?to\s+|help me\s+|(?:can|could|would) you\s+)*"
KIND_PATTERNS = [
    ("monitor", re.compile(_ASK + r"(monitor|track|watch|follow|keep (me )?(up to date|updated|an eye)|"
                           r"alert me|notify me)\b", re.I)),
    ("learn", re.compile(_ASK + r"(learn|study|teach (me|yourself)|build (a |an )?(\w+ )?understanding|"
                         r"get (up to speed|familiar)|master|cover)\b", re.I)),
    ("gaps", re.compile(r"\b(unanswered|open|unresolved|outstanding) (scientific )?questions?\b|\bknowledge gaps?\b|"
                        r"\b(what|which) (is|are|remains?) (still )?unknown\b", re.I)),
    ("contradictions", re.compile(r"\bcontradict\w*|\bconflicting (evidence|findings|results|data)|\bdisagree\w*|"
                                  r"\binconsisten(t|cies|cy)\b", re.I)),
    ("verify", re.compile(_ASK + r"(verify|fact[- ]check|audit|check) (the |my )?(claims?|notes?|sources?|"
                          r"citations?|facts?)\b", re.I)),
    ("investigate", re.compile(_ASK + r"(investigate|explore|research|look into|review|survey|examine|"
                               r"analy[sz]e|assess|evaluate|dig into)\b|\b(recent|latest|current|new) (developments?|"
                               r"advances?|research|evidence|progress|findings)\b|\bliterature review\b", re.I)),
]
_LEAD = re.compile(_ASK + r"(monitor|track|watch|follow|keep (me )?(up to date|updated) (on|with)|"
                   r"keep an eye on|alert me (about|to)|notify me (about|of)|learn( about)?|study|teach (me|yourself)"
                   r"( about)?|build (a |an )?(\w+ )?understanding of|get (up to speed|familiar) (on|with)|master|"
                   r"cover|investigate|explore|research|look into|review|survey|examine|analy[sz]e|assess|evaluate|"
                   r"dig into|identify|find|list|verify|fact[- ]check|audit|check)\s+(the\s+)?", re.I)
_RECENT = re.compile(r"\b(recent|latest|current|new|emerging) (developments?|advances?|research|evidence|progress|"
                     r"findings|publications?|studies|papers|literature)\s+(in|on|about|regarding|for|of|involving|"
                     r"concerning|related to|on the topic of)\s+", re.I)
_FOUNDATIONAL = re.compile(r"\b(foundational|basic|introductory|elementary) (understanding|knowledge|grounding|"
                           r"overview)\b|\bthe basics of\b", re.I)


@dataclass
class Plan:
    kind: str
    topic: str
    level: str | None = None
    recent: bool = False
    subquestions: list[dict] = field(default_factory=list)
    method: str = "templates"  # curriculum | model | templates
    notes: list[str] = field(default_factory=list)


def classify(request: str) -> str:
    for kind, pattern in KIND_PATTERNS:
        if pattern.search(request):
            return kind
    return "question"


def detect_level(request: str) -> str | None:
    m = _LEVEL_RE.search(request)
    if not m:
        return "introductory" if _FOUNDATIONAL.search(request) else None
    word = (m.group(1) or m.group(3) or "").lower().replace("-", " ")
    return LEVEL_WORDS.get(word) or LEVEL_WORDS.get(word.replace(" ", "-"))


def topic_of(request: str) -> str:
    """The subject of a request: "Learn undergraduate-level biochemistry" → "biochemistry"."""
    text = re.sub(r"\s+", " ", request).strip().rstrip(".?!")
    text = _LEVEL_RE.sub(" ", text)
    text = _LEAD.sub("", text, count=1)
    text = _RECENT.sub("", text, count=1)
    text = re.sub(r"^(about|on|in|of|regarding|the|a|an)\s+", "", text.strip(), flags=re.I)
    text = re.sub(r"^(the )?(basics|fundamentals|foundations|principles) of\s+", "", text, flags=re.I)
    text = re.sub(r"\b(unanswered|open|unresolved|outstanding) (scientific )?questions? (in|about|on|regarding)\s+",
                  "", text, flags=re.I)
    text = re.sub(r"\b(contradictions?|conflicting (evidence|findings|results)) (within|in|about|on)\s+", "", text,
                  flags=re.I)
    text = re.sub(r"^(publications?|papers|studies|research|literature) (on|about|involving|regarding|in|"
                  r"concerning)\s+", "", text, flags=re.I)
    text = re.sub(r"^(claims?|facts?|citations?|sources?) (in|of|from) (my |the )?", "", text, flags=re.I)
    text = re.sub(r"\s+notes?$", "", text, flags=re.I) if text.lower() != "notes" else text
    text = re.sub(r"\s+", " ", text).strip(" ,;:-")
    return text or request.strip()


def monitor_target(request: str) -> tuple[str, list, str | None]:
    """What a monitoring request watches: (topic, journals, hint).

    "Monitor antimicrobial resistance in NEJM and The Lancet" watches that topic in two journals; "Monitor NEJM"
    watches everything new in NEJM (the topic is then ""). Journals come from where the sentence names them, or
    from a "(journals: …)" suffix added by the forms. The hint explains an ambiguous name that was not taken as a
    journal. Raises ValueError for a journal SYNAPSE does not know in the suffix."""
    from ..research import journals as J

    text, named = J.take_suffix(re.sub(r"\s+", " ", request or "").strip())
    chosen = J.require(named) if named else []
    lead = _LEAD.match(text)
    lead_end = lead.end() if lead else 0
    text, found, hint = J.split_names(text, lead_end)
    chosen += [j for j in found if j not in chosen]
    if chosen:
        hint = None
    rest = text[lead_end:].strip(" ,;:") if len(text) > lead_end else ""
    topic = topic_of(text) if rest or not lead else ""
    topic = re.sub(r"^(for|about|on|regarding|concerning)\s+", "", topic, flags=re.I).strip()
    if chosen and not J.topic_terms(topic):
        topic = ""
    return topic, chosen, hint


def _template_questions(kind: str, topic: str, level: str | None, recent: bool) -> list[dict]:
    # The level shapes the explanation, not the search: "at undergraduate level" in a literature query finds papers
    # about teaching the subject. Background questions search encyclopedic sources for the topic itself.
    if kind == "learn":
        return [
            {"question": f"What are the foundational concepts and terminology of {topic}?", "mode": "quick",
             "queries": [topic]},
            {"question": f"What are the central principles, mechanisms and models of {topic}?", "mode": "standard",
             "queries": [f"{topic} principles", f"{topic} mechanisms"]},
            {"question": f"Which other subjects does {topic} build on?", "mode": "quick", "queries": [topic]},
            {"question": f"What are important applications of {topic}?", "mode": "standard",
             "queries": [f"{topic} applications"]},
            {"question": f"What questions in {topic} remain open?", "mode": "deep",
             "queries": [f"{topic} open questions", f"{topic} unresolved"]},
        ]
    questions = [
        {"question": f"What is the current evidence on {topic}?", "mode": "deep"},
        {"question": f"What recent developments have been reported on {topic}?", "mode": "current-events"},
        {"question": f"Where does the evidence on {topic} conflict, and why?", "mode": "critical"},
        {"question": f"What remains unknown about {topic}?", "mode": "deep"},
    ]
    if recent:
        questions.insert(0, questions.pop(1))
    return questions


def _model_questions(app, kind: str, topic: str, level: str | None, *, privacy: str, limit: int) -> list[dict] | None:
    from ..ai import AIRequest, ProviderError

    lvl = f" at {level.replace('-', ' ')} level" if level else ""
    goal = (f"build a structured understanding of {topic}{lvl}" if kind == "learn"
            else f"investigate {topic} thoroughly")
    prompt = (f"A researcher wants to {goal}. Propose between 3 and {limit} focused research questions that together "
              "cover it, from foundations to open problems. Each question must stand alone and be answerable from "
              "the scientific literature. Answer with JSON: {\"questions\": [\"...\"]}. Do not answer the questions.")
    req = AIRequest.simple("plan", prompt, system="You plan scientific research. Be concrete and concise.",
                           tier="light", json_mode=True, max_tokens=500, privacy=privacy, purpose="research planning")
    try:
        result = app.ai.complete(req)
    except ProviderError:
        return None
    except Exception:  # noqa: BLE001 - planning falls back to templates
        log.exception("model planning failed")
        return None
    if result.provider == "extractive" or not isinstance(result.data, dict):
        return None
    out, seen = [], set()
    for q in result.data.get("questions") or []:
        q = re.sub(r"\s+", " ", str(q)).strip()
        key = normalize_name(q)
        if 10 <= len(q) <= 300 and key not in seen:
            seen.add(key)
            out.append({"question": q if q.endswith("?") else q + "?",
                        "mode": "standard" if kind == "learn" else "deep"})
    return out[:limit] or None


def plan(app, request: str, *, kind: str | None = None, level: str | None = None, privacy: str = "personal",
         limit: int = 8, use_model: bool = True) -> Plan:
    kind = kind or classify(request)
    topic = topic_of(request)
    result = Plan(kind=kind, topic=topic, level=level or detect_level(request), recent=bool(_RECENT.search(request)))
    if kind not in ("learn", "investigate") or limit <= 0:
        return result
    curriculum = None
    try:
        from ..genesis import curriculum_plan  # noqa: PLC0415 - GENESIS is optional at this layer

        curriculum = curriculum_plan(app, topic, result.level, limit=limit)
    except ImportError:
        curriculum = None
    if curriculum:
        result.subquestions, result.method = curriculum[:limit], "curriculum"
        return result
    if curriculum == []:  # a curriculum covers the topic, and the vault already covers its units at this level
        result.notes.append("your notes already cover the curriculum units for this topic at this level, so the "
                            "questions go beyond them")
    if use_model:
        questions = _model_questions(app, kind, topic, result.level, privacy=privacy, limit=limit)
        if questions:
            result.subquestions, result.method = questions, "model"
            result.notes.append("sub-questions proposed by a model; you can cancel any you do not want")
            return result
    result.subquestions = _template_questions(kind, topic, result.level, result.recent)[:limit]
    result.notes.append("no model was available to plan, so standard questions were used")
    return result


def title_for(kind: str, request: str) -> str:
    text = re.sub(r"\s+", " ", request).strip()
    return truncate(text[0].upper() + text[1:] if text else text, 140)
