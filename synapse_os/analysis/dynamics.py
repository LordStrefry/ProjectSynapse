"""Infectious disease dynamics and vaccine evaluation: vaccine effectiveness, herd immunity,
epidemic growth and compartmental (SIR/SEIR) models."""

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
    fill,
    fmt,
    header,
    null_note,
)
from .core import py_literal as P
from .core import r_literal as R

ORENSTEIN = ("Orenstein WA, Bernier RH, Dondero TJ, Hinman AR, Marks JS, Bart KJ, Sirotkin B. Field evaluation of "
             "vaccine efficacy. Bull World Health Organ. 1985;63(6):1055-1068.")
FARRINGTON = ("Farrington CP. Estimation of vaccine effectiveness using the screening method. Int J Epidemiol. "
              "1993;22(4):742-746.")
JACKSON_NELSON = ("Jackson ML, Nelson JC. The test-negative design for estimating influenza vaccine effectiveness. "
                  "Vaccine. 2013;31(17):2165-2168.")
HALLORAN = ("Halloran ME, Longini IM Jr, Struchiner CJ. Design and Analysis of Vaccine Studies. New York: Springer; "
            "2010.")
ANDERSON_MAY = ("Anderson RM, May RM. Infectious Diseases of Humans: Dynamics and Control. Oxford: Oxford "
                "University Press; 1991.")
FINE = 'Fine P, Eames K, Heymann DL. "Herd immunity": a rough guide. Clin Infect Dis. 2011;52(7):911-916.'
WALLINGA_LIPSITCH = ("Wallinga J, Lipsitch M. How generation intervals shape the relationship between growth rates "
                     "and reproductive numbers. Proc Biol Sci. 2007;274(1609):599-604.")
KERMACK = ("Kermack WO, McKendrick AG. A contribution to the mathematical theory of epidemics. Proc R Soc Lond A. "
           "1927;115(772):700-721.")
KEELING_ROHANI = ("Keeling MJ, Rohani P. Modeling Infectious Diseases in Humans and Animals. Princeton: Princeton "
                  "University Press; 2008.")
MA_EARN = ("Ma J, Earn DJD. Generality of the final size formula for an epidemic of a newly invading infectious "
           "disease. Bull Math Biol. 2006;68(3):679-702.")
WILSON = ("Wilson EB. Probable inference, the law of succession, and statistical inference. "
          "J Am Stat Assoc. 1927;22(158):209-212.")
AGRESTI = "Agresti A. Categorical Data Analysis. 3rd ed. Hoboken, NJ: Wiley; 2013."


# ============================================================================ vaccine effectiveness
VE_DESIGNS = ("cohort", "person-time", "case-control", "test-negative", "screening")

PY_WILSON = '''\
def wilson(x, n):
    p = x / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


'''
R_WILSON = '''\
wilson <- function(x, n) {
  p <- x / n
  centre <- (p + z^2 / (2 * n)) / (1 + z^2 / n)
  half <- z * sqrt(p * (1 - p) / n + z^2 / (4 * n^2)) / (1 + z^2 / n)
  c(max(0, centre - half), min(1, centre + half))
}
'''
PY_VE_COHORT = '''\
cv, nv = <<cv>>, <<nv>>  # cases and people among the vaccinated
cu, nu = <<cu>>, <<nu>>  # cases and people among the unvaccinated
show("Attack rate among the vaccinated", cv / nv, *wilson(cv, nv), percent=True)
show("Attack rate among the unvaccinated", cu / nu, *wilson(cu, nu), percent=True)
cells = [cv, nv - cv, cu, nu - cu]
if 0 in cells:  # Haldane-Anscombe correction
    cells = [x + 0.5 for x in cells]
a, b, c, d = cells
rr = (a / (a + b)) / (c / (c + d))
se = math.sqrt(1 / a - 1 / (a + b) + 1 / c - 1 / (c + d))  # Katz
rr_ci = [math.exp(math.log(rr) + s * z * se) for s in (-1, 1)]
show("Risk ratio (vaccinated / unvaccinated)", rr, *rr_ci)
show("Vaccine effectiveness (1 - RR)", 1 - rr, 1 - rr_ci[1], 1 - rr_ci[0], percent=True)
'''
R_VE_COHORT = '''\
cv <- <<cv>>; nv <- <<nv>>  # cases and people among the vaccinated
cu <- <<cu>>; nu <- <<nu>>  # cases and people among the unvaccinated
ci <- wilson(cv, nv); show("Attack rate among the vaccinated", cv / nv, ci[1], ci[2], percent = TRUE)
ci <- wilson(cu, nu); show("Attack rate among the unvaccinated", cu / nu, ci[1], ci[2], percent = TRUE)
h <- c(cv, nv - cv, cu, nu - cu)
if (any(h == 0)) h <- h + 0.5  # Haldane-Anscombe correction
rr <- (h[1] / (h[1] + h[2])) / (h[3] / (h[3] + h[4]))
se <- sqrt(1 / h[1] - 1 / (h[1] + h[2]) + 1 / h[3] - 1 / (h[3] + h[4]))  # Katz
rr_ci <- exp(log(rr) + c(-1, 1) * z * se)
show("Risk ratio (vaccinated / unvaccinated)", rr, rr_ci[1], rr_ci[2])
show("Vaccine effectiveness (1 - RR)", 1 - rr, 1 - rr_ci[2], 1 - rr_ci[1], percent = TRUE)
'''
PY_VE_RATES = '''\
cv, ptv = <<cv>>, <<ptv>>  # cases and person-time among the vaccinated
cu, ptu = <<cu>>, <<ptu>>  # cases and person-time among the unvaccinated
irr = (cv / ptv) / (cu / ptu)
if cv > 0:
    se = math.sqrt(1 / cv + 1 / cu)
    ci = [math.exp(math.log(irr) + s * z * se) for s in (-1, 1)]
    show("Vaccine effectiveness (1 - IRR)", 1 - irr, 1 - ci[1], 1 - ci[0], percent=True)
else:
    show("Vaccine effectiveness (1 - IRR)", 1 - irr, percent=True)
if stats:
    p = stats.binomtest(cv, cv + cu).proportion_ci(confidence_level=confidence, method="exact")
    odds = [math.inf if q == 1 else q / (1 - q) for q in (p.low, p.high)]
    show("Vaccine effectiveness (1 - IRR), exact conditional", 1 - irr,
         1 - odds[1] * ptu / ptv, 1 - odds[0] * ptu / ptv, percent=True)
'''
R_VE_RATES = '''\
cv <- <<cv>>; ptv <- <<ptv>>  # cases and person-time among the vaccinated
cu <- <<cu>>; ptu <- <<ptu>>  # cases and person-time among the unvaccinated
irr <- (cv / ptv) / (cu / ptu)
if (cv > 0) {
  ci <- exp(log(irr) + c(-1, 1) * z * sqrt(1 / cv + 1 / cu))
  show("Vaccine effectiveness (1 - IRR)", 1 - irr, 1 - ci[2], 1 - ci[1], percent = TRUE)
} else show("Vaccine effectiveness (1 - IRR)", 1 - irr, percent = TRUE)
exact <- poisson.test(c(cv, cu), c(ptv, ptu), conf.level = confidence)$conf.int
show("Vaccine effectiveness (1 - IRR), exact conditional", 1 - irr, 1 - exact[2], 1 - exact[1], percent = TRUE)
'''
PY_VE_CC = '''\
a, c = <<a>>, <<c>>  # cases: vaccinated, unvaccinated
b, d = <<b>>, <<d>>  # <<controls>>: vaccinated, unvaccinated
show("Vaccination coverage among cases", a / (a + c), *wilson(a, a + c), percent=True)
show("Vaccination coverage among <<controls>>", b / (b + d), *wilson(b, b + d), percent=True)
cells = [a, b, c, d]
if 0 in cells:  # Haldane-Anscombe correction
    cells = [x + 0.5 for x in cells]
odds_ratio = (cells[0] * cells[3]) / (cells[1] * cells[2])
se = math.sqrt(sum(1 / x for x in cells))  # Woolf
or_ci = [math.exp(math.log(odds_ratio) + s * z * se) for s in (-1, 1)]
show("Odds ratio (vaccinated vs unvaccinated)", odds_ratio, *or_ci)
show("Vaccine effectiveness (1 - OR)", 1 - odds_ratio, 1 - or_ci[1], 1 - or_ci[0], percent=True)
if stats:
    res = stats.contingency.odds_ratio([[a, b], [c, d]], kind="conditional")
    ci = res.confidence_interval(confidence_level=confidence)
    show("Vaccine effectiveness (1 - OR), exact conditional", 1 - res.statistic, 1 - ci.high, 1 - ci.low,
         percent=True)
'''
R_VE_CC = '''\
a <- <<a>>; c <- <<c>>  # cases: vaccinated, unvaccinated
b <- <<b>>; d <- <<d>>  # <<controls>>: vaccinated, unvaccinated
ci <- wilson(a, a + c); show("Vaccination coverage among cases", a / (a + c), ci[1], ci[2], percent = TRUE)
ci <- wilson(b, b + d); show("Vaccination coverage among <<controls>>", b / (b + d), ci[1], ci[2], percent = TRUE)
h <- c(a, b, c, d)
if (any(h == 0)) h <- h + 0.5  # Haldane-Anscombe correction
odds_ratio <- (h[1] * h[4]) / (h[2] * h[3])
or_ci <- exp(log(odds_ratio) + c(-1, 1) * z * sqrt(sum(1 / h)))  # Woolf
show("Odds ratio (vaccinated vs unvaccinated)", odds_ratio, or_ci[1], or_ci[2])
show("Vaccine effectiveness (1 - OR)", 1 - odds_ratio, 1 - or_ci[2], 1 - or_ci[1], percent = TRUE)
fisher <- fisher.test(matrix(c(a, b, c, d), nrow = 2, byrow = TRUE), conf.level = confidence)
show("Vaccine effectiveness (1 - OR), exact conditional", 1 - unname(fisher$estimate),
     1 - fisher$conf.int[2], 1 - fisher$conf.int[1], percent = TRUE)
'''
PY_VE_SCREENING = '''\
cv, cu = <<cv>>, <<cu>>  # cases: vaccinated, unvaccinated
coverage = <<coverage>>  # proportion of the population vaccinated (PPV)


def ve(pcv):
    return 1 - (pcv / (1 - pcv)) * ((1 - coverage) / coverage)


pcv = cv / (cv + cu)
low, high = wilson(cv, cv + cu)
show("Proportion of cases vaccinated (PCV)", pcv, low, high, percent=True)
show("Vaccine effectiveness (screening method)", ve(pcv), -math.inf if high == 1 else ve(high), ve(low),
     percent=True)
'''
R_VE_SCREENING = '''\
cv <- <<cv>>; cu <- <<cu>>  # cases: vaccinated, unvaccinated
coverage <- <<coverage>>  # proportion of the population vaccinated (PPV)
ve <- function(pcv) 1 - (pcv / (1 - pcv)) * ((1 - coverage) / coverage)
pcv <- cv / (cv + cu)
ci <- wilson(cv, cv + cu)
show("Proportion of cases vaccinated (PCV)", pcv, ci[1], ci[2], percent = TRUE)
show("Vaccine effectiveness (screening method)", ve(pcv), if (ci[2] == 1) -Inf else ve(ci[2]), ve(ci[1]),
     percent = TRUE)
'''


def _haldane(cells: list[float]) -> list[float]:
    return [x + 0.5 for x in cells] if 0 in cells else list(cells)


def vaccine_effectiveness(v: dict) -> Calculation:
    design, conf = v["design"], v["confidence"]
    z = st.z_value(conf)
    cv, cu = v["cases_vaccinated"], v["cases_unvaccinated"]
    est: list[Estimate] = []
    warnings: list[str] = []
    notes: list[str] = []
    refs = [ORENSTEIN, HALLORAN]
    title = f"Vaccine effectiveness ({design})"
    py = header("python", title, conf, scipy=design in ("person-time", "case-control", "test-negative"))
    rc = header("r", title, conf)

    def wilson_est(key, label, x, n):
        return Estimate(key, label, x / n, *st.wilson_interval(x, n, conf), "Wilson score", percent=True)

    if design == "cohort":
        nv, nu = v["population_vaccinated"], v["population_unvaccinated"]
        if not (0 < nv and 0 < nu) or cv > nv or cu > nu:
            raise AnalysisError("Each group needs at least one person, and cases cannot exceed the group size.")
        if cu == 0:
            raise AnalysisError("No cases among the unvaccinated: vaccine effectiveness cannot be estimated.")
        a, b, c, d = _haldane([cv, nv - cv, cu, nu - cu])
        if 0 in (cv, nv - cv, cu, nu - cu):
            warnings.append("A cell is zero, so 0.5 was added to every cell (Haldane-Anscombe correction).")
        rr = (a / (a + b)) / (c / (c + d))
        se = math.sqrt(1 / a - 1 / (a + b) + 1 / c - 1 / (c + d))
        lo, hi = (math.exp(math.log(rr) + s * z * se) for s in (-1, 1))
        est += [wilson_est("ar_vaccinated", "Attack rate among the vaccinated", cv, nv),
                wilson_est("ar_unvaccinated", "Attack rate among the unvaccinated", cu, nu),
                Estimate("risk_ratio", "Risk ratio (vaccinated / unvaccinated)", rr, lo, hi, "Katz (log scale)"),
                Estimate("ve", "Vaccine effectiveness (1 - RR)", 1 - rr, 1 - hi, 1 - lo, "1 − Katz interval",
                         percent=True)]
        formulas = [r"VE = 1 - \frac{AR_V}{AR_U} = 1 - RR, \qquad \text{CI} = \left[1 - RR_{\text{upper}},\ "
                    r"1 - RR_{\text{lower}}\right]"]
        method = ("Attack rates compare cases among vaccinated and unvaccinated people followed over the same period; "
                  "VE is one minus the risk ratio, with the interval from the Katz interval for the risk ratio.")
        assumptions = ["Vaccinated and unvaccinated groups have comparable exposure and risk (no confounding).",
                       "Complete follow-up over the same period; cases are ascertained equally in both groups."]
        py += PY_WILSON + fill(PY_VE_COHORT, cv=str(cv), nv=str(nv), cu=str(cu), nu=str(nu))
        rc += R_WILSON + fill(R_VE_COHORT, cv=str(cv), nv=str(nv), cu=str(cu), nu=str(nu))
        refs.append(WILSON)
    elif design == "person-time":
        ptv, ptu = v["person_time_vaccinated"], v["person_time_unvaccinated"]
        if cu == 0:
            raise AnalysisError("No cases among the unvaccinated: vaccine effectiveness cannot be estimated.")
        irr = (cv / ptv) / (cu / ptu)
        if cv > 0:
            se = math.sqrt(1 / cv + 1 / cu)
            lo, hi = (math.exp(math.log(irr) + s * z * se) for s in (-1, 1))
            est.append(Estimate("ve", "Vaccine effectiveness (1 - IRR)", 1 - irr, 1 - hi, 1 - lo,
                                "1 − log-scale Wald interval", percent=True))
        else:
            est.append(Estimate("ve", "Vaccine effectiveness (1 - IRR)", 1 - irr, percent=True,
                                method="No asymptotic interval without vaccinated cases"))
        p_low, p_high = st.clopper_pearson(cv, cv + cu, conf)
        odds = [math.inf if q == 1 else q / (1 - q) for q in (p_low, p_high)]
        est.append(Estimate("ve_exact", "Vaccine effectiveness (1 - IRR), exact conditional", 1 - irr,
                            1 - odds[1] * ptu / ptv, 1 - odds[0] * ptu / ptv, "Exact conditional (binomial)",
                            percent=True))
        formulas = [r"VE = 1 - \frac{c_V / PT_V}{c_U / PT_U}, \quad \mathrm{SE}(\ln IRR) = \sqrt{\tfrac{1}{c_V}"
                    r" + \tfrac{1}{c_U}}"]
        method = ("Incidence rates per person-time among vaccinated and unvaccinated; VE is one minus the rate ratio, "
                  "with a log-scale Wald interval and the exact interval conditioning on the total number of cases.")
        assumptions = ["Constant rates within each group (Poisson process); person-time is classified by current "
                       "vaccination status.", "No confounding by age, exposure or prior infection."]
        slots = dict(cv=str(cv), ptv=P(ptv), cu=str(cu), ptu=P(ptu))
        py += fill(PY_VE_RATES, **slots)
        rc += fill(R_VE_RATES, cv=str(cv), ptv=R(ptv), cu=str(cu), ptu=R(ptu))
    elif design in ("case-control", "test-negative"):
        b, d = v["controls_vaccinated"], v["controls_unvaccinated"]
        a, c = cv, cu
        controls = "test-negative controls" if design == "test-negative" else "controls"
        if a + c == 0 or b + d == 0:
            raise AnalysisError("The table needs at least one case and one control.")
        if b + a == 0 or c + d == 0:
            raise AnalysisError("Nobody is vaccinated (or nobody is unvaccinated): effectiveness cannot be estimated.")
        cells = _haldane([a, b, c, d])
        if 0 in (a, b, c, d):
            warnings.append("A cell is zero, so 0.5 was added to every cell for the Woolf interval "
                            "(Haldane-Anscombe correction); the exact estimate needs no correction.")
        odds_ratio = (cells[0] * cells[3]) / (cells[1] * cells[2])
        se = math.sqrt(sum(1 / x for x in cells))
        lo, hi = (math.exp(math.log(odds_ratio) + s * z * se) for s in (-1, 1))
        est += [wilson_est("coverage_cases", "Vaccination coverage among cases", a, a + c),
                wilson_est("coverage_controls", f"Vaccination coverage among {controls}", b, b + d),
                Estimate("odds_ratio", "Odds ratio (vaccinated vs unvaccinated)", odds_ratio, lo, hi, "Woolf (log scale)"),
                Estimate("ve", "Vaccine effectiveness (1 - OR)", 1 - odds_ratio, 1 - hi, 1 - lo, "1 − Woolf interval",
                         percent=True)]
        table = st.ConditionalTable(a, b, c, d)
        if table.estimable:
            e_lo, e_hi = table.exact_interval(conf)
            est.append(Estimate("ve_exact", "Vaccine effectiveness (1 - OR), exact conditional",
                                1 - table.conditional_mle(), 1 - e_hi, 1 - e_lo, "1 − exact conditional interval",
                                percent=True))
        formulas = [r"VE = 1 - OR = 1 - \frac{a\,d}{b\,c}, \quad \mathrm{SE}(\ln OR) = \sqrt{\tfrac{1}{a} + "
                    r"\tfrac{1}{b} + \tfrac{1}{c} + \tfrac{1}{d}}"]
        method = ("Vaccination odds among cases are compared with those among controls; VE is one minus the odds "
                  "ratio (Woolf interval), with the exact conditional estimate alongside.")
        assumptions = (["Test-negative controls are people tested for the same symptoms who test negative: the design "
                        "assumes vaccination does not change the risk of the other causes of those symptoms, and "
                        "that health-care seeking does not differ by vaccination status (it controls for it)."]
                       if design == "test-negative" else
                       ["Controls represent the vaccination coverage of the population that gave rise to the cases."])
        assumptions.append("This crude estimate is not adjusted for age, calendar time or other confounders; adjusted "
                           "estimates need logistic regression.")
        refs += [JACKSON_NELSON] if design == "test-negative" else []
        refs += [WILSON, AGRESTI]
        slots = dict(a=str(a), b=str(b), c=str(c), d=str(d), controls=controls)
        py += PY_WILSON + fill(PY_VE_CC, **slots)
        rc += R_WILSON + fill(R_VE_CC, **slots)
    else:
        coverage = v["coverage"]
        if coverage is None or not 0 < coverage < 1:
            raise AnalysisError("The screening method needs population vaccination coverage strictly between 0 and 1.")
        if cv + cu == 0 or cu == 0:
            raise AnalysisError("The screening method needs cases, including at least one unvaccinated case.")

        def ve_of(pcv: float) -> float:
            return 1 - (pcv / (1 - pcv)) * ((1 - coverage) / coverage)

        pcv = cv / (cv + cu)
        low, high = st.wilson_interval(cv, cv + cu, conf)
        est += [Estimate("pcv", "Proportion of cases vaccinated (PCV)", pcv, low, high, "Wilson score", percent=True),
                Estimate("ve", "Vaccine effectiveness (screening method)", ve_of(pcv),
                         -math.inf if high == 1 else ve_of(high), ve_of(low),
                         "Wilson interval for PCV, coverage treated as known", percent=True)]
        formulas = [r"VE = 1 - \frac{PCV}{1 - PCV} \cdot \frac{1 - PPV}{PPV}"]
        method = ("The screening method compares the proportion of cases vaccinated (PCV) with population coverage "
                  "(PPV). The interval transforms the Wilson interval for PCV and treats coverage as known without "
                  "error, so it is too narrow when coverage is itself estimated.")
        assumptions = ["Coverage (PPV) refers to the same population, age group and period as the cases.",
                       "Cases are a representative sample of all cases in that population."]
        refs = [FARRINGTON, ORENSTEIN, WILSON]
        py += PY_WILSON + fill(PY_VE_SCREENING, cv=str(cv), cu=str(cu), coverage=P(coverage))
        rc += R_WILSON + fill(R_VE_SCREENING, cv=str(cv), cu=str(cu), coverage=R(coverage))
    ve = next(e for e in est if e.key == "ve")
    if msg := null_note("vaccine effectiveness", ve, 0, conf):
        notes.append(msg)
    return Calculation(calculator="vaccine_effectiveness", title=title, inputs={}, confidence=conf, estimates=est,
                       formulas=formulas, method=method,
                       assumptions=assumptions + ["VE is a population average for the outcome studied (e.g. "
                                                  "symptomatic infection); it says nothing about other outcomes."],
                       warnings=warnings, notes=notes, references=refs, python=py, r=rc)


# ============================================================================ herd immunity
PY_HERD = '''\
r0, ve, prior = <<r0>>, <<ve>>, <<prior>>  # basic reproduction number, vaccine effectiveness, prior immunity
hit = max(0.0, 1 - 1 / r0)
show("Herd immunity threshold (1 - 1/R0)", hit, percent=True)
show("Critical vaccination coverage (threshold / VE)", hit / ve, percent=True)
if prior > 0:
    show("Effective reproduction number before vaccination", r0 * (1 - prior))
    show("Critical coverage given prior immunity", max(0.0, 1 - 1 / (r0 * (1 - prior))) / ve, percent=True)
'''
PY_HERD_COVERAGE = '''\
coverage = <<coverage>>
show("Effective reproduction number at this coverage", r0 * (1 - prior) * (1 - coverage * ve))
'''
R_HERD = '''\
r0 <- <<r0>>; ve <- <<ve>>; prior <- <<prior>>  # basic reproduction number, vaccine effectiveness, prior immunity
hit <- max(0, 1 - 1 / r0)
show("Herd immunity threshold (1 - 1/R0)", hit, percent = TRUE)
show("Critical vaccination coverage (threshold / VE)", hit / ve, percent = TRUE)
if (prior > 0) {
  show("Effective reproduction number before vaccination", r0 * (1 - prior))
  show("Critical coverage given prior immunity", max(0, 1 - 1 / (r0 * (1 - prior))) / ve, percent = TRUE)
}
'''
R_HERD_COVERAGE = '''\
coverage <- <<coverage>>
show("Effective reproduction number at this coverage", r0 * (1 - prior) * (1 - coverage * ve))
'''


def herd_immunity(v: dict) -> Calculation:
    r0, ve, prior, coverage = v["r0"], v["ve"], v["prior_immunity"], v.get("coverage")
    if ve <= 0:
        raise AnalysisError("Vaccine effectiveness must be above zero.")
    if prior >= 1:
        raise AnalysisError("Prior immunity must be below 100%.")
    hit = max(0.0, 1 - 1 / r0)
    est = [Estimate("hit", "Herd immunity threshold (1 - 1/R0)", hit, percent=True),
           Estimate("critical_coverage", "Critical vaccination coverage (threshold / VE)", hit / ve, percent=True)]
    notes, warnings = [], []
    if r0 <= 1:
        notes.append("R0 ≤ 1: sustained transmission is not expected even without immunity.")
    if hit / ve > 1:
        warnings.append("The critical coverage exceeds 100%: with this effectiveness, vaccination alone cannot "
                        "reach the herd immunity threshold under these assumptions.")
    if prior > 0:
        est += [Estimate("r_before", "Effective reproduction number before vaccination", r0 * (1 - prior)),
                Estimate("critical_coverage_prior", "Critical coverage given prior immunity",
                         max(0.0, 1 - 1 / (r0 * (1 - prior))) / ve, percent=True)]
    slots = dict(r0=P(r0), ve=P(ve), prior=P(prior))
    py = header("python", "Herd immunity threshold", None) + fill(PY_HERD, **slots)
    rc = header("r", "Herd immunity threshold", None) + fill(R_HERD, r0=R(r0), ve=R(ve), prior=R(prior))
    if coverage is not None:
        re = r0 * (1 - prior) * (1 - coverage * ve)
        est.append(Estimate("re", "Effective reproduction number at this coverage", re))
        notes.append(f"At {fmt(coverage * 100)}% coverage the effective reproduction number is {fmt(re)}, "
                     + ("below 1: outbreaks would be expected to die out." if re < 1 else
                        "at or above 1: sustained transmission remains possible."))
        py += fill(PY_HERD_COVERAGE, coverage=P(coverage))
        rc += fill(R_HERD_COVERAGE, coverage=R(coverage))
    return Calculation(
        calculator="herd_immunity", title="Herd immunity threshold", inputs={}, confidence=None, estimates=est,
        formulas=[r"H = 1 - \frac{1}{R_0}, \qquad V_c = \frac{H}{E}, \qquad R_e = R_0 (1 - p)(1 - v E)"],
        method="Classical threshold for a homogeneously mixing population: transmission declines once the "
               "immune fraction exceeds 1 − 1/R0. Vaccination with effectiveness E against infection must cover "
               "H / E of the population.",
        assumptions=["Homogeneous random mixing; R0 applies to the population considered.",
                     "Immunity is complete and lasting; the vaccine is all-or-nothing with effectiveness E against "
                     "infection (not only disease).",
                     "Vaccination is independent of prior immunity.",
                     "Heterogeneous contact patterns change the threshold, and waning immunity or new variants raise "
                     "it; treat the result as a rough guide."],
        warnings=warnings, notes=notes, references=[ANDERSON_MAY, FINE], python=py, r=rc)


# ============================================================================ epidemic growth
PY_GROWTH = '''\
<<rate_block>>
show("Growth rate r (per day)", r)
show("<<time_label>>", math.log(2) / abs(r))
show("Daily growth", math.exp(r) - 1, percent=True)
'''
R_GROWTH = '''\
<<rate_block>>
show("Growth rate r (per day)", r)
show("<<time_label>>", log(2) / abs(r))
show("Daily growth", exp(r) - 1, percent = TRUE)
'''


def growth(v: dict) -> Calculation:
    rate, doubling = v.get("growth_rate"), v.get("doubling_time")
    c1, c2, interval = v.get("count_start"), v.get("count_end"), v.get("interval")
    given = sum(x is not None for x in (rate, doubling)) + (1 if any(x is not None for x in (c1, c2, interval)) else 0)
    if given != 1:
        raise AnalysisError("Give exactly one of: the growth rate, the doubling time, or two counts with the interval "
                            "between them.")
    if rate is not None:
        r, py_block, r_block = rate, f"r = {P(rate)}  # growth rate per day", f"r <- {R(rate)}  # growth rate per day"
    elif doubling is not None:
        if doubling == 0:
            raise AnalysisError("The doubling time cannot be zero.")
        r = math.log(2) / doubling
        py_block = f"doubling_time = {P(doubling)}  # days\nr = math.log(2) / doubling_time"
        r_block = f"doubling_time <- {R(doubling)}  # days\nr <- log(2) / doubling_time"
    else:
        if None in (c1, c2, interval) or c1 <= 0 or c2 <= 0 or interval <= 0:
            raise AnalysisError("Give both counts (above zero) and the interval in days between them.")
        r = math.log(c2 / c1) / interval
        py_block = (f"count_start, count_end, interval = {P(c1)}, {P(c2)}, {P(interval)}  # cases at two times, days apart\n"
                    "r = math.log(count_end / count_start) / interval")
        r_block = (f"count_start <- {R(c1)}; count_end <- {R(c2)}; interval <- {R(interval)}  # cases at two times\n"
                   "r <- log(count_end / count_start) / interval")
    if r == 0:
        raise AnalysisError("The growth rate is zero: the epidemic is neither growing nor shrinking.")
    time_label = "Doubling time (days)" if r > 0 else "Halving time (days)"
    est = [Estimate("r", "Growth rate r (per day)", r),
           Estimate("doubling_time" if r > 0 else "halving_time", time_label, math.log(2) / abs(r)),
           Estimate("daily_growth", "Daily growth", math.exp(r) - 1, percent=True)]
    py = header("python", "Epidemic growth rate", None) + fill(PY_GROWTH, rate_block=py_block, time_label=time_label)
    rc = header("r", "Epidemic growth rate", None) + fill(R_GROWTH, rate_block=r_block, time_label=time_label)
    mean, sd = v.get("generation_mean"), v.get("generation_sd")
    formulas = [r"r = \frac{\ln(C_2 / C_1)}{t_2 - t_1}, \qquad T_d = \frac{\ln 2}{r}"]
    assumptions = ["The counts grow (or shrink) exponentially over the interval, with constant reporting and testing.",
                   "No uncertainty is propagated: these are point values."]
    if mean is not None:
        if sd is None:
            reproduction, how = 1 + r * mean, "exponential generation interval"
            py += f"generation_mean = {P(mean)}\nshow(\"Reproduction number (exponential generation interval)\", 1 + r * generation_mean)\n"
            rc += f"generation_mean <- {R(mean)}\nshow(\"Reproduction number (exponential generation interval)\", 1 + r * generation_mean)\n"
            formulas.append(r"R = 1 + r\,T_g \quad \text{(exponentially distributed generation interval)}")
        elif sd == 0:
            reproduction, how = math.exp(r * mean), "fixed generation interval"
            py += f"generation_mean = {P(mean)}\nshow(\"Reproduction number (fixed generation interval)\", math.exp(r * generation_mean))\n"
            rc += f"generation_mean <- {R(mean)}\nshow(\"Reproduction number (fixed generation interval)\", exp(r * generation_mean))\n"
            formulas.append(r"R = e^{r T_g} \quad \text{(fixed generation interval)}")
        else:
            shape, scale = (mean / sd) ** 2, sd ** 2 / mean
            if 1 + r * scale <= 0:
                raise AnalysisError("The decline is too fast for this generation interval distribution.")
            reproduction, how = (1 + r * scale) ** shape, "gamma-distributed generation interval"
            py += (f"generation_mean, generation_sd = {P(mean)}, {P(sd)}\n"
                   "shape, scale = (generation_mean / generation_sd) ** 2, generation_sd ** 2 / generation_mean\n"
                   "show(\"Reproduction number (gamma-distributed generation interval)\", (1 + r * scale) ** shape)\n")
            rc += (f"generation_mean <- {R(mean)}; generation_sd <- {R(sd)}\n"
                   "shape <- (generation_mean / generation_sd)^2; scale <- generation_sd^2 / generation_mean\n"
                   "show(\"Reproduction number (gamma-distributed generation interval)\", (1 + r * scale)^shape)\n")
            formulas.append(r"R = (1 + r\theta)^k, \quad k = \left(\frac{\mu}{\sigma}\right)^2, \ \theta = "
                            r"\frac{\sigma^2}{\mu} \quad \text{(gamma generation interval, Wallinga \& Lipsitch)}")
        est.append(Estimate("reproduction_number", f"Reproduction number ({how})", reproduction,
                            method="Wallinga & Lipsitch (2007)"))
        assumptions.append("The generation interval (infection to onward infection) is known and stable; using the "
                           "serial interval instead is an approximation.")
    return Calculation(
        calculator="growth", title="Epidemic growth rate, doubling time and reproduction number", inputs={},
        confidence=None, estimates=est, formulas=formulas,
        method="The exponential growth rate links to the doubling time and, through the generation interval "
               "distribution, to the reproduction number: R = 1 / M(−r), where M is the moment generating function "
               "of the generation interval (Wallinga & Lipsitch).",
        assumptions=assumptions, references=[WALLINGA_LIPSITCH, ANDERSON_MAY], python=py, r=rc)


# ============================================================================ SIR / SEIR model
PY_SIR = '''\
population, r0 = <<population>>, <<r0>>
infectious_days, latent_days = <<infectious>>, <<latent>>  # latent_days = 0 gives the SIR model
i0, immune = <<i0>>, <<immune>>  # initially infectious and initially immune people
days, steps_per_day = <<days>>, 10
gamma_rate = 1 / infectious_days
sigma = 1 / latent_days if latent_days else None
beta = r0 * gamma_rate
show("Transmission rate beta (per day)", beta)


def deriv(s, e, i, r):
    new_infections = beta * s * i / population
    if sigma is None:
        return (-new_infections, 0.0, new_infections - gamma_rate * i, gamma_rate * i)
    return (-new_infections, new_infections - sigma * e, sigma * e - gamma_rate * i, gamma_rate * i)


s0 = population - i0 - immune
state = (s0, 0.0, i0, immune)
daily = [state]
dt = 1 / steps_per_day
for _ in range(days):  # fourth-order Runge-Kutta
    for _ in range(steps_per_day):
        k1 = deriv(*state)
        k2 = deriv(*(x + dt / 2 * k for x, k in zip(state, k1)))
        k3 = deriv(*(x + dt / 2 * k for x, k in zip(state, k2)))
        k4 = deriv(*(x + dt * k for x, k in zip(state, k3)))
        state = tuple(x + dt / 6 * (p + 2 * q + 2 * u + w) for x, p, q, u, w in zip(state, k1, k2, k3, k4))
    daily.append(state)
peak_day = max(range(len(daily)), key=lambda t: daily[t][2])
show("Peak prevalence (simulated)", daily[peak_day][2] / population, percent=True)
print(f"Day of peak prevalence (simulated) = {peak_day}")
show("Cumulative infected by day <<days>> (simulated)", (i0 + s0 - daily[-1][0]) / population, percent=True)


def final_size_gap(s):
    return s - s0 * math.exp(-r0 * (population - s - immune) / population)


lo, hi = 0.0, s0
for _ in range(200):
    mid = (lo + hi) / 2
    lo, hi = (mid, hi) if final_size_gap(mid) < 0 else (lo, mid)
show("Final size (final-size equation)", (i0 + s0 - (lo + hi) / 2) / population, percent=True)
show("Herd immunity threshold (1 - 1/R0)", max(0.0, 1 - 1 / r0), percent=True)
'''
PY_SIR_PEAK = '''\
x = s0 * r0 / population
show("Peak prevalence (analytic, SIR)",
     (i0 + s0 - population / r0 * (1 + math.log(x))) / population if x > 1 else i0 / population, percent=True)
'''
R_SIR = '''\
population <- <<population>>; r0 <- <<r0>>
infectious_days <- <<infectious>>; latent_days <- <<latent>>  # latent_days = 0 gives the SIR model
i0 <- <<i0>>; immune <- <<immune>>  # initially infectious and initially immune people
days <- <<days>>; steps_per_day <- 10
gamma_rate <- 1 / infectious_days
beta <- r0 * gamma_rate
show("Transmission rate beta (per day)", beta)
deriv <- function(y) {
  new_infections <- beta * y[1] * y[3] / population
  if (latent_days == 0) return(c(-new_infections, 0, new_infections - gamma_rate * y[3], gamma_rate * y[3]))
  sigma <- 1 / latent_days
  c(-new_infections, new_infections - sigma * y[2], sigma * y[2] - gamma_rate * y[3], gamma_rate * y[3])
}
s0 <- population - i0 - immune
y <- c(s0, 0, i0, immune)
dt <- 1 / steps_per_day
daily <- matrix(NA_real_, nrow = days + 1, ncol = 4)
daily[1, ] <- y
for (day in seq_len(days)) {  # fourth-order Runge-Kutta
  for (step in seq_len(steps_per_day)) {
    k1 <- deriv(y); k2 <- deriv(y + dt / 2 * k1); k3 <- deriv(y + dt / 2 * k2); k4 <- deriv(y + dt * k3)
    y <- y + dt / 6 * (k1 + 2 * k2 + 2 * k3 + k4)
  }
  daily[day + 1, ] <- y
}
peak_row <- which.max(daily[, 3])
show("Peak prevalence (simulated)", daily[peak_row, 3] / population, percent = TRUE)
cat(sprintf("Day of peak prevalence (simulated) = %.0f\\n", peak_row - 1))
show("Cumulative infected by day <<days>> (simulated)", (i0 + s0 - daily[days + 1, 1]) / population, percent = TRUE)
final_size_gap <- function(s) s - s0 * exp(-r0 * (population - s - immune) / population)
lo <- 0; hi <- s0
for (it in 1:200) { mid <- (lo + hi) / 2; if (final_size_gap(mid) < 0) lo <- mid else hi <- mid }
show("Final size (final-size equation)", (i0 + s0 - (lo + hi) / 2) / population, percent = TRUE)
show("Herd immunity threshold (1 - 1/R0)", max(0, 1 - 1 / r0), percent = TRUE)
'''
R_SIR_PEAK = '''\
x <- s0 * r0 / population
show("Peak prevalence (analytic, SIR)",
     if (x > 1) (i0 + s0 - population / r0 * (1 + log(x))) / population else i0 / population, percent = TRUE)
'''
MAX_DAYS = 3650
STEPS_PER_DAY = 10


def simulate(model: str, population: float, r0: float, infectious: float, latent: float, i0: float, immune: float,
             days: int) -> list[tuple[float, float, float, float]]:
    """Daily (S, E, I, R) from a fourth-order Runge-Kutta integration (10 steps per day)."""
    gamma_rate = 1 / infectious
    sigma = 1 / latent if model == "SEIR" else None
    beta = r0 * gamma_rate

    def deriv(s, e, i, r):
        new_infections = beta * s * i / population
        if sigma is None:
            return (-new_infections, 0.0, new_infections - gamma_rate * i, gamma_rate * i)
        return (-new_infections, new_infections - sigma * e, sigma * e - gamma_rate * i, gamma_rate * i)

    state = (population - i0 - immune, 0.0, i0, immune)
    daily = [state]
    dt = 1 / STEPS_PER_DAY
    for _ in range(days):
        for _ in range(STEPS_PER_DAY):
            k1 = deriv(*state)
            k2 = deriv(*(x + dt / 2 * k for x, k in zip(state, k1)))
            k3 = deriv(*(x + dt / 2 * k for x, k in zip(state, k2)))
            k4 = deriv(*(x + dt * k for x, k in zip(state, k3)))
            state = tuple(x + dt / 6 * (p + 2 * q + 2 * u + w) for x, p, q, u, w in zip(state, k1, k2, k3, k4))
        daily.append(state)
    return daily


def final_size(population: float, r0: float, i0: float, immune: float) -> float:
    """Susceptibles left at the end, from ln(S0/S∞) = R0 (N − S∞ − R_init) / N (also exact for SEIR)."""
    s0 = population - i0 - immune
    lo, hi = 0.0, s0
    for _ in range(200):
        mid = (lo + hi) / 2
        gap = mid - s0 * math.exp(-r0 * (population - mid - immune) / population)
        lo, hi = (mid, hi) if gap < 0 else (lo, mid)
    return (lo + hi) / 2


def compartmental(v: dict) -> Calculation:
    model, population, r0 = v["model"], v["population"], v["r0"]
    infectious, latent = v["infectious_period"], v.get("latent_period")
    i0, days = v["initial_infected"], v["days"]
    immune = v["initial_immune"] * population
    if model == "SEIR" and not latent:
        raise AnalysisError("The SEIR model needs the latent period (days from infection to infectiousness).")
    if i0 + immune >= population:
        raise AnalysisError("Initially infected and immune people must be fewer than the population.")
    latent_days = latent if model == "SEIR" else 0
    daily = simulate(model, population, r0, infectious, latent_days or 1.0, i0, immune, days)
    s0 = population - i0 - immune
    peak_day = max(range(len(daily)), key=lambda t: daily[t][2])
    s_inf = final_size(population, r0, i0, immune)
    est = [Estimate("beta", "Transmission rate beta (per day)", r0 / infectious, method="R0 / infectious period"),
           Estimate("peak_prevalence", "Peak prevalence (simulated)", daily[peak_day][2] / population, percent=True,
                    method="Runge-Kutta (4th order), 10 steps per day"),
           Estimate("peak_day", "Day of peak prevalence (simulated)", peak_day, integer=True),
           Estimate("attack_rate", f"Cumulative infected by day {days} (simulated)",
                    (i0 + s0 - daily[-1][0]) / population, percent=True),
           Estimate("final_size", "Final size (final-size equation)", (i0 + s0 - s_inf) / population, percent=True,
                    method="Root of the final-size equation"),
           Estimate("hit", "Herd immunity threshold (1 - 1/R0)", max(0.0, 1 - 1 / r0), percent=True)]
    warnings = []
    if model == "SIR":
        x = s0 * r0 / population
        peak = (i0 + s0 - population / r0 * (1 + math.log(x))) / population if x > 1 else i0 / population
        est.append(Estimate("peak_analytic", "Peak prevalence (analytic, SIR)", peak, percent=True,
                            method="Conserved quantity S + I − (N/R0) ln S"))
    ongoing = (daily[-1][1] + daily[-1][2]) / population
    if ongoing > 1e-6:
        warnings.append(f"The epidemic has not finished by day {days} ({fmt(ongoing * 100)}% still infected), so the "
                        "simulated cumulative total is below the final size; simulate more days.")
    if s0 * r0 / population <= 1:
        warnings.append("R0 × (initially susceptible fraction) ≤ 1, so no epidemic grows from the initial cases.")
    step = max(1, math.ceil(days / 52))
    rows = []
    for t in range(0, len(daily), step):
        s, e, i, r = daily[t]
        rows.append([t, round(s), round(e), round(i), round(r), fmt(i / population * 100) + "%"])
    if (len(daily) - 1) % step:
        s, e, i, r = daily[-1]
        rows.append([len(daily) - 1, round(s), round(e), round(i), round(r), fmt(i / population * 100) + "%"])
    columns = ["Day", "Susceptible", "Exposed", "Infectious", "Recovered", "Prevalence"]
    if model == "SIR":
        columns.pop(2)
        for row in rows:
            row.pop(2)
    series = {"day": list(range(len(daily))), "S": [round(x[0], 2) for x in daily],
              "I": [round(x[2], 2) for x in daily], "R": [round(x[3], 2) for x in daily]}
    if model == "SEIR":
        series["E"] = [round(x[1], 2) for x in daily]
    slots = dict(population=P(population), r0=P(r0), infectious=P(infectious), latent=P(latent_days), i0=P(i0),
                 immune=P(immune), days=str(days))
    rslots = dict(population=R(population), r0=R(r0), infectious=R(infectious), latent=R(latent_days), i0=R(i0),
                  immune=R(immune), days=str(days))
    py = header("python", f"{model} compartmental model", None) + fill(PY_SIR, **slots)
    rc = header("r", f"{model} compartmental model", None) + fill(R_SIR, **rslots)
    if model == "SIR":
        py += PY_SIR_PEAK
        rc += R_SIR_PEAK
    formulas = ([r"\frac{dS}{dt} = -\beta \frac{S I}{N}, \quad \frac{dI}{dt} = \beta \frac{S I}{N} - \gamma I, \quad "
                 r"\frac{dR}{dt} = \gamma I, \qquad \beta = R_0 \gamma, \ \gamma = 1/D"]
                if model == "SIR" else
                [r"\frac{dS}{dt} = -\beta \frac{S I}{N}, \quad \frac{dE}{dt} = \beta \frac{S I}{N} - \sigma E, \quad "
                 r"\frac{dI}{dt} = \sigma E - \gamma I, \quad \frac{dR}{dt} = \gamma I, \qquad \sigma = 1/L"])
    formulas += [r"\ln\frac{S_0}{S_\infty} = R_0 \, \frac{N - S_\infty - R_0^{\text{init}}}{N} \quad "
                 r"\text{(final-size equation)}"]
    if model == "SIR":
        formulas.append(r"I_{\max} = I_0 + S_0 - \frac{N}{R_0}\left(1 + \ln\frac{R_0 S_0}{N}\right)")
    return Calculation(
        calculator="compartmental", title=f"{model} epidemic model", inputs={}, confidence=None, estimates=est,
        formulas=formulas,
        method=f"A deterministic {model} model integrated with the fourth-order Runge-Kutta method (10 steps per day). "
               "The final size also comes from the analytic final-size equation (true for SIR and SEIR alike), and "
               + ("the analytic peak from the conserved quantity of the SIR system; " if model == "SIR" else "")
               + "agreement between simulation and analytic results checks the integration.",
        assumptions=["Homogeneous mixing in a closed population (no births, deaths or migration over the period).",
                     "Exponentially distributed " + ("latent and " if model == "SEIR" else "") + "infectious periods.",
                     "Recovery gives lasting immunity; R0 stays constant (no interventions or behaviour change).",
                     "Deterministic: no chance extinction of small outbreaks; best for large populations."],
        warnings=warnings, references=[KERMACK, ANDERSON_MAY, KEELING_ROHANI, MA_EARN], python=py, r=rc,
        table={"columns": columns, "rows": rows}, series=series)


# ============================================================================ registry
CALCULATORS = [
    Calculator(
        "vaccine_effectiveness", "Vaccine effectiveness", "Vaccines",
        "VE from cohort attack rates, person-time rates, case-control or test-negative studies, or the screening "
        "method.",
        (Param("design", "Study design", "choice", "cohort", choices=VE_DESIGNS),
         Param("cases_vaccinated", "Cases among the vaccinated", "count", required=True),
         Param("cases_unvaccinated", "Cases among the unvaccinated", "count", required=True),
         Param("population_vaccinated", "Vaccinated people", "count", required=True, designs=("cohort",)),
         Param("population_unvaccinated", "Unvaccinated people", "count", required=True, designs=("cohort",)),
         Param("person_time_vaccinated", "Person-time among the vaccinated", "positive", required=True,
               designs=("person-time",)),
         Param("person_time_unvaccinated", "Person-time among the unvaccinated", "positive", required=True,
               designs=("person-time",)),
         Param("controls_vaccinated", "Vaccinated controls", "count", required=True,
               designs=("case-control", "test-negative")),
         Param("controls_unvaccinated", "Unvaccinated controls", "count", required=True,
               designs=("case-control", "test-negative")),
         Param("coverage", "Population vaccination coverage", "fraction", required=True, designs=("screening",)),
         CONFIDENCE),
        vaccine_effectiveness, VE_DESIGNS),
    Calculator(
        "herd_immunity", "Herd immunity threshold", "Transmission dynamics",
        "Herd immunity threshold, critical vaccination coverage and the effective reproduction number.",
        (Param("r0", "Basic reproduction number (R0)", "positive", required=True),
         Param("ve", "Vaccine effectiveness against infection", "fraction", 1.0),
         Param("coverage", "Vaccination coverage", "fraction", help="Optional: gives the effective reproduction number"),
         Param("prior_immunity", "Prior immunity (fraction of population)", "fraction", 0.0)),
        herd_immunity),
    Calculator(
        "growth", "Epidemic growth rate and doubling time", "Transmission dynamics",
        "Growth rate, doubling time and (with the generation interval) the reproduction number.",
        (Param("growth_rate", "Growth rate r (per day)", "number"),
         Param("doubling_time", "Doubling time (days)", "number"),
         Param("count_start", "Count at the start", "positive"), Param("count_end", "Count at the end", "positive"),
         Param("interval", "Days between the counts", "positive"),
         Param("generation_mean", "Mean generation interval (days)", "positive"),
         Param("generation_sd", "Standard deviation of the generation interval (days)", "number", minimum=0)),
        growth),
    Calculator(
        "compartmental", "SIR / SEIR epidemic model", "Transmission dynamics",
        "Deterministic SIR or SEIR simulation with peak, final size (simulated and analytic) and the epidemic curve.",
        (Param("model", "Model", "choice", "SIR", choices=("SIR", "SEIR")),
         Param("population", "Population size", "positive", 100000.0),
         Param("r0", "Basic reproduction number (R0)", "positive", required=True),
         Param("infectious_period", "Mean infectious period (days)", "positive", required=True),
         Param("latent_period", "Mean latent period (days)", "positive", designs=("SEIR",)),
         Param("initial_infected", "Initially infectious people", "positive", 1.0),
         Param("initial_immune", "Initially immune fraction", "fraction", 0.0),
         Param("days", "Days to simulate", "integer", 365, minimum=1, maximum=MAX_DAYS)),
        compartmental),
]
