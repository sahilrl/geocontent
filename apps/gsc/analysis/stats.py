"""
Upper-tail probabilities for the surge rules, in plain Python (math.lgamma, no scipy).

Tails are summed upward from the observed value in log space, so very small p-values (the ones
that matter after a multiple-testing correction) stay accurate instead of rounding to 0 or
losing precision in 1 − CDF.
"""

from math import exp, inf, lgamma, log, log1p

_REL_EPS = 1e-17     # stop once a term adds less than this fraction to the sum
_MAX_TERMS = 1_000_000


def _sum_log_terms(log_terms) -> float:
    """exp(logsumexp(log_terms)) for an iterable that stops itself."""
    terms = list(log_terms)
    if not terms:
        return 0.0
    m = max(terms)
    if m == -inf:
        return 0.0
    return exp(m) * sum(exp(t - m) for t in terms)


def count_tail(x: int, mean: float, dispersion: float = 1.0) -> float:
    """P(X ≥ x) for a count with this mean and variance `dispersion × mean`.

    dispersion = 1 is exactly Poisson. Above 1 it's a negative binomial with the same mean and
    the wider variance (r = mean / (dispersion − 1), success probability 1 / dispersion).
    """
    if x <= 0:
        return 1.0
    if mean <= 0:
        return 0.0
    if dispersion < 1:
        raise ValueError("dispersion must be at least 1")

    if dispersion == 1:
        log_mean = log(mean)

        def log_pmf(k):
            return k * log_mean - mean - lgamma(k + 1)
    else:
        r = mean / (dispersion - 1)
        log_p, log_q = -log(dispersion), log1p(-1 / dispersion)
        base = r * log_p - lgamma(r)

        def log_pmf(k):
            return base + lgamma(k + r) - lgamma(k + 1) + k * log_q

    def terms():
        total_rel, first = 0.0, None
        for i in range(_MAX_TERMS):
            k = x + i
            t = log_pmf(k)
            yield t
            if first is None:
                first = t
            total_rel += exp(t - first)
            past_mode = k > mean
            if past_mode and exp(t - first) < _REL_EPS * total_rel:
                return

    return min(1.0, _sum_log_terms(terms()))


def binom_tail(k: int, n: int, p: float) -> float:
    """P(X ≥ k) for X ~ Binomial(n, p)."""
    if k <= 0:
        return 1.0
    if k > n or p <= 0:
        return 0.0
    if p >= 1:
        return 1.0
    log_p, log_q = log(p), log1p(-p)
    head = lgamma(n + 1)
    return min(1.0, _sum_log_terms(
        head - lgamma(j + 1) - lgamma(n - j + 1) + j * log_p + (n - j) * log_q
        for j in range(k, n + 1)
    ))
