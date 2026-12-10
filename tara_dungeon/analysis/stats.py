"""Exact binomial confidence intervals and descriptive cost statistics.

Implemented with Python's standard math library so offline analysis stays light,
deterministic, and free of extra runtime dependencies.
"""

import math
import statistics
from typing import TypedDict


class ProportionInterval(TypedDict):
    k: int
    n: int
    rate: float | None
    ci_low: float | None
    ci_high: float | None


class MetricSummary(TypedDict):
    count: int
    missing: int
    total: float | None
    mean: float | None
    median: float | None
    min: float | None
    max: float | None


def _log_binom_pmf(j: int, n: int, p: float) -> float:
    return (
        math.lgamma(n + 1)
        - math.lgamma(j + 1)
        - math.lgamma(n - j + 1)
        + j * math.log(p)
        + (n - j) * math.log1p(-p)
    )


def _binom_tail_upper(k: int, n: int, p: float) -> float:
    if p <= 0.0:
        return 0.0 if k > 0 else 1.0
    if p >= 1.0:
        return 1.0
    return sum(math.exp(_log_binom_pmf(j, n, p)) for j in range(k, n + 1))


def _binom_tail_lower(k: int, n: int, p: float) -> float:
    if p <= 0.0:
        return 1.0
    if p >= 1.0:
        return 1.0 if k >= n else 0.0
    return sum(math.exp(_log_binom_pmf(j, n, p)) for j in range(0, k + 1))


def clopper_pearson(k: int, n: int, *, alpha: float = 0.05) -> tuple[float, float]:
    """Exact two-sided Clopper-Pearson confidence interval for k successes in n trials."""
    if n <= 0:
        raise ValueError("n must be positive")
    if k < 0 or k > n:
        raise ValueError(f"k={k} must lie in [0, {n}]")
    if not (0.0 < alpha < 1.0):
        raise ValueError("alpha must lie in (0, 1)")
    half = alpha / 2.0
    if k == 0:
        low = 0.0
    else:
        lo, hi = 0.0, 1.0
        for _ in range(80):
            mid = (lo + hi) / 2.0
            if _binom_tail_upper(k, n, mid) < half:
                lo = mid
            else:
                hi = mid
        low = (lo + hi) / 2.0
    if k == n:
        high = 1.0
    else:
        lo, hi = 0.0, 1.0
        for _ in range(80):
            mid = (lo + hi) / 2.0
            if _binom_tail_lower(k, n, mid) > half:
                lo = mid
            else:
                hi = mid
        high = (lo + hi) / 2.0
    return low, high


def proportion_ci(k: int, n: int, *, alpha: float = 0.05) -> ProportionInterval:
    """Summarize k/n with rate and exact Clopper-Pearson bounds (None when n == 0)."""
    if n == 0:
        return {"k": 0, "n": 0, "rate": None, "ci_low": None, "ci_high": None}
    low, high = clopper_pearson(k, n, alpha=alpha)
    return {
        "k": k,
        "n": n,
        "rate": round(k / n, 4),
        "ci_low": round(low, 4),
        "ci_high": round(high, 4),
    }


def metric_summary(values: list[float | int | None]) -> MetricSummary:
    """Descriptive summary over numeric values; preserves completeness when values are missing."""
    present = [float(v) for v in values if v is not None]
    missing = len(values) - len(present)
    if not present:
        return {
            "count": 0,
            "missing": missing,
            "total": None,
            "mean": None,
            "median": None,
            "min": None,
            "max": None,
        }
    return {
        "count": len(present),
        "missing": missing,
        "total": round(sum(present), 3) if missing == 0 else None,
        "mean": round(statistics.mean(present), 3),
        "median": round(statistics.median(present), 3),
        "min": round(min(present), 3),
        "max": round(max(present), 3),
    }
