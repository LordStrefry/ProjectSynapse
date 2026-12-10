"""How certain is a body of evidence, and what kind of knowledge is a claim?

``assess_certainty`` is *inspired by* GRADE (Grading of Recommendations, Assessment, Development and Evaluations):

* The starting level comes from the strongest study design that supports the claim. Randomised trials and
  systematic reviews start high, observational designs start low, case reports, laboratory and animal work,
  modelling, preprints and opinion start very low.
* It is then lowered for the GRADE domains SYNAPSE can detect in the text it has read: risk of bias (only obvious
  signals such as "open-label" or "not peer reviewed"), inconsistency (conflicting findings), indirectness
  (laboratory or animal evidence for a claim about people), and imprecision (a single small study, or a confidence
  interval that includes no effect). Publication bias cannot be judged automatically, so the result says so.
* Observational evidence can be raised for a large effect or a dose-response gradient.

The result is always labelled as an automated assessment. It is not a formal GRADE review, which needs people
who read the full studies. Definitions and textbook principles are not rated: certainty applies to empirical
findings (effects, risks, associations), not to what a reference work defines.

``consensus_category`` places a claim in one of the categories of the Phase II brief. Consensus is never decided by
counting publications or agreeing agents: "established" needs a review-level source, consistency, independent
support and at least moderate certainty.
"""

from __future__ import annotations

import re

from .claims import EvidenceRecord

CERTAINTY_LEVELS = ["very-low", "low", "moderate", "high"]
CERTAINTY_LABELS = {
    "high": "High: further research is very unlikely to change confidence in this finding",
    "moderate": "Moderate: further research is likely to have an important impact on confidence",
    "low": "Low: further research is very likely to change the estimate",
    "very-low": "Very low: any estimate is very uncertain",
    "not-rated": "Not rated: no empirical evidence was read (or only reference works)",
}
ASSESSMENT_LABEL = ("Automated, GRADE-inspired assessment of the text SYNAPSE could read; not a formal GRADE review")

START = {
    "rct": "high", "meta-analysis": "high", "systematic-review": "high",
    "guideline": "moderate",
    "non-randomized-trial": "low", "cohort": "low", "case-control": "low", "cross-sectional": "low",
    "ecological": "low", "observational": "low", "narrative-review": "low",
    "case-series": "very-low", "case-report": "very-low", "experimental-lab": "very-low", "animal": "very-low",
    "in-vitro": "very-low", "modeling": "very-low", "preprint": "very-low", "expert-opinion": "very-low",
    "trial-registration": "very-low", "unknown": "very-low", "web": "very-low",
}
NOT_RATED = {"reference"}
PRECLINICAL = {"animal", "in-vitro", "experimental-lab"}
OBSERVATIONAL = {"cohort", "case-control", "cross-sectional", "ecological", "observational", "non-randomized-trial"}
SYNTHESIS = {"meta-analysis", "systematic-review", "guideline"}

_SAMPLE = [
    re.compile(r"\b[nN]\s*=\s*(\d{1,3}(?:,\d{3})+|\d+)\b"),
    re.compile(r"\b(\d{1,3}(?:,\d{3})+|\d+)\s+(?:participants|patients|subjects|children|adults|individuals|people|"
               r"persons|women|men|infants|households|volunteers|residents|pregnancies)\b", re.I),
]
_RATIO = re.compile(r"\b(?:a?(?:OR|HR|RR|IRR)|relative risk|risk ratio|rate ratio|odds ratio|hazard ratio)\b"
                    r"[^0-9]{0,14}(\d+(?:\.\d+)?)(?:[^0-9]{0,30}?(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?))?", re.I)
_EFFICACY = re.compile(r"\b(?:protective )?efficacy\b[^0-9]{0,20}(\d+(?:\.\d+)?)\s?%", re.I)
_BIAS = re.compile(r"\bopen-label\b|\bunblinded\b|\bnon-blinded\b|\bnot blinded\b|\bquasi-experimental\b", re.I)
_DOSE = re.compile(r"\bdose[- ](?:response|dependent)\b", re.I)
_CLAIM_PRECLINICAL = re.compile(r"\b(?:mice|mouse|murine|rats?|macaques?|in vitro|cell lines?|cultured|animal|"
                                r"model(?:s|led|ing)?|simulation)\b", re.I)


def _down(level: str, steps: int = 1) -> str:
    return CERTAINTY_LEVELS[max(0, CERTAINTY_LEVELS.index(level) - steps)]


def _up(level: str, steps: int = 1) -> str:
    return CERTAINTY_LEVELS[min(len(CERTAINTY_LEVELS) - 1, CERTAINTY_LEVELS.index(level) + steps)]


def sample_sizes(text: str) -> list[int]:
    out = []
    for pattern in _SAMPLE:
        for m in pattern.finditer(text or ""):
            try:
                out.append(int(m.group(1).replace(",", "")))
            except ValueError:
                continue
    return out


def effect_estimates(text: str) -> list[dict]:
    """Ratio estimates (with their confidence interval when stated) and efficacy percentages, as written."""
    out = []
    for m in _RATIO.finditer(text or ""):
        est = float(m.group(1))
        lo = float(m.group(2)) if m.group(2) else None
        hi = float(m.group(3)) if m.group(3) else None
        if lo is not None and hi is not None and not (lo <= est <= hi):
            lo = hi = None  # the numbers after the estimate were not its interval
        out.append({"kind": "ratio", "estimate": est, "low": lo, "high": hi, "text": m.group(0)[:80]})
    for m in _EFFICACY.finditer(text or ""):
        value = float(m.group(1))
        if 0 < value < 100:
            out.append({"kind": "efficacy", "estimate": round(1 - value / 100, 4), "low": None, "high": None,
                        "text": m.group(0)[:80]})
    return out


def assess_certainty(records: list[EvidenceRecord], *, claim: str = "", texts: dict[str, str] | None = None) -> dict:
    """Certainty of the evidence for one claim, with every reason.

    ``records`` are per-source verdicts; ``texts`` optionally maps source ids to all the text SYNAPSE read for
    them (abstract or full text), used to find sample sizes and effect estimates.
    """
    texts = texts or {}
    usable = [r for r in records if not r.retracted and r.verdict in ("supports", "partial", "contradicts")]
    support = [r for r in usable if r.verdict == "supports"] or [r for r in usable if r.verdict == "partial"]
    contra = [r for r in usable if r.verdict == "contradicts"]
    result = {"level": "not-rated", "start": None, "reasons": [], "notes": [], "label": ASSESSMENT_LABEL,
              "basis": sorted({r.basis for r in usable}), "studies": len({r.source_id for r in support})}
    if not support:
        result["notes"].append("no source SYNAPSE read supports this claim" if usable else
                               "no accessible evidence was read")
        return result
    designs = [r.design or "unknown" for r in support]
    rated = [d for d in designs if d not in NOT_RATED]
    if not rated:
        result["notes"].append("only reference works support this: certainty ratings apply to empirical findings")
        return result
    best = max(rated, key=lambda d: CERTAINTY_LEVELS.index(START.get(d, "very-low")))
    level = START.get(best, "very-low")
    result["start"] = level
    result["notes"].append(f"starting level {level}: the strongest supporting design is {best.replace('-', ' ')}")
    reasons = result["reasons"]
    joined = " ".join(filter(None, [texts.get(r.source_id, "") or (r.quote or "") for r in support]))

    # Risk of bias: only what can be seen in the text.
    if all(r.peer_reviewed is False or r.design == "preprint" for r in support):
        reasons.append({"domain": "risk of bias", "change": -1, "detail": "supported only by work that has not "
                                                                         "been peer reviewed"})
    elif best in ("rct", "non-randomized-trial") and _BIAS.search(joined):
        reasons.append({"domain": "risk of bias", "change": -1,
                        "detail": f"possible risk of bias: {_BIAS.search(joined).group(0)} design"})
    else:
        result["notes"].append("risk of bias was not assessed in detail (needs the full methods)")

    # Inconsistency.
    if contra:
        confirmed = sum(1 for r in contra if r.confirmed)
        reasons.append({"domain": "inconsistency", "change": -1,
                        "detail": f"{len(contra)} source(s) report the opposite" +
                                  ("" if confirmed else " (found by text matching; needs review)")})

    # Indirectness.
    if all(d in PRECLINICAL | {"modeling"} for d in rated) and not _CLAIM_PRECLINICAL.search(claim):
        reasons.append({"domain": "indirectness", "change": -1,
                        "detail": "only laboratory, animal or modelling evidence for a claim about people"})

    # Imprecision.
    sizes = sample_sizes(joined)
    effects = effect_estimates(joined)
    crossing = [e for e in effects if e["kind"] == "ratio" and e["low"] is not None and e["low"] <= 1 <= e["high"]]
    if crossing:
        e = crossing[0]
        reasons.append({"domain": "imprecision", "change": -1,
                        "detail": f"the confidence interval includes no effect ({e['text']})"})
    elif sizes and max(sizes) < 100 and best not in SYNTHESIS:
        reasons.append({"domain": "imprecision", "change": -1, "detail": f"small sample (largest n = {max(sizes)})"})
    elif len({r.source_id for r in support}) == 1 and best not in SYNTHESIS and not (sizes and max(sizes) >= 300):
        reasons.append({"domain": "imprecision", "change": -1, "detail": "a single study"})
    result["notes"].append("publication bias cannot be judged automatically")

    downgrade = min(3, sum(1 for r in reasons if r["change"] < 0))
    level = _down(level, downgrade)

    # Upgrades, for observational evidence without serious inconsistency.
    if best in OBSERVATIONAL and not contra:
        large = [e for e in effects if (e["estimate"] <= 0.5 or e["estimate"] >= 2.0)
                 and (e["low"] is None or not (e["low"] <= 1 <= e["high"]))]
        if large:
            reasons.append({"domain": "large effect", "change": +1, "detail": f"large effect ({large[0]['text']})"})
            level = _up(level)
        if _DOSE.search(joined):
            reasons.append({"domain": "dose-response", "change": +1, "detail": "a dose-response gradient is reported"})
            level = _up(level)

    independent = len({(r.first_author or r.source_id).lower() for r in support})
    if independent >= 2:
        result["notes"].append(f"supported by {independent} independent sources")
    if result["basis"] == ["abstract"]:
        result["notes"].append("assessed from abstracts only")
    result["level"] = level
    result["sample_sizes"] = sorted(set(sizes))[-3:]
    result["effects"] = effects[:4]
    return result


# ---------------------------------------------------------------------------------------------- consensus

CONSENSUS_CATEGORIES = {
    "foundational": "Foundational principle",
    "established": "Established scientific consensus",
    "strong": "Strongly supported finding",
    "preliminary": "Preliminary finding",
    "emerging": "Emerging development",
    "disputed": "Disputed finding",
    "retracted": "Retracted or invalidated",
    "unanswered": "Unanswered scientific question",
    "hypothesis": "SYNAPSE-generated hypothesis",
    "unassessed": "Not yet assessed",
}


def consensus_category(*, status: str | None, records: list[EvidenceRecord], certainty: dict | None,
                       epistemic: str | None = None, note_type: str | None = None, foundational: bool = False,
                       this_year: int | None = None) -> tuple[str, str]:
    """(category, reason) for a claim. Deterministic; every reason says what it rests on."""
    if note_type == "hypothesis" or (epistemic in ("hypothesis", "speculation") and status in (None, "ai-generated",
                                                                                               "unverified")):
        return "hypothesis", "proposed by SYNAPSE or a model, not established by evidence"
    if note_type == "question":
        return "unanswered", "recorded as an open question"
    if status == "retracted-source":
        return "retracted", "the supporting source has been retracted"
    if status == "outdated":
        return "retracted", "superseded by newer information"
    live = [r for r in records if not r.retracted]
    support = [r for r in live if r.verdict == "supports"]
    contra = [r for r in live if r.verdict == "contradicts"]
    level = (certainty or {}).get("level", "not-rated")
    if status == "disputed" or (contra and support) or any(r.confirmed for r in contra):
        return "disputed", f"{len(support)} source(s) support it and {len(contra)} contradict it"
    if foundational and (status == "user-verified" or support):
        return "foundational", "a foundational principle in a SYNAPSE curriculum, supported by a source"
    independent = len({(r.first_author or r.source_id).lower() for r in support})
    synthesis = [r for r in support if r.design in SYNTHESIS]
    if synthesis and independent >= 2 and level in ("high", "moderate"):
        return "established", (f"supported by a {synthesis[0].design.replace('-', ' ')} and {independent} "
                               f"independent sources, no conflicting evidence found, {level} certainty")
    if support and level in ("high", "moderate"):
        return "strong", f"{level} certainty from {independent} source(s); no conflicting evidence found"
    if support:
        years = [r.year for r in support if r.year]
        if this_year and years and min(years) >= this_year - 2:
            return "emerging", f"recent evidence only ({min(years)} onwards), {level.replace('-', ' ')} certainty"
        return "preliminary", f"{level.replace('-', ' ')} certainty from {independent} source(s)"
    if contra:
        return "disputed", "the sources SYNAPSE read report the opposite"
    if status == "user-verified":
        return "strong", "you verified it against its sources"
    return "unassessed", "no source SYNAPSE has read supports it yet"


LAYERS = {
    "verified": "Verified: supported by a source SYNAPSE read, or checked by you",
    "candidate": "Candidate: not yet verified; never used as evidence for other claims",
    "contested": "Contested: conflicting evidence",
    "personal": "Your own statement",
    "historical": "Kept for history: outdated or relies on a retracted source",
}


def knowledge_layer(status: str | None) -> str:
    if status in ("user-verified", "source-supported", "computed"):
        return "verified"
    if status == "disputed":
        return "contested"
    if status == "user-asserted":
        return "personal"
    if status in ("outdated", "retracted-source"):
        return "historical"
    return "candidate"
