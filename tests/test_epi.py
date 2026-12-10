"""Deterministic epidemiology and biostatistics calculators.

The numbers are checked three independent ways: against SciPy and statsmodels as oracles, against worked examples
with known answers, and by running the reproducible code that every result ships with. Then the paths a user takes:
saving an analysis note, re-running it after an edit in Obsidian, the HTTP API, the CLI and the MCP tools.
"""

import asyncio
import contextlib
import io
import json
import math
import random
import re
import shutil
import subprocess

import pytest

from synapse_os.analysis import CALCULATORS, AnalysisError, compute, get
from synapse_os.analysis import stats as st
from synapse_os.mcp_server import SynapseTools, ToolError, build_server
from synapse_os.vault.markdown import NoteDocument, parse_note
from tests.conftest import write_note
from tests.test_assistant import no_rate_limit_waits, ollama, research  # noqa: F401


def close(a, b, rel=1e-9, abs_=1e-12) -> bool:
    return math.isclose(a, b, rel_tol=rel, abs_tol=abs_)


@pytest.fixture(scope="module")
def scipy():
    pytest.importorskip("scipy")
    from scipy import special, stats

    return special, stats


# ============================================================================ the numerical core vs SciPy
def test_special_functions_match_scipy(scipy):
    special, stats = scipy
    rng = random.Random(20261210)
    for _ in range(250):
        a = rng.choice([rng.uniform(0.05, 1), rng.uniform(1, 30), rng.uniform(30, 400)])
        x = a * rng.uniform(0.01, 3)
        p = rng.uniform(0.001, 0.999)
        b = rng.uniform(0.2, 60)
        y = rng.uniform(0.001, 0.999)
        df = rng.randint(1, 40)
        assert close(st.gammainc(a, x), special.gammainc(a, x), abs_=1e-14)
        assert close(st.gammaincc(a, x), special.gammaincc(a, x), abs_=1e-14)
        assert close(st.gamma_quantile(p, a), stats.gamma.ppf(p, a), rel=1e-8)
        assert close(st.betainc(a, b, y), special.betainc(a, b, y), abs_=1e-14)
        assert close(st.beta_quantile(p, a, b), stats.beta.ppf(p, a, b), rel=1e-8, abs_=1e-14)
        assert close(st.chi2_sf(x, df), stats.chi2.sf(x, df), abs_=1e-14)
        assert close(st.chi2_quantile(p, df), stats.chi2.ppf(p, df), rel=1e-8)
        assert close(st.normal_quantile(p), stats.norm.ppf(p))


def _r_two_sided(pmf, x, support) -> float:
    """R's binom.test / poisson.test two-sided p: every outcome no more likely than the observed one."""
    limit = pmf(x) * (1 + 1e-7)
    return min(1.0, sum(pmf(k) for k in support if pmf(k) <= limit))


def test_binomial_and_poisson_match_scipy(scipy):
    _, stats = scipy
    rng = random.Random(7)
    for _ in range(150):
        n = rng.choice([rng.randint(1, 30), rng.randint(30, 400)])
        x = rng.randint(0, n)
        p = rng.uniform(0.02, 0.98)
        conf = rng.choice([0.9, 0.95, 0.99])
        assert close(st.binom_cdf(x, n, p), stats.binom.cdf(x, n, p), rel=1e-9, abs_=1e-13)
        assert close(st.binom_sf(x, n, p), stats.binom.sf(x, n, p), rel=1e-9, abs_=1e-13)
        assert close(st.binom_test_two_sided(x, n, p),
                     _r_two_sided(lambda k: stats.binom.pmf(k, n, p), x, range(n + 1)), rel=1e-8, abs_=1e-13)
        result = stats.binomtest(x, n, p)
        for method, ours in (("exact", st.clopper_pearson(x, n, conf)), ("wilson", st.wilson_interval(x, n, conf))):
            ci = result.proportion_ci(confidence_level=conf, method=method)
            assert close(ours[0], ci.low, rel=1e-8, abs_=1e-12) and close(ours[1], ci.high, rel=1e-8, abs_=1e-12)
        mu = rng.uniform(0.2, 60)
        k = rng.randint(0, int(mu * 2) + 3)
        assert close(st.poisson_cdf(k, mu), stats.poisson.cdf(k, mu), abs_=1e-13)
        assert close(st.poisson_sf(k, mu), stats.poisson.sf(k, mu), abs_=1e-13)
        top = int(mu + 40 * math.sqrt(mu) + 50)
        assert close(st.poisson_test_two_sided(k, mu),
                     _r_two_sided(lambda j: stats.poisson.pmf(j, mu), k, range(top)), rel=1e-8, abs_=1e-13)
        low, high = st.poisson_exact_interval(k, conf)
        alpha = 1 - conf
        assert close(low, 0.0 if k == 0 else stats.chi2.ppf(alpha / 2, 2 * k) / 2, rel=1e-8)
        assert close(high, stats.chi2.ppf(1 - alpha / 2, 2 * k + 2) / 2, rel=1e-8)


def test_conditional_tables_match_scipy(scipy):
    _, stats = scipy
    from scipy.stats.contingency import odds_ratio

    rng = random.Random(11)
    for _ in range(80):
        a, b, c, d = (rng.randint(1, 40) for _ in range(4))
        t = st.ConditionalTable(a, b, c, d)
        assert close(t.fisher_p(), stats.fisher_exact([[a, b], [c, d]]).pvalue, rel=1e-8, abs_=1e-13)
        ref = odds_ratio([[a, b], [c, d]], kind="conditional")
        assert close(t.conditional_mle(), ref.statistic, rel=1e-6)
        low, high = t.exact_interval(0.95)
        ci = ref.confidence_interval(confidence_level=0.95)
        assert close(low, ci.low, rel=1e-6) and close(high, ci.high, rel=1e-6)


def test_fisher_lady_tasting_tea():
    """Fisher's tea-tasting experiment: 3 of 4 cups right. Two-sided p = 34/70; the conditional MLE of the odds
    ratio solves psi^4 - 36 psi^2 - 32 psi - 3 = 0 (E[a | psi] = 3 over the hypergeometric support)."""
    t = st.ConditionalTable(3, 1, 1, 3)
    assert close(t.fisher_p(), 34 / 70, rel=1e-12)
    psi = t.conditional_mle()
    assert abs(psi ** 4 - 36 * psi ** 2 - 32 * psi - 3) < 1e-6 * psi ** 4
    assert round(psi, 4) == 6.4083
    assert st.ConditionalTable(4, 0, 0, 4).conditional_mle() == math.inf
    assert st.ConditionalTable(0, 4, 4, 0).conditional_mle() == 0.0


# ============================================================================ calculators vs statsmodels
TABLES = [(30, 70, 15, 85), (12, 5, 30, 41), (7, 93, 3, 97), (55, 45, 60, 40)]


@pytest.mark.parametrize("cells", TABLES)
def test_two_by_two_matches_statsmodels_and_scipy(cells, scipy):
    _, stats = scipy
    sm = pytest.importorskip("statsmodels.stats.contingency_tables")
    import numpy as np

    a, b, c, d = cells
    calc = compute("two_by_two", {"a": a, "b": b, "c": c, "d": d})
    table = sm.Table2x2(np.array([[a, b], [c, d]], dtype=float))
    for key, value, ci in (("risk_ratio", table.riskratio, table.riskratio_confint()),
                           ("odds_ratio", table.oddsratio, table.oddsratio_confint())):
        e = calc.get(key)
        assert close(e.value, value) and close(e.low, ci[0], rel=1e-9) and close(e.high, ci[1], rel=1e-9)
    pearson = table.test_nominal_association()
    assert close(calc.get("chi_square").statistic, pearson.statistic) and close(calc.get("chi_square").p, pearson.pvalue)
    yates = stats.chi2_contingency([[a, b], [c, d]], correction=True)
    assert close(calc.get("chi_square_yates").statistic, yates.statistic)
    assert close(calc.get("chi_square_yates").p, yates.pvalue)
    assert close(calc.get("fisher").p, stats.fisher_exact([[a, b], [c, d]]).pvalue, rel=1e-8)
    rd = calc.get("risk_difference")
    assert close(rd.value, a / (a + b) - c / (c + d))


def test_stratified_matches_statsmodels():
    sm = pytest.importorskip("statsmodels.stats.contingency_tables")
    import numpy as np

    strata = [[10, 20, 15, 55], [25, 30, 12, 33], [8, 12, 9, 40]]
    calc = compute("stratified", {"strata": strata, "labels": "young, middle, old"})
    ref = sm.StratifiedTable([np.array([[a, b], [c, d]], dtype=float) for a, b, c, d in strata])
    mh = calc.get("mh_or")
    low, high = ref.oddsratio_pooled_confint()
    assert close(mh.value, ref.oddsratio_pooled) and close(mh.low, low, rel=1e-9) and close(mh.high, high, rel=1e-9)
    assert close(calc.get("mh_rr").value, ref.riskratio_pooled)
    for key, corrected in (("cmh", False), ("cmh_corrected", True)):
        test = ref.test_null_odds(correction=corrected)
        assert close(calc.get(key).statistic, test.statistic) and close(calc.get(key).p, test.pvalue)
    bd = ref.test_equal_odds(adjust=True)
    assert close(calc.get("breslow_day").statistic, bd.statistic, rel=1e-8)
    assert close(calc.get("breslow_day").p, bd.pvalue, rel=1e-8)
    assert calc.table["rows"][0][0] == "young" and len(calc.table["rows"]) == 3


def test_single_informative_stratum_reduces_to_the_crude_estimates():
    """A stratum with one occupied cell adds nothing to any Mantel-Haenszel sum, so the analysis reduces to the
    first table: the RGB variance becomes Woolf's, the Greenland-Robins variance Katz's, and the CMH statistic
    (n-1)/n times Pearson's. The homogeneity test needs two informative strata, and the result says so."""
    crude = compute("two_by_two", {"a": 30, "b": 70, "c": 15, "d": 85})
    for empty in ([2, 0, 0, 0], [0, 0, 0, 2]):
        one = compute("stratified", {"strata": [[30, 70, 15, 85], empty]})
        for mh, key in (("mh_or", "odds_ratio"), ("mh_rr", "risk_ratio")):
            e1, e2 = one.get(mh), crude.get(key)
            assert close(e1.value, e2.value) and close(e1.low, e2.low) and close(e1.high, e2.high)
        assert close(one.get("cmh").statistic, crude.get("chi_square").statistic * 199 / 200)
        assert "breslow_day" not in {t.key for t in one.tests}
        assert any("Breslow-Day test of homogeneity was not computed" in n for n in one.notes)
    with pytest.raises(AnalysisError, match="at least two strata"):
        compute("stratified", {"strata": [[30, 70, 15, 85]]})


# ============================================================================ worked examples with known answers
@pytest.mark.parametrize("inputs, expected", [
    # Fleiss (2003): p1 = 0.2 vs p2 = 0.1, alpha 0.05 two-sided, power 0.8 -> 199 per group (219 with continuity
    # correction); R's power.prop.test gives n = 198.96.
    ({"design": "two-proportions", "p1": 0.2, "p2": 0.1}, {"n1": 199, "n2": 199, "n1_cc": 219, "n2_cc": 219}),
    # The same comparison phrased as a baseline risk and a risk ratio.
    ({"design": "two-proportions", "p0": 0.1, "risk_ratio": 2}, {"n1": 199, "n2": 199}),
    # Estimating a proportion of 50% within +/-5 points: 1.96^2 x 0.25 / 0.05^2 = 384.1 -> 385.
    ({"design": "proportion", "p": 0.5, "margin": 0.05}, {"n": 385}),
    # ... from a population of 1000 (finite population correction) -> 278.
    ({"design": "proportion", "p": 0.5, "margin": 0.05, "population": 1000}, {"n": 278}),
    # Two means, SD 10, difference 5: 2 (1.96 + 0.8416)^2 x 100 / 25 = 62.8 -> 63 per group.
    ({"design": "two-means", "sd": 10, "difference": 5}, {"n1": 63, "n2": 63}),
])
def test_sample_sizes(inputs, expected):
    calc = compute("sample_size", inputs)
    assert {k: calc.get(k).value for k in expected} == expected


def test_unequal_allocation_sample_size():
    """Fleiss' formula with n2 = r n1, computed here directly from the textbook expression."""
    p1, p2, r = 0.3, 0.15, 2.0
    za, zb = st.normal_quantile(0.975), st.normal_quantile(0.8)
    pbar = (p1 + r * p2) / (1 + r)
    n1 = (za * math.sqrt((r + 1) * pbar * (1 - pbar)) + zb * math.sqrt(r * p1 * (1 - p1) + p2 * (1 - p2))) ** 2 \
        / (r * (p1 - p2) ** 2)
    calc = compute("sample_size", {"design": "two-proportions", "p1": p1, "p2": p2, "ratio": r})
    assert calc.get("n1").value == math.ceil(n1)
    assert calc.get("n2").value == math.ceil(r * n1)  # n2 = r x n1, rounded up once (88 and 175)


def test_vaccine_and_transmission_examples():
    ve = compute("vaccine_effectiveness", {"cases_vaccinated": 10, "cases_unvaccinated": 50,
                                           "population_vaccinated": 1000, "population_unvaccinated": 1000})
    assert close(ve.get("ve").value, 0.8)
    tnd = compute("vaccine_effectiveness", {"design": "test-negative", "cases_vaccinated": 20,
                                            "cases_unvaccinated": 80, "controls_vaccinated": 60,
                                            "controls_unvaccinated": 40})
    assert close(tnd.get("ve").value, 1 - (20 * 40) / (80 * 60))
    # Farrington's screening method: 60% of cases vaccinated, 90% coverage -> 1 - (0.6/0.4)(0.1/0.9) = 5/6.
    screening = compute("vaccine_effectiveness", {"design": "screening", "cases_vaccinated": 60,
                                                  "cases_unvaccinated": 40, "coverage": 0.9})
    assert close(screening.get("ve").value, 5 / 6)

    measles = compute("herd_immunity", {"r0": 12, "ve": 0.95, "coverage": 0.9})
    assert close(measles.get("hit").value, 11 / 12)
    assert close(measles.get("critical_coverage").value, (11 / 12) / 0.95)
    assert close(measles.get("re").value, 12 * (1 - 0.9 * 0.95))

    growth = compute("growth", {"doubling_time": 3, "generation_mean": 5, "generation_sd": 2})
    r = math.log(2) / 3
    assert close(growth.get("r").value, r) and close(growth.get("daily_growth").value, 2 ** (1 / 3) - 1)
    assert close(growth.get("reproduction_number").value, (1 + r * 0.8) ** 6.25)  # Wallinga-Lipsitch, gamma
    assert close(compute("growth", {"growth_rate": r, "generation_mean": 5}).get("reproduction_number").value, 1 + 5 * r)
    assert close(compute("growth", {"growth_rate": r, "generation_mean": 5, "generation_sd": 0})
                 .get("reproduction_number").value, math.exp(5 * r))
    counts = compute("growth", {"count_start": 100, "count_end": 400, "interval": 6})
    assert close(counts.get("doubling_time").value, 3.0)


def test_sir_and_seir_final_size_and_peak():
    sir = compute("compartmental", {"r0": 2, "infectious_period": 5})
    # Final size z solves z = 1 - exp(-R0 z): 0.79681 for R0 = 2.
    z = 0.5
    for _ in range(200):
        z = 1 - math.exp(-2 * z)
    assert abs(sir.get("final_size").value - z) < 1e-4
    assert abs(sir.get("attack_rate").value - sir.get("final_size").value) < 1e-4  # the simulation agrees
    assert abs(sir.get("peak_prevalence").value - (1 - 0.5 - math.log(2) / 2)) < 2e-4  # analytic SIR peak
    seir = compute("compartmental", {"model": "SEIR", "r0": 2, "infectious_period": 5, "latent_period": 3})
    assert abs(seir.get("final_size").value - z) < 1e-4  # the latent period does not change the final size
    assert seir.get("peak_day").value > sir.get("peak_day").value  # ... but delays the peak
    assert len(sir.series["day"]) == 366 and len(sir.table["rows"]) <= 54


def test_rates_smr_standardization_and_proportions_match_scipy(scipy):
    _, stats = scipy
    rates = compute("rates", {"cases_exposed": 30, "person_time_exposed": 1000, "cases_unexposed": 15,
                              "person_time_unexposed": 1200})
    exact = rates.get("rate_ratio_exact")
    ci = stats.binomtest(30, 45).proportion_ci(method="exact")
    scale = 1200 / 1000
    assert close(exact.value, 30 / 1000 / (15 / 1200))
    assert close(exact.low, ci.low / (1 - ci.low) * scale, rel=1e-8)
    assert close(exact.high, ci.high / (1 - ci.high) * scale, rel=1e-8)
    assert close(rates.get("exact").p, stats.binomtest(30, 45, 1000 / 2200).pvalue, rel=1e-8)

    smr = compute("smr", {"observed": 30, "expected": 20})
    assert close(smr.get("smr").value, 1.5)
    assert close(smr.get("smr").low, stats.chi2.ppf(0.025, 60) / 2 / 20, rel=1e-8)
    assert close(smr.get("smr").high, stats.chi2.ppf(0.975, 62) / 2 / 20, rel=1e-8)
    assert close(smr.get("poisson").p, _r_two_sided(lambda k: stats.poisson.pmf(k, 20), 30, range(200)), rel=1e-8)
    by_strata = compute("smr", {"observed": 30, "person_time": [10000, 5000], "reference_rates": [100, 200],
                                "per": 100000})
    assert close(by_strata.get("smr").value, 30 / (10 + 10))

    cases, pts, std = [10, 30, 60], [10000, 8000, 5000], [50000, 30000, 20000]
    dsr = compute("direct_standardization", {"cases": cases, "person_time": pts, "standard_population": std,
                                             "per": 100000})
    w = [s / sum(std) for s in std]
    rate = sum(wi * d / n for wi, d, n in zip(w, cases, pts))
    var = sum((wi / n) ** 2 * d for wi, d, n in zip(w, cases, pts))
    wm = max(wi / n for wi, n in zip(w, pts))
    e = dsr.get("adjusted_rate")
    assert close(e.value, rate * 1e5)
    assert close(e.low, stats.gamma.ppf(0.025, rate ** 2 / var, scale=var / rate) * 1e5, rel=1e-8)  # epitools
    assert close(e.high, stats.gamma.ppf(0.975, (rate + wm) ** 2 / (var + wm ** 2),
                                         scale=(var + wm ** 2) / (rate + wm)) * 1e5, rel=1e-8)

    prop = compute("proportion", {"events": 12, "total": 40, "confidence": "90%"})
    for key, method in (("wilson", "wilson"), ("exact", "exact")):
        ci = stats.binomtest(12, 40).proportion_ci(confidence_level=0.9, method=method)
        assert close(prop.get(key).low, ci.low, rel=1e-8) and close(prop.get(key).high, ci.high, rel=1e-8)
    assert "90% CI" in prop.lines()[0]


def test_diagnostic_accuracy():
    calc = compute("diagnostic", {"tp": 90, "fp": 10, "fn": 10, "tn": 90, "prevalence": "5%"})
    values = {e.key: e.value for e in calc.estimates}
    assert values["sensitivity"] == values["specificity"] == 0.9
    assert close(values["lr_positive"], 9) and close(values["lr_negative"], 1 / 9) and close(values["dor"], 81)
    assert close(values["ppv_at"], 0.045 / (0.045 + 0.095))  # Bayes at the stated prevalence
    no_fp = compute("diagnostic", {"tp": 45, "fp": 0, "fn": 5, "tn": 50})
    assert no_fp.get("specificity").value == 1.0 and no_fp.get("specificity").high == 1.0
    keys = {e.key for e in no_fp.estimates}
    assert "lr_positive" not in keys and "dor" not in keys  # left out, and the result says why
    assert any("positive likelihood ratio is not estimable" in n for n in no_fp.notes)
    assert any("diagnostic odds ratio is not estimable" in n for n in no_fp.notes)


def test_zero_cells_and_edge_cases_are_explained():
    zero = compute("two_by_two", {"a": 0, "b": 20, "c": 5, "d": 15})
    assert any("zero" in w.lower() for w in zero.warnings)
    assert zero.get("odds_ratio_exact").value == 0.0
    assert all(math.isfinite(zero.get(k).value) for k in ("risk_ratio", "odds_ratio"))  # Haldane-corrected
    common = compute("two_by_two", {"a": 40, "b": 60, "c": 20, "d": 80, "design": "case-control"})
    assert "risk_ratio" not in {e.key for e in common.estimates}  # risks are not estimable in a case-control study
    with pytest.raises(AnalysisError):
        compute("rates", {"cases_exposed": 3, "person_time_exposed": 100, "cases_unexposed": 0,
                          "person_time_unexposed": 100})
    flat = compute("compartmental", {"r0": 0.8, "infectious_period": 5})
    assert flat.warnings


# ============================================================================ the shipped code reproduces the numbers
CASES = [
    ("two_by_two", {"a": 30, "b": 70, "c": 15, "d": 85}),
    ("two_by_two", {"a": 0, "b": 20, "c": 5, "d": 15}),
    ("two_by_two", {"a": 40, "b": 60, "c": 20, "d": 80, "design": "case-control"}),
    ("two_by_two", {"a": 12, "b": 88, "c": 30, "d": 270, "design": "cross-sectional", "confidence": 0.9}),
    ("stratified", {"strata": "10 20 15 55; 25 30 12 33; 8 12 9 40", "labels": "young, middle, old"}),
    ("stratified", {"strata": [[40, 60, 20, 80], [15, 35, 10, 40]], "design": "case-control"}),
    ("rates", {"cases_exposed": 30, "person_time_exposed": 1000, "cases_unexposed": 15,
               "person_time_unexposed": 1200, "per": 1000, "time_unit": "person-years"}),
    ("rates", {"cases_exposed": 0, "person_time_exposed": 500, "cases_unexposed": 6, "person_time_unexposed": 800}),
    ("proportion", {"events": 12, "total": 40}),
    ("proportion", {"events": 0, "total": 25, "confidence": "99%"}),
    ("diagnostic", {"tp": 90, "fp": 10, "fn": 10, "tn": 90, "prevalence": 0.05}),
    ("diagnostic", {"tp": 45, "fp": 0, "fn": 5, "tn": 50}),
    ("smr", {"observed": 30, "expected": 20}),
    ("smr", {"observed": 7, "person_time": [1200, 800, 400], "reference_rates": [50, 150, 400], "per": 100000,
             "labels": "40-49, 50-59, 60-69"}),
    ("direct_standardization", {"cases": [10, 30, 60], "person_time": [10000, 8000, 5000],
                                "standard_population": [50000, 30000, 20000], "per": 100000}),
    ("sample_size", {"design": "two-proportions", "p1": 0.2, "p2": 0.1}),
    ("sample_size", {"design": "two-proportions", "p0": 0.1, "odds_ratio": 2.5, "ratio": 2, "power": "90%"}),
    ("sample_size", {"design": "proportion", "p": 0.3, "margin": 0.04, "population": 5000, "deff": 1.5}),
    ("sample_size", {"design": "two-means", "sd": 10, "difference": 5}),
    ("vaccine_effectiveness", {"cases_vaccinated": 10, "cases_unvaccinated": 50, "population_vaccinated": 1000,
                               "population_unvaccinated": 1000}),
    ("vaccine_effectiveness", {"design": "person-time", "cases_vaccinated": 12, "cases_unvaccinated": 40,
                               "person_time_vaccinated": 5200, "person_time_unvaccinated": 4100}),
    ("vaccine_effectiveness", {"design": "case-control", "cases_vaccinated": 20, "cases_unvaccinated": 80,
                               "controls_vaccinated": 60, "controls_unvaccinated": 40}),
    ("vaccine_effectiveness", {"design": "test-negative", "cases_vaccinated": 35, "cases_unvaccinated": 90,
                               "controls_vaccinated": 210, "controls_unvaccinated": 160}),
    ("vaccine_effectiveness", {"design": "screening", "cases_vaccinated": 60, "cases_unvaccinated": 40,
                               "coverage": 0.9}),
    ("herd_immunity", {"r0": 12, "ve": 0.95, "coverage": 0.9, "prior_immunity": 0.2}),
    ("growth", {"count_start": 120, "count_end": 380, "interval": 7, "generation_mean": 5.2, "generation_sd": 1.7}),
    ("growth", {"growth_rate": -0.05, "generation_mean": 5}),
    ("compartmental", {"r0": 2.5, "infectious_period": 7}),
    ("compartmental", {"model": "SEIR", "r0": 3, "infectious_period": 5, "latent_period": 4, "population": 50000,
                       "initial_immune": 0.1, "days": 200}),
]


def _ids(case):
    return case[0]


def _run_python(code: str) -> list[str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        exec(compile(code, "<synapse-generated>", "exec"), {"__name__": "__main__"})  # noqa: S102 - our own code
    return [line.strip() for line in out.getvalue().splitlines() if line.strip()]


@pytest.mark.parametrize("calculator, inputs", CASES, ids=[_ids(c) for c in CASES])
def test_generated_python_reproduces_every_result(calculator, inputs, scipy):
    calc = compute(calculator, inputs)
    assert calc.code_lines(), "every calculation should have reproducible lines"
    assert sorted(_run_python(calc.python)) == sorted(calc.code_lines())


@pytest.mark.skipif(shutil.which("Rscript") is None, reason="R is not installed")
@pytest.mark.parametrize("calculator, inputs", CASES, ids=[_ids(c) for c in CASES])
def test_generated_r_reproduces_every_result(calculator, inputs, tmp_path):
    calc = compute(calculator, inputs)
    script = tmp_path / "analysis.R"
    script.write_text(calc.r, encoding="utf-8")
    run = subprocess.run(["Rscript", "--vanilla", str(script)], capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    printed = [line.strip() for line in run.stdout.splitlines() if line.strip()]
    assert sorted(printed) == sorted(calc.code_lines())


def test_every_calculator_is_covered_by_the_reproduction_cases():
    assert {c for c, _ in CASES} == set(CALCULATORS)


# ============================================================================ validation
def test_inputs_are_validated_with_explanations():
    with pytest.raises(AnalysisError, match="Unknown input"):
        compute("two_by_two", {"a": 1, "b": 2, "c": 3, "d": 4, "e": 5})
    with pytest.raises(AnalysisError, match="d"):
        compute("two_by_two", {"a": 1, "b": 2, "c": 3})
    with pytest.raises(AnalysisError):
        compute("two_by_two", {"a": -1, "b": 2, "c": 3, "d": 4})
    with pytest.raises(AnalysisError):
        compute("two_by_two", {"a": 2.5, "b": 2, "c": 3, "d": 4})
    with pytest.raises(AnalysisError):
        compute("two_by_two", {"a": 10 ** 13, "b": 2, "c": 3, "d": 4})
    with pytest.raises(AnalysisError, match="number"):
        compute("proportion", {"events": "x", "total": 10})
    with pytest.raises(AnalysisError):
        compute("proportion", {"events": 3, "total": 10, "confidence": 150})
    with pytest.raises(AnalysisError, match="coverage"):
        compute("vaccine_effectiveness", {"design": "screening", "cases_vaccinated": 1, "cases_unvaccinated": 2})
    with pytest.raises(AnalysisError, match="four counts"):
        compute("stratified", {"strata": "1 2 3; 4 5 6 7"})
    with pytest.raises(LookupError, match="Available"):
        get("t_test_of_vibes")
    assert compute("two_by_two", {"a": 1, "b": 2, "c": 3, "d": 4, "design": "Case_Control"}).inputs["design"] \
        == "case-control"
    assert compute("proportion", {"events": 3, "total": 10, "confidence": "95%"}).confidence == 0.95
    assert compute("herd_immunity", {"r0": 3, "ve": "90%"}).inputs["ve"] == 0.9
    assert get("two-by-two").key == "two_by_two"


# ============================================================================ notes, re-runs, API, CLI, MCP
def _links_from(app, note_id: str) -> set[str]:
    return {r["dst_name"] for r in app.db.query("SELECT dst_name FROM links WHERE src_id = ?", (note_id,))}


def test_saved_analysis_note_and_rerun(app):
    write_note(app, "01 - Knowledge/Mantel-Haenszel method.md",
               "---\ntype: concept\ndomain: biostatistics\n---\n# Mantel-Haenszel method\n\nPooled stratified estimates.\n")
    app.refresh_index()
    project = app.projects.create("Dengue cohort study")
    calc = app.analysis.compute("stratified", {"strata": "10 20 15 55; 25 30 12 33", "labels": "young, old"})
    saved = app.analysis.save(calc, title="ADE stratified by age", question="Is the ADE association confounded by age?",
                              project="Dengue cohort study")
    path = app.fs.root / saved["path"]
    assert saved["path"].startswith("02 - Research/Analyses/")
    note = parse_note(path.read_text(encoding="utf-8"), saved["path"])
    fm = note.frontmatter
    assert fm["type"] == "analysis" and fm["status"] == "computed" and fm["calculator"] == "stratified"
    assert fm["inputs"]["strata"] == [[10, 20, 15, 55], [25, 30, 12, 33]]
    assert len(fm["results"]["mh_or"]) == 3 and "cmh_p" in fm["results"]
    assert fm["projects"] and "Dengue cohort study" in fm["projects"][0]
    body = note.body
    for part in ("Computed by SYNAPSE", "## Question", "Is the ADE association confounded by age?", "## Results",
                 "## Method", "$$", "## Assumptions", "## Reproducible code", "```python", "```r", "## References"):
        assert part in body, part
    links = _links_from(app, saved["id"])
    assert "Mantel-Haenszel method" in links and "Dengue cohort study" in links
    assert app.notes.get_row(project["id"])["title"] == "Dengue cohort study"

    # R list indexing such as g[[2]] sits inside the code blocks; it must never become a link to a note "2".
    rates = app.analysis.save(app.analysis.compute("rates", {"cases_exposed": 30, "person_time_exposed": 1000,
                                                             "cases_unexposed": 15, "person_time_unexposed": 1200}),
                              title="Dengue incidence by exposure")
    assert "g[[2]]" in (app.fs.root / rates["path"]).read_text(encoding="utf-8")
    assert not any(re.fullmatch(r"\d+", name) for name in _links_from(app, rates["id"]))

    again = app.analysis.rerun("ADE stratified by age")
    assert again["changed"] is False and again["method_version"] == 1
    assert app.analysis.rerun(f"[[{saved['title']}]]")["changed"] is False

    # The user corrects a count in Obsidian; a re-run shows exactly what moved.
    doc = NoteDocument.from_text(path.read_text(encoding="utf-8"))
    inputs = dict(doc.frontmatter["inputs"])
    inputs["strata"] = [[12, 18, 15, 55], [25, 30, 12, 33]]
    doc.set_fm("inputs", inputs)
    path.write_text(doc.render(), encoding="utf-8")
    app.refresh_index()
    edited = app.analysis.rerun(saved["id"])
    assert edited["changed"] is True
    assert "mh_or" in {d["result"] for d in edited["differences"]}

    with pytest.raises(AnalysisError, match="not a saved analysis"):
        app.analysis.rerun("Mantel-Haenszel method")
    with pytest.raises(LookupError):
        app.analysis.save(calc, project="No such project")


@pytest.fixture()
def api(app, tmp_path):
    from fastapi.testclient import TestClient

    from synapse_os.server.app import create_app
    from tests.test_server import BASE

    return TestClient(create_app(app, static_dir=tmp_path / "no-interface"), base_url=BASE)


def test_analysis_api_scopes_and_errors(api, app):
    from tests.test_server import CSRF, pair

    reader = {**pair(api, scopes=["read"], name="Phone (read only)"), **CSRF}
    writer = {**pair(api, scopes=["read", "write"], name="Desktop"), **CSRF}
    listed = api.get("/api/analysis/calculators", headers=reader)
    assert listed.status_code == 200 and {c["key"] for c in listed.json()["calculators"]} == set(CALCULATORS)
    body = {"inputs": {"a": 30, "b": 70, "c": 15, "d": 85}}
    r = api.post("/api/analysis/two_by_two", json=body, headers=reader)
    assert r.status_code == 200, r.text
    calc = r.json()["calculation"]
    assert calc["lines"][2].startswith("Risk ratio (RR) = 2 (95% CI 1.149 to 3.482)")
    assert "import" in calc["python"] and "sprintf" in calc["r"]
    assert api.post("/api/analysis/two_by_two", json={**body, "save": True}, headers=reader).status_code == 403
    saved = api.post("/api/analysis/two_by_two", json={**body, "save": True, "title": "RR from the API"},
                     headers=writer)
    assert saved.status_code == 200, saved.text
    assert saved.json()["note"]["path"].endswith("RR from the API.md")
    rerun = api.post("/api/analysis/rerun", json={"note": "RR from the API"}, headers=reader)
    assert rerun.status_code == 200 and rerun.json()["changed"] is False
    assert api.post("/api/analysis/no_such_thing", json=body, headers=reader).status_code == 404
    bad = api.post("/api/analysis/two_by_two", json={"inputs": {"a": "lots"}}, headers=reader)
    assert bad.status_code == 400 and "(a) must be a number" in bad.json()["error"]
    huge = api.post("/api/analysis/stratified", json={"inputs": {"strata": "1 2 3 4;" * 30000}}, headers=reader)
    assert huge.status_code == 413
    assert api.post("/api/analysis/two_by_two", json=body).status_code in (401, 403)  # no device token
    audit = app.db.query("SELECT actor, action FROM audit_log WHERE action = 'analysis-saved'")
    assert [(a["actor"], a["action"]) for a in audit] == [("device:Desktop", "analysis-saved")]


def test_calc_cli(app, capsys):
    from synapse_os.cli import main
    from synapse_os.config import save_config

    assert main(["calc"]) == 0
    assert "two_by_two" in capsys.readouterr().out
    assert main(["calc", "show", "vaccine_effectiveness"]) == 0
    assert "coverage" in capsys.readouterr().out
    assert main(["calc", "two_by_two", "a=30", "b=70", "c=15", "d=85"]) == 0
    out = capsys.readouterr().out
    assert "Risk ratio (RR) = 2 (95% CI 1.149 to 3.482)" in out and "no AI" in out
    assert main(["calc", "stratified", "strata=10 20 15 55; 25 30 12 33", "labels=young, old", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["calculator"] == "stratified" and data["table"]["rows"][1][0] == "old"
    assert main(["calc", "proportion", "events=3", "total=10", "--code", "r"]) == 0
    assert "sprintf" in capsys.readouterr().out
    assert main(["calc", "proportion", "events=x", "total=10"]) == 1
    assert "Cannot calculate" in capsys.readouterr().err
    assert main(["calc", "nonsense"]) == 1

    save_config(app.paths, app.config)
    home = str(app.paths.home)
    assert main(["--home", home, "calc", "two_by_two", "a=30", "b=70", "c=15", "d=85", "--save",
                 "--title", "RR from the CLI"]) == 0
    assert "Saved to the vault" in capsys.readouterr().out
    assert main(["--home", home, "calc", "rerun", "RR from the CLI"]) == 0
    assert "re-run gives the stored results" in capsys.readouterr().out


def test_mcp_calculator_tools(app):
    t = SynapseTools(app)
    catalog = t.calculators()
    assert all(key in catalog for key in CALCULATORS) and "design* " not in catalog
    detail = t.calculators("vaccine_effectiveness")
    assert "coverage*" in detail and "for design screening" in detail
    with pytest.raises(ToolError, match="Available"):
        t.calculators("nope")
    text = t.calculate("two_by_two", {"a": 30, "b": 70, "c": 15, "d": 85})
    assert "Risk ratio (RR) = 2 (95% CI 1.149 to 3.482)" in text and "not from a model" in text
    assert "```python" not in text
    assert "```python" in t.calculate("proportion", {"events": 3, "total": 10}, code="python")
    assert "```r" in t.calculate("proportion", {"events": 3, "total": 10}, code="both")
    with pytest.raises(ToolError, match="Cannot calculate"):
        t.calculate("two_by_two", {"a": 30})
    with pytest.raises(ToolError, match="code must be"):
        t.calculate("proportion", {"events": 3, "total": 10}, code="fortran")
    read_only = SynapseTools(app, allow_writes=False)
    with pytest.raises(ToolError, match="turned off"):
        read_only.save_analysis("proportion", {"events": 3, "total": 10})
    with pytest.raises(ToolError, match="No project"):
        t.save_analysis("proportion", {"events": 3, "total": 10}, project="Missing")
    saved = t.save_analysis("proportion", {"events": 3, "total": 10}, title="Seroprevalence pilot",
                            question="What share of the pilot sample was seropositive?")
    assert "Saved to the vault" in saved and "Seroprevalence pilot" in saved
    row = app.notes.find_by_name("Seroprevalence pilot")
    assert row["type"] == "analysis"
    audit = app.db.query("SELECT actor FROM audit_log WHERE action = 'analysis-saved'")
    assert [a["actor"] for a in audit] == ["mcp:claude"]

    async def main():
        from mcp import Client

        async with Client(build_server(app)) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert tools["calculate"].annotations.read_only_hint is True
            assert tools["list_calculators"].annotations.read_only_hint is True
            assert tools["save_analysis"].annotations.read_only_hint is False
            result = await client.call_tool("calculate", {"calculator": "herd_immunity", "inputs": {"r0": 12}})
            assert "91.67%" in result.content[0].text
            refused = await client.call_tool("calculate", {"calculator": "herd_immunity", "inputs": {"r0": -1}})
            assert refused.content[0].text.startswith("Refused:")

    asyncio.run(main())


# ============================================================================ pointing questions at calculators
@pytest.mark.parametrize("question, expected", [
    ("What is the risk ratio if 30 of 100 exposed and 15 of 100 unexposed got sick?", ["two_by_two"]),
    ("Does age confound the association? Use Mantel-Haenszel", ["stratified"]),
    ("How many participants do I need to detect 20% versus 10%?", ["sample_size"]),
    ("Sensitivity and specificity of the NS1 rapid test", ["diagnostic"]),
    ("Calculate vaccine effectiveness from a test-negative design", ["vaccine_effectiveness"]),
    ("What is the herd immunity threshold for measles?", ["herd_immunity"]),
    ("Explain an SEIR model for dengue with R0 of 3", ["compartmental"]),
    ("Seroprevalence was 12 of 40; what is the 95% confidence interval?", ["proportion"]),
    ("Age-adjusted incidence per 100,000 person-years", ["rates", "direct_standardization"]),
    ("What makes antibody-dependent enhancement dangerous in dengue?", []),
    ("Sir Isaac Newton and gravity", []),
    ("Run a sensitivity analysis on my cohort", []),
])
def test_questions_are_matched_to_calculators(question, expected):
    from synapse_os.analysis.match import match

    assert [c.key for c in match(question)] == expected


RR_QUESTION = "What is the risk ratio if 30 of 100 exposed and 15 of 100 unexposed developed severe dengue?"


@pytest.mark.usefixtures("research")
def test_calculator_hint_reaches_the_model(app, request):
    server = request.getfixturevalue("ollama")
    res = app.assistant.ask(RR_QUESTION, research=False)
    assert res["provider"]["provider"] == "ollama"
    assert [c["key"] for c in res["calculators"]] == ["two_by_two"]
    prompts = [body["messages"][-1]["content"] for path, body in server.requests
               if path == "/api/chat" and not body.get("format")]
    assert any("SYNAPSE CALCULATORS THAT FIT THIS QUESTION" in p and "synapse calc two_by_two" in p
               and "Do not compute effect estimates" in p for p in prompts)


def test_calculators_are_offered_when_no_model_is_available(app):
    res = app.assistant.ask(RR_QUESTION, research=False)
    assert res["provider"]["provider"] == "extractive"
    assert res["answer"].startswith("**Calculators for this question**")
    assert "synapse calc two_by_two" in res["answer"]
    plain = app.assistant.ask("What makes antibody-dependent enhancement dangerous in dengue?", research=False)
    assert plain["calculators"] == [] and "Calculators for this question" not in plain["answer"]


def test_mcp_recall_points_to_the_calculator(app):
    t = SynapseTools(app)
    recalled = t.recall(RR_QUESTION)
    assert "## Calculators that fit this question" in recalled and "two_by_two" in recalled
    assert "Calculators" not in t.recall("Who was Sir Isaac Newton?")
