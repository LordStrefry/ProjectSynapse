"""Measures of association, frequency, diagnostic accuracy, standardization and study size.

Each calculator returns a :class:`~synapse_os.analysis.core.Calculation` whose generated Python
and R code repeat the same arithmetic in the same order, so the preserved code reproduces the
stored numbers digit for digit (checked by ``tests/test_epi.py``).
"""

from __future__ import annotations

import math

from . import stats as st
from .core import (
    CONFIDENCE,
    AnalysisError,
    Calculation,
    Calculator,
    Estimate,
    Param,
    TestResult,
    fill,
    fmt,
    header,
    null_note,
)
from .core import py_literal as P
from .core import r_literal as R

# ---------------------------------------------------------------------------- references
ROTHMAN = ("Rothman KJ, Greenland S, Lash TL. Modern Epidemiology. 3rd ed. Philadelphia: "
           "Lippincott Williams & Wilkins; 2008.")
AGRESTI = "Agresti A. Categorical Data Analysis. 3rd ed. Hoboken, NJ: Wiley; 2013."
KATZ = ("Katz D, Baptista J, Azen SP, Pike MC. Obtaining confidence intervals for the risk ratio in "
        "cohort studies. Biometrics. 1978;34(3):469-474.")
WOOLF = ("Woolf B. On estimating the relation between blood group and disease. Ann Hum Genet. "
         "1955;19(4):251-253.")
WILSON = ("Wilson EB. Probable inference, the law of succession, and statistical inference. "
          "J Am Stat Assoc. 1927;22(158):209-212.")
YATES = ("Yates F. Contingency tables involving small numbers and the χ² test. Suppl J R Stat Soc. "
         "1934;1(2):217-235.")
ALTMAN_NNT = "Altman DG. Confidence intervals for the number needed to treat. BMJ. 1998;317(7168):1309-1312."
MIETTINEN = ("Miettinen OS. Proportion of disease caused or prevented by a given exposure, trait or "
             "intervention. Am J Epidemiol. 1974;99(5):325-332.")
MANTEL_HAENSZEL = ("Mantel N, Haenszel W. Statistical aspects of the analysis of data from retrospective "
                   "studies of disease. J Natl Cancer Inst. 1959;22(4):719-748.")
RGB = ("Robins J, Breslow N, Greenland S. Estimators of the Mantel-Haenszel variance consistent in both "
       "sparse data and large-strata limiting models. Biometrics. 1986;42(2):311-323.")
GREENLAND_ROBINS = ("Greenland S, Robins JM. Estimation of a common effect parameter from sparse follow-up "
                    "data. Biometrics. 1985;41(1):55-68.")
BRESLOW_DAY_1 = ("Breslow NE, Day NE. Statistical Methods in Cancer Research. Volume I: The Analysis of "
                 "Case-Control Studies. Lyon: IARC Scientific Publications No. 32; 1980.")
TARONE = "Tarone RE. On heterogeneity tests based on efficient scores. Biometrika. 1985;72(1):91-95."
CLOPPER_PEARSON = ("Clopper CJ, Pearson ES. The use of confidence or fiducial limits illustrated in the case "
                   "of the binomial. Biometrika. 1934;26(4):404-413.")
SIMEL = ("Simel DL, Samsa GP, Matchar DB. Likelihood ratios with confidence: sample size estimation for "
         "diagnostic test studies. J Clin Epidemiol. 1991;44(8):763-770.")
BRESLOW_DAY_2 = ("Breslow NE, Day NE. Statistical Methods in Cancer Research. Volume II: The Design and "
                 "Analysis of Cohort Studies. Lyon: IARC Scientific Publications No. 82; 1987.")
ULM = ("Ulm K. Simple method to calculate the confidence interval of a standardized mortality ratio (SMR). "
       "Am J Epidemiol. 1990;131(2):373-375.")
FAY_FEUER = ("Fay MP, Feuer EJ. Confidence intervals for directly standardized rates: a method based on the "
             "gamma distribution. Stat Med. 1997;16(7):791-801.")
FLEISS = "Fleiss JL, Levin B, Paik MC. Statistical Methods for Rates and Proportions. 3rd ed. Hoboken, NJ: Wiley; 2003."

CROSS_TABLE_ORIENTATION = ("Rows are exposure groups and columns are outcome: a = exposed cases, "
                           "b = exposed {non}, c = unexposed cases, d = unexposed {non}.")
NOT_CAUSAL = ("Crude estimates do not address confounding, selection bias or measurement error, and an "
              "association is not evidence of causation; stratify (Mantel-Haenszel) or model to adjust.")
WILSON_FORMULA = (r"\hat p \pm \text{Wilson: } \frac{\hat p + \frac{z^2}{2n} \pm z\sqrt{\frac{\hat p(1-\hat p)}{n}"
                  r" + \frac{z^2}{4n^2}}}{1 + \frac{z^2}{n}}")
LOG_CI = (r"\text{ratio CI} = \exp\!\left(\ln\hat\theta \pm z_{1-\alpha/2}\,\mathrm{SE}(\ln\hat\theta)\right),"
          r"\qquad \text{difference CI} = \hat\theta \pm z_{1-\alpha/2}\,\mathrm{SE}(\hat\theta)")


def _ratio_ci(value: float, se: float, z: float) -> tuple[float, float]:
    # Same arithmetic as the generated code: exp(log(x) + s * z * se) for s in (-1, 1)
    return math.exp(math.log(value) + -1 * z * se), math.exp(math.log(value) + 1 * z * se)


# ============================================================================ 2x2 table
DESIGNS_2X2 = ("cohort", "case-control", "cross-sectional")
_LABELS = {
    "cohort": dict(r1="Risk among the exposed", r0="Risk among the unexposed", rr="Risk ratio (RR)",
                   rd="Risk difference (RD)", odds="Odds ratio (OR)", rr_name="risk ratio", odds_name="odds ratio",
                   exact="Odds ratio, conditional MLE (exact)", non="non-cases"),
    "cross-sectional": dict(r1="Prevalence among the exposed", r0="Prevalence among the unexposed",
                            rr="Prevalence ratio (PR)", rd="Prevalence difference (PD)",
                            odds="Prevalence odds ratio (POR)", rr_name="prevalence ratio",
                            odds_name="prevalence odds ratio",
                            exact="Prevalence odds ratio, conditional MLE (exact)", non="non-cases"),
    "case-control": dict(odds="Odds ratio (OR)", odds_name="odds ratio", exact="Odds ratio, conditional MLE (exact)",
                         non="controls"),
}

PY_2X2_CELLS = '''\
a, b, c, d = <<a>>, <<b>>, <<c>>, <<d>>  # a exposed cases, b exposed <<non>>, c unexposed cases, d unexposed <<non>>
zero = 0 in (a, b, c, d)
# With a zero cell, 0.5 is added to every cell for the ratio measures (Haldane-Anscombe correction).
ha, hb, hc, hd = (x + 0.5 for x in (a, b, c, d)) if zero else (a, b, c, d)


def wilson(x, n):
    p = x / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


'''
PY_2X2_RISKS = '''\
r1, r0 = a / (a + b), c / (c + d)
show("<<r1>>", r1, *wilson(a, a + b), percent=True)
show("<<r0>>", r0, *wilson(c, c + d), percent=True)
rr = (ha / (ha + hb)) / (hc / (hc + hd))
se = math.sqrt(1 / ha - 1 / (ha + hb) + 1 / hc - 1 / (hc + hd))  # Katz
rr_ci = [math.exp(math.log(rr) + s * z * se) for s in (-1, 1)]
show("<<rr>>", rr, *rr_ci)
rd = r1 - r0
se = math.sqrt(r1 * (1 - r1) / (a + b) + r0 * (1 - r0) / (c + d))  # Wald
rd_ci = [rd - z * se, rd + z * se]
show("<<rd>>", rd, *rd_ci)
'''
PY_2X2_CASES = '''\
show("Proportion of cases exposed", a / (a + c), *wilson(a, a + c), percent=True)
show("Proportion of controls exposed", b / (b + d), *wilson(b, b + d), percent=True)
'''
PY_2X2_ODDS = '''\
odds_ratio = (ha * hd) / (hb * hc)
se = math.sqrt(1 / ha + 1 / hb + 1 / hc + 1 / hd)  # Woolf
or_ci = [math.exp(math.log(odds_ratio) + s * z * se) for s in (-1, 1)]
show("<<odds>>", odds_ratio, *or_ci)
'''
PY_2X2_IMPACT = '''\
rt = (a + c) / (a + b + c + d)
if r1 >= r0:
    show("Attributable fraction among the exposed", (r1 - r0) / r1,
         *(() if zero else [(x - 1) / x for x in rr_ci]), percent=True)
    show("Population attributable fraction", (rt - r0) / rt, percent=True)
else:
    show("Preventable fraction among the exposed", (r0 - r1) / r0,
         *(() if zero else [1 - rr_ci[1], 1 - rr_ci[0]]), percent=True)
    show("Population preventable fraction", (r0 - rt) / r0, percent=True)
if rd != 0:
    label = "Number needed to harm (NNH)" if rd > 0 else "Number needed to treat (NNT)"
    if rd_ci[0] > 0 or rd_ci[1] < 0:
        show(label, 1 / abs(rd), *sorted(1 / abs(x) for x in rd_ci))
    else:
        show(label, 1 / abs(rd))
'''
PY_2X2_CASE_IMPACT = '''\
if odds_ratio >= 1:
    show("Attributable fraction among the exposed (from OR)", (odds_ratio - 1) / odds_ratio,
         *[(x - 1) / x for x in or_ci], percent=True)
    show("Population attributable fraction (Miettinen, from OR)", a / (a + c) * (odds_ratio - 1) / odds_ratio,
         percent=True)
else:
    show("Preventable fraction among the exposed (from OR)", 1 - odds_ratio, 1 - or_ci[1], 1 - or_ci[0],
         percent=True)
    show("Population preventable fraction (from OR)", b / (b + d) * (1 - odds_ratio), percent=True)
'''
PY_2X2_TESTS = '''\
n = a + b + c + d
observed = [a, b, c, d]
expected = [(a + b) * (a + c) / n, (a + b) * (b + d) / n, (c + d) * (a + c) / n, (c + d) * (b + d) / n]
chi2 = sum((o - e) ** 2 / e for o, e in zip(observed, expected))
show_test("Pearson chi-square test", math.erfc(math.sqrt(chi2 / 2)), chi2, 1)
yates = min(0.5, abs(a - expected[0]))
chi2 = sum((abs(o - e) - yates) ** 2 / e for o, e in zip(observed, expected))
show_test("Chi-square test with Yates correction", math.erfc(math.sqrt(chi2 / 2)), chi2, 1)
if stats:
    show_test("Fisher's exact test", stats.fisher_exact([[a, b], [c, d]])[1])
'''
PY_2X2_EXACT = '''\
if stats:
    res = stats.contingency.odds_ratio([[a, b], [c, d]], kind="conditional")
    show("<<exact>>", res.statistic, *res.confidence_interval(confidence_level=confidence))
'''

R_2X2_CELLS = '''\
a <- <<a>>; b <- <<b>>; c <- <<c>>; d <- <<d>>  # a exposed cases, b exposed <<non>>, c unexposed cases, d unexposed <<non>>
zero <- any(c(a, b, c, d) == 0)
h <- c(a, b, c, d) + if (zero) 0.5 else 0  # Haldane-Anscombe correction for the ratio measures
wilson <- function(x, n) {
  p <- x / n
  centre <- (p + z^2 / (2 * n)) / (1 + z^2 / n)
  half <- z * sqrt(p * (1 - p) / n + z^2 / (4 * n^2)) / (1 + z^2 / n)
  c(max(0, centre - half), min(1, centre + half))
}

'''
R_2X2_RISKS = '''\
r1 <- a / (a + b); r0 <- c / (c + d)
ci <- wilson(a, a + b); show("<<r1>>", r1, ci[1], ci[2], percent = TRUE)
ci <- wilson(c, c + d); show("<<r0>>", r0, ci[1], ci[2], percent = TRUE)
rr <- (h[1] / (h[1] + h[2])) / (h[3] / (h[3] + h[4]))
se <- sqrt(1 / h[1] - 1 / (h[1] + h[2]) + 1 / h[3] - 1 / (h[3] + h[4]))  # Katz
rr_ci <- exp(log(rr) + c(-1, 1) * z * se)
show("<<rr>>", rr, rr_ci[1], rr_ci[2])
rd <- r1 - r0
se <- sqrt(r1 * (1 - r1) / (a + b) + r0 * (1 - r0) / (c + d))  # Wald
rd_ci <- rd + c(-1, 1) * z * se
show("<<rd>>", rd, rd_ci[1], rd_ci[2])
'''
R_2X2_CASES = '''\
ci <- wilson(a, a + c); show("Proportion of cases exposed", a / (a + c), ci[1], ci[2], percent = TRUE)
ci <- wilson(b, b + d); show("Proportion of controls exposed", b / (b + d), ci[1], ci[2], percent = TRUE)
'''
R_2X2_ODDS = '''\
odds_ratio <- (h[1] * h[4]) / (h[2] * h[3])
se <- sqrt(sum(1 / h))  # Woolf
or_ci <- exp(log(odds_ratio) + c(-1, 1) * z * se)
show("<<odds>>", odds_ratio, or_ci[1], or_ci[2])
'''
R_2X2_IMPACT = '''\
rt <- (a + c) / (a + b + c + d)
if (r1 >= r0) {
  af_ci <- if (zero) NULL else (rr_ci - 1) / rr_ci
  show("Attributable fraction among the exposed", (r1 - r0) / r1, af_ci[1], af_ci[2], percent = TRUE)
  show("Population attributable fraction", (rt - r0) / rt, percent = TRUE)
} else {
  pf_ci <- if (zero) NULL else 1 - rev(rr_ci)
  show("Preventable fraction among the exposed", (r0 - r1) / r0, pf_ci[1], pf_ci[2], percent = TRUE)
  show("Population preventable fraction", (r0 - rt) / r0, percent = TRUE)
}
if (rd != 0) {
  label <- if (rd > 0) "Number needed to harm (NNH)" else "Number needed to treat (NNT)"
  if (rd_ci[1] > 0 || rd_ci[2] < 0) {
    nnt_ci <- sort(1 / abs(rd_ci))
    show(label, 1 / abs(rd), nnt_ci[1], nnt_ci[2])
  } else {
    show(label, 1 / abs(rd))
  }
}
'''
R_2X2_CASE_IMPACT = '''\
if (odds_ratio >= 1) {
  af_ci <- (or_ci - 1) / or_ci
  show("Attributable fraction among the exposed (from OR)", (odds_ratio - 1) / odds_ratio,
       af_ci[1], af_ci[2], percent = TRUE)
  show("Population attributable fraction (Miettinen, from OR)", a / (a + c) * (odds_ratio - 1) / odds_ratio,
       percent = TRUE)
} else {
  show("Preventable fraction among the exposed (from OR)", 1 - odds_ratio, 1 - or_ci[2], 1 - or_ci[1],
       percent = TRUE)
  show("Population preventable fraction (from OR)", b / (b + d) * (1 - odds_ratio), percent = TRUE)
}
'''
R_2X2_TESTS = '''\
tab <- matrix(c(a, b, c, d), nrow = 2, byrow = TRUE)
pearson <- suppressWarnings(chisq.test(tab, correct = FALSE))
show_test("Pearson chi-square test", pearson$p.value, unname(pearson$statistic), 1)
yates <- suppressWarnings(chisq.test(tab, correct = TRUE))
show_test("Chi-square test with Yates correction", yates$p.value, unname(yates$statistic), 1)
fisher <- fisher.test(tab, conf.level = confidence)
show_test("Fisher's exact test", fisher$p.value)
'''
R_2X2_EXACT = '''\
show("<<exact>>", unname(fisher$estimate), fisher$conf.int[1], fisher$conf.int[2])
'''


def two_by_two(v: dict) -> Calculation:
    a, b, c, d = v["a"], v["b"], v["c"], v["d"]
    design, conf = v["design"], v["confidence"]
    lab = _LABELS[design]
    n1, n0, m1, m0, n = a + b, c + d, a + c, b + d, a + b + c + d
    if n1 == 0 or n0 == 0:
        raise AnalysisError("The table needs at least one exposed (a + b) and one unexposed (c + d) person.")
    if m1 == 0 or m0 == 0:
        raise AnalysisError(f"The table needs at least one case (a + c) and one of the {lab['non']} (b + d).")
    z = st.z_value(conf)
    zero = 0 in (a, b, c, d)
    ha, hb, hc, hd = (x + 0.5 for x in (a, b, c, d)) if zero else (a, b, c, d)
    est: list[Estimate] = []
    notes: list[str] = []
    warnings: list[str] = []
    refs = [ROTHMAN]
    formulas: list[str] = []

    if design != "case-control":
        r1, r0 = a / n1, c / n0
        est.append(Estimate("risk_exposed", lab["r1"], r1, *st.wilson_interval(a, n1, conf), "Wilson score",
                            percent=True))
        est.append(Estimate("risk_unexposed", lab["r0"], r0, *st.wilson_interval(c, n0, conf), "Wilson score",
                            percent=True))
        rr = (ha / (ha + hb)) / (hc / (hc + hd))
        se = math.sqrt(1 / ha - 1 / (ha + hb) + 1 / hc - 1 / (hc + hd))
        rr_ci = _ratio_ci(rr, se, z)
        est.append(Estimate("risk_ratio", lab["rr"], rr, *rr_ci, "Katz (log scale)"))
        rd = r1 - r0
        se = math.sqrt(r1 * (1 - r1) / n1 + r0 * (1 - r0) / n0)
        rd_ci = (rd - z * se, rd + z * se)
        est.append(Estimate("risk_difference", lab["rd"], rd, *rd_ci, "Wald"))
        formulas += [r"R_1 = \frac{a}{a+b}, \qquad R_0 = \frac{c}{c+d}",
                     r"RR = \frac{R_1}{R_0}, \qquad \mathrm{SE}(\ln RR) = \sqrt{\tfrac{1}{a} - \tfrac{1}{a+b}"
                     r" + \tfrac{1}{c} - \tfrac{1}{c+d}}",
                     r"RD = R_1 - R_0, \qquad \mathrm{SE}(RD) = \sqrt{\tfrac{R_1(1-R_1)}{a+b} + \tfrac{R_0(1-R_0)}{c+d}}"]
        refs += [KATZ, WILSON]
    else:
        est.append(Estimate("cases_exposed", "Proportion of cases exposed", a / m1,
                            *st.wilson_interval(a, m1, conf), "Wilson score", percent=True))
        est.append(Estimate("controls_exposed", "Proportion of controls exposed", b / m0,
                            *st.wilson_interval(b, m0, conf), "Wilson score", percent=True))
        refs.append(WILSON)

    odds_ratio = (ha * hd) / (hb * hc)
    se = math.sqrt(1 / ha + 1 / hb + 1 / hc + 1 / hd)
    or_ci = _ratio_ci(odds_ratio, se, z)
    est.append(Estimate("odds_ratio", lab["odds"], odds_ratio, *or_ci, "Woolf (log scale)"))
    formulas += [r"OR = \frac{ad}{bc}, \qquad \mathrm{SE}(\ln OR) = \sqrt{\tfrac{1}{a} + \tfrac{1}{b} + \tfrac{1}{c}"
                 r" + \tfrac{1}{d}}", LOG_CI]
    refs.append(WOOLF)

    table = st.ConditionalTable(a, b, c, d)
    if table.estimable:
        lo, hi = table.exact_interval(conf)
        est.append(Estimate("odds_ratio_exact", lab["exact"], table.conditional_mle(), lo, hi,
                            "Conditional maximum likelihood; exact interval from the noncentral hypergeometric"))
        refs.append(AGRESTI)
    else:
        notes.append("The exact conditional odds ratio is not computed for tables this large; the Woolf "
                     "interval is adequate at this size.")

    if design == "cohort":
        rt = (a + c) / n
        if r1 >= r0:
            ci = () if zero else ((rr_ci[0] - 1) / rr_ci[0], (rr_ci[1] - 1) / rr_ci[1])
            est.append(Estimate("af_exposed", "Attributable fraction among the exposed", (r1 - r0) / r1, *ci,
                                "From the risk ratio interval", percent=True))
            est.append(Estimate("paf", "Population attributable fraction", (rt - r0) / rt,
                                method="Uses the study population's exposure prevalence", percent=True))
        else:
            ci = () if zero else (1 - rr_ci[1], 1 - rr_ci[0])
            est.append(Estimate("pf_exposed", "Preventable fraction among the exposed", (r0 - r1) / r0, *ci,
                                "From the risk ratio interval", percent=True))
            est.append(Estimate("ppf", "Population preventable fraction", (r0 - rt) / r0,
                                method="Uses the study population's exposure prevalence", percent=True))
        if zero:
            notes.append("With a zero cell no interval is given for the attributable or preventable fraction.")
        if rd != 0:
            label = "Number needed to harm (NNH)" if rd > 0 else "Number needed to treat (NNT)"
            if rd_ci[0] > 0 or rd_ci[1] < 0:
                low, high = sorted(1 / abs(x) for x in rd_ci)
                est.append(Estimate("nnt", label, 1 / abs(rd), low, high, "Inverted risk difference interval"))
            else:
                parts = []
                if rd_ci[0] < 0:
                    parts.append(f"NNT (benefit) {fmt(1 / abs(rd_ci[0]))}")
                if rd_ci[1] > 0:
                    parts.append(f"NNH {fmt(1 / rd_ci[1])}")
                est.append(Estimate("nnt", label, 1 / abs(rd), method="Inverted risk difference interval",
                                    note="The risk difference interval includes 0, so the interval runs from "
                                         + " through infinity to ".join(parts) + "."))
        formulas += [r"AF_e = \frac{R_1 - R_0}{R_1}, \qquad PAF = \frac{R - R_0}{R}, \quad R = \frac{a+c}{N}",
                     r"NNT = \frac{1}{|RD|}"]
        refs += [ALTMAN_NNT, MIETTINEN]
    elif design == "case-control":
        if odds_ratio >= 1:
            est.append(Estimate("af_exposed", "Attributable fraction among the exposed (from OR)",
                                (odds_ratio - 1) / odds_ratio, (or_ci[0] - 1) / or_ci[0], (or_ci[1] - 1) / or_ci[1],
                                "From the odds ratio interval", percent=True))
            est.append(Estimate("paf", "Population attributable fraction (Miettinen, from OR)",
                                a / (a + c) * (odds_ratio - 1) / odds_ratio, method="Miettinen's case-based formula",
                                percent=True))
        else:
            est.append(Estimate("pf_exposed", "Preventable fraction among the exposed (from OR)", 1 - odds_ratio,
                                1 - or_ci[1], 1 - or_ci[0], "From the odds ratio interval", percent=True))
            est.append(Estimate("ppf", "Population preventable fraction (from OR)", b / (b + d) * (1 - odds_ratio),
                                method="Exposure prevalence among controls", percent=True))
        formulas.append(r"AF_e = \frac{OR - 1}{OR}, \qquad PAF = p_c\,\frac{OR - 1}{OR}, \quad p_c = \frac{a}{a+c}")
        refs.append(MIETTINEN)

    observed = [a, b, c, d]
    expected = [n1 * m1 / n, n1 * m0 / n, n0 * m1 / n, n0 * m0 / n]
    chi2 = sum((o - e) ** 2 / e for o, e in zip(observed, expected))
    yates = min(0.5, abs(a - expected[0]))
    chi2_y = sum((abs(o - e) - yates) ** 2 / e for o, e in zip(observed, expected))
    tests = [TestResult("chi_square", "Pearson chi-square test", st.chi2_sf(chi2, 1), chi2, 1,
                        "Pearson, no continuity correction"),
             TestResult("chi_square_yates", "Chi-square test with Yates correction", st.chi2_sf(chi2_y, 1), chi2_y, 1,
                        "Yates continuity correction"),
             TestResult("fisher", "Fisher's exact test", table.fisher_p(),
                        method="Two-sided: sums all tables with these margins no more likely than the observed one")]
    formulas += [r"\chi^2 = \sum \frac{(O - E)^2}{E}, \qquad E = \frac{\text{row total} \times \text{column total}}{N}",
                 WILSON_FORMULA]
    refs.append(YATES)

    if zero:
        warnings.append("A cell is zero, so the asymptotic ratio estimates and intervals add 0.5 to every cell "
                        "(Haldane-Anscombe correction); the exact conditional odds ratio needs no correction.")
    if min(expected) < 5:
        warnings.append("At least one expected count is below 5, so the chi-square p-values are unreliable; use "
                        "Fisher's exact test and the exact interval.")
    if design != "case-control" and max(r1, r0) > 0.1:
        warnings.append(f"The outcome is common (above 10% in at least one group), so the {lab['odds_name']} is "
                        f"further from 1 than the {lab['rr_name']}; report the {lab['rr_name']}.")
    if design == "case-control":
        notes.append("Risks, the risk ratio and the risk difference cannot be estimated from case-control sampling. "
                     "The odds ratio estimates the risk ratio only for a rare outcome (cumulative sampling), and the "
                     "rate ratio under incidence-density sampling.")
    for key, name in (("risk_ratio", lab.get("rr_name")), ("odds_ratio", lab["odds_name"])):
        found = next((e for e in est if e.key == key), None)
        if found and (msg := null_note(name, found, 1, conf)):
            notes.append(msg)

    non = lab["non"]
    slots = dict(a=str(a), b=str(b), c=str(c), d=str(d), non=non, **{k: lab[k] for k in lab if k != "non"})
    py = header("python", f"2×2 table ({design})", conf, scipy=True) + fill(PY_2X2_CELLS, **slots)
    rc = header("r", f"2×2 table ({design})", conf) + fill(R_2X2_CELLS, **slots)
    if design == "case-control":
        py += fill(PY_2X2_CASES, **slots) + fill(PY_2X2_ODDS, **slots) + PY_2X2_CASE_IMPACT
        rc += fill(R_2X2_CASES, **slots) + fill(R_2X2_ODDS, **slots) + R_2X2_CASE_IMPACT
    else:
        py += fill(PY_2X2_RISKS, **slots) + fill(PY_2X2_ODDS, **slots)
        rc += fill(R_2X2_RISKS, **slots) + fill(R_2X2_ODDS, **slots)
        if design == "cohort":
            py += PY_2X2_IMPACT
            rc += R_2X2_IMPACT
    py += PY_2X2_TESTS
    rc += R_2X2_TESTS
    if table.estimable:
        py += fill(PY_2X2_EXACT, **slots)
        rc += fill(R_2X2_EXACT, **slots)

    outcome = "Controls" if design == "case-control" else "Non-cases"
    method = {
        "cohort": "Risks are the proportions of each exposure group who developed the outcome (Wilson score "
                  "intervals). The risk ratio uses the Katz log interval, the risk difference a Wald interval and the "
                  "odds ratio Woolf's logit interval.",
        "cross-sectional": "Prevalences are the proportions of each exposure group with the outcome (Wilson score "
                           "intervals). The prevalence ratio uses the Katz log interval, the prevalence difference a "
                           "Wald interval and the prevalence odds ratio Woolf's logit interval.",
        "case-control": "Exposure prevalence is compared between cases and controls (Wilson score intervals); the "
                        "odds ratio uses Woolf's logit interval.",
    }[design] + (" The exact conditional odds ratio is the conditional maximum-likelihood estimate given the table "
                 "margins, with an exact interval from inverting two one-sided noncentral hypergeometric tests (as "
                 "R's fisher.test). The chi-square tests compare observed with expected counts under independence.")
    return Calculation(
        calculator="two_by_two", title=f"2×2 table ({design} study)", inputs={}, confidence=conf, estimates=est,
        tests=tests, formulas=formulas, method=method,
        assumptions=[CROSS_TABLE_ORIENTATION.format(non=non[:-1] if non.endswith("s") else non),
                     "Observations are independent." + (" Risks assume complete follow-up of a closed cohort; use "
                                                        "person-time rates when follow-up differs." if design == "cohort"
                                                        else ""),
                     NOT_CAUSAL,
                     "Asymptotic intervals (Wilson, Katz, Wald, Woolf) need reasonably large counts; the exact "
                     "conditional interval does not."]
        + (["Attributable fractions assume the association is causal; the population fraction treats the study "
            "population's exposure prevalence as the target population's."] if design != "cross-sectional" else []),
        warnings=warnings, notes=notes, references=list(dict.fromkeys(refs)), python=py, r=rc,
        table={"columns": ["", "Cases", outcome, "Total"],
               "rows": [["Exposed", a, b, n1], ["Unexposed", c, d, n0], ["Total", m1, m0, n]]})


# ============================================================================ Mantel-Haenszel
PY_MH = '''\
# One row per stratum: a exposed cases, b exposed <<non>>, c unexposed cases, d unexposed <<non>>
strata = <<strata>>
strata = [row for row in strata if sum(row) > 1]  # strata of 0 or 1 people carry no information

R = S = PR = PS_QR = QS = 0.0
observed = expected = variance = 0.0
for a, b, c, d in strata:
    n = a + b + c + d
    r_i, s_i = a * d / n, b * c / n
    p_i, q_i = (a + d) / n, (b + c) / n
    R += r_i
    S += s_i
    PR += p_i * r_i
    PS_QR += p_i * s_i + q_i * r_i
    QS += q_i * s_i
    observed += a
    expected += (a + b) * (a + c) / n
    variance += (a + b) * (c + d) * (a + c) * (b + d) / (n * n * (n - 1))
total = [sum(row[i] for row in strata) for i in range(4)]
if total[1] * total[2] > 0:
    show("Crude odds ratio (strata pooled)", total[0] * total[3] / (total[1] * total[2]))
if R > 0 and S > 0:
    or_mh = R / S
    se = math.sqrt(PR / (2 * R * R) + PS_QR / (2 * R * S) + QS / (2 * S * S))  # Robins-Breslow-Greenland
    show("Mantel-Haenszel odds ratio", or_mh, *[math.exp(math.log(or_mh) + k * z * se) for k in (-1, 1)])
if variance > 0:
    delta = abs(observed - expected)
    chi2 = delta ** 2 / variance
    show_test("Cochran-Mantel-Haenszel test", math.erfc(math.sqrt(chi2 / 2)), chi2, 1)
    chi2 = (delta - (0.5 if delta >= 0.5 else 0.0)) ** 2 / variance
    show_test("Cochran-Mantel-Haenszel test with continuity correction", math.erfc(math.sqrt(chi2 / 2)), chi2, 1)
'''
PY_MH_RR = '''\
mh_num = mh_den = mh_var = 0.0
for a, b, c, d in strata:
    n = a + b + c + d
    mh_num += a * (c + d) / n
    mh_den += c * (a + b) / n
    mh_var += (a + c) * (a + b) * (c + d) / (n * n) - a * c / n
if total[2] > 0 and total[0] + total[1] > 0:
    show("Crude <<rr_name>> (strata pooled)",
         (total[0] / (total[0] + total[1])) / (total[2] / (total[2] + total[3])))
if mh_num > 0 and mh_den > 0:
    rr_mh = mh_num / mh_den
    se = math.sqrt(mh_var / (mh_num * mh_den))  # Greenland-Robins
    show("Mantel-Haenszel <<rr_name>>", rr_mh, *[math.exp(math.log(rr_mh) + k * z * se) for k in (-1, 1)])
'''
PY_MH_BD = '''\
if R > 0 and S > 0:  # Breslow-Day test that the odds ratio is the same in every stratum
    bd = diff = var_total = 0.0
    informative = 0
    for a, b, c, d in strata:
        n1, n0, m1 = a + b, c + d, a + c
        lo, hi = max(0, m1 - n0), min(n1, m1)
        if lo == hi:
            continue
        qa, qb, qc = 1 - or_mh, (n0 - m1) + or_mh * (n1 + m1), -or_mh * n1 * m1
        if qa == 0:
            fitted = -qc / qb
        else:
            q = -0.5 * (qb + math.copysign(1, qb) * math.sqrt(max(0.0, qb * qb - 4 * qa * qc)))
            fitted = min((q / qa, qc / q), key=lambda x: max(lo - x, x - hi, 0))
        v = 1 / (1 / fitted + 1 / (n1 - fitted) + 1 / (m1 - fitted) + 1 / (n0 - m1 + fitted))
        bd += (a - fitted) ** 2 / v
        diff += a - fitted
        var_total += v
        informative += 1
    if stats and informative > 1:
        tarone = bd - diff ** 2 / var_total
        show_test("Breslow-Day test of homogeneity (Tarone-corrected)",
                  stats.chi2.sf(tarone, informative - 1), tarone, informative - 1)
'''
R_MH = '''\
# One row per stratum: a exposed cases, b exposed <<non>>, c unexposed cases, d unexposed <<non>>
strata <- rbind(<<rows>>)
strata <- strata[rowSums(strata) > 1, , drop = FALSE]  # strata of 0 or 1 people carry no information
a <- strata[, 1]; b <- strata[, 2]; c <- strata[, 3]; d <- strata[, 4]; n <- rowSums(strata)
if (sum(b) * sum(c) > 0) show("Crude odds ratio (strata pooled)", sum(a) * sum(d) / (sum(b) * sum(c)))
tab <- array(t(strata[, c(1, 3, 2, 4)]), dim = c(2, 2, nrow(strata)))
mh <- mantelhaen.test(tab, correct = FALSE, conf.level = confidence)
or_mh <- unname(mh$estimate)
if (is.finite(or_mh) && or_mh > 0) show("Mantel-Haenszel odds ratio", or_mh, mh$conf.int[1], mh$conf.int[2])
show_test("Cochran-Mantel-Haenszel test", mh$p.value, unname(mh$statistic), 1)
mh_cc <- mantelhaen.test(tab, correct = TRUE)
show_test("Cochran-Mantel-Haenszel test with continuity correction", mh_cc$p.value, unname(mh_cc$statistic), 1)
'''
R_MH_RR = '''\
if (sum(c) > 0 && sum(a) + sum(b) > 0) show("Crude <<rr_name>> (strata pooled)", (sum(a) / (sum(a) + sum(b))) / (sum(c) / (sum(c) + sum(d))))
mh_num <- sum(a * (c + d) / n); mh_den <- sum(c * (a + b) / n)
if (mh_num > 0 && mh_den > 0) {
  rr_mh <- mh_num / mh_den
  se <- sqrt(sum((a + c) * (a + b) * (c + d) / n^2 - a * c / n) / (mh_num * mh_den))  # Greenland-Robins
  rr_ci <- exp(log(rr_mh) + c(-1, 1) * z * se)
  show("Mantel-Haenszel <<rr_name>>", rr_mh, rr_ci[1], rr_ci[2])
}
'''
R_MH_BD = '''\
if (is.finite(or_mh) && or_mh > 0) {  # Breslow-Day test that the odds ratio is the same in every stratum
  n1 <- a + b; n0 <- c + d; m1 <- a + c
  lo <- pmax(0, m1 - n0); hi <- pmin(n1, m1); use <- lo < hi
  fitted <- mapply(function(n1, n0, m1, lo, hi) {
    qa <- 1 - or_mh; qb <- (n0 - m1) + or_mh * (n1 + m1); qc <- -or_mh * n1 * m1
    if (qa == 0) return(-qc / qb)
    q <- -0.5 * (qb + (if (qb >= 0) 1 else -1) * sqrt(max(0, qb^2 - 4 * qa * qc)))
    roots <- c(q / qa, qc / q)
    roots[which.min(pmax(lo - roots, roots - hi, 0))]
  }, n1[use], n0[use], m1[use], lo[use], hi[use])
  v <- 1 / (1 / fitted + 1 / (n1[use] - fitted) + 1 / (m1[use] - fitted) + 1 / (n0[use] - m1[use] + fitted))
  if (sum(use) > 1) {
    tarone <- sum((a[use] - fitted)^2 / v) - sum(a[use] - fitted)^2 / sum(v)
    show_test("Breslow-Day test of homogeneity (Tarone-corrected)",
              pchisq(tarone, sum(use) - 1, lower.tail = FALSE), tarone, sum(use) - 1)
  }
}
'''


def _fitted_a(psi: float, n1: int, n0: int, m1: int, lo: int, hi: int) -> float:
    """Expected exposed cases in a stratum under a common odds ratio ``psi`` (Breslow-Day)."""
    qa, qb, qc = 1 - psi, (n0 - m1) + psi * (n1 + m1), -psi * n1 * m1
    if qa == 0:
        return -qc / qb
    q = -0.5 * (qb + math.copysign(1, qb) * math.sqrt(max(0.0, qb * qb - 4 * qa * qc)))
    return min((q / qa, qc / q), key=lambda x: max(lo - x, x - hi, 0))


def stratified(v: dict) -> Calculation:
    design, conf = v["design"], v["confidence"]
    raw = v["strata"]
    labels = list(v.get("labels") or [])
    if len(raw) < 2:
        raise AnalysisError("Stratified analysis needs at least two strata (one row of a, b, c, d per stratum).")
    if labels and len(labels) != len(raw):
        raise AnalysisError(f"There are {len(raw)} strata but {len(labels)} labels.")
    labels = labels or [f"Stratum {i + 1}" for i in range(len(raw))]
    lab = _LABELS[design]
    kept = [(lab_, row) for lab_, row in zip(labels, raw) if sum(row) > 1]
    warnings: list[str] = []
    notes: list[str] = []
    dropped = [lab_ for lab_, row in zip(labels, raw) if sum(row) <= 1]
    if dropped:
        notes.append(f"Strata with fewer than two people carry no information and were left out: {', '.join(dropped)}.")
    if len(kept) < 2:
        raise AnalysisError("At least two strata must contain two or more people.")
    strata = [row for _, row in kept]
    z = st.z_value(conf)

    big_r = big_s = pr = ps_qr = qs = 0.0
    observed = expected = variance = 0.0
    for a, b, c, d in strata:
        n = a + b + c + d
        r_i, s_i = a * d / n, b * c / n
        p_i, q_i = (a + d) / n, (b + c) / n
        big_r += r_i
        big_s += s_i
        pr += p_i * r_i
        ps_qr += p_i * s_i + q_i * r_i
        qs += q_i * s_i
        observed += a
        expected += (a + b) * (a + c) / n
        variance += (a + b) * (c + d) * (a + c) * (b + d) / (n * n * (n - 1))
    total = [sum(row[i] for row in strata) for i in range(4)]
    est: list[Estimate] = []
    crude_or = total[0] * total[3] / (total[1] * total[2]) if total[1] * total[2] > 0 else None
    est.append(Estimate("crude_or", "Crude odds ratio (strata pooled)", crude_or, method="Pooled 2×2 table",
                        code=crude_or is not None))
    or_mh = None
    if big_r > 0 and big_s > 0:
        or_mh = big_r / big_s
        se = math.sqrt(pr / (2 * big_r * big_r) + ps_qr / (2 * big_r * big_s) + qs / (2 * big_s * big_s))
        est.append(Estimate("mh_or", "Mantel-Haenszel odds ratio", or_mh,
                            *(math.exp(math.log(or_mh) + k * z * se) for k in (-1, 1)), "Robins-Breslow-Greenland"))
    else:
        est.append(Estimate("mh_or", "Mantel-Haenszel odds ratio", None, code=False,
                            note="Not estimable: no stratum has both a·d and b·c above zero."))

    rr_name = lab.get("rr_name")
    crude_rr = or_rr = None
    if design != "case-control":
        mh_num = mh_den = mh_var = 0.0
        for a, b, c, d in strata:
            n = a + b + c + d
            mh_num += a * (c + d) / n
            mh_den += c * (a + b) / n
            mh_var += (a + c) * (a + b) * (c + d) / (n * n) - a * c / n
        if total[2] > 0 and total[0] + total[1] > 0:
            crude_rr = (total[0] / (total[0] + total[1])) / (total[2] / (total[2] + total[3]))
        est.append(Estimate("crude_rr", f"Crude {rr_name} (strata pooled)", crude_rr, method="Pooled 2×2 table",
                            code=crude_rr is not None))
        if mh_num > 0 and mh_den > 0:
            or_rr = mh_num / mh_den
            se = math.sqrt(mh_var / (mh_num * mh_den))
            est.append(Estimate("mh_rr", f"Mantel-Haenszel {rr_name}", or_rr,
                                *(math.exp(math.log(or_rr) + k * z * se) for k in (-1, 1)), "Greenland-Robins"))
        else:
            est.append(Estimate("mh_rr", f"Mantel-Haenszel {rr_name}", None, code=False,
                                note="Not estimable: no cases in one of the exposure groups."))

    tests: list[TestResult] = []
    if variance > 0:
        delta = abs(observed - expected)
        chi2 = delta ** 2 / variance
        tests.append(TestResult("cmh", "Cochran-Mantel-Haenszel test", st.chi2_sf(chi2, 1), chi2, 1,
                                "No continuity correction"))
        chi2 = (delta - (0.5 if delta >= 0.5 else 0.0)) ** 2 / variance
        tests.append(TestResult("cmh_corrected", "Cochran-Mantel-Haenszel test with continuity correction",
                                st.chi2_sf(chi2, 1), chi2, 1, "Continuity correction of 0.5 (as R's default)"))
    else:
        notes.append("The Cochran-Mantel-Haenszel test was not computed: it needs at least one stratum in which both "
                     "exposure groups and both outcomes occur.")
    if or_mh is not None:
        bd = diff = var_total = 0.0
        informative = 0
        for a, b, c, d in strata:
            n1, n0, m1 = a + b, c + d, a + c
            lo, hi = max(0, m1 - n0), min(n1, m1)
            if lo == hi:
                continue
            fitted = _fitted_a(or_mh, n1, n0, m1, lo, hi)
            var = 1 / (1 / fitted + 1 / (n1 - fitted) + 1 / (m1 - fitted) + 1 / (n0 - m1 + fitted))
            bd += (a - fitted) ** 2 / var
            diff += a - fitted
            var_total += var
            informative += 1
        if informative > 1:
            tarone = bd - diff ** 2 / var_total
            df = informative - 1
            tests.append(TestResult("breslow_day", "Breslow-Day test of homogeneity (Tarone-corrected)",
                                    st.chi2_sf(tarone, df), tarone, df, "Tarone-corrected Breslow-Day"))
            if st.chi2_sf(tarone, df) < 0.05:
                warnings.append("The test of homogeneity suggests the odds ratio differs between strata (effect "
                                "modification); report stratum-specific estimates rather than only the summary.")
        else:
            notes.append("The Breslow-Day test of homogeneity was not computed: it needs at least two strata in which "
                         f"both exposure groups and both outcomes occur (there {'is' if informative == 1 else 'are'} "
                         f"{informative} here).")

    rows = []
    for (name, (a, b, c, d)) in kept:
        stratum_or = a * d / (b * c) if b * c > 0 else None
        row = [name, a, b, c, d, fmt(stratum_or) if stratum_or is not None else "—"]
        if design != "case-control":
            n1, n0 = a + b, c + d
            stratum_rr = (a / n1) / (c / n0) if n1 and n0 and c > 0 else None
            row.append(fmt(stratum_rr) if stratum_rr is not None else "—")
        rows.append(row)
    columns = ["Stratum", "a", "b", "c", "d", "Odds ratio"] + ([rr_name.capitalize()] if rr_name else [])

    for crude, adjusted, name in ((crude_or, or_mh, "odds ratio"), (crude_rr, or_rr, rr_name)):
        if crude and adjusted:
            change = abs(crude - adjusted) / adjusted * 100
            if fmt(crude) == fmt(adjusted):
                notes.append(f"The crude and Mantel-Haenszel {name}s are the same to four significant digits "
                             f"({fmt(adjusted)}): no sign of confounding by the stratification variable.")
            else:
                notes.append(f"The crude {name} ({fmt(crude)}) differs from the Mantel-Haenszel {name} "
                             f"({fmt(adjusted)}) by {fmt(change)}%. A change above about 10% is a common heuristic "
                             "sign of confounding by the stratification variable, not a formal test.")
    for key, name in (("mh_or", "Mantel-Haenszel odds ratio"), ("mh_rr", f"Mantel-Haenszel {rr_name}")):
        found = next((e for e in est if e.key == key and e.value is not None), None)
        if found and (msg := null_note(name, found, 1, conf)):
            notes.append(msg)

    non = lab["non"]
    slots = dict(strata=P(strata), rows=", ".join(R(row) for row in strata), non=non, rr_name=rr_name or "")
    py = header("python", f"Mantel-Haenszel stratified analysis ({design})", conf, scipy=True) + fill(PY_MH, **slots)
    rc = header("r", f"Mantel-Haenszel stratified analysis ({design})", conf) + fill(R_MH, **slots)
    if design != "case-control":
        py += fill(PY_MH_RR, **slots)
        rc += fill(R_MH_RR, **slots)
    py += PY_MH_BD
    rc += R_MH_BD
    formulas = [r"OR_{MH} = \frac{\sum_i a_i d_i / n_i}{\sum_i b_i c_i / n_i}",
                r"\widehat{\mathrm{Var}}(\ln OR_{MH}) = \frac{\sum P_i R_i}{2R^2} + \frac{\sum (P_i S_i + Q_i R_i)}{2RS}"
                r" + \frac{\sum Q_i S_i}{2S^2}, \quad R_i = \tfrac{a_i d_i}{n_i}, S_i = \tfrac{b_i c_i}{n_i},"
                r" P_i = \tfrac{a_i + d_i}{n_i}, Q_i = \tfrac{b_i + c_i}{n_i}",
                r"\chi^2_{CMH} = \frac{\left(\left|\sum a_i - \sum E(a_i)\right| - c\right)^2}{\sum \mathrm{Var}(a_i)},"
                r" \quad E(a_i) = \frac{n_{1i} m_{1i}}{n_i}, \ \mathrm{Var}(a_i) = \frac{n_{1i} n_{0i} m_{1i} m_{0i}}"
                r"{n_i^2 (n_i - 1)}"]
    refs = [MANTEL_HAENSZEL, RGB, BRESLOW_DAY_1, TARONE, ROTHMAN]
    if design != "case-control":
        formulas.insert(2, r"RR_{MH} = \frac{\sum_i a_i n_{0i}/n_i}{\sum_i c_i n_{1i}/n_i}, \quad"
                           r" \widehat{\mathrm{Var}}(\ln RR_{MH}) = \frac{\sum (m_{1i} n_{1i} n_{0i}/n_i^2 - a_i c_i/n_i)}"
                           r"{\left(\sum a_i n_{0i}/n_i\right)\left(\sum c_i n_{1i}/n_i\right)}")
        refs.insert(2, GREENLAND_ROBINS)
    return Calculation(
        calculator="stratified", title=f"Mantel-Haenszel stratified analysis ({design} study)", inputs={},
        confidence=conf, estimates=est, tests=tests, formulas=formulas,
        method="Each stratum is a 2×2 table of the same exposure and outcome within one level of a potential "
               "confounder. The Mantel-Haenszel estimators pool the strata with weights that remain valid when "
               "strata are sparse; the odds ratio interval uses the Robins-Breslow-Greenland variance (as R's "
               "mantelhaen.test) and the risk ratio interval the Greenland-Robins variance. The "
               "Cochran-Mantel-Haenszel test asks whether exposure and outcome are associated within strata; the "
               "Breslow-Day test (Tarone-corrected) asks whether the odds ratio is the same in every stratum.",
        assumptions=[CROSS_TABLE_ORIENTATION.format(non=non[:-1] if non.endswith("s") else non) + " One row per stratum.",
                     "The summary estimate assumes a common effect across strata; check the homogeneity test.",
                     "Adjusts only for the stratification variable; residual confounding by other factors remains "
                     "possible, and the analysis does not establish causation."],
        warnings=warnings, notes=notes, references=refs, python=py, r=rc,
        table={"columns": columns, "rows": rows})


# ============================================================================ person-time rates
PY_RATES = '''\
a, pt1 = <<a>>, <<pt1>>  # cases and person-time among the exposed
c, pt0 = <<c>>, <<pt0>>  # cases and person-time among the unexposed
per = <<per>>  # rates per this much person-time

irr = (a / pt1) / (c / pt0)
if a > 0 and c > 0:
    se = math.sqrt(1 / a + 1 / c)
    show("Rate ratio (IRR)", irr, *[math.exp(math.log(irr) + s * z * se) for s in (-1, 1)])
else:
    show("Rate ratio (IRR)", irr)
ird = a / pt1 - c / pt0
se = math.sqrt(a / pt1 ** 2 + c / pt0 ** 2)
show("Rate difference (per <<per_text>>)", ird * per, (ird - z * se) * per, (ird + z * se) * per)
expected = (a + c) * pt1 / (pt1 + pt0)
variance = (a + c) * pt1 * pt0 / (pt1 + pt0) ** 2
chi2 = (a - expected) ** 2 / variance
show_test("Score test (chi-square)", math.erfc(math.sqrt(chi2 / 2)), chi2, 1)
if stats:
    alpha = 1 - confidence
    for label, cases, pt in (("<<r1>>", a, pt1), ("<<r0>>", c, pt0)):
        low = stats.gamma.ppf(alpha / 2, cases) if cases > 0 else 0.0
        show(label, cases / pt * per, low / pt * per, stats.gamma.ppf(1 - alpha / 2, cases + 1) / pt * per)
    test = stats.binomtest(a, a + c, pt1 / (pt1 + pt0))
    ci = test.proportion_ci(confidence_level=confidence, method="exact")
    odds = [math.inf if p == 1 else p / (1 - p) for p in (ci.low, ci.high)]
    show("Rate ratio (IRR), exact conditional", irr, *[o * pt0 / pt1 for o in odds])
    show_test("Exact conditional test (binomial)", test.pvalue)
'''
R_RATES = '''\
a <- <<a>>; pt1 <- <<pt1>>  # cases and person-time among the exposed
c <- <<c>>; pt0 <- <<pt0>>  # cases and person-time among the unexposed
per <- <<per>>  # rates per this much person-time

irr <- (a / pt1) / (c / pt0)
if (a > 0 && c > 0) {
  ci <- exp(log(irr) + c(-1, 1) * z * sqrt(1 / a + 1 / c))
  show("Rate ratio (IRR)", irr, ci[1], ci[2])
} else show("Rate ratio (IRR)", irr)
ird <- a / pt1 - c / pt0
se <- sqrt(a / pt1^2 + c / pt0^2)
show("Rate difference (per <<per_text>>)", ird * per, (ird - z * se) * per, (ird + z * se) * per)
expected <- (a + c) * pt1 / (pt1 + pt0)
chi2 <- (a - expected)^2 / ((a + c) * pt1 * pt0 / (pt1 + pt0)^2)
show_test("Score test (chi-square)", pchisq(chi2, 1, lower.tail = FALSE), chi2, 1)
for (g in list(list("<<r1>>", a, pt1), list("<<r0>>", c, pt0))) {
  ci <- poisson.test(g[[2]], g[[3]], conf.level = confidence)$conf.int
  show(g[[1]], g[[2]] / g[[3]] * per, ci[1] * per, ci[2] * per)
}
exact <- poisson.test(c(a, c), c(pt1, pt0), conf.level = confidence)
show("Rate ratio (IRR), exact conditional", irr, exact$conf.int[1], exact$conf.int[2])
show_test("Exact conditional test (binomial)", exact$p.value)
'''


def _per_text(per: float) -> str:
    return f"{per:,.0f}" if per == int(per) else fmt(per)


def rates(v: dict) -> Calculation:
    a, pt1 = v["cases_exposed"], v["person_time_exposed"]
    c, pt0 = v["cases_unexposed"], v["person_time_unexposed"]
    per, unit, conf = v["per"], v["time_unit"], v["confidence"]
    if a + c == 0:
        raise AnalysisError("There are no cases in either group, so no rate ratio can be estimated.")
    if c == 0:
        raise AnalysisError("There are no cases among the unexposed, so the rate ratio is infinite; "
                            "report the rates and the rate difference instead.")
    z = st.z_value(conf)
    per_text = f"{_per_text(per)} {unit}"
    r1_label, r0_label = f"Rate among the exposed (per {per_text})", f"Rate among the unexposed (per {per_text})"
    est = []
    for key, label, cases, pt in (("rate_exposed", r1_label, a, pt1), ("rate_unexposed", r0_label, c, pt0)):
        low, high = st.poisson_exact_interval(cases, conf)
        est.append(Estimate(key, label, cases / pt * per, low / pt * per, high / pt * per, "Exact Poisson (Garwood)"))
    irr = (a / pt1) / (c / pt0)
    if a > 0:
        se = math.sqrt(1 / a + 1 / c)
        est.append(Estimate("rate_ratio", "Rate ratio (IRR)", irr,
                            *(math.exp(math.log(irr) + s * z * se) for s in (-1, 1)), "Wald on the log scale"))
    else:
        est.append(Estimate("rate_ratio", "Rate ratio (IRR)", irr, method="No asymptotic interval with zero cases"))
    p_low, p_high = st.clopper_pearson(a, a + c, conf)
    odds = [math.inf if p == 1 else p / (1 - p) for p in (p_low, p_high)]
    est.append(Estimate("rate_ratio_exact", "Rate ratio (IRR), exact conditional", irr,
                        *(o * pt0 / pt1 for o in odds), "Clopper-Pearson interval for a / (a + c)"))
    ird = a / pt1 - c / pt0
    se = math.sqrt(a / pt1 ** 2 + c / pt0 ** 2)
    est.append(Estimate("rate_difference", f"Rate difference (per {per_text})", ird * per, (ird - z * se) * per,
                        (ird + z * se) * per, "Wald"))
    expected = (a + c) * pt1 / (pt1 + pt0)
    variance = (a + c) * pt1 * pt0 / (pt1 + pt0) ** 2
    chi2 = (a - expected) ** 2 / variance
    tests = [TestResult("score", "Score test (chi-square)", st.chi2_sf(chi2, 1), chi2, 1, "Score test given a + c"),
             TestResult("exact", "Exact conditional test (binomial)",
                        st.binom_test_two_sided(a, a + c, pt1 / (pt1 + pt0)),
                        method="Binomial test of a given a + c, as R's poisson.test")]
    notes = [n for n in [null_note("rate ratio", est[3], 1, conf)] if n]
    if irr >= 1:
        notes.append(f"Attributable fraction among the exposed (IRR − 1) / IRR = {fmt((irr - 1) / irr * 100)}%, "
                     "assuming the association is causal.")
    slots = dict(a=str(a), c=str(c), pt1=P(pt1), pt0=P(pt0), per=P(per), per_text=per_text, r1=r1_label, r0=r0_label)
    py = header("python", "Incidence rate comparison", conf, scipy=True) + fill(PY_RATES, **slots)
    rc = header("r", "Incidence rate comparison", conf) + fill(R_RATES, **slots)
    return Calculation(
        calculator="rates", title="Incidence rate comparison (person-time)", inputs={}, confidence=conf,
        estimates=est, tests=tests,
        formulas=[r"IR_1 = \frac{a}{PT_1}, \quad IR_0 = \frac{c}{PT_0}, \quad IRR = \frac{IR_1}{IR_0}, \quad "
                  r"\mathrm{SE}(\ln IRR) = \sqrt{\tfrac{1}{a} + \tfrac{1}{c}}",
                  r"IRD = IR_1 - IR_0, \quad \mathrm{SE}(IRD) = \sqrt{\tfrac{a}{PT_1^2} + \tfrac{c}{PT_0^2}}",
                  r"\text{exact: } a \mid (a + c) \sim \mathrm{Binomial}\!\left(a + c,\ "
                  r"\frac{IRR \cdot PT_1}{IRR \cdot PT_1 + PT_0}\right)",
                  r"\text{rate CI: } \left[\tfrac{1}{2}\chi^2_{\alpha/2}(2x),\ \tfrac{1}{2}\chi^2_{1-\alpha/2}(2x+2)"
                  r"\right] / PT", LOG_CI],
        method="Incidence rates are cases divided by person-time at risk, with exact Poisson intervals. The rate "
               "ratio is given with a log-scale Wald interval and with the exact interval that conditions on the "
               "total number of cases (the binomial method of R's poisson.test). The rate difference uses a Wald "
               "interval.",
        assumptions=["Cases follow a Poisson process: a constant rate within each group and independent events.",
                     "Person-time counts only time at risk; each person contributes to one exposure group at a time.",
                     NOT_CAUSAL],
        warnings=[], notes=notes, references=[ROTHMAN, BRESLOW_DAY_2, CLOPPER_PEARSON], python=py, r=rc,
        table={"columns": ["", "Cases", f"Person-time ({unit})"],
               "rows": [["Exposed", a, fmt(pt1)], ["Unexposed", c, fmt(pt0)], ["Total", a + c, fmt(pt1 + pt0)]]})


# ============================================================================ single proportion
PY_PROPORTION = '''\
x, n = <<x>>, <<n>>  # events, total
p = x / n
centre = (p + z * z / (2 * n)) / (1 + z * z / n)
half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
show("Proportion (Wilson score interval)", p, max(0.0, centre - half), min(1.0, centre + half), percent=True)
se = math.sqrt(p * (1 - p) / n)
show("Proportion (Wald interval)", p, max(0.0, p - z * se), min(1.0, p + z * se), percent=True)
if stats:
    ci = stats.binomtest(x, n).proportion_ci(confidence_level=confidence, method="exact")
    show("Proportion (Clopper-Pearson exact interval)", p, ci.low, ci.high, percent=True)
'''
R_PROPORTION = '''\
x <- <<x>>; n <- <<n>>  # events, total
p <- x / n
centre <- (p + z^2 / (2 * n)) / (1 + z^2 / n)
half <- z * sqrt(p * (1 - p) / n + z^2 / (4 * n^2)) / (1 + z^2 / n)
show("Proportion (Wilson score interval)", p, max(0, centre - half), min(1, centre + half), percent = TRUE)
se <- sqrt(p * (1 - p) / n)
show("Proportion (Wald interval)", p, max(0, p - z * se), min(1, p + z * se), percent = TRUE)
ci <- binom.test(x, n, conf.level = confidence)$conf.int
show("Proportion (Clopper-Pearson exact interval)", p, ci[1], ci[2], percent = TRUE)
'''


def proportion(v: dict) -> Calculation:
    x, n, conf = v["events"], v["total"], v["confidence"]
    if n == 0:
        raise AnalysisError("The total must be at least 1.")
    if x > n:
        raise AnalysisError("There cannot be more events than the total.")
    z = st.z_value(conf)
    p = x / n
    se = math.sqrt(p * (1 - p) / n)
    est = [Estimate("wilson", "Proportion (Wilson score interval)", p, *st.wilson_interval(x, n, conf),
                    "Wilson score", percent=True),
           Estimate("exact", "Proportion (Clopper-Pearson exact interval)", p, *st.clopper_pearson(x, n, conf),
                    "Clopper-Pearson", percent=True),
           Estimate("wald", "Proportion (Wald interval)", p, max(0.0, p - z * se), min(1.0, p + z * se), "Wald",
                    percent=True)]
    warnings = []
    if min(x, n - x) < 5:
        warnings.append("Fewer than 5 events or non-events: the Wald interval is unreliable; use the Wilson or "
                        "exact interval.")
    slots = dict(x=str(x), n=str(n))
    return Calculation(
        calculator="proportion", title="Proportion with confidence intervals", inputs={}, confidence=conf,
        estimates=est,
        formulas=[r"\hat p = \frac{x}{n}", WILSON_FORMULA,
                  r"\text{Clopper-Pearson: } \left[B_{\alpha/2}(x,\ n-x+1),\ B_{1-\alpha/2}(x+1,\ n-x)\right]",
                  r"\text{Wald: } \hat p \pm z\sqrt{\hat p(1-\hat p)/n}"],
        method="The Wilson score interval inverts the score test and behaves well for small samples and proportions "
               "near 0 or 1. The Clopper-Pearson interval inverts the exact binomial test (conservative: coverage of "
               "at least the nominal level). The Wald interval is shown for comparison only.",
        assumptions=["Events are independent with a common probability (binomial sampling).",
                     "For a prevalence, the sample is representative of the target population (no design effect)."],
        warnings=warnings, references=[WILSON, CLOPPER_PEARSON, AGRESTI],
        python=header("python", "Proportion with confidence intervals", conf, scipy=True) + fill(PY_PROPORTION, **slots),
        r=header("r", "Proportion with confidence intervals", conf) + fill(R_PROPORTION, **slots))


# ============================================================================ diagnostic accuracy
PY_DIAGNOSTIC = '''\
tp, fp, fn, tn = <<tp>>, <<fp>>, <<fn>>, <<tn>>  # true/false positives, false/true negatives


def wilson(x, n):
    p = x / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


sens, spec = tp / (tp + fn), tn / (tn + fp)
show("Sensitivity", sens, *wilson(tp, tp + fn), percent=True)
show("Specificity", spec, *wilson(tn, tn + fp), percent=True)
if tp + fp > 0:
    show("Positive predictive value (sample prevalence)", tp / (tp + fp), *wilson(tp, tp + fp), percent=True)
if tn + fn > 0:
    show("Negative predictive value (sample prevalence)", tn / (tn + fn), *wilson(tn, tn + fn), percent=True)
n = tp + fp + fn + tn
show("Prevalence in the sample", (tp + fn) / n, *wilson(tp + fn, n), percent=True)
show("Accuracy", (tp + tn) / n, *wilson(tp + tn, n), percent=True)
show("Youden's index", sens + spec - 1)
if tp > 0 and fp > 0:
    lr = sens / (1 - spec)
    se = math.sqrt(1 / tp - 1 / (tp + fn) + 1 / fp - 1 / (fp + tn))
    show("Positive likelihood ratio (LR+)", lr, *[math.exp(math.log(lr) + s * z * se) for s in (-1, 1)])
if fn > 0 and tn > 0:
    lr = (1 - sens) / spec
    se = math.sqrt(1 / fn - 1 / (tp + fn) + 1 / tn - 1 / (fp + tn))
    show("Negative likelihood ratio (LR-)", lr, *[math.exp(math.log(lr) + s * z * se) for s in (-1, 1)])
if min(tp, fp, fn, tn) > 0:
    dor = (tp * tn) / (fp * fn)
    se = math.sqrt(1 / tp + 1 / fp + 1 / fn + 1 / tn)
    show("Diagnostic odds ratio", dor, *[math.exp(math.log(dor) + s * z * se) for s in (-1, 1)])
'''
PY_DIAGNOSTIC_PREV = '''\
prevalence = <<prevalence>>  # predictive values in a population with this prevalence
show("Positive predictive value at the given prevalence",
     sens * prevalence / (sens * prevalence + (1 - spec) * (1 - prevalence)), percent=True)
show("Negative predictive value at the given prevalence",
     spec * (1 - prevalence) / (spec * (1 - prevalence) + (1 - sens) * prevalence), percent=True)
'''
R_DIAGNOSTIC = '''\
tp <- <<tp>>; fp <- <<fp>>; fn <- <<fn>>; tn <- <<tn>>  # true/false positives, false/true negatives
wilson <- function(x, n) {
  p <- x / n
  centre <- (p + z^2 / (2 * n)) / (1 + z^2 / n)
  half <- z * sqrt(p * (1 - p) / n + z^2 / (4 * n^2)) / (1 + z^2 / n)
  c(max(0, centre - half), min(1, centre + half))
}
proportion <- function(label, x, n) { ci <- wilson(x, n); show(label, x / n, ci[1], ci[2], percent = TRUE) }
ratio <- function(label, value, se) { ci <- exp(log(value) + c(-1, 1) * z * se); show(label, value, ci[1], ci[2]) }
sens <- tp / (tp + fn); spec <- tn / (tn + fp); n <- tp + fp + fn + tn
proportion("Sensitivity", tp, tp + fn)
proportion("Specificity", tn, tn + fp)
if (tp + fp > 0) proportion("Positive predictive value (sample prevalence)", tp, tp + fp)
if (tn + fn > 0) proportion("Negative predictive value (sample prevalence)", tn, tn + fn)
proportion("Prevalence in the sample", tp + fn, n)
proportion("Accuracy", tp + tn, n)
show("Youden's index", sens + spec - 1)
if (tp > 0 && fp > 0) ratio("Positive likelihood ratio (LR+)", sens / (1 - spec),
                            sqrt(1 / tp - 1 / (tp + fn) + 1 / fp - 1 / (fp + tn)))
if (fn > 0 && tn > 0) ratio("Negative likelihood ratio (LR-)", (1 - sens) / spec,
                            sqrt(1 / fn - 1 / (tp + fn) + 1 / tn - 1 / (fp + tn)))
if (min(tp, fp, fn, tn) > 0) ratio("Diagnostic odds ratio", (tp * tn) / (fp * fn), sqrt(1 / tp + 1 / fp + 1 / fn + 1 / tn))
'''
R_DIAGNOSTIC_PREV = '''\
prevalence <- <<prevalence>>  # predictive values in a population with this prevalence
show("Positive predictive value at the given prevalence",
     sens * prevalence / (sens * prevalence + (1 - spec) * (1 - prevalence)), percent = TRUE)
show("Negative predictive value at the given prevalence",
     spec * (1 - prevalence) / (spec * (1 - prevalence) + (1 - sens) * prevalence), percent = TRUE)
'''


def diagnostic(v: dict) -> Calculation:
    tp, fp, fn, tn, conf = v["tp"], v["fp"], v["fn"], v["tn"], v["confidence"]
    prevalence = v.get("prevalence")
    if tp + fn == 0 or tn + fp == 0:
        raise AnalysisError("Accuracy needs at least one person with the condition (tp + fn) and one without (tn + fp).")
    z = st.z_value(conf)
    n = tp + fp + fn + tn
    sens, spec = tp / (tp + fn), tn / (tn + fp)

    def prop(key, label, x, total):
        return Estimate(key, label, x / total, *st.wilson_interval(x, total, conf), "Wilson score", percent=True)

    def ratio(key, label, value, se, method):
        return Estimate(key, label, value, *(math.exp(math.log(value) + s * z * se) for s in (-1, 1)), method)

    est = [prop("sensitivity", "Sensitivity", tp, tp + fn), prop("specificity", "Specificity", tn, tn + fp)]
    notes = []
    if tp + fp > 0:
        est.append(prop("ppv", "Positive predictive value (sample prevalence)", tp, tp + fp))
    if tn + fn > 0:
        est.append(prop("npv", "Negative predictive value (sample prevalence)", tn, tn + fn))
    est += [prop("prevalence", "Prevalence in the sample", tp + fn, n), prop("accuracy", "Accuracy", tp + tn, n),
            Estimate("youden", "Youden's index", sens + spec - 1, method="Sensitivity + specificity − 1")]
    if tp > 0 and fp > 0:
        est.append(ratio("lr_positive", "Positive likelihood ratio (LR+)", sens / (1 - spec),
                         math.sqrt(1 / tp - 1 / (tp + fn) + 1 / fp - 1 / (fp + tn)), "Log method (Simel et al.)"))
    else:
        notes.append("The positive likelihood ratio is not estimable (no true or no false positives).")
    if fn > 0 and tn > 0:
        est.append(ratio("lr_negative", "Negative likelihood ratio (LR-)", (1 - sens) / spec,
                         math.sqrt(1 / fn - 1 / (tp + fn) + 1 / tn - 1 / (fp + tn)), "Log method (Simel et al.)"))
    else:
        notes.append("The negative likelihood ratio is not estimable (no false or no true negatives).")
    if min(tp, fp, fn, tn) > 0:
        est.append(ratio("dor", "Diagnostic odds ratio", (tp * tn) / (fp * fn),
                         math.sqrt(1 / tp + 1 / fp + 1 / fn + 1 / tn), "Woolf (log scale)"))
    else:
        notes.append("The diagnostic odds ratio is not estimable because a cell is zero (no continuity correction "
                     "is applied).")
    slots = dict(tp=str(tp), fp=str(fp), fn=str(fn), tn=str(tn))
    py = header("python", "Diagnostic test accuracy", conf) + fill(PY_DIAGNOSTIC, **slots)
    rc = header("r", "Diagnostic test accuracy", conf) + fill(R_DIAGNOSTIC, **slots)
    if prevalence is not None:
        if not 0 < prevalence < 1:
            raise AnalysisError("The prevalence for predictive values must be between 0 and 1 (exclusive).")
        est.append(Estimate("ppv_at", "Positive predictive value at the given prevalence",
                            sens * prevalence / (sens * prevalence + (1 - spec) * (1 - prevalence)),
                            method="Bayes' theorem", percent=True))
        est.append(Estimate("npv_at", "Negative predictive value at the given prevalence",
                            spec * (1 - prevalence) / (spec * (1 - prevalence) + (1 - sens) * prevalence),
                            method="Bayes' theorem", percent=True))
        py += fill(PY_DIAGNOSTIC_PREV, prevalence=P(prevalence))
        rc += fill(R_DIAGNOSTIC_PREV, prevalence=R(prevalence))
    return Calculation(
        calculator="diagnostic", title="Diagnostic test accuracy", inputs={}, confidence=conf, estimates=est,
        formulas=[r"Se = \frac{TP}{TP + FN}, \quad Sp = \frac{TN}{TN + FP}, \quad PPV = \frac{TP}{TP + FP}, \quad"
                  r" NPV = \frac{TN}{TN + FN}",
                  r"LR^+ = \frac{Se}{1 - Sp}, \quad \mathrm{SE}(\ln LR^+) = \sqrt{\tfrac{1}{TP} - \tfrac{1}{TP+FN}"
                  r" + \tfrac{1}{FP} - \tfrac{1}{FP+TN}}",
                  r"PPV(\pi) = \frac{Se\,\pi}{Se\,\pi + (1 - Sp)(1 - \pi)}, \quad NPV(\pi) = \frac{Sp(1-\pi)}"
                  r"{Sp(1-\pi) + (1-Se)\pi}", WILSON_FORMULA],
        method="Accuracy measures come from the cross-classification of test result against the reference "
               "standard, with Wilson score intervals for proportions and log-scale intervals for likelihood "
               "ratios (Simel et al.). Predictive values from the sample reflect the sample's prevalence; use the "
               "prevalence input to see them in another population.",
        assumptions=["The reference standard classifies the condition correctly.",
                     "Sensitivity and specificity are assumed transportable between populations; spectrum effects "
                     "can make them differ.",
                     "Predictive values from the sample are valid only if the sample prevalence matches the "
                     "population of interest (not in case-control sampling)."],
        notes=notes, references=[SIMEL, WILSON, AGRESTI], python=py, r=rc,
        table={"columns": ["", "Condition present", "Condition absent", "Total"],
               "rows": [["Test positive", tp, fp, tp + fp], ["Test negative", fn, tn, fn + tn],
                        ["Total", tp + fn, fp + tn, n]]})


# ============================================================================ indirect standardization
PY_SMR = '''\
observed = <<observed>>
<<expected_block>>
alpha = 1 - confidence
if stats:
    low = stats.gamma.ppf(alpha / 2, observed) if observed > 0 else 0.0
    high = stats.gamma.ppf(1 - alpha / 2, observed + 1)
    show("Standardized ratio (O/E)", observed / expected, low / expected, high / expected)

    def poisson_test(x, mu):  # two-sided exact test, as R's poisson.test
        relerr = 1 + 1e-7
        d = stats.poisson.pmf(x, mu)
        if x == mu:
            return 1.0
        if x < mu:
            top = math.ceil(2 * mu - x)
            while stats.poisson.pmf(top, mu) > d:
                top *= 2
            y = sum(stats.poisson.pmf(range(math.ceil(mu), top + 1), mu) <= d * relerr)
            return min(1.0, stats.poisson.cdf(x, mu) + stats.poisson.sf(top - y, mu))
        y = sum(stats.poisson.pmf(range(0, math.floor(mu) + 1), mu) <= d * relerr)
        return min(1.0, stats.poisson.cdf(y - 1, mu) + stats.poisson.sf(x - 1, mu))

    show_test("Exact Poisson test (O = E)", poisson_test(observed, expected))
show("Excess cases (O - E)", observed - expected)
'''
R_SMR = '''\
observed <- <<observed>>
<<expected_block>>
test <- poisson.test(observed, expected, conf.level = confidence)
show("Standardized ratio (O/E)", observed / expected, test$conf.int[1], test$conf.int[2])
show_test("Exact Poisson test (O = E)", test$p.value)
show("Excess cases (O - E)", observed - expected)
'''


def smr(v: dict) -> Calculation:
    observed, conf, per = v["observed"], v["confidence"], v["per"]
    pts, ref = v.get("person_time"), v.get("reference_rates")
    expected = v.get("expected")
    table = None
    if expected is None:
        if not pts or not ref:
            raise AnalysisError("Give either the expected count or, per stratum, the study person-time and the "
                                "reference rates.")
        if len(pts) != len(ref):
            raise AnalysisError(f"There are {len(pts)} person-time values but {len(ref)} reference rates.")
        if any(x < 0 for x in pts + ref):
            raise AnalysisError("Person-time and reference rates cannot be negative.")
        expected = sum(p * r / per for p, r in zip(pts, ref))
        labels = list(v.get("labels") or []) or [f"Stratum {i + 1}" for i in range(len(pts))]
        if len(labels) != len(pts):
            raise AnalysisError(f"There are {len(pts)} strata but {len(labels)} labels.")
        table = {"columns": ["Stratum", "Person-time", f"Reference rate (per {_per_text(per)})", "Expected"],
                 "rows": [[lab, fmt(p), fmt(r), fmt(p * r / per)] for lab, p, r in zip(labels, pts, ref)]}
        py_block = (f"person_time = {P(pts)}\nreference_rates = {P(ref)}  # per {_per_text(per)}\n"
                    f"expected = sum(p * r / {P(per)} for p, r in zip(person_time, reference_rates))")
        r_block = (f"person_time <- {R(pts)}\nreference_rates <- {R(ref)}  # per {_per_text(per)}\n"
                   f"expected <- sum(person_time * reference_rates / {R(per)})")
    else:
        py_block = f"expected = {P(expected)}"
        r_block = f"expected <- {R(expected)}"
    if expected <= 0:
        raise AnalysisError("The expected count must be greater than zero.")
    low, high = st.poisson_exact_interval(observed, conf)
    est = [Estimate("smr", "Standardized ratio (O/E)", observed / expected, low / expected, high / expected,
                    "Exact Poisson interval for O, divided by E"),
           Estimate("excess", "Excess cases (O - E)", observed - expected)]
    if table:
        est.insert(0, Estimate("expected", "Expected cases (E)", expected, method="Σ person-time × reference rate",
                               code=False))
    tests = [TestResult("poisson", "Exact Poisson test (O = E)", st.poisson_test_two_sided(observed, expected),
                        method="Two-sided exact test, as R's poisson.test")]
    notes = [n for n in [null_note("standardized ratio", est[-2], 1, conf)] if n]
    slots = dict(observed=str(observed), expected_block=py_block)
    return Calculation(
        calculator="smr", title="Standardized mortality/incidence ratio (indirect standardization)", inputs={},
        confidence=conf, estimates=est, tests=tests,
        formulas=[r"E = \sum_i PT_i \cdot \lambda_i^{\text{ref}}, \qquad SMR = \frac{O}{E}",
                  r"\text{CI} = \frac{1}{E}\left[\tfrac{1}{2}\chi^2_{\alpha/2}(2O),\ \tfrac{1}{2}\chi^2_{1-\alpha/2}(2O+2)\right]"],
        method="Expected cases apply the reference population's stratum-specific rates to the study population's "
               "person-time. The observed count is treated as Poisson, giving an exact interval for O/E and an "
               "exact two-sided test (as R's poisson.test).",
        assumptions=["The reference rates are known without error (true when the reference population is large).",
                     "The observed count is Poisson; strata-specific ratios are assumed similar.",
                     "SMRs from different study populations are not directly comparable with each other, because "
                     "each uses its own population's structure."],
        notes=notes, references=[BRESLOW_DAY_2, ULM, ROTHMAN],
        python=header("python", "Standardized ratio (O/E)", conf, scipy=True) + fill(PY_SMR, **slots),
        r=header("r", "Standardized ratio (O/E)", conf) + fill(R_SMR, observed=str(observed), expected_block=r_block),
        table=table)


# ============================================================================ direct standardization
PY_DSR = '''\
cases = <<cases>>
person_time = <<person_time>>
standard = <<standard>>  # standard population
per = <<per>>

weights = [s / sum(standard) for s in standard]
crude = sum(cases) / sum(person_time)
adjusted = sum(w * d / n for w, d, n in zip(weights, cases, person_time))
variance = sum((w / n) ** 2 * d for w, d, n in zip(weights, cases, person_time))
show("Directly standardized rate (normal approximation, per <<per_text>>)", adjusted * per,
     (adjusted - z * math.sqrt(variance)) * per, (adjusted + z * math.sqrt(variance)) * per)
if stats:
    alpha = 1 - confidence
    total = sum(cases)
    low = stats.gamma.ppf(alpha / 2, total) if total > 0 else 0.0
    high = stats.gamma.ppf(1 - alpha / 2, total + 1)
    show("Crude rate (per <<per_text>>)", crude * per, low / sum(person_time) * per, high / sum(person_time) * per)
    wm = max(w / n for w, n in zip(weights, person_time))
    low = variance / adjusted * stats.gamma.ppf(alpha / 2, adjusted ** 2 / variance) if adjusted > 0 else 0.0
    high = (variance + wm ** 2) / (adjusted + wm) * stats.gamma.ppf(
        1 - alpha / 2, (adjusted + wm) ** 2 / (variance + wm ** 2))
    show("Directly standardized rate (Fay-Feuer gamma, per <<per_text>>)", adjusted * per, low * per, high * per)
'''
R_DSR = '''\
cases <- <<cases>>
person_time <- <<person_time>>
standard <- <<standard>>  # standard population
per <- <<per>>

weights <- standard / sum(standard)
crude <- sum(cases) / sum(person_time)
adjusted <- sum(weights * cases / person_time)
variance <- sum((weights / person_time)^2 * cases)
show("Directly standardized rate (normal approximation, per <<per_text>>)", adjusted * per,
     (adjusted - z * sqrt(variance)) * per, (adjusted + z * sqrt(variance)) * per)
ci <- poisson.test(sum(cases), sum(person_time), conf.level = confidence)$conf.int
show("Crude rate (per <<per_text>>)", crude * per, ci[1] * per, ci[2] * per)
alpha <- 1 - confidence
wm <- max(weights / person_time)
low <- if (adjusted > 0) qgamma(alpha / 2, shape = adjusted^2 / variance, scale = variance / adjusted) else 0
high <- qgamma(1 - alpha / 2, shape = (adjusted + wm)^2 / (variance + wm^2), scale = (variance + wm^2) / (adjusted + wm))
show("Directly standardized rate (Fay-Feuer gamma, per <<per_text>>)", adjusted * per, low * per, high * per)
'''


def direct_standardization(v: dict) -> Calculation:
    cases, pts, std, per, conf = v["cases"], v["person_time"], v["standard_population"], v["per"], v["confidence"]
    k = len(cases)
    if k == 0 or len(pts) != k or len(std) != k:
        raise AnalysisError(f"Cases ({len(cases)}), person-time ({len(pts)}) and standard population ({len(std)}) "
                            "need one value per stratum each.")
    if any(p <= 0 for p in pts):
        raise AnalysisError("Every stratum needs person-time (or population) above zero.")
    if any(s < 0 for s in std) or sum(std) <= 0:
        raise AnalysisError("The standard population must be non-negative with a positive total.")
    labels = list(v.get("labels") or []) or [f"Stratum {i + 1}" for i in range(k)]
    if len(labels) != k:
        raise AnalysisError(f"There are {k} strata but {len(labels)} labels.")
    z = st.z_value(conf)
    alpha = 1 - conf
    per_text = _per_text(per)
    weights = [s / sum(std) for s in std]
    crude = sum(cases) / sum(pts)
    adjusted = sum(w * d / n for w, d, n in zip(weights, cases, pts))
    variance = sum((w / n) ** 2 * d for w, d, n in zip(weights, cases, pts))
    total = sum(cases)
    low, high = st.poisson_exact_interval(total, conf)
    wm = max(w / n for w, n in zip(weights, pts))
    ff_low = variance / adjusted * st.gamma_quantile(alpha / 2, adjusted ** 2 / variance) if adjusted > 0 else 0.0
    ff_high = (variance + wm ** 2) / (adjusted + wm) * st.gamma_quantile(
        1 - alpha / 2, (adjusted + wm) ** 2 / (variance + wm ** 2))
    est = [Estimate("crude_rate", f"Crude rate (per {per_text})", crude * per, low / sum(pts) * per,
                    high / sum(pts) * per, "Exact Poisson"),
           Estimate("adjusted_rate", f"Directly standardized rate (Fay-Feuer gamma, per {per_text})", adjusted * per,
                    ff_low * per, ff_high * per, "Fay-Feuer gamma"),
           Estimate("adjusted_rate_normal", f"Directly standardized rate (normal approximation, per {per_text})",
                    adjusted * per, (adjusted - z * math.sqrt(variance)) * per,
                    (adjusted + z * math.sqrt(variance)) * per, "Normal approximation")]
    warnings = []
    if total < 100:
        warnings.append("With fewer than 100 cases the normal-approximation interval can be poor (even negative); "
                        "use the Fay-Feuer gamma interval.")
    slots = dict(cases=P(cases), person_time=P(pts), standard=P(std), per=P(per), per_text=per_text)
    rslots = dict(cases=R(cases), person_time=R(pts), standard=R(std), per=R(per), per_text=per_text)
    return Calculation(
        calculator="direct_standardization", title="Directly standardized rate", inputs={}, confidence=conf,
        estimates=est,
        formulas=[r"w_i = \frac{N_i^{\text{std}}}{\sum_j N_j^{\text{std}}}, \qquad DSR = \sum_i w_i \frac{d_i}{n_i}",
                  r"\widehat{\mathrm{Var}}(DSR) = \sum_i \left(\frac{w_i}{n_i}\right)^2 d_i",
                  r"\text{Fay-Feuer: } \left[\frac{v}{y}\,G^{-1}_{\alpha/2}\!\left(\frac{y^2}{v}\right),\ "
                  r"\frac{v + w_M^2}{y + w_M}\,G^{-1}_{1-\alpha/2}\!\left(\frac{(y + w_M)^2}{v + w_M^2}\right)\right],"
                  r"\quad w_M = \max_i \frac{w_i}{n_i}"],
        method="The directly standardized rate is the weighted average of stratum-specific rates, with weights from "
               "a standard population, so populations with different age (or other) structures can be compared. "
               "The Fay-Feuer interval treats the rate as a weighted sum of Poisson counts and approximates it with "
               "a gamma distribution; it is conservative and is what national cancer statistics use.",
        assumptions=["Stratum counts are Poisson; rates within a stratum are constant.",
                     "Compare standardized rates only when they use the same standard population.",
                     "Standardization removes confounding only by the standardizing variable."],
        warnings=warnings, references=[FAY_FEUER, BRESLOW_DAY_2, ROTHMAN],
        python=header("python", "Directly standardized rate", conf, scipy=True) + fill(PY_DSR, **slots),
        r=header("r", "Directly standardized rate", conf) + fill(R_DSR, **rslots),
        table={"columns": ["Stratum", "Cases", "Person-time", f"Rate (per {per_text})", "Standard weight"],
               "rows": [[lab, d, fmt(n), fmt(d / n * per), fmt(w)] for lab, d, n, w in zip(labels, cases, pts, weights)]})


# ============================================================================ sample size
SAMPLE_DESIGNS = ("proportion", "two-proportions", "two-means")
PY_SS_HEAD = '''\
def show_n(label, value):
    print(f"{label} = {value}")


'''
R_SS_HEAD = '''\
show_n <- function(label, value) cat(sprintf("%s = %.0f\\n", label, value))

'''
PY_SS_PROPORTION = '''\
p, margin, deff = <<p>>, <<margin>>, <<deff>>  # expected proportion, half-width of the interval, design effect
population = <<population>>  # None = large population
n0 = z ** 2 * p * (1 - p) / margin ** 2
n = n0 if population is None else n0 / (1 + (n0 - 1) / population)
show_n("Required sample size", math.ceil(n * deff - 1e-9))
'''
R_SS_PROPORTION = '''\
p <- <<p>>; margin <- <<margin>>; deff <- <<deff>>  # expected proportion, half-width of the interval, design effect
population <- <<population>>  # NA = large population
n0 <- z^2 * p * (1 - p) / margin^2
n <- if (is.na(population)) n0 else n0 / (1 + (n0 - 1) / population)
show_n("Required sample size", ceiling(n * deff - 1e-9))
'''
PY_SS_TWO_PROPORTIONS = '''\
p1, p2, ratio = <<p1>>, <<p2>>, <<ratio>>  # proportions in groups 1 and 2; group 2 size = ratio x group 1
alpha, power = <<alpha>>, <<power>>
z_alpha, z_beta = NormalDist().inv_cdf(1 - alpha / 2), NormalDist().inv_cdf(power)
p_bar = (p1 + ratio * p2) / (1 + ratio)
delta = abs(p1 - p2)
n1 = (z_alpha * math.sqrt((1 + 1 / ratio) * p_bar * (1 - p_bar))
      + z_beta * math.sqrt(p1 * (1 - p1) + p2 * (1 - p2) / ratio)) ** 2 / delta ** 2
show_n("Group 1 size", math.ceil(n1 - 1e-9))
show_n("Group 2 size", math.ceil(ratio * n1 - 1e-9))
n1_cc = n1 / 4 * (1 + math.sqrt(1 + 2 * (ratio + 1) / (ratio * n1 * delta))) ** 2
show_n("Group 1 size (Fleiss continuity correction)", math.ceil(n1_cc - 1e-9))
show_n("Group 2 size (Fleiss continuity correction)", math.ceil(ratio * n1_cc - 1e-9))
'''
R_SS_TWO_PROPORTIONS = '''\
p1 <- <<p1>>; p2 <- <<p2>>; ratio <- <<ratio>>  # proportions in groups 1 and 2; group 2 size = ratio x group 1
alpha <- <<alpha>>; power <- <<power>>
z_alpha <- qnorm(1 - alpha / 2); z_beta <- qnorm(power)
p_bar <- (p1 + ratio * p2) / (1 + ratio)
delta <- abs(p1 - p2)
n1 <- (z_alpha * sqrt((1 + 1 / ratio) * p_bar * (1 - p_bar)) +
       z_beta * sqrt(p1 * (1 - p1) + p2 * (1 - p2) / ratio))^2 / delta^2
show_n("Group 1 size", ceiling(n1 - 1e-9))
show_n("Group 2 size", ceiling(ratio * n1 - 1e-9))
n1_cc <- n1 / 4 * (1 + sqrt(1 + 2 * (ratio + 1) / (ratio * n1 * delta)))^2
show_n("Group 1 size (Fleiss continuity correction)", ceiling(n1_cc - 1e-9))
show_n("Group 2 size (Fleiss continuity correction)", ceiling(ratio * n1_cc - 1e-9))
'''
PY_SS_TWO_MEANS = '''\
sd, difference, ratio = <<sd>>, <<difference>>, <<ratio>>  # common SD, difference to detect, group 2 / group 1
alpha, power = <<alpha>>, <<power>>
z_alpha, z_beta = NormalDist().inv_cdf(1 - alpha / 2), NormalDist().inv_cdf(power)
n1 = (z_alpha + z_beta) ** 2 * sd ** 2 * (1 + 1 / ratio) / difference ** 2
show_n("Group 1 size", math.ceil(n1 - 1e-9))
show_n("Group 2 size", math.ceil(ratio * n1 - 1e-9))
'''
R_SS_TWO_MEANS = '''\
sd <- <<sd>>; difference <- <<difference>>; ratio <- <<ratio>>  # common SD, difference to detect, group 2 / group 1
alpha <- <<alpha>>; power <- <<power>>
z_alpha <- qnorm(1 - alpha / 2); z_beta <- qnorm(power)
n1 <- (z_alpha + z_beta)^2 * sd^2 * (1 + 1 / ratio) / difference^2
show_n("Group 1 size", ceiling(n1 - 1e-9))
show_n("Group 2 size", ceiling(ratio * n1 - 1e-9))
'''


def _ceil(x: float) -> int:
    # Round up, but not when floating-point noise puts an exact integer a hair above it.
    return math.ceil(x - 1e-9)


def sample_size(v: dict) -> Calculation:
    design = v["design"]
    alpha, power, ratio = v["alpha"], v["power"], v["ratio"]
    if not 0 < alpha < 1 or not 0 < power < 1:
        raise AnalysisError("Alpha and power must be between 0 and 1.")
    est: list[Estimate] = []
    formulas: list[str]
    assumptions: list[str]
    conf = v["confidence"] if design == "proportion" else None
    py = header("python", f"Sample size ({design})", conf) + PY_SS_HEAD
    rc = header("r", f"Sample size ({design})", conf) + R_SS_HEAD
    if design == "proportion":
        p, margin, deff, population = v["p"], v["margin"], v["deff"], v.get("population")
        if not 0 < p < 1 or not 0 < margin < 1:
            raise AnalysisError("The expected proportion and the margin must be between 0 and 1.")
        z = st.z_value(conf)
        n0 = z ** 2 * p * (1 - p) / margin ** 2
        n = n0 if population is None else n0 / (1 + (n0 - 1) / population)
        est.append(Estimate("n", "Required sample size", _ceil(n * deff), method="Normal approximation",
                            integer=True, note=f"Before rounding: {fmt(n * deff)}"))
        formulas = [r"n_0 = \frac{z_{1-\alpha/2}^2\, p(1-p)}{d^2}, \qquad n = \frac{n_0}{1 + (n_0 - 1)/N}"
                    r" \times \text{DEFF}"]
        assumptions = ["Simple random sampling (multiply by the design effect for cluster sampling).",
                       "The expected proportion is a guess; 0.5 gives the largest (safest) sample size.",
                       "Add to the result for expected non-response."]
        py += fill(PY_SS_PROPORTION, p=P(p), margin=P(margin), deff=P(deff),
                   population="None" if population is None else P(population))
        rc += fill(R_SS_PROPORTION, p=R(p), margin=R(margin), deff=R(deff),
                   population="NA" if population is None else R(population))
    elif design == "two-proportions":
        p1, p2 = v.get("p1"), v.get("p2")
        p0, rr, odds_ratio = v.get("p0"), v.get("risk_ratio"), v.get("odds_ratio")
        derived = None
        if p1 is None or p2 is None:
            if p0 is None or (rr is None) == (odds_ratio is None):
                raise AnalysisError("Give p1 and p2, or p0 with either a risk ratio (cohort) or an odds ratio "
                                    "(case-control).")
            p2 = p0
            if rr is not None:
                p1 = rr * p0
                derived = f"p1 = RR × p0 = {fmt(p1)} (cohort: risk among the exposed)"
            else:
                p1 = odds_ratio * p0 / (1 + p0 * (odds_ratio - 1))
                derived = (f"p1 = OR·p0 / (1 + p0(OR − 1)) = {fmt(p1)} (case-control: exposure prevalence among "
                           "cases)")
        if not (0 < p1 < 1 and 0 < p2 < 1) or p1 == p2:
            raise AnalysisError("p1 and p2 must differ and lie strictly between 0 and 1.")
        z_alpha, z_beta = st.normal_quantile(1 - alpha / 2), st.normal_quantile(power)
        p_bar = (p1 + ratio * p2) / (1 + ratio)
        delta = abs(p1 - p2)
        n1 = (z_alpha * math.sqrt((1 + 1 / ratio) * p_bar * (1 - p_bar))
              + z_beta * math.sqrt(p1 * (1 - p1) + p2 * (1 - p2) / ratio)) ** 2 / delta ** 2
        n1_cc = n1 / 4 * (1 + math.sqrt(1 + 2 * (ratio + 1) / (ratio * n1 * delta))) ** 2
        est += [Estimate("n1", "Group 1 size", _ceil(n1), method="Normal approximation", integer=True,
                         note=f"Before rounding: {fmt(n1)}"),
                Estimate("n2", "Group 2 size", _ceil(ratio * n1), integer=True),
                Estimate("n1_cc", "Group 1 size (Fleiss continuity correction)", _ceil(n1_cc), integer=True),
                Estimate("n2_cc", "Group 2 size (Fleiss continuity correction)", _ceil(ratio * n1_cc), integer=True)]
        formulas = [r"n_1 = \frac{\left[z_{1-\alpha/2}\sqrt{(1 + 1/k)\,\bar p(1-\bar p)} + z_{1-\beta}"
                    r"\sqrt{p_1(1-p_1) + p_2(1-p_2)/k}\right]^2}{(p_1 - p_2)^2}, \quad \bar p = \frac{p_1 + k p_2}{1 + k},"
                    r" \quad n_2 = k\,n_1",
                    r"n_1' = \frac{n_1}{4}\left(1 + \sqrt{1 + \frac{2(k + 1)}{k\,n_1 |p_1 - p_2|}}\right)^2"]
        assumptions = ["Two-sided test of two independent proportions at the given alpha and power.",
                       "The continuity-corrected size matches Fisher's exact or the corrected chi-square test; the "
                       "uncorrected size matches the uncorrected chi-square test.",
                       "Add to the result for expected loss to follow-up or non-response."]
        if derived:
            assumptions.insert(0, derived)
        py += fill(PY_SS_TWO_PROPORTIONS, p1=P(p1), p2=P(p2), ratio=P(ratio), alpha=P(alpha), power=P(power))
        rc += fill(R_SS_TWO_PROPORTIONS, p1=R(p1), p2=R(p2), ratio=R(ratio), alpha=R(alpha), power=R(power))
    else:
        sd, difference = v.get("sd"), v.get("difference")
        if sd is None or difference is None or sd <= 0 or difference == 0:
            raise AnalysisError("Give the common standard deviation (sd > 0) and the difference in means to detect.")
        z_alpha, z_beta = st.normal_quantile(1 - alpha / 2), st.normal_quantile(power)
        n1 = (z_alpha + z_beta) ** 2 * sd ** 2 * (1 + 1 / ratio) / difference ** 2
        est += [Estimate("n1", "Group 1 size", _ceil(n1), method="Normal approximation", integer=True,
                         note=f"Before rounding: {fmt(n1)}"),
                Estimate("n2", "Group 2 size", _ceil(ratio * n1), integer=True)]
        formulas = [r"n_1 = \frac{(z_{1-\alpha/2} + z_{1-\beta})^2\,\sigma^2\,(1 + 1/k)}{\Delta^2}, \quad n_2 = k\,n_1"]
        assumptions = ["Two-sided comparison of two means with a common, known standard deviation.",
                       "With small groups a t-test needs slightly more people than this normal approximation."]
        py += fill(PY_SS_TWO_MEANS, sd=P(sd), difference=P(difference), ratio=P(ratio), alpha=P(alpha), power=P(power))
        rc += fill(R_SS_TWO_MEANS, sd=R(sd), difference=R(difference), ratio=R(ratio), alpha=R(alpha), power=R(power))
    return Calculation(
        calculator="sample_size", title=f"Sample size ({design})", inputs={}, confidence=conf, estimates=est,
        formulas=formulas,
        method="Closed-form normal-approximation sample size formulas (Fleiss, Levin & Paik), rounded up to whole "
               "people.",
        assumptions=assumptions, references=[FLEISS, ROTHMAN], python=py, r=rc)


# ============================================================================ registry
DESIGN_2X2 = Param("design", "Study design", "choice", "cohort", choices=DESIGNS_2X2,
                   help="Determines which measures are valid: risks need cohort data, case-control allows odds ratios only")

CALCULATORS = [
    Calculator(
        "two_by_two", "2×2 table: risk ratio, odds ratio, risk difference", "Measures of association",
        "Risks or exposure prevalences, risk/prevalence ratio, risk difference, odds ratio (Woolf and exact), "
        "attributable fractions, NNT, chi-square and Fisher's exact tests.",
        (Param("a", "Exposed cases (a)", "count", required=True),
         Param("b", "Exposed non-cases or controls (b)", "count", required=True),
         Param("c", "Unexposed cases (c)", "count", required=True),
         Param("d", "Unexposed non-cases or controls (d)", "count", required=True),
         DESIGN_2X2, CONFIDENCE),
        two_by_two, DESIGNS_2X2),
    Calculator(
        "stratified", "Stratified analysis (Mantel-Haenszel)", "Measures of association",
        "Adjust a 2×2 association for a confounder: Mantel-Haenszel odds and risk ratios, CMH test and the "
        "Breslow-Day test of homogeneity.",
        (Param("strata", "Strata (a b c d per stratum)", "tables", required=True,
               help="One 2×2 table per stratum, e.g. [[10, 20, 30, 40], [5, 15, 10, 30]] or “10 20 30 40; 5 15 10 30”"),
         Param("labels", "Stratum labels", "labels", help="Optional names such as age groups"),
         DESIGN_2X2, CONFIDENCE),
        stratified, DESIGNS_2X2),
    Calculator(
        "rates", "Incidence rates (person-time)", "Measures of association",
        "Rates with exact intervals, rate ratio (Wald and exact conditional), rate difference and tests.",
        (Param("cases_exposed", "Cases among the exposed", "count", required=True),
         Param("person_time_exposed", "Person-time among the exposed", "positive", required=True),
         Param("cases_unexposed", "Cases among the unexposed", "count", required=True),
         Param("person_time_unexposed", "Person-time among the unexposed", "positive", required=True),
         Param("per", "Express rates per", "positive", 1000.0, help="e.g. 1000 or 100000"),
         Param("time_unit", "Person-time unit", "choice", "person-years",
               choices=("person-years", "person-months", "person-weeks", "person-days")),
         CONFIDENCE),
        rates),
    Calculator(
        "proportion", "Proportion (prevalence, attack rate)", "Frequency",
        "A proportion with Wilson, Clopper-Pearson exact and Wald intervals.",
        (Param("events", "Events (numerator)", "count", required=True),
         Param("total", "Total (denominator)", "count", required=True), CONFIDENCE),
        proportion),
    Calculator(
        "diagnostic", "Diagnostic test accuracy", "Screening and diagnosis",
        "Sensitivity, specificity, predictive values (also at another prevalence), likelihood ratios, Youden's "
        "index and the diagnostic odds ratio.",
        (Param("tp", "True positives", "count", required=True), Param("fp", "False positives", "count", required=True),
         Param("fn", "False negatives", "count", required=True), Param("tn", "True negatives", "count", required=True),
         Param("prevalence", "Prevalence for predictive values", "fraction",
               help="Optional: predictive values in a population with this prevalence"),
         CONFIDENCE),
        diagnostic),
    Calculator(
        "smr", "Standardized mortality/incidence ratio", "Standardization",
        "Indirect standardization: observed vs expected cases with an exact Poisson interval and test.",
        (Param("observed", "Observed cases (O)", "count", required=True),
         Param("expected", "Expected cases (E)", "positive", help="Give E directly, or the strata below"),
         Param("person_time", "Study person-time per stratum", "numbers"),
         Param("reference_rates", "Reference rates per stratum", "numbers"),
         Param("per", "Reference rates are per", "positive", 100000.0),
         Param("labels", "Stratum labels", "labels"), CONFIDENCE),
        smr),
    Calculator(
        "direct_standardization", "Directly standardized rate", "Standardization",
        "Age- (or otherwise) standardized rate with Fay-Feuer gamma and normal intervals, and the crude rate.",
        (Param("cases", "Cases per stratum", "counts", required=True),
         Param("person_time", "Person-time (or population) per stratum", "numbers", required=True),
         Param("standard_population", "Standard population per stratum", "numbers", required=True),
         Param("per", "Express rates per", "positive", 100000.0), Param("labels", "Stratum labels", "labels"),
         CONFIDENCE),
        direct_standardization),
    Calculator(
        "sample_size", "Sample size", "Study design",
        "Sample size to estimate a proportion, or to compare two proportions (cohort, case-control) or two means.",
        (Param("design", "Purpose", "choice", "two-proportions", choices=SAMPLE_DESIGNS),
         Param("p", "Expected proportion", "fraction", 0.5, designs=("proportion",)),
         Param("margin", "Margin of error (half-width)", "fraction", 0.05, designs=("proportion",)),
         Param("population", "Population size (finite population correction)", "positive", designs=("proportion",)),
         Param("deff", "Design effect", "positive", 1.0, designs=("proportion",)),
         Param("p1", "Proportion in group 1", "fraction", designs=("two-proportions",)),
         Param("p2", "Proportion in group 2", "fraction", designs=("two-proportions",)),
         Param("p0", "Baseline proportion (unexposed risk or control exposure)", "fraction",
               designs=("two-proportions",)),
         Param("risk_ratio", "Risk ratio to detect", "positive", designs=("two-proportions",)),
         Param("odds_ratio", "Odds ratio to detect", "positive", designs=("two-proportions",)),
         Param("sd", "Standard deviation", "positive", designs=("two-means",)),
         Param("difference", "Difference in means to detect", "number", designs=("two-means",)),
         Param("alpha", "Significance level (two-sided)", "fraction", 0.05,
               designs=("two-proportions", "two-means")),
         Param("power", "Power", "fraction", 0.8, designs=("two-proportions", "two-means")),
         Param("ratio", "Group 2 size / group 1 size", "positive", 1.0, designs=("two-proportions", "two-means")),
         CONFIDENCE),
        sample_size, SAMPLE_DESIGNS),
]
