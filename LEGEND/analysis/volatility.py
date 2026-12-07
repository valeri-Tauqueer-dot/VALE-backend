"""Volatility and risk (method volatility@1.0): range-based estimators, clustering, drawdown, historical VaR/ES."""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from ..core import stats as S
from ..core.util import iso, r
from .frame import Frame

METHOD = "volatility@1.0"
_LN2 = math.log(2.0)


def _window_estimators(b, lo: int, hi: int) -> Dict[str, float]:
    """Per-bar volatility over bars lo..hi-1 with four estimators."""
    c_, o, h, l, c = b.c, b.o, b.h, b.l, b.c
    lr = [math.log(c_[i] / c_[i - 1]) for i in range(max(lo, 1), hi) if c_[i] > 0 and c_[i - 1] > 0]
    out: Dict[str, float] = {"close_to_close": S.stdev(lr, 1) if len(lr) > 2 else float("nan")}
    if b.close_only or hi - lo < 3:
        return out
    pk = gk = rs = 0.0
    m = 0
    for i in range(lo, hi):
        if min(o[i], h[i], l[i], c[i]) <= 0:
            continue
        hl, co = math.log(h[i] / l[i]), math.log(c[i] / o[i])
        pk += hl * hl
        gk += 0.5 * hl * hl - (2 * _LN2 - 1) * co * co
        rs += math.log(h[i] / c[i]) * math.log(h[i] / o[i]) + math.log(l[i] / c[i]) * math.log(l[i] / o[i])
        m += 1
    if m:
        out["parkinson"] = math.sqrt(max(pk / (4 * _LN2 * m), 0.0))
        out["garman_klass"] = math.sqrt(max(gk / m, 0.0))
        out["rogers_satchell"] = math.sqrt(max(rs / m, 0.0))
    return out


def drawdowns(c: List[float], ts: List[float], top: int = 3) -> Dict[str, Any]:
    n = len(c)
    peak_i = 0
    episodes: List[Tuple[float, int, int, int]] = []          # depth, peak index, trough index, recovery index (or -1)
    trough_i = 0
    for i in range(1, n):
        if c[i] >= c[peak_i]:
            if trough_i > peak_i and c[trough_i] < c[peak_i]:
                episodes.append((c[trough_i] / c[peak_i] - 1.0, peak_i, trough_i, i))
            peak_i = trough_i = i
        elif c[i] < c[trough_i] or trough_i <= peak_i:
            trough_i = i
    cur_depth = c[-1] / c[peak_i] - 1.0
    if trough_i > peak_i and c[trough_i] < c[peak_i]:
        episodes.append((c[trough_i] / c[peak_i] - 1.0, peak_i, trough_i, -1))
    episodes.sort(key=lambda e: e[0])
    best = [{"depth": r(d, 4), "peak": iso(ts[p]), "trough": iso(ts[t]), "recovered": iso(ts[rc]) if rc >= 0 else None,
             "bars_peak_to_trough": t - p, "bars_underwater": (rc - p) if rc >= 0 else (n - 1 - p)} for d, p, t, rc in episodes[:top]]
    return {"max": best[0] if best else None, "top": best,
            "current": {"depth": r(cur_depth, 4), "since_peak_bars": n - 1 - peak_i, "peak": iso(ts[peak_i]), "peak_price": r(c[peak_i])}}


def tail_risk(lr: List[float]) -> Dict[str, Any]:
    x = sorted(v for v in lr if v == v)
    n = len(x)
    out: Dict[str, Any] = {"sample": n, "method": "historical simulation on 1-bar log returns", "levels": {}}
    for q in (0.95, 0.99):
        k = int(math.floor(n * (1 - q)))
        if n < 20 or k < 1:
            out["levels"][f"{int(q * 100)}"] = {"var": None, "es": None, "tail_points": k, "unreliable": True}
            continue
        var = -S.quantile(x, 1 - q)
        es = -sum(x[:k]) / k
        out["levels"][f"{int(q * 100)}"] = {"var": r(var, 5), "es": r(es, 5), "tail_points": k, "unreliable": k < 10}
    out["note"] = ("describes this sample only; events worse than anything in the sample are not represented. "
                   "A level is marked unreliable when fewer than 10 observations stand behind it.")
    return out


def volatility(fr: Frame, struct: Optional[Dict[str, Any]] = None) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    b, cfg, n = fr.bars, fr.cfg, len(fr)
    base: Dict[str, Any] = {"timeframe": fr.name, "method": METHOD, "bars": n}
    if n < cfg.min_bars_state:
        return {**base, "available": False, "unavailable": [f"needs at least {cfg.min_bars_state} bars, found {n}"]}, []
    obs: List[Dict[str, Any]] = []
    ppy = fr.periods_per_year
    ann = math.sqrt(ppy) if ppy == ppy else float("nan")
    est = _window_estimators(b, max(1, n - 20), n)
    estimators = {k: {"per_bar": r(v, 6), "annualised": r(v * ann, 4)} for k, v in est.items()}
    rvs = fr.rv(20)
    rank = S.trailing_pct_rank(rvs, 500, 40)[n - 1]
    out: Dict[str, Any] = {**base, "available": True, "window": 20, "estimators": estimators,
                           "rank_vs_last_500": r(rank, 3), "annualisation": f"x sqrt({ppy:,.0f} bars per year)" if ann == ann else None}
    if est.get("close_to_close") == est.get("close_to_close"):
        v = est["close_to_close"]
        obs.append({"kind": "realised_vol", "text": f"Realised volatility over 20 bars is {v * 100:.2f}% per bar" +
                    (f" (about {v * ann * 100:.0f}% annualised)" if ann == ann else "") +
                    (f", higher than {rank * 100:.0f}% of the last {min(500, n)} bars." if rank == rank else "."),
                    "value": estimators["close_to_close"], "method": METHOD, "role": "FACT"})
    # clustering
    lr = [x for x in fr.ret[-2000:] if x == x]
    if len(lr) >= 100:
        sq = [x * x for x in lr]
        acfs = {str(k): r(S.acf(sq, k), 3) for k in (1, 2, 3, 5, 10)}
        slope, _, r2, _t = S.ols(sq[:-1], sq[1:])
        lm = len(sq) * r2 if r2 == r2 else float("nan")
        p = S.chi2_sf_1df(lm) if lm == lm else float("nan")
        present = bool(p == p and p < 0.01 and (acfs["1"] or 0) > 0.05)
        out["clustering"] = {"acf_squared_returns": acfs, "arch_lm_1": {"statistic": r(lm, 2), "p_value": r(p, 5), "n": len(sq)}, "present": present,
                             "note": "ARCH-LM tests whether a large move tends to be followed by another large move"}
        obs.append({"kind": "vol_clustering", "text": ("Volatility clustering is present: large moves tend to follow large moves "
                                                       f"(ARCH-LM p={p:.4f}, n={len(sq)})." if present else
                                                       f"No clear volatility clustering in this sample (ARCH-LM p={p:.3f}, n={len(sq)})."),
                    "value": out["clustering"], "method": METHOD, "role": "FACT"})
    # drawdown
    dd = drawdowns(b.c, b.ts)
    out["drawdown"] = dd
    cur = dd["current"]
    obs.append({"kind": "drawdown", "text": f"Price is {abs(cur['depth']) * 100:.1f}% below its high of {cur['peak']} ({cur['since_peak_bars']} bars ago)." if cur["depth"] < -1e-9
                else "Price is at its high for this sample.", "value": cur, "method": METHOD, "role": "FACT"})
    if dd["max"]:
        m = dd["max"]
        obs.append({"kind": "max_drawdown", "text": f"The deepest fall in this sample was {abs(m['depth']) * 100:.1f}% (peak {m['peak'][:10]}, trough {m['trough'][:10]}).",
                    "value": m, "method": METHOD, "role": "FACT"})
    tr = tail_risk(lr)
    out["tail_risk"] = tr
    lv = tr["levels"].get("95", {})
    if lv.get("var") is not None:
        obs.append({"kind": "tail_risk", "text": f"Historical 1-bar loss at the 95% level: {lv['var'] * 100:.2f}% (expected shortfall {lv['es'] * 100:.2f}%), from {tr['sample']} bars" +
                    ("; the tail is too thin to rely on." if lv["unreliable"] else "."), "value": tr, "method": METHOD, "role": "FACT"})
    if struct and struct.get("available"):
        out["invalidation_levels"] = struct.get("invalidation_levels")
    out["limitations"] = (["Only closes were supplied: range-based estimators are not available."] if b.close_only else [])
    return out, obs
