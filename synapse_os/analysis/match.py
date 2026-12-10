"""Which calculators fit a question: plain keyword cues, no model.

Used to point the assistant (and Claude over MCP) at a deterministic calculator instead of letting a language model
do the arithmetic, which it cannot be trusted to get right.
"""

from __future__ import annotations

import re

from .core import Calculator

_FLAGS = re.IGNORECASE
CUES: dict[str, re.Pattern] = {
    "two_by_two": re.compile(
        r"\b(risk ratios?|relative risks?|odds ratios?|risk differences?|attributable (risk|fraction)s?|"
        r"number needed to (treat|harm)|nn[th]|2\s*[x×]\s*2|two[- ]by[- ]two|contingency tables?|chi[- ]squared?|"
        r"fisher'?s exact)\b", _FLAGS),
    "stratified": re.compile(
        r"\b(mantel[- ]haenszel|stratif(y|ied|ication)|confound(er|ers|ing)?|breslow[- ]day|effect modification|"
        r"cmh test|adjusted (odds|risk) ratios?)\b", _FLAGS),
    "rates": re.compile(
        r"\b(incidence rates?|rate ratios?|incidence rate ratios?|irr|person[- ](time|years?|months?|days?)|"
        r"incidence density|rate differences?)\b", _FLAGS),
    "proportion": re.compile(
        r"\b((sero)?prevalence|proportion|percentage)\b.{0,60}\b(confidence intervals?|ci|margin of error)\b|"
        r"\b(wilson (score )?interval|clopper[- ]pearson|binomial (confidence )?interval)\b", _FLAGS),
    "diagnostic": re.compile(
        r"\b(sensitivity(?! analys)|specificity|positive predictive|negative predictive|ppv|npv|likelihood ratios?|"
        r"youden|diagnostic (accuracy|odds ratio)|false positives?|false negatives?)\b", _FLAGS),
    "smr": re.compile(
        r"\b(smr|standardi[sz]ed (mortality|morbidity|incidence) ratios?|indirect(ly)? standardi[sz]\w*|"
        r"observed (to|and|vs\.?|versus) expected)\b", _FLAGS),
    "direct_standardization": re.compile(
        r"\b(direct(ly)? standardi[sz]\w*|age[- ](adjusted|standardi[sz]ed)|standard population)\b", _FLAGS),
    "sample_size": re.compile(
        r"\b(sample sizes?|power (calculation|analysis)|statistical power|"
        r"how many (participants|subjects|people|patients|cases|samples))\b", _FLAGS),
    "vaccine_effectiveness": re.compile(
        r"\b(vaccine (effectiveness|efficacy)|test[- ]negative (design|study)|screening method)\b", _FLAGS),
    "herd_immunity": re.compile(
        r"\b(herd immunity|critical (vaccination )?coverage|(herd )?immunity threshold)\b", _FLAGS),
    "growth": re.compile(
        r"\b(doubling time|growth rate|exponential growth|generation (interval|time)|serial interval)\b", _FLAGS),
    "compartmental": re.compile(
        r"\b((?-i:S(E)?IR)|compartmental|final (epidemic )?size|epidemic (curve|peak|model)|"
        r"basic reproduct(ion|ive) number|r0|r_0|r naught)\b", _FLAGS),
}


def match(question: str, *, limit: int = 3) -> list[Calculator]:
    """Calculators whose cues appear in the question, in catalogue order (at most ``limit``)."""
    from . import CALCULATORS

    text = " ".join(str(question or "").split())[:4000]
    if not text:
        return []
    return [CALCULATORS[key] for key, cue in CUES.items() if key in CALCULATORS and cue.search(text)][:limit]
