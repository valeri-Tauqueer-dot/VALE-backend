"""
VALE MARCO - Pattern Discovery

File:
    MARCO/engine/patterns.py

Purpose (MARCO architecture, section 3.5):
    Search a numeric series (or a pair of series) for trends, anomalies,
    change points, correlation, lead-lag and autocorrelation - and say how
    strong the evidence for each really is.

Rules this module follows:
    * A pattern is a source of HYPOTHESES, never proof. Every result states
      "association only, not causation" (or, for a trend, that it describes
      the series and does not explain it) and lists alternative explanations.
    * The data are whatever the caller supplies. MARCO does not invent or
      fetch series. The series themselves are unverified.
    * Every result carries a strength: STRONG / MODERATE / WEAK / INSUFFICIENT.
      INSUFFICIENT means "not enough data to judge"; WEAK with detected=False
      means "enough data, and no clear pattern". The thresholds are written
      next to the code that applies them.
    * Bad input (NaN, inf, text, None, or a magnitude above 1e50) is removed and
      REPORTED, never ignored silently. Input is capped at MAX_POINTS.
    * No randomness without a fixed seed: the same input always gives the same
      output.
"""

from __future__ import annotations

import math
import random
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .models import Strength, jsonable

MAX_POINTS = 5000
MAX_MAGNITUDE = 1e50      # larger values are removed (and reported): their squares could overflow
MIN_TREND = 8
MIN_ANOMALY = 8
MIN_CHANGE = 12
MIN_CORR = 8
MIN_LAGS = 20
MIN_ACF = 20
PERMUTATIONS = 500
SEED = 20260915

ASSOCIATION_NOTE = "association only, not causation"
GENERIC_ALTERNATIVES = [
    "a third factor drives both series",
    "the direction of influence is the reverse of what is assumed",
    "coincidence, or a shared trend or season",
    "a change in how the data are defined or measured",
]

_T95 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
        11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131, 16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093, 20: 2.086,
        21: 2.080, 22: 2.074, 23: 2.069, 24: 2.064, 25: 2.060, 26: 2.056, 27: 2.052, 28: 2.048, 29: 2.045, 30: 2.042}
_T95_TAIL = ((30, 2.042), (40, 2.021), (60, 2.000), (120, 1.980))


# ---------------------------------------------------------------------------
# small numeric helpers
# ---------------------------------------------------------------------------


def t_critical_95(df: int) -> float:
    """Two-sided 95% Student-t critical value (standard table, interpolated in 1/df beyond 30)."""

    if df < 1:
        return float("inf")
    if df <= 30:
        return _T95[df]
    if df >= 120:
        return 1.980 + (1.960 - 1.980) * (1 - 120.0 / df) if df < 10 ** 6 else 1.960
    for (d0, t0), (d1, t1) in zip(_T95_TAIL, _T95_TAIL[1:]):
        if d0 <= df <= d1:
            w = (1.0 / d0 - 1.0 / df) / (1.0 / d0 - 1.0 / d1)
            return t0 + w * (t1 - t0)
    return 1.960


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _mean(v: Sequence[float]) -> float:
    return math.fsum(v) / len(v)


def _stdev(v: Sequence[float]) -> float:
    if len(v) < 2:
        return 0.0
    m = _mean(v)
    return math.sqrt(math.fsum((x - m) ** 2 for x in v) / (len(v) - 1))


def _quantile(sorted_v: Sequence[float], q: float) -> float:
    if not sorted_v:
        return float("nan")
    pos = q * (len(sorted_v) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(sorted_v) - 1)
    return sorted_v[lo] + (pos - lo) * (sorted_v[hi] - sorted_v[lo])


def _median(v: Sequence[float]) -> float:
    return _quantile(sorted(v), 0.5)


def _pearson(x: Sequence[float], y: Sequence[float]) -> Optional[float]:
    n = len(x)
    if n < 2 or n != len(y):
        return None
    mx, my = _mean(x), _mean(y)
    sxx = math.fsum((a - mx) ** 2 for a in x)
    syy = math.fsum((b - my) ** 2 for b in y)
    if sxx <= 0 or syy <= 0:
        return None
    sxy = math.fsum((a - mx) * (b - my) for a, b in zip(x, y))
    return max(-1.0, min(1.0, sxy / math.sqrt(sxx * syy)))


def _ranks(v: Sequence[float]) -> List[float]:
    order = sorted(range(len(v)), key=lambda i: v[i])
    ranks = [0.0] * len(v)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
            j += 1
        average = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = average
        i = j + 1
    return ranks


def _fisher_ci(r: float, n: int) -> Optional[Tuple[float, float]]:
    if n <= 3 or abs(r) >= 1.0:
        return (r, r) if abs(r) >= 1.0 else None
    z = math.atanh(r)
    se = 1.0 / math.sqrt(n - 3)
    return math.tanh(z - 1.96 * se), math.tanh(z + 1.96 * se)


def _r(value: Optional[float], digits: int = 6) -> Optional[float]:
    return None if value is None or value != value or value in (float("inf"), float("-inf")) else round(value, digits)


# ---------------------------------------------------------------------------
# input cleaning
# ---------------------------------------------------------------------------


def _to_float(item: Any) -> Optional[float]:
    if isinstance(item, bool):
        return None
    if isinstance(item, (int, float)):
        value = float(item)
    elif isinstance(item, str):
        try:
            value = float(item.strip().replace(",", ""))
        except ValueError:
            return None
    else:
        return None
    return value if math.isfinite(value) and abs(value) <= MAX_MAGNITUDE else None


def clean_series(values: Any) -> Tuple[List[float], Dict[str, Any]]:
    """Numbers only, in order. Everything removed is counted in the report."""

    report = {"received": 0, "used": 0, "removed": 0, "truncated": 0}
    if not isinstance(values, (list, tuple)):
        report["note"] = "input was not a list or tuple"
        return [], report
    report["received"] = len(values)
    out: List[float] = []
    for item in values:
        value = _to_float(item)
        if value is None:
            report["removed"] += 1
        else:
            out.append(value)
    if len(out) > MAX_POINTS:
        report["truncated"] = len(out) - MAX_POINTS
        out = out[:MAX_POINTS]
    report["used"] = len(out)
    return out, report


def clean_pairs(x: Any, y: Any) -> Tuple[List[float], List[float], Dict[str, Any]]:
    report = {"received": [0, 0], "used": 0, "removed_pairs": 0, "truncated": 0, "length_mismatch": False}
    if not isinstance(x, (list, tuple)) or not isinstance(y, (list, tuple)):
        report["note"] = "both inputs must be lists or tuples"
        return [], [], report
    report["received"] = [len(x), len(y)]
    report["length_mismatch"] = len(x) != len(y)
    xs, ys = [], []
    for a, b in zip(x, y):
        fa, fb = _to_float(a), _to_float(b)
        if fa is None or fb is None:
            report["removed_pairs"] += 1
        else:
            xs.append(fa)
            ys.append(fb)
    if len(xs) > MAX_POINTS:
        report["truncated"] = len(xs) - MAX_POINTS
        xs, ys = xs[:MAX_POINTS], ys[:MAX_POINTS]
    report["used"] = len(xs)
    return xs, ys, report


def _base(kind: str, n: int, strength: str, detected: bool, report: Dict[str, Any], note: str,
          limitations: List[str], alternatives: List[str], **findings: Any) -> Dict[str, Any]:
    return jsonable({
        "kind": kind, "n": n, "strength": strength, "detected": detected, "findings": findings,
        "note": note, "limitations": limitations, "alternatives": alternatives, "input": report,
        "label": "INFERENCE", "basis": "computed from the supplied series, which MARCO has not verified",
    })


def _insufficient(kind: str, n: int, need: int, report: Dict[str, Any], note: str, why: Optional[str] = None) -> Dict[str, Any]:
    return _base(kind, n, Strength.INSUFFICIENT, False, report, note,
                 [why or f"{n} usable points; at least {need} are needed to judge this"], [])


def _lag1(v: Sequence[float]) -> Optional[float]:
    if len(v) < 3:
        return None
    return _pearson(list(v[:-1]), list(v[1:]))


# ---------------------------------------------------------------------------
# public analyses
# ---------------------------------------------------------------------------


def _guarded(kind: str):
    """Turn any unexpected numerical failure into an honest INSUFFICIENT result instead of an exception."""

    def wrap(fn):
        def inner(*args: Any, **kwargs: Any) -> Dict[str, Any]:
            try:
                return fn(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001 - the contract is "never raises"
                return _base(kind, 0, Strength.INSUFFICIENT, False, {"received": 0, "used": 0},
                             ASSOCIATION_NOTE if kind in ("correlation", "lead_lag") else "no pattern is claimed",
                             [f"the computation failed ({type(exc).__name__}); no pattern is claimed"], [])
        inner.__name__ = fn.__name__
        inner.__doc__ = fn.__doc__
        return inner
    return wrap



@_guarded("describe")
def describe(values: Any) -> Dict[str, Any]:
    v, report = clean_series(values)
    if not v:
        return jsonable({"kind": "describe", "n": 0, "input": report, "findings": {}, "limitations": ["no usable numbers"]})
    s = sorted(v)
    q1, q3 = _quantile(s, 0.25), _quantile(s, 0.75)
    med = _median(v)
    mad = _median([abs(x - med) for x in v])
    return jsonable({"kind": "describe", "n": len(v), "input": report,
                     "findings": {"mean": _r(_mean(v)), "median": _r(med), "stdev": _r(_stdev(v)), "min": _r(s[0]), "max": _r(s[-1]),
                                  "q1": _r(q1), "q3": _r(q3), "mad": _r(mad)},
                     "limitations": ["summary statistics describe these numbers only"]})


@_guarded("trend")
def trend(values: Any, x: Any = None) -> Dict[str, Any]:
    """Ordinary least squares slope with a 95% confidence interval (t table)."""

    if x is None:
        y, report = clean_series(values)
        xs = [float(i) for i in range(len(y))]
    else:
        xs, y, report = clean_pairs(x, values)
    n = len(y)
    note = "a trend describes the series; it does not explain it"
    if n < MIN_TREND:
        return _insufficient("trend", n, MIN_TREND, report, note)

    mx, my = _mean(xs), _mean(y)
    sxx = math.fsum((a - mx) ** 2 for a in xs)
    if sxx <= 0:
        return _insufficient("trend", n, MIN_TREND, report, note, "all x values are identical, so no slope can be fitted")
    slope = math.fsum((a - mx) * (b - my) for a, b in zip(xs, y)) / sxx
    intercept = my - slope * mx
    residuals = [b - (intercept + slope * a) for a, b in zip(xs, y)]
    sse = math.fsum(r * r for r in residuals)
    sst = math.fsum((b - my) ** 2 for b in y)
    r2 = 0.0 if sst <= 0 else max(0.0, 1.0 - sse / sst)
    se = math.sqrt(sse / (n - 2) / sxx) if n > 2 else float("nan")
    t_crit = t_critical_95(n - 2)
    ci = (slope - t_crit * se, slope + t_crit * se)
    flat = sst <= 0
    includes_zero = ci[0] <= 0.0 <= ci[1]
    resid_ac = _lag1(residuals)

    limitations = ["the confidence interval assumes independent, similarly scattered residuals",
                   "a straight line may be the wrong shape; a curve or a break can look like a weak trend"]
    if resid_ac is not None and resid_ac > 0.5:
        limitations.append(f"residuals are strongly autocorrelated (lag-1 = {resid_ac:.2f}); the interval is probably too narrow")
    if n < 20:
        limitations.append("fewer than 20 points: the trend is capped at MODERATE")

    if flat:
        direction, strength, detected = "flat", Strength.WEAK, False
    elif includes_zero:
        direction, strength, detected = "no clear trend", Strength.WEAK, False
    else:
        direction = "up" if slope > 0 else "down"
        detected = True
        if r2 >= 0.7 and n >= 20:
            strength = Strength.STRONG
        elif r2 >= 0.3:
            strength = Strength.MODERATE
        else:
            strength = Strength.WEAK
        if (resid_ac is not None and resid_ac > 0.5) or n < 20:
            strength = Strength.MODERATE if strength == Strength.STRONG else strength

    return _base("trend", n, strength, detected, report, note, limitations,
                 ["a one-off event or policy change", "a change in definition or measurement", "a long cycle that looks like a trend in a short window"],
                 slope=_r(slope), intercept=_r(intercept), slope_se=_r(se), slope_ci95=[_r(ci[0]), _r(ci[1])], r_squared=_r(r2, 4),
                 direction=direction, change_over_range=_r(slope * (xs[-1] - xs[0])), residual_lag1_autocorrelation=_r(resid_ac, 4))


@_guarded("anomalies")
def anomalies(values: Any) -> Dict[str, Any]:
    """Modified z-score (median / MAD) with an IQR fallback; reports which method was used."""

    v, report = clean_series(values)
    n = len(v)
    note = "an unusual value is not necessarily an error; it may be real"
    if n < MIN_ANOMALY:
        return _insufficient("anomalies", n, MIN_ANOMALY, report, note)
    med = _median(v)
    mad = _median([abs(x - med) for x in v])
    found: List[Dict[str, Any]] = []
    if mad > 0:
        method = "modified z-score (|0.6745 * (x - median) / MAD| > 3.5)"
        for i, x in enumerate(v):
            score = 0.6745 * (x - med) / mad
            if abs(score) > 3.5:
                found.append({"index": i, "value": _r(x), "score": _r(score, 3)})
    else:
        s = sorted(v)
        q1, q3 = _quantile(s, 0.25), _quantile(s, 0.75)
        iqr = q3 - q1
        if iqr <= 0:
            return _base("anomalies", n, Strength.INSUFFICIENT, False, report, note,
                         ["more than half of the values are identical, so there is no spread to measure unusual values against"], [],
                         method="none")
        method = "IQR fences (1.5 x IQR); the MAD was zero"
        low, high = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        for i, x in enumerate(v):
            if x < low or x > high:
                found.append({"index": i, "value": _r(x), "fence": _r(low if x < low else high)})
    detected = bool(found)
    strength = (Strength.MODERATE if n >= 20 else Strength.WEAK) if detected else Strength.WEAK
    return _base("anomalies", n, strength, detected, report, note,
                 ["the rule assumes most values are typical; heavy tails or a regime change produce many 'anomalies'",
                  "the rule looks at values, not at their order"],
                 ["a data-entry or unit error", "a one-off real event", "a change of regime or measurement", "a heavy-tailed process in which large values are normal"],
                 method=method, anomalies=found[:50], count=len(found), median=_r(med), mad=_r(mad))


def _cusum_stat(v: Sequence[float], lo: int, hi: int) -> Tuple[float, int]:
    mean = _mean(v)
    running, best, best_k = 0.0, 0.0, lo
    for k in range(len(v) - 1):
        running += v[k] - mean
        if lo <= k + 1 <= hi and abs(running) > best:
            best, best_k = abs(running), k + 1
    return best, best_k


@_guarded("change_point")
def change_point(values: Any) -> Dict[str, Any]:
    """One mean shift, located by CUSUM; significance from a seeded permutation test."""

    v, report = clean_series(values)
    n = len(v)
    note = "a change in level describes the series; it does not say what caused it"
    if n < MIN_CHANGE:
        return _insufficient("change_point", n, MIN_CHANGE, report, note)
    lo, hi = 3, n - 3
    observed, k = _cusum_stat(v, lo, hi)
    perms = PERMUTATIONS if n <= 2000 else 200
    rng = random.Random(SEED)
    work = list(v)
    exceed = 0
    for _ in range(perms):
        rng.shuffle(work)
        if _cusum_stat(work, lo, hi)[0] >= observed - 1e-12:
            exceed += 1
    p = (1 + exceed) / (perms + 1)
    before, after = v[:k], v[k:]
    pooled = math.sqrt(((len(before) - 1) * _stdev(before) ** 2 + (len(after) - 1) * _stdev(after) ** 2) / max(1, n - 2))
    diff = _mean(after) - _mean(before)
    effect = diff / pooled if pooled > 0 else (float("inf") if diff else 0.0)
    # A genuine step is itself strongly autocorrelated, so dependence is judged on what is LEFT after the step
    # is removed: if the residuals around the two segment means are still persistent, the series has a trend
    # (or other dependence) and the permutation test is not valid.
    residuals = [x - _mean(before) for x in before] + [x - _mean(after) for x in after]
    ac = _lag1(residuals)
    trending = ac is not None and abs(ac) > 0.5

    limitations = ["the permutation test assumes the observations are exchangeable (no trend, no autocorrelation)",
                   "only one mean shift is searched for; several changes or a changing variance are not modelled",
                   f"p-value from {perms} seeded permutations (resolution {1.0 / (perms + 1):.4f})"]
    if trending:
        limitations.append(f"after removing the shift the residuals are still strongly autocorrelated (lag-1 = {ac:.2f}); a 'change point' may be the trend itself")
    detected = p < 0.05
    if detected and p < 0.01 and abs(effect) >= 0.8 and n >= 30:
        strength = Strength.STRONG
    elif detected and abs(effect) >= 0.5:
        strength = Strength.MODERATE
    else:
        strength = Strength.WEAK
    if trending and strength != Strength.WEAK:
        strength = Strength.WEAK
    effect_out = None if effect in (float("inf"), float("-inf")) else _r(effect, 3)
    return _base("change_point", n, strength, detected, report, note, limitations,
                 ["a one-off event or policy change", "a change in how the data are collected", "a gradual trend that the single-shift model cuts in two"],
                 location_index=k, mean_before=_r(_mean(before)), mean_after=_r(_mean(after)), difference=_r(diff), effect_size=effect_out,
                 p_value=_r(p, 4), permutations=perms, residual_lag1_autocorrelation=_r(ac, 4))


@_guarded("correlation")
def correlation(x: Any, y: Any) -> Dict[str, Any]:
    """Pearson r with a Fisher-z interval, Spearman r, and a first-difference check for shared trends."""

    xs, ys, report = clean_pairs(x, y)
    n = len(xs)
    if n < MIN_CORR:
        return _insufficient("correlation", n, MIN_CORR, report, ASSOCIATION_NOTE)
    r = _pearson(xs, ys)
    if r is None:
        return _insufficient("correlation", n, MIN_CORR, report, ASSOCIATION_NOTE, "one of the series is constant, so no correlation can be computed")
    ci = _fisher_ci(r, n)
    rho = _pearson(_ranks(xs), _ranks(ys))
    dx = [b - a for a, b in zip(xs, xs[1:])]
    dy = [b - a for a, b in zip(ys, ys[1:])]
    r_diff = _pearson(dx, dy) if len(dx) >= 4 else None
    tx, ty = trend(xs), trend(ys)
    both_trend = bool(tx["detected"] and ty["detected"])

    flags: List[str] = []
    limitations = ["the interval assumes independent pairs; time series usually are not",
                   "correlation measures straight-line association only"]
    if abs(r) >= 0.5 and (r_diff is None or abs(r_diff) < 0.3 or (r_diff * r) < 0):
        flags.append("SHARED_TREND_SUSPECTED")
        limitations.append("the series correlate in LEVELS but their changes do not move together: two trending series correlate even when unrelated")
    if rho is not None and abs(r - rho) > 0.3:
        flags.append("NONLINEAR_OR_OUTLIER_DRIVEN")
        limitations.append("Pearson and Spearman disagree strongly: a few extreme points or a curved relationship may drive the result")
    if both_trend:
        limitations.append("both series have a detectable trend, which inflates the correlation of levels")

    includes_zero = ci is not None and ci[0] <= 0.0 <= ci[1]
    detected = ci is not None and not includes_zero
    if not detected:
        strength = Strength.WEAK
    elif abs(r) >= 0.7 and n >= 30:
        strength = Strength.STRONG
    elif abs(r) >= 0.4:
        strength = Strength.MODERATE
    else:
        strength = Strength.WEAK
    if "SHARED_TREND_SUSPECTED" in flags:
        strength = Strength.WEAK
    elif "NONLINEAR_OR_OUTLIER_DRIVEN" in flags and strength == Strength.STRONG:
        strength = Strength.MODERATE
    if n < 20 and strength == Strength.STRONG:
        strength = Strength.MODERATE

    return _base("correlation", n, strength, detected, report, ASSOCIATION_NOTE, limitations, list(GENERIC_ALTERNATIVES),
                 pearson_r=_r(r, 4), pearson_ci95=None if ci is None else [_r(ci[0], 4), _r(ci[1], 4)], r_squared=_r(r * r, 4),
                 spearman_r=_r(rho, 4), first_difference_r=_r(r_diff, 4), flags=flags, both_series_trend=both_trend)


@_guarded("lead_lag")
def lead_lag(x: Any, y: Any, max_lag: int = 5) -> Dict[str, Any]:
    """Correlation of x[t] with y[t+lag] for lags -max_lag..+max_lag. Positive lag = x leads y."""

    xs, ys, report = clean_pairs(x, y)
    n = len(xs)
    if n < MIN_LAGS:
        return _insufficient("lead_lag", n, MIN_LAGS, report, ASSOCIATION_NOTE)
    # Two trending series correlate at EVERY lag (a spurious regression). When either one has a detectable trend the
    # lags are computed on first differences (changes) instead, and the result says so.
    differenced = False
    if trend(xs)["detected"] or trend(ys)["detected"]:
        xs = [b - a for a, b in zip(xs, xs[1:])]
        ys = [b - a for a, b in zip(ys, ys[1:])]
        differenced, n = True, len(xs)
        if n < MIN_LAGS:
            return _insufficient("lead_lag", n, MIN_LAGS, report, ASSOCIATION_NOTE, "after differencing a trending series too few points remain")
    max_lag = max(1, min(int(max_lag), 12, n // 4))
    rows: List[Dict[str, Any]] = []
    for lag in range(-max_lag, max_lag + 1):
        if lag >= 0:
            a, b = xs[: n - lag], ys[lag:]
        else:
            a, b = xs[-lag:], ys[: n + lag]
        r = _pearson(a, b)
        if r is None or len(a) < MIN_CORR:
            continue
        z = math.atanh(max(-0.999999, min(0.999999, r))) * math.sqrt(max(1, len(a) - 3))
        p = 2.0 * (1.0 - _norm_cdf(abs(z)))
        rows.append({"lag": lag, "r": _r(r, 4), "n": len(a), "p_unadjusted": _r(p, 5)})
    if not rows:
        return _insufficient("lead_lag", n, MIN_LAGS, report, ASSOCIATION_NOTE, "no lag could be computed (a series is constant)")
    best = max(rows, key=lambda row: abs(row["r"]))
    tests = len(rows)
    alpha = 0.05 / tests
    survives = best["p_unadjusted"] is not None and best["p_unadjusted"] < alpha
    detected = bool(survives and abs(best["r"]) >= 0.3)
    strength = Strength.MODERATE if (detected and abs(best["r"]) >= 0.5 and n >= 30) else Strength.WEAK
    limitations = [f"{tests} lags were tested and the best was chosen after looking: chance alone can make one look strong (adjusted threshold p < {alpha:.4f})",
                   "a lead-lag association does not show which series influences the other",
                   "shared trends and seasonality create spurious lead-lag correlations",
                   "lead-lag is exploratory and is never rated STRONG"]
    if differenced:
        limitations.append("a trend was detected in at least one series, so the lags were computed on first differences (changes), not on levels")
    return _base("lead_lag", n, strength, detected, report, ASSOCIATION_NOTE, limitations, list(GENERIC_ALTERNATIVES),
                 differenced=differenced, best_lag=best["lag"], best_r=best["r"], tests_run=tests, adjusted_alpha=_r(alpha, 5), survives_adjustment=survives,
                 lags=rows, reading="positive lag means the first series moves BEFORE the second")


@_guarded("autocorrelation")
def autocorrelation(values: Any, max_lag: int = 10) -> Dict[str, Any]:
    v, report = clean_series(values)
    n = len(v)
    note = "autocorrelation describes repetition inside one series; it does not explain it"
    if n < MIN_ACF:
        return _insufficient("autocorrelation", n, MIN_ACF, report, note)
    mean = _mean(v)
    denom = math.fsum((x - mean) ** 2 for x in v)
    if denom <= 0:
        return _insufficient("autocorrelation", n, MIN_ACF, report, note, "the series is constant")
    max_lag = max(1, min(int(max_lag), n // 3))
    band = 1.96 / math.sqrt(n)
    acf = []
    for k in range(1, max_lag + 1):
        value = math.fsum((v[t] - mean) * (v[t + k] - mean) for t in range(n - k)) / denom
        acf.append({"lag": k, "r": _r(value, 4), "significant": abs(value) > band})
    significant = [a for a in acf if a["significant"]]
    detected = bool(significant)
    candidate = None
    for i in range(1, len(acf) - 1):
        a = acf[i]
        if a["significant"] and a["r"] > 0 and a["r"] > acf[i - 1]["r"] and a["r"] > acf[i + 1]["r"] and n >= 3 * a["lag"]:
            candidate = a["lag"]
            break
    strength = Strength.WEAK
    if detected and max(abs(a["r"]) for a in significant) >= 0.5 and n >= 30:
        strength = Strength.MODERATE
    limitations = [f"approximate 95% band +/-{band:.3f} assumes a white-noise null; a trend inflates every lag",
                   f"{len(acf)} lags were examined at once, so about {max(1, round(len(acf) * 0.05))} may exceed the band by chance"]
    if candidate:
        limitations.append(f"a candidate period of {candidate} is only a candidate: at least two full cycles are needed to confirm it")
    return _base("autocorrelation", n, strength, detected, report, note, limitations,
                 ["a trend or level shift", "a seasonal or calendar effect", "overlapping measurement windows"],
                 acf=acf, band=_r(band, 4), significant_lags=[a["lag"] for a in significant], candidate_period=candidate)


__all__ = ["ASSOCIATION_NOTE", "MAX_POINTS", "anomalies", "autocorrelation", "change_point", "clean_pairs", "clean_series",
           "correlation", "describe", "lead_lag", "t_critical_95", "trend"]
