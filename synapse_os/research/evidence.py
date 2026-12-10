"""Study-design and evidence classification.

Publication-type metadata (assigned by indexers such as MEDLINE) is trusted first; title/abstract
keywords are used only when no type is available, and the basis is recorded so the user can see how a
classification was made. Design describes *what kind* of evidence a study provides, not its quality.
"""

from __future__ import annotations

import re

from ..schema import EVIDENCE_LEVELS
from .models import SourceRecord

# Publication-type labels (PubMed/Europe PMC/Crossref/OpenAlex/Semantic Scholar) -> design key
TYPE_MAP = [
    (r"^meta-?analysis$|^metaanalysis$", "meta-analysis"),
    (r"systematic review", "systematic-review"),
    (r"practice guideline|^guideline$|consensus development conference", "guideline"),
    (r"randomi[sz]ed controlled trial|^randomizedcontrolledtrial$|equivalence trial|pragmatic clinical trial", "rct"),
    (r"controlled clinical trial|clinical trial, phase|^clinical trial$|^clinicaltrial$|clinical study", "non-randomized-trial"),
    (r"observational study|^observational$", "observational"),
    (r"case reports?|^casereport$", "case-report"),
    (r"^review$|scoping review|^review-article$", "narrative-review"),
    (r"^preprint$|posted-content", "preprint"),
]
# Weak types: MEDLINE indexes some journals' short research reports as "Letter", so an abstract that
# describes a study design takes precedence over these labels.
WEAK_TYPES = re.compile(r"editorial|comment|letter|^news$|opinion", re.I)

# Synthesis designs are checked first: a review describes the trials or models it summarises, and
# those words must not make it look like a trial or a model itself.
SYNTHESIS_RULES = [
    ("meta-analysis", r"\bmeta-?analys[ie]s\b|\bpooled analysis\b"),
    ("systematic-review", r"\bsystematic(?:ally)? review(?:ed)?\b|\bprisma\b|\bumbrella review\b"),
    ("narrative-review", r"\bthis (?:narrative |scoping |literature |critical |mini-?)?review\b|\bnarrative review\b"
                         r"|\bscoping review\b|\breview article\b"),
]
# In a title, "review" or "overview" names the kind of article ("... - a Review"); "peer review" does not.
REVIEW_TITLE = re.compile(r"(?<!peer )(?<!peer-)\breview\b|\boverview\b", re.I)
# The designs MEDLINE's "Observational Study" type covers; which one it is comes from the abstract.
OBSERVATIONAL = ("cohort", "case-control", "cross-sectional", "ecological")

KEYWORD_RULES = [
    ("rct", r"\brandomi[sz]ed\b.{0,40}\b(?:trial|controlled)\b|\bplacebo-controlled\b"),
    ("non-randomized-trial", r"\b(?:single-arm|open-label|non-randomi[sz]ed|phase (?:i|ii|1|2))\b.{0,30}\btrial\b"),
    ("cohort", r"\b(?:prospective|retrospective|longitudinal|population-based)?\s*cohort\b"),
    ("case-control", r"\bcase[- ]control\b"),
    ("cross-sectional", r"\bcross-sectional\b|\bseroprevalence survey\b|\bprevalence survey\b"),
    ("ecological", r"\becological (?:study|analysis)\b"),
    ("modeling", r"\b(?:mathematical|compartmental|agent-based|transmission|simulation) model(?:s|ling|ing)?\b|\bsir model\b|\bseir\b"),
    ("case-series", r"\bcase series\b"),
    ("case-report", r"\bcase report\b|\bwe (?:report|describe|present) (?:a|an|the) (?:case|patient)\b"),
    ("animal", r"\b(?:mice|murine|mouse model|rats?|macaques?|rhesus|non-human primates?|animal model|ferrets?|hamsters?)\b"),
    ("in-vitro", r"\bin vitro\b|\bcell lines?\b|\bcultured (?:cells|monocytes|macrophages)\b"),
    ("narrative-review", r"\b(?:this|we) review\b|\bnarrative review\b|\bliterature review\b"),
]


def classify_design(record: SourceRecord) -> tuple[str, str]:
    """Return (design key, basis)."""
    if record.kind == "trial":
        if record.extra.get("has_results"):
            design = "rct" if record.extra.get("randomized") else "non-randomized-trial"
            return design, "trial registry design fields (results posted)"
        return "trial-registration", "trial registry entry"
    if record.kind == "reference":
        return "reference", "reference work"
    if record.kind == "web":
        return "web", "general web page"
    if record.kind == "guideline":
        return "guideline", "issuing organisation"
    types = [t.strip().lower() for t in record.publication_types if t]
    text = f"{record.title}. {record.abstract or ''}".lower()
    for pattern, design in TYPE_MAP:
        for t in types:
            if re.search(pattern, t):
                if design == "preprint":
                    break
                if design == "narrative-review":
                    # "Review" is a generic article type; a systematic review or meta-analysis says so in its text.
                    for key, rule in SYNTHESIS_RULES[:2]:
                        if re.search(rule, text, re.S):
                            return key, f"publication type '{t}'; keywords in title/abstract"
                if design == "observational":
                    for key, rule in KEYWORD_RULES:
                        if key in OBSERVATIONAL and re.search(rule, text, re.S):
                            return key, f"publication type '{t}'; keywords in title/abstract"
                return design, f"publication type '{t}'"
    weak = next((t for t in types if WEAK_TYPES.search(t)), None)
    suffix = f" (indexed as '{weak}')" if weak else ""
    for design, pattern in SYNTHESIS_RULES:
        if re.search(pattern, text, re.S):
            return design, "keywords in title/abstract" + suffix
    if REVIEW_TITLE.search(record.title or ""):
        return "narrative-review", "the title calls it a review" + suffix
    for design, pattern in KEYWORD_RULES:
        if re.search(pattern, text, re.S):
            if design == "animal" and not re.search(pattern, (record.title or "").lower()) and \
                    re.search(r"\b(?:patients?|participants?|children|adults|humans?)\b", text):
                continue  # human study that mentions animals in passing (a title naming the animal settles it)
            return design, "keywords in title/abstract" + suffix
    if weak and len(record.abstract or "") < 600:
        return "expert-opinion", f"publication type '{weak}'"
    if record.kind == "preprint":
        return "preprint", "preprint server"
    return "unknown", "no publication type or design keywords" + (f" (indexed as '{weak}')" if weak else "")


def assess(record: SourceRecord) -> SourceRecord:
    """Fill study_design, evidence_level, peer_reviewed and retraction status in place."""
    types = " | ".join(record.publication_types).lower()
    if "retracted publication" in types or "retraction of publication" in types or record.extra.get("is_retracted"):
        record.retracted = True
    if record.kind == "preprint" or "preprint" in types:
        record.peer_reviewed = False if record.peer_reviewed is None else record.peer_reviewed
    elif record.kind == "article" and record.peer_reviewed is None and record.venue:
        record.peer_reviewed = None  # journals usually are, but SYNAPSE does not assume it
    design, basis = classify_design(record)
    if record.kind == "preprint" and design not in ("preprint", "unknown"):
        basis += "; preprint, not peer reviewed"
    record.study_design = design
    record.design_basis = basis
    record.evidence_level = design if design in EVIDENCE_LEVELS else "unknown"
    return record


def evidence_rank(record: SourceRecord) -> int:
    level = EVIDENCE_LEVELS.get(record.evidence_level or "unknown", EVIDENCE_LEVELS["unknown"])
    rank = level.rank
    if record.kind == "preprint":
        rank = min(rank, 2)
    if record.retracted:
        rank = -5
    return rank


def evidence_label(record: SourceRecord) -> str:
    level = EVIDENCE_LEVELS.get(record.evidence_level or "unknown", EVIDENCE_LEVELS["unknown"])
    label = level.label
    if record.kind == "preprint" and record.evidence_level != "preprint":
        label += " (preprint, not peer reviewed)"
    if record.retracted:
        label = "RETRACTED - " + label
    return label
