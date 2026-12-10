"""Distribution functions and exact intervals for the epidemiology calculators.

Pure Python (standard library only), so the calculators install everywhere without compiled
numeric packages. Every function here is cross-checked against SciPy and statsmodels in
``tests/test_epi.py``; the exact tests follow the conventions of R's ``binom.test``,
``poisson.test`` and ``fisher.test`` so results can be reproduced there.
"""

from __future__ import annotations

import math
from statistics import NormalDist

_NORMAL = NormalDist()
_TINY = 1e-300
_EPS = 1e-15
# R's tolerance when collecting outcomes "at most as likely as the observed one".
_REL_ERR = 1 + 1e-7


# ---------------------------------------------------------------------------- normal / chi-square
def z_value(confidence: float) -> float:
    """Two-sided standard normal critical value (1.959964 for 95%)."""
    return _NORMAL.inv_cdf(0.5 + confidence / 2)


def normal_quantile(p: float) -> float:
    return _NORMAL.inv_cdf(p)


def normal_two_sided_p(z: float) -> float:
    return math.erfc(abs(z) / math.sqrt(2))


def chi2_sf(x: float, df: float) -> float:
    """Upper tail probability of the chi-square distribution."""
    if x <= 0:
        return 1.0
    if df == 1:
        return math.erfc(math.sqrt(x / 2))
    return gammaincc(df / 2, x / 2)


def chi2_quantile(p: float, df: float) -> float:
    return 2 * gamma_quantile(p, df / 2)


# ---------------------------------------------------------------------------- incomplete gamma
def gammainc(a: float, x: float) -> float:
    """Regularized lower incomplete gamma function P(a, x)."""
    if x <= 0:
        return 0.0
    if x < a + 1:
        return _gamma_series(a, x)
    return 1.0 - _gamma_fraction(a, x)


def gammaincc(a: float, x: float) -> float:
    """Regularized upper incomplete gamma function Q(a, x) = 1 - P(a, x)."""
    if x <= 0:
        return 1.0
    if x < a + 1:
        return 1.0 - _gamma_series(a, x)
    return _gamma_fraction(a, x)


def _gamma_series(a: float, x: float) -> float:
    ap = a
    term = total = 1.0 / a
    for _ in range(1_000_000):
        ap += 1
        term *= x / ap
        total += term
        if abs(term) < abs(total) * _EPS:
            break
    return total * math.exp(-x + a * math.log(x) - math.lgamma(a))


def _gamma_fraction(a: float, x: float) -> float:
    # Modified Lentz evaluation of the continued fraction for Q(a, x).
    b = x + 1 - a
    c = 1 / _TINY
    d = 1 / b
    h = d
    for i in range(1, 1_000_000):
        an = -i * (i - a)
        b += 2
        d = an * d + b
        d = _TINY if abs(d) < _TINY else d
        c = b + an / c
        c = _TINY if abs(c) < _TINY else c
        d = 1 / d
        delta = d * c
        h *= delta
        if abs(delta - 1) <= _EPS:
            break
    return math.exp(-x + a * math.log(x) - math.lgamma(a)) * h


def gamma_quantile(p: float, shape: float) -> float:
    """x such that P(shape, x) = p (unit scale)."""
    if p <= 0:
        return 0.0
    if p >= 1:
        return math.inf
    hi = max(1.0, shape + 10 * math.sqrt(shape) + 10)
    while gammainc(shape, hi) < p:
        hi *= 2
    return _bisect(lambda x: gammainc(shape, x), 0.0, hi, p)


# ---------------------------------------------------------------------------- incomplete beta
def betainc(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta function I_x(a, b)."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                     + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1) / (a + b + 2):
        return front * _beta_fraction(a, b, x) / a
    return 1.0 - front * _beta_fraction(b, a, 1 - x) / b


def _beta_fraction(a: float, b: float, x: float) -> float:
    qab, qap, qam = a + b, a + 1, a - 1
    c = 1.0
    d = 1 - qab * x / qap
    d = 1 / (_TINY if abs(d) < _TINY else d)
    h = d
    for m in range(1, 1_000_000):
        m2 = 2 * m
        for aa in (m * (b - m) * x / ((qam + m2) * (a + m2)),
                   -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))):
            d = 1 + aa * d
            d = 1 / (_TINY if abs(d) < _TINY else d)
            c = 1 + aa / c
            c = _TINY if abs(c) < _TINY else c
            delta = d * c
            h *= delta
        if abs(delta - 1) <= _EPS:
            break
    return h


def beta_quantile(p: float, a: float, b: float) -> float:
    if p <= 0:
        return 0.0
    if p >= 1:
        return 1.0
    return _bisect(lambda x: betainc(a, b, x), 0.0, 1.0, p)


def _bisect(f, lo: float, hi: float, target: float) -> float:
    """Root of an increasing function f(x) = target on [lo, hi], to full double precision."""
    for _ in range(2000):
        mid = (lo + hi) / 2
        if mid in (lo, hi):
            break
        if f(mid) < target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# ---------------------------------------------------------------------------- binomial
def binom_logpmf(k: int, n: int, p: float) -> float:
    if p == 0:
        return 0.0 if k == 0 else -math.inf
    if p == 1:
        return 0.0 if k == n else -math.inf
    return (math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)
            + k * math.log(p) + (n - k) * math.log1p(-p))


def binom_cdf(k: int, n: int, p: float) -> float:
    """P(X <= k)."""
    if k < 0:
        return 0.0
    if k >= n:
        return 1.0
    return betainc(n - k, k + 1, 1 - p)


def binom_sf(k: int, n: int, p: float) -> float:
    """P(X > k)."""
    if k < 0:
        return 1.0
    if k >= n:
        return 0.0
    return betainc(k + 1, n - k, p)


def _count_tail(start: int, end: int, logpmf, limit: float, decreasing: bool) -> int:
    """How many i in [start, end] have logpmf(i) <= limit, for a pmf that is monotone on that
    range (true on either side of the mean of a binomial or Poisson distribution)."""
    if start > end:
        return 0
    lo, hi = start, end + 1
    while lo < hi:
        mid = (lo + hi) // 2
        below = logpmf(mid) <= limit
        if below == decreasing:
            hi = mid
        else:
            lo = mid + 1
    return end + 1 - lo if decreasing else lo - start


def binom_test_two_sided(x: int, n: int, p: float) -> float:
    """Exact two-sided binomial test p-value, summing outcomes no more likely than the observed
    one (the method of R's ``binom.test`` and SciPy's ``binomtest``)."""
    if p == 0:
        return float(x == 0)
    if p == 1:
        return float(x == n)
    m = n * p
    if x == m:
        return 1.0
    limit = binom_logpmf(x, n, p) + math.log(_REL_ERR)
    pmf = lambda i: binom_logpmf(i, n, p)  # noqa: E731
    if x < m:
        y = _count_tail(math.ceil(m), n, pmf, limit, decreasing=True)
        return min(1.0, binom_cdf(x, n, p) + binom_sf(n - y, n, p))
    y = _count_tail(0, math.floor(m), pmf, limit, decreasing=False)
    return min(1.0, binom_cdf(y - 1, n, p) + binom_sf(x - 1, n, p))


def wilson_interval(x: int, n: int, confidence: float) -> tuple[float, float]:
    z = z_value(confidence)
    p = x / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def clopper_pearson(x: int, n: int, confidence: float) -> tuple[float, float]:
    alpha = 1 - confidence
    low = 0.0 if x == 0 else beta_quantile(alpha / 2, x, n - x + 1)
    high = 1.0 if x == n else beta_quantile(1 - alpha / 2, x + 1, n - x)
    return low, high


# ---------------------------------------------------------------------------- Poisson
def poisson_logpmf(k: int, mu: float) -> float:
    if mu == 0:
        return 0.0 if k == 0 else -math.inf
    return k * math.log(mu) - mu - math.lgamma(k + 1)


def poisson_cdf(k: int, mu: float) -> float:
    """P(X <= k)."""
    if k < 0:
        return 0.0
    return gammaincc(k + 1, mu)


def poisson_sf(k: int, mu: float) -> float:
    """P(X > k)."""
    if k < 0:
        return 1.0
    return gammainc(k + 1, mu)


def poisson_exact_interval(k: int, confidence: float) -> tuple[float, float]:
    """Exact (Garwood) interval for a Poisson count."""
    alpha = 1 - confidence
    low = 0.0 if k == 0 else gamma_quantile(alpha / 2, k)
    return low, gamma_quantile(1 - alpha / 2, k + 1)


def poisson_test_two_sided(x: int, mu: float) -> float:
    """Exact two-sided test of a Poisson count against expectation ``mu`` (R's ``poisson.test``)."""
    if mu == 0:
        return float(x == 0)
    if x == mu:
        return 1.0
    d = poisson_logpmf(x, mu)
    limit = d + math.log(_REL_ERR)
    pmf = lambda i: poisson_logpmf(i, mu)  # noqa: E731
    if x < mu:
        upper = math.ceil(2 * mu - x)
        while poisson_logpmf(upper, mu) > d:
            upper *= 2
        y = _count_tail(math.ceil(mu), upper, pmf, limit, decreasing=True)
        return min(1.0, poisson_cdf(x, mu) + poisson_sf(upper - y, mu))
    y = _count_tail(0, math.floor(mu), pmf, limit, decreasing=False)
    return min(1.0, poisson_cdf(y - 1, mu) + poisson_sf(x - 1, mu))


# ---------------------------------------------------------------------------- 2x2 exact inference
def _log_choose(n: int, k: int) -> float:
    return math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)


def _logsumexp(values: list[float]) -> float:
    top = max(values)
    if top == -math.inf:
        return top
    return top + math.log(sum(math.exp(v - top) for v in values))


class ConditionalTable:
    """Distribution of cell ``a`` of a 2x2 table [[a, b], [c, d]] given all four margins:
    hypergeometric under the null, Fisher's noncentral hypergeometric for odds ratio psi."""

    #: Above this many possible values of ``a`` the root searches are skipped (too slow, and
    #: the asymptotic interval is adequate at that size).
    MAX_SUPPORT_FOR_ESTIMATION = 5000

    def __init__(self, a: int, b: int, c: int, d: int):
        n1, n0, m1 = a + b, c + d, a + c
        self.x = a
        self.lo = max(0, m1 - n0)
        self.hi = min(n1, m1)
        self.support = range(self.lo, self.hi + 1)
        self.base = [_log_choose(n1, k) + _log_choose(n0, m1 - k) for k in self.support]

    @property
    def estimable(self) -> bool:
        return len(self.base) <= self.MAX_SUPPORT_FOR_ESTIMATION

    def _logw(self, log_psi: float) -> tuple[list[float], float]:
        logw = [b + k * log_psi for b, k in zip(self.base, self.support)]
        return logw, _logsumexp(logw)

    def fisher_p(self) -> float:
        """Two-sided p-value: probabilities of tables no more likely than the observed one."""
        logw, total = self._logw(0.0)
        observed = logw[self.x - self.lo]
        limit = observed + math.log(_REL_ERR)
        return min(1.0, sum(math.exp(v - total) for v in logw if v <= limit))

    def mean(self, log_psi: float) -> float:
        logw, total = self._logw(log_psi)
        return sum(k * math.exp(v - total) for k, v in zip(self.support, logw))

    def cdf(self, log_psi: float) -> float:
        """P(A <= x) under odds ratio exp(log_psi)."""
        logw, total = self._logw(log_psi)
        return math.exp(_logsumexp(logw[: self.x - self.lo + 1]) - total)

    def sf_inclusive(self, log_psi: float) -> float:
        """P(A >= x) under odds ratio exp(log_psi)."""
        logw, total = self._logw(log_psi)
        return math.exp(_logsumexp(logw[self.x - self.lo:]) - total)

    def conditional_mle(self) -> float:
        if self.x == self.lo:
            return 0.0
        if self.x == self.hi:
            return math.inf
        return math.exp(_solve_increasing(self.mean, self.x))

    def exact_interval(self, confidence: float) -> tuple[float, float]:
        alpha = (1 - confidence) / 2
        low = 0.0 if self.x == self.lo else math.exp(_solve_increasing(self.sf_inclusive, alpha))
        high = math.inf if self.x == self.hi else math.exp(
            _solve_increasing(lambda t: -self.cdf(t), -alpha))
        return low, high


def _solve_increasing(f, target: float, lo: float = -60.0, hi: float = 60.0) -> float:
    """Root of an increasing function of log(psi), by bisection to full precision."""
    for _ in range(400):
        mid = (lo + hi) / 2
        if mid in (lo, hi):
            break
        if f(mid) < target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2
