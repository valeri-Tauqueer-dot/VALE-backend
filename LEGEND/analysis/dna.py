"""Market DNA (method dna@1.0): a descriptive, conditional profile of how THIS market behaved in THIS sample.

It is versioned and bound to an instrument, an interval and a period. It is not a fixed identity: it carries a stability
check against the first and second half of the sample and a structural-break flag, and every calendar effect is judged
against a multiple-testing threshold so that chance patterns are not reported as findings.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Tuple

from ..core import stats as S
from ..core.util import iso, r
from .frame import Frame

METHOD = "dna@1.0"


def z_two_sided(p: float) -> float:
    """z such that a two-sided normal tail has probability p."""
    lo, hi = 0.0, 10.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if 2 * S.norm_sf(mid) > p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def _t(x: List[float]) -> float:
    n = len(x)
    if n < 3:
        return float("nan")
    sd = S.stdev(x, 1)
    return S.mean(x) / (sd / math.sqrt(n)) if sd and sd > 0 else float("nan")


def _bucket_effects(lr: List[float], keys: List[int], names: Dict[int, str], min_n: int = 30) -> Dict[str, Any]:
    by: Dict[int, List[float]] = {}
    for x, k in zip(lr, keys):
        if x == x:
            by.setdefault(k, []).append(x)
    rows = {k: v for k, v in by.items() if len(v) >= min_n}
    m = len(rows)
    if not m:
        return {"tested": 0, "note": f"no bucket has {min_n} or more bars"}
    thr = z_two_sided(0.05 / m)
    out = []
    for k in sorted(rows):
        v = rows[k]
        t = _t(v)
        out.append({"bucket": names.get(k, str(k)), "n": len(v), "mean_bps": r(S.mean(v) * 1e4, 2), "t": r(t, 2),
                    "significant_after_correction": bool(t == t and abs(t) > thr)})
    sig = [o for o in out if o["significant_after_correction"]]
    return {"tested": m, "threshold_abs_t": r(thr, 2), "buckets": out if m <= 8 else sorted(out, key=lambda o: -abs(o["t"] or 0))[:6],
            "significant": sig,
            "note": f"{m} buckets were tested at once; with a 5% threshold per bucket about {m * 0.05:.1f} would look significant by chance, so the bar is raised to |t| > {thr:.2f}"}


def market_dna(fr: Frame) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    b, cfg, n = fr.bars, fr.cfg, len(fr)
    base: Dict[str, Any] = {"timeframe": fr.name, "method": METHOD, "bars": n}
    if n < cfg.min_bars_dna:
        return {**base, "available": False, "unavailable": [f"needs at least {cfg.min_bars_dna} bars, found {n}"]}, []
    obs: List[Dict[str, Any]] = []
    ret = fr.ret
    idx = [i for i in range(1, n) if ret[i] == ret[i]]
    lr = [ret[i] for i in idx]
    ppy = fr.periods_per_year
    out: Dict[str, Any] = {**base, "available": True,
                           "scope": {"interval": fr.name, "period": [iso(b.ts[0]), iso(b.ts[-1])], "bars": n,
                                     "conditional_on": "this instrument, this interval and this sample period; it may stop applying after a structural change"}}
    # volatility profile
    rv = sorted(x for x in fr.rv(20) if x == x)
    if rv:
        out["volatility_profile"] = {"per_bar_p10": r(S.quantile(rv, 0.1), 5), "per_bar_median": r(S.quantile(rv, 0.5), 5), "per_bar_p90": r(S.quantile(rv, 0.9), 5),
                                     "annualised_median": r(S.quantile(rv, 0.5) * math.sqrt(ppy), 3) if ppy == ppy else None}
        obs.append({"kind": "dna_volatility", "text": f"Typical 20-bar volatility is {S.quantile(rv, 0.5) * 100:.2f}% per bar (10th to 90th percentile {S.quantile(rv, 0.1) * 100:.2f}% to {S.quantile(rv, 0.9) * 100:.2f}%).",
                    "value": out["volatility_profile"], "method": METHOD, "role": "FACT"})
    # persistence against mean reversion
    H = S.hurst_rs(lr)
    vrs = {}
    for k in (2, 5, 10):
        vr, z = S.variance_ratio(lr, k)
        vrs[str(k)] = {"vr": r(vr, 3), "z": r(z, 2)}
    z5 = S.variance_ratio(lr, 5)[1]
    if H == H and z5 == z5:
        verdict = ("persistent (moves tend to continue)" if (z5 > 2.0 and H > 0.55) else
                   "mean-reverting (moves tend to partly reverse)" if (z5 < -2.0 and H < 0.45) else
                   "not distinguishable from a random walk")
    else:
        verdict = "not assessable"
    out["persistence"] = {"hurst": r(H, 3), "variance_ratio": vrs, "reading": verdict,
                          "note": "a variance ratio above 1 leans to persistence and below 1 to reversal; |z| above 2 is needed before it is called anything but a random walk"}
    obs.append({"kind": "dna_persistence", "text": f"Persistence: Hurst {H:.2f}, variance ratio over 5 bars {vrs['5']['vr']} (z {vrs['5']['z']}): {verdict}.", "value": out["persistence"], "method": METHOD, "role": "FACT"})
    # mean reversion of the price level (Dickey-Fuller style: is the level pulled back, or is it a random walk?)
    y = [math.log(x) for x in b.c if x > 0]
    if len(y) == n:
        dy = [y[i] - y[i - 1] for i in range(1, n)]
        beta, _, _, tdf = S.ols(y[:-1], dy)
        rej = bool(tdf == tdf and tdf < -2.86)
        hl = (-math.log(2) / math.log(1 + beta)) if (rej and -1 < beta < 0) else None
        out["mean_reversion"] = {"df_t_stat": r(tdf, 2), "rejects_random_walk_at_5pct": rej, "half_life_bars": r(hl, 1) if hl else None,
                                 "critical_value": -2.86, "reading": "the price level is pulled back toward a mean in this sample" if rej else "no evidence that the price level reverts to a mean"}
        obs.append({"kind": "dna_mean_reversion", "text": ("Mean reversion: the level shows a pull back toward a mean" + (f" with a half-life of about {hl:.0f} bars" if hl else "") + f" (DF t {tdf:.2f})."
                                                         if rej else f"Mean reversion: no evidence that the price level reverts to a mean (DF t {tdf:.2f} against the -2.86 threshold)."),
                    "value": out["mean_reversion"], "method": METHOD, "role": "FACT"})
    out["distribution"] = {"skew": r(S.skew(lr), 3), "excess_kurtosis": r(S.kurtosis(lr), 2)}
    k_ = out["distribution"]["excess_kurtosis"]
    if k_ is not None:
        obs.append({"kind": "dna_tails", "text": f"Return tails are {'much fatter than' if k_ > 3 else 'somewhat fatter than' if k_ > 1 else 'close to'} a normal distribution (excess kurtosis {k_:.1f}).",
                    "value": out["distribution"], "method": METHOD, "role": "FACT"})
    # response to shocks
    sd = S.stdev(lr, 1)
    shock: Dict[str, Any] = {"threshold": "return beyond 2.5 standard deviations"}
    for name, test in (("down", lambda x: x < -2.5 * sd), ("up", lambda x: x > 2.5 * sd)):
        nxt1, nxt5 = [], []
        for i in idx:
            if test(ret[i]) and i + 5 < n:
                nxt1.append(ret[i + 1])
                nxt5.append(sum(ret[i + 1:i + 6]))
        shock[name] = {"n": len(nxt1), "next_bar_mean_bps": r(S.mean(nxt1) * 1e4, 1) if nxt1 else None, "next_5_bars_mean_bps": r(S.mean(nxt5) * 1e4, 1) if nxt5 else None,
                       "t_next_5": r(_t(nxt5), 2) if len(nxt5) >= 3 else None, "enough_events": len(nxt1) >= 20}
    out["shock_response"] = shock
    for name in ("down", "up"):
        s_ = shock[name]
        if s_["n"] >= 5:
            t5 = s_["t_next_5"]
            weak = t5 is None or abs(t5) < 2.0
            obs.append({"kind": "dna_shock", "text": f"After {s_['n']} large {name} moves, the next 5 bars averaged {s_['next_5_bars_mean_bps']} bps (t {t5})" + ("; too few events to rely on" if not s_["enough_events"] else "") + ("; not distinguishable from zero." if weak else "; distinguishable from zero in this sample."),
                        "value": s_, "method": METHOD, "role": "FACT"})
    # calendar effects: only for intraday and daily data, with a multiple-testing correction
    iv = fr.interval_s or 0
    if 0 < iv < 7 * 86400:
        ts = [b.ts[i] for i in idx]
        cal: Dict[str, Any] = {"timezone": "UTC"}
        if iv < 86400:
            cal["hour_of_day"] = _bucket_effects(lr, [int((t % 86400) // 3600) for t in ts], {h: f"{h:02d}:00" for h in range(24)})
        wd = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        cal["weekday"] = _bucket_effects(lr, [int((t // 86400 + 3) % 7) for t in ts], {i: wd[i] for i in range(7)})
        out["calendar_effects"] = cal
        sig = [(k, o) for k, v in cal.items() if isinstance(v, dict) for o in v.get("significant", [])]
        obs.append({"kind": "dna_calendar", "text": (f"{len(sig)} calendar effect(s) survive the multiple-testing correction: " + ", ".join(f"{k.replace('_', ' ')} {o['bucket']} ({o['mean_bps']} bps, t {o['t']})" for k, o in sig[:3]) + "."
                                                     if sig else "No hour-of-day or weekday effect survives the multiple-testing correction."),
                    "value": {"significant": [{"family": k, **o} for k, o in sig]}, "method": METHOD, "role": "FACT"})
    # stability: do the first and second halves behave alike?
    h = len(lr) // 2
    a_, b_ = lr[:h], lr[h:]
    stab: Dict[str, Any] = {}
    if h >= 100:
        va, vb = S.stdev(a_, 1) ** 2, S.stdev(b_, 1) ** 2
        z = math.log(vb / va) / math.sqrt(2.0 / (len(a_) - 1) + 2.0 / (len(b_) - 1)) if va > 0 and vb > 0 else float("nan")
        ha, hb = S.hurst_rs(a_), S.hurst_rs(b_)
        stab = {"volatility_ratio_second_to_first": r(math.sqrt(vb / va), 3) if va > 0 else None, "log_variance_z": r(z, 2),
                "hurst_first_half": r(ha, 3), "hurst_second_half": r(hb, 3),
                "first_half_to": iso(b.ts[idx[h - 1]]), "structural_break_flag": bool(z == z and abs(z) > 3.0)}
        stab["stable"] = bool(not stab["structural_break_flag"] and (ha != ha or hb != hb or abs(ha - hb) < 0.15))
        stab["reading"] = ("the two halves of the sample behave alike" if stab["stable"] else
                           "the two halves differ: treat this profile as conditional on the period, not as a fixed property")
        obs.append({"kind": "dna_stability", "text": f"Stability: volatility in the second half is {stab['volatility_ratio_second_to_first']}x the first half (z {stab['log_variance_z']}); {stab['reading']}.",
                    "value": stab, "method": METHOD, "role": "FACT"})
    out["stability"] = stab or {"note": "too short to compare two halves"}
    out["limitations"] = ["Descriptive only: it says how this sample behaved, not how the market will behave.", "Regime-specific behaviour is averaged together here; see the regime analysis."]
    return out, obs
