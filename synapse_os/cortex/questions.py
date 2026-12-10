"""CORE and STRATEGIST: what kind of question this is, which reasoning it needs, and how much work it gets.

Everything here is pattern matching on the question's wording plus the keyword classifier, so it is fast, free and
repeatable. It decides which CORTEX steps run; it never decides what the answer is.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from ..knowledge.classifier import classify
from ..knowledge.taxonomy import domain_group, domain_label

FORMS = {
    "effect": "whether something changes an outcome (an intervention or an exposure)",
    "comparison": "which of two or more options differs or works better",
    "mechanism": "how or why something happens",
    "frequency": "how common something is (prevalence, incidence, burden)",
    "prognosis": "what is likely to happen (course, risk, prediction)",
    "diagnosis": "how something is detected or told apart",
    "quantitative": "a calculation, an estimate or a model",
    "definition": "what something is",
    "open": "a question of another kind",
}
REASONING = {
    "causal": "whether one thing causes another, and what else could explain an association",
    "probabilistic": "how likely something is, and how uncertain the estimates are",
    "inductive": "what the studies together support beyond the people they studied",
    "deductive": "what follows from established principles",
    "abductive": "which explanation best accounts for what was observed",
    "analogical": "whether findings from a similar system (another species, pathogen or field) carry over",
}
SCIENTIFIC_GROUPS = {"life-sciences", "medicine-public-health", "physical-sciences", "formal-sciences",
                     "technology-engineering"}
ANALYTIC_FORMS = {"effect", "comparison", "mechanism", "prognosis", "diagnosis", "frequency"}
DEEP_MODES = {"deep", "literature-review", "critical", "comparative", "hypothesis"}
DEPTHS = ("quick", "standard", "deep")

_FORM_CUES = [
    ("comparison", re.compile(r"\b(?:vs\.?|versus|compared (?:with|to)|better than|worse than|difference between|"
                              r"differ(?:s|ences?)?\b|which (?:is|are) (?:better|more|less|safer))", re.I)),
    ("frequency", re.compile(r"\bhow (?:common|many|often|prevalent|frequent)\b|\bprevalence\b|\bincidence\b|"
                             r"\bburden of\b|\bproportion of\b|\bseroprevalence\b", re.I)),
    ("diagnosis", re.compile(r"\bdiagnos\w*|\bdetect\w*|\btest(?:s|ing)? for\b|\bscreen(?:ing)? for\b|"
                             r"\bsensitivity and specificity\b|\bdistinguish\w*|\bdifferentiat\w*", re.I)),
    ("prognosis", re.compile(r"\bprognos\w*|\bsurvival (?:rates?|times?|analysis)\b|\bmortality\b|\bpredict\w*|"
                             r"\bcourse of\b|\blikely to\b|\blong-term outcomes?\b", re.I)),
    ("effect", re.compile(r"\b(?:does|do|did|can|could|would|will|is|are)\b[^?]{0,80}\b(?:reduce|increase|prevent|"
                          r"cause|improve|affect|protect|lower|raise|lead to|work|worsen|change|enhance|inhibit|"
                          r"effective|efficacious)\w*|\beffect(?:s|iveness)? of\b|\bimpact of\b|\befficacy\b|"
                          r"\brisk of\b|\bassociated with\b", re.I)),
    ("mechanism", re.compile(r"\bhow\b|\bwhy\b|\bmechanism\w*|\bpathway\w*|\bpathogenesis\b|\bmediat\w*|"
                             r"\bwhat makes\b|\bunderl(?:y|ies|ying)\b", re.I)),
    ("quantitative", re.compile(r"\bcalculat\w*|\bcompute\b|\bsample size\b|\bstatistical power\b|\bR0\b|"
                                r"\breproduction number\b|\bsimulat\w*|\bestimate the\b", re.I)),
    ("definition", re.compile(r"^\s*(?:what (?:is|are)|define|definition of|explain what)\b", re.I)),
]
_REASONING_CUES = {
    "causal": re.compile(r"\bcaus\w*|\blead(?:s)? to\b|\bresult(?:s)? in\b|\bresponsible for\b|\bdriv(?:e|es|ing)\b|"
                         r"\bbecause\b|\bdue to\b|\beffect(?:s)? of\b|\bprevent\w*|\brisk of\b|\breduce\w*|"
                         r"\bincrease\w*", re.I),
    "probabilistic": re.compile(r"\bprobab\w*|\blikel\w*|\bchance\b|\brisk\b|\bodds\b|\buncertain\w*|"
                                r"\bconfidence\b|\bsignifican\w*|\bhow sure\b|\bhow strong\b", re.I),
    "inductive": re.compile(r"\bevidence\b|\bstud(?:y|ies)\b|\btrials?\b|\bdata\b|\bgenerali[sz]\w*|\bin general\b|"
                            r"\bacross\b|\bpopulations?\b|\bglobal(?:ly)?\b", re.I),
    "deductive": re.compile(r"\bfollows? from\b|\bmust\b|\btherefore\b|\bgiven that\b|\bif\b[^?]{1,80}\bthen\b|"
                            r"\bprinciples?\b|\blaws? of\b|\bderiv\w*|\bprove\b|\bequation\w*", re.I),
    "abductive": re.compile(r"\bwhy\b|\bexplain\w*|\baccount(?:s)? for\b|\bbest explanation\b|\bhypothes\w*|"
                            r"\bwhat could\b|\bwhat might\b", re.I),
    "analogical": re.compile(r"\bsimilar(?:ly)? to\b|\banalog\w*|\binform\b|\bapply to\b|\bextrapolat\w*|"
                             r"\btransfer\w* to\b|\bin (?:mice|animals|vitro)\b|\blike other\b|\blessons? from\b",
                             re.I),
}
_RECENT = re.compile(r"\b(?:recent|latest|new|current|emerging|this year|20[2-3]\d)\b", re.I)


@dataclass
class QuestionFrame:
    question: str
    form: str
    forms: list[str]
    reasoning: list[str]
    domains: list[str]
    domain_labels: list[str]
    groups: list[str]
    scientific: bool
    interdisciplinary: bool
    recency: bool
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "QuestionFrame":
        return cls(**{k: data.get(k) for k in cls.__dataclass_fields__})  # type: ignore[arg-type]

    def describe(self) -> str:
        parts = [f"{FORMS.get(self.form, self.form)}"]
        if self.domain_labels:
            parts.append("domains: " + ", ".join(self.domain_labels[:4]))
        if self.reasoning:
            parts.append("reasoning: " + ", ".join(self.reasoning))
        if self.interdisciplinary:
            parts.append("crosses disciplines")
        return " · ".join(parts)


def frame_question(question: str) -> QuestionFrame:
    """The question's form, the kinds of reasoning it calls for, and its scientific domains."""
    q = question or ""
    forms = [name for name, rx in _FORM_CUES if rx.search(q)]
    # "What is the effect of X" is an effect question, not a definition.
    if "definition" in forms and len(forms) > 1:
        forms.remove("definition")
    form = forms[0] if forms else "open"
    reasoning = [name for name, rx in _REASONING_CUES.items() if rx.search(q)]
    if form in ("effect", "comparison") and "causal" not in reasoning:
        reasoning.insert(0, "causal")
    if form in ("effect", "comparison", "frequency", "prognosis") and "inductive" not in reasoning:
        reasoning.append("inductive")
    if form == "quantitative" and "deductive" not in reasoning:
        reasoning.append("deductive")
    if form == "mechanism":
        # A mechanism is a causal explanation, and choosing between candidate mechanisms is abduction.
        reasoning += [r for r in ("causal", "abductive") if r not in reasoning]
    cls = classify(q)
    domains = cls.domains[:4]
    groups = list(dict.fromkeys(domain_group(d) for d in domains))
    scientific = any(g in SCIENTIFIC_GROUPS for g in groups)
    # Biology and medicine are neighbours; a question that spans them is not yet "interdisciplinary".
    distinct = {("biomedical" if g in ("life-sciences", "medicine-public-health") else g) for g in groups
                if g in SCIENTIFIC_GROUPS}
    interdisciplinary = len(distinct) >= 2
    if interdisciplinary and "analogical" not in reasoning:
        reasoning.append("analogical")
    notes = []
    if not domains:
        notes.append("no scientific domain was recognized from the wording")
    return QuestionFrame(q, form, forms, reasoning, domains, [domain_label(d) for d in domains], groups, scientific,
                         interdisciplinary, bool(_RECENT.search(q)), notes)


def choose_depth(frame: QuestionFrame, *, requested: str | None, mode: str | None, agent: str | None,
                 private: bool = False) -> tuple[str, str]:
    """STRATEGIST: how much of the workflow a question gets, and why."""
    if requested in DEPTHS:
        return requested, "you chose this depth" if requested != "deep" else "you asked for the full investigation"
    if mode in DEEP_MODES:
        return "deep", f"the {mode} research mode gets the full investigation"
    if agent in ("critic", "scholar"):
        return "deep", f"{agent.upper()} questions get the full investigation"
    if mode in ("quick", "local") or private:
        return "quick", ("quick answers skip the appraisal" if mode == "quick" else
                         "answers from your notes only skip the appraisal" if mode == "local" else
                         "private conversations are not appraised or saved")
    if frame.scientific and (frame.form in ANALYTIC_FORMS or "causal" in frame.reasoning):
        return "standard", "a scientific question about " + FORMS.get(frame.form, frame.form)
    if frame.scientific:
        return "quick", f"a question about {FORMS.get(frame.form, frame.form)}: the appraisal steps would add little"
    return "quick", "not a scientific question: the appraisal steps would add little"
