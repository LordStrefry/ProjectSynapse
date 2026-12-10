"""FORGE: arithmetic checks of the statistics that sources and answers report.

Every check is a formula applied to numbers as they were written, with its inputs shown, so you can redo it by hand.
Nothing here judges whether a study is right; it finds numbers that do not fit together (often a typo, a copying
error, or an interval computed by a method other than the usual one), and numbers in an answer that none of the
sources SYNAPSE read contains.

Checks:

* **Inside the interval:** a point estimate should lie between its confidence limits.
* **Symmetry:** ratio measures (OR, RR, HR, IRR, PR) are usually estimated on the log scale, so a Wald interval is
  symmetric around log(estimate); differences (MD, SMD, RD) are symmetric on the natural scale. A clear asymmetry
  beyond rounding suggests another interval method (exact, profile likelihood, bootstrap) or a typo.
* **Significance:** an interval that excludes the null (1 for ratios, 0 for differences) means p < 0.05 for a 95%
  interval, and the reverse. The p-value implied by the interval is computed from the standard error the interval
  implies, and compared with a p-value reported next to it.
* **Vaccine efficacy:** VE = 1 − RR, so "efficacy 80% (95% CI 73–85)" is checked as RR 0.20 (0.15–0.27).
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass

RATIO_MEASURES = {"or": "odds ratio", "aor": "adjusted odds ratio", "rr": "risk ratio", "arr": "adjusted risk ratio",
                  "hr": "hazard ratio", "ahr": "adjusted hazard ratio", "irr": "incidence rate ratio",
                  "pr": "prevalence ratio", "apr": "adjusted prevalence ratio", "rate ratio": "rate ratio",
                  "odds ratio": "odds ratio", "risk ratio": "risk ratio", "relative risk": "relative risk",
                  "hazard ratio": "hazard ratio", "incidence rate ratio": "incidence rate ratio",
                  "prevalence ratio": "prevalence ratio"}
DIFFERENCE_MEASURES = {"md": "mean difference", "smd": "standardized mean difference", "rd": "risk difference",
                       "mean difference": "mean difference", "risk difference": "risk difference",
                       "standardized mean difference": "standardized mean difference"}
_NUM = r"[−-]?\d+(?:\.\d+)?"
_MEASURE = (r"(?P<measure>adjusted (?:odds|risk|hazard|prevalence) ratio|odds ratio|risk ratio|relative risk|hazard ratio|"
            r"incidence rate ratio|prevalence ratio|rate ratio|standardi[sz]ed mean difference|mean difference|"
            r"risk difference|(?-i:aOR|aRR|aHR|aPR|IRR|SMD|OR|RR|HR|PR|MD|RD))")
_ESTIMATE = re.compile(
    _MEASURE + r"\)?\s*(?:\([A-Za-z]{1,4}\))?\s*(?:of|was|were|=|:|,)?\s*(?P<est>" + _NUM + r")\s*"
    r"[,;(\[]?\s*(?:(?P<level>9[059])\s?%\s*(?:CI|confidence interval|CrI|credible interval)\s*[:,=]?\s*)?"
    r"[(\[]?\s*(?P<lo>" + _NUM + r")\s*(?:-|–|—|to|,)\s*(?P<hi>" + _NUM + r")\s*[)\]]?", re.I)
_EFFICACY = re.compile(r"\b(?:vaccine |protective )?efficacy\b[^0-9%]{0,30}?(?P<est>\d+(?:\.\d+)?)\s?%\s*[,;(\[]?\s*"
                       r"(?:(?P<level>9[059])\s?%\s*(?:CI|confidence interval)\s*[:,=]?\s*)?[(\[]?\s*"
                       r"(?P<lo>[−-]?\d+(?:\.\d+)?)\s?%?\s*(?:-|–|—|to|,)\s*(?P<hi>[−-]?\d+(?:\.\d+)?)\s?%?", re.I)
_P_VALUE = re.compile(r"\bp\s*(?:-?value)?\s*(?P<op>[<>≤≥=]|of)\s*"
                      r"(?P<p>\d(?:\.\d+)?\s?[x×]\s?10\s?\^?[−-]\d+|0?\.\d+|1(?:\.0+)?)", re.I)


def _f(text: str) -> float:
    return float(text.replace("−", "-"))


def _decimals(text: str) -> int:
    return len(text.split(".")[1]) if "." in text else 0


def _phi(z: float) -> float:
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def _z_for(level: float) -> float:
    return {90: 1.644854, 95: 1.959964, 99: 2.575829}.get(int(round(level)), 1.959964)


@dataclass
class EstimateCheck:
    measure: str
    kind: str                    # ratio | difference | efficacy
    text: str                    # as written
    estimate: float
    low: float
    high: float
    level: float
    reported_p: str | None
    inside: bool
    symmetric: bool | None       # None: cannot be judged (for example a limit at or below zero for a ratio)
    asymmetry: float | None      # 0 = perfectly symmetric; 1 = the estimate sits at one limit
    implied_p: float | None
    significant: bool            # the interval excludes the null
    p_consistent: bool | None    # None when no p-value was reported
    verdict: str                 # consistent | check
    notes: list[str]
    source: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


def _parse_p(m: re.Match | None) -> tuple[str | None, float | None, str | None]:
    if m is None:
        return None, None, None
    raw = m.group("p").replace(" ", "").replace("−", "-")
    if "x" in raw.lower() or "×" in raw:
        base, exp = re.split(r"[x×]", raw.lower())
        value = float(base) * 10 ** float(exp.replace("10^", "").replace("10", "", 1) or 0)
    else:
        value = float(raw)
    op = m.group("op")
    op = "=" if op == "of" else op
    return f"p {op} {m.group('p')}", value, op


def _check(measure_key: str, kind: str, text: str, est_s: str, lo_s: str, hi_s: str, level: float,
           p_match: re.Match | None) -> EstimateCheck | None:
    est, lo, hi = _f(est_s), _f(lo_s), _f(hi_s)
    if lo > hi:
        lo, hi = hi, lo
    if lo == hi:
        return None
    notes: list[str] = []
    inside = lo <= est <= hi
    if not inside:
        notes.append(f"the estimate {est_s} lies outside its interval ({lo_s} to {hi_s})")
    ratio = kind in ("ratio", "efficacy")
    null = 1.0 if ratio else 0.0
    # Rounding: each number may be off by half a unit in its last decimal place.
    places = max(_decimals(est_s), _decimals(lo_s), _decimals(hi_s))
    half_unit = 0.5 * 10 ** (-places)
    symmetric, asymmetry, implied_p = None, None, None
    if ratio and lo > 0 and est > 0:
        a, b, c = math.log(lo), math.log(est), math.log(hi)
        half = (c - a) / 2
        if half > 0:
            asymmetry = abs(b - (a + c) / 2) / half
            slack = (half_unit / lo + half_unit / hi + 2 * half_unit / est) / (2 * half)
            symmetric = asymmetry <= max(0.15, slack)
            se = half / _z_for(level)
            implied_p = 2 * (1 - _phi(abs(b) / se)) if se > 0 else None
    elif not ratio:
        half = (hi - lo) / 2
        if half > 0:
            asymmetry = abs(est - (lo + hi) / 2) / half
            symmetric = asymmetry <= max(0.15, (2 * half_unit) / half)
            se = half / _z_for(level)
            implied_p = 2 * (1 - _phi(abs(est) / se)) if se > 0 else None
    if symmetric is False:
        notes.append("the interval is not symmetric around the estimate on the "
                     + ("log scale" if ratio else "natural scale")
                     + " (another interval method, or a typo)")
    significant = not (lo <= null <= hi)
    reported, p_value, op = _parse_p(p_match)
    p_consistent = None
    if p_value is not None and op in ("<", "≤", "="):
        alpha = 1 - level / 100
        reported_sig = p_value < alpha if op == "=" else p_value <= alpha
        p_consistent = reported_sig == significant
        if op == "=" and implied_p is not None and p_consistent and p_value > 0 and implied_p > 0:
            if abs(math.log10(p_value) - math.log10(implied_p)) > 1.0 and min(p_value, implied_p) > 1e-4:
                p_consistent = False
                notes.append(f"the reported {reported} differs from the p ≈ {implied_p:.2g} the interval implies")
        elif not p_consistent:
            notes.append(f"the reported {reported} disagrees with an interval that "
                         + ("excludes" if significant else "includes") + f" {null:g}")
    elif p_value is not None and op in (">", "≥"):
        p_consistent = (not significant) if p_value >= 1 - level / 100 else None
        if p_consistent is False:
            notes.append(f"the reported {reported} disagrees with an interval that excludes {null:g}")
    label = RATIO_MEASURES.get(measure_key) or DIFFERENCE_MEASURES.get(measure_key) or measure_key
    verdict = "consistent" if inside and symmetric is not False and p_consistent is not False else "check"
    return EstimateCheck(label, kind, text.strip()[:160], est, lo, hi, level, reported, inside, symmetric,
                         round(asymmetry, 3) if asymmetry is not None else None,
                         round(implied_p, 6) if implied_p is not None else None, significant, p_consistent,
                         verdict, notes)


def check_estimates(text: str, *, source: str | None = None) -> list[EstimateCheck]:
    """Every effect estimate with a confidence interval in ``text``, checked."""
    out: list[EstimateCheck] = []
    text = text or ""
    for m in _ESTIMATE.finditer(text):
        key = m.group("measure").lower().replace("standardised", "standardized")
        kind = "ratio" if key in RATIO_MEASURES or key.startswith("adjusted") else "difference"
        if key.startswith("adjusted"):
            key = "a" + {"odds": "or", "risk": "rr", "hazard": "hr", "prevalence": "pr"}[key.split()[1]]
        level = float(m.group("level") or 95)
        tail = text[m.end():m.end() + 40]
        p_match = _P_VALUE.search(tail)
        check = _check(key, kind, m.group(0), m.group("est"), m.group("lo"), m.group("hi"), level, p_match)
        if check is not None:
            check.source = source
            out.append(check)
    for m in _EFFICACY.finditer(text):
        est, lo, hi = _f(m.group("est")), _f(m.group("lo")), _f(m.group("hi"))
        if not (0 < est < 100 and lo < 100 and hi < 100):
            continue
        level = float(m.group("level") or 95)
        # VE = 1 - RR: the interval limits swap ends.
        rr, rr_lo, rr_hi = (1 - est / 100), (1 - max(lo, hi) / 100), (1 - min(lo, hi) / 100)
        places = max(_decimals(m.group("est")), _decimals(m.group("lo")), _decimals(m.group("hi"))) + 2
        fmt = f"{{:.{places}f}}"
        check = _check("rr", "efficacy", m.group(0), fmt.format(rr), fmt.format(rr_lo), fmt.format(rr_hi), level,
                       _P_VALUE.search(text[m.end():m.end() + 40]))
        if check is not None:
            check.measure = "vaccine efficacy (checked as 1 − risk ratio)"
            check.source = source
            out.append(check)
    return out


# ---------------------------------------------------------------------------------------------- numbers in answers
_ANSWER_NUMBER = re.compile(r"(?<![\w.\[])(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+|\d+)(?P<pct>\s?%)?(?![\w\]])")
_YEAR = re.compile(r"^(1[89]\d\d|20\d\d)$")


def numbers_in(text: str) -> list[str]:
    """Numbers in a piece of prose worth checking: decimals, percentages and counts above ten (not years or
    citation numbers)."""
    out = []
    clean = re.sub(r"\[(?:N?\d+(?:\s*[,–-]\s*N?\d+)*)\]", " ", text or "")
    for m in _ANSWER_NUMBER.finditer(clean):
        raw = m.group("num")
        value = raw.replace(",", "")
        if _YEAR.match(value) and not m.group("pct"):
            continue
        if "." not in value and not m.group("pct") and int(value) <= 10:
            continue
        out.append(raw + ("%" if m.group("pct") else ""))
    return list(dict.fromkeys(out))


def _forms(number: str) -> set[str]:
    raw = number.rstrip("%").replace(",", "")
    forms = {raw, number.rstrip("%")}
    if "." in raw:
        trimmed = raw.rstrip("0").rstrip(".")
        forms.add(trimmed)
        try:
            forms.add(f"{float(raw):.1f}")
            forms.add(f"{float(raw):.2f}")
        except ValueError:
            pass
    else:
        forms.add(f"{int(raw):,}")
    return {f for f in forms if f}


def unsupported_numbers(answer_text: str, source_texts: list[str]) -> list[str]:
    """Numbers in the answer that appear in none of the texts SYNAPSE gave the model (they may come from the model's
    general knowledge, or be wrong)."""
    haystack = " ".join(source_texts)
    found_numbers = set()
    for m in _ANSWER_NUMBER.finditer(haystack):
        found_numbers |= _forms(m.group("num"))
    missing = []
    for number in numbers_in(answer_text):
        if not (_forms(number) & found_numbers):
            missing.append(number)
    return missing
