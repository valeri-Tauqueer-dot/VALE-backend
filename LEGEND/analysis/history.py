"""Historical intelligence (method history@1.0): measured coverage first, then analogues with their base rates.

An analogue is a comparison, not a proof. Each result carries its sample size, the unconditional base rate for the same
horizon, and a warning when the span is so long that the market itself may have changed.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from ..core import stats as S
from ..core.config import LegendConfig
from ..core.models import Dataset
from ..core.util import iso, r
from ..data.coverage import coverage_of, supports_years
from .frame import Frame

METHOD = "history@1.0"
_YEAR = 365.25 * 86400.0
HORIZONS = (5, 20)


def _features(fr: Frame) -> List[Optional[List[float]]]:
    n, c = len(fr), fr.bars.c
    sma200 = fr.sma(200)
    top = S.rolling_max(c, 250)
    rv = fr.rv(20)
    er = fr.er
    out: List[Optional[List[float]]] = [None] * n
    for t in range(200, n):
        if sma200[t] == sma200[t] and rv[t] == rv[t] and er[t] == er[t] and top[t] == top[t] and c[t - 60] > 0:
            out[t] = [math.log(c[t] / c[t - 60]), rv[t], c[t] / top[t] - 1.0, er[t], c[t] / sma200[t] - 1.0]
    return out


def history(ds: Dataset, fr: Frame, cfg: LegendConfig, years_requested: Optional[float] = None) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    n = len(fr)
    cov = coverage_of(ds)
    out: Dict[str, Any] = {"method": METHOD, "coverage": cov, "timeframe": fr.name}
    obs: List[Dict[str, Any]] = [{"kind": "coverage", "text": (cov.get("statement", "no data") or "no data").rstrip(".") + ".", "value": cov, "method": METHOD, "role": "FACT"}]
    if years_requested:
        sup = supports_years(ds, years_requested)
        out["requested_span"] = sup
        obs.append({"kind": "coverage_claim", "text": sup["statement"], "value": sup, "method": METHOD, "role": "FACT"})
    span_y = (fr.bars.ts[-1] - fr.bars.ts[0]) / _YEAR if n > 1 else 0.0
    if span_y >= 20:
        out["era_warning"] = (f"The data spans {span_y:.0f} years. Market access, trading technology, regulation and participants changed over such a span, "
                              "so early and recent periods may not be comparable.")
    if n < cfg.min_bars_history or span_y < 2.0:
        need = f"needs at least {cfg.min_bars_history} bars spanning 2 years; found {n} bars over {span_y:.2f} years"
        return {**out, "available": False, "unavailable": [need]}, obs
    feats = _features(fr)
    valid = [t for t in range(n) if feats[t] is not None]
    if len(valid) < 300:
        return {**out, "available": False, "unavailable": ["too few bars with every analogue feature defined"]}, obs
    cols = list(zip(*[feats[t] for t in valid]))
    med = [S.median(list(c)) for c in cols]
    scale = [(S.mad(list(c)) * 1.4826) or (S.stdev(list(c)) or 1.0) for c in cols]
    def z(v: List[float]) -> List[float]:
        return [(x - m) / s for x, m, s in zip(v, med, scale)]
    cur_t = valid[-1]
    cur = z(feats[cur_t])                                # type: ignore[arg-type]
    hmax = max(HORIZONS)
    cands = [(math.sqrt(sum((a - b) ** 2 for a, b in zip(z(feats[t]), cur))), t) for t in valid if t + hmax < n and cur_t - t > 60]   # type: ignore[arg-type]
    cands.sort()
    chosen: List[Tuple[float, int]] = []
    for d, t in cands:
        if all(abs(t - u) > 60 for _, u in chosen):
            chosen.append((d, t))
        if len(chosen) >= cfg.analogue_k:
            break
    c = fr.bars.c
    def fwd(t: int, h: int) -> float:
        return c[t + h] / c[t] - 1.0
    ana = []
    for d, t in chosen:
        low = min(fr.bars.l[t + 1:t + 21]) / c[t] - 1.0 if not fr.bars.close_only else min(c[t + 1:t + 21]) / c[t] - 1.0
        ana.append({"time": iso(fr.bars.ts[t]), "years_ago": r((fr.bars.ts[-1] - fr.bars.ts[t]) / _YEAR, 2), "distance": r(d, 3),
                    **{f"forward_{h}_bars": r(fwd(t, h), 4) for h in HORIZONS}, "worst_dip_next_20_bars": r(low, 4)})
    base_all = {h: [fwd(t, h) for t in valid if t + h < n] for h in HORIZONS}
    base = {f"{h}_bars": {"n": len(v), "median": r(S.median(v), 4), "share_positive": r(sum(1 for x in v if x > 0) / len(v), 3)} for h, v in base_all.items() if v}
    dist = {}
    for h in HORIZONS:
        v = [fwd(t, h) for _, t in chosen]
        if v:
            dist[f"{h}_bars"] = {"n": len(v), "min": r(min(v), 4), "median": r(S.median(v), 4), "max": r(max(v), 4), "share_positive": r(sum(1 for x in v if x > 0) / len(v), 2)}
    features = ["60-bar return", "20-bar volatility", "drawdown from 250-bar high", "efficiency ratio", "distance from 200-bar average"]
    out.update({"available": True, "features": features, "feature_scaling": "median and MAD of the whole sample",
                "analogues": ana, "forward_distribution": dist, "base_rate": base,
                "statement": (f"The {len(ana)} closest earlier periods are listed with what followed. With only {len(ana)} of them this is a comparison, not statistical evidence; "
                              "the base rate for the whole sample is shown next to it."),
                "comparability": "A similar-looking period is not an identical one. Check the era, the volatility and the market structure before relying on the comparison."})
    if ana:
        d20 = dist.get("20_bars")
        b20 = base.get("20_bars")
        if d20 and b20:
            obs.append({"kind": "analogues", "text": f"The {d20['n']} closest earlier periods were followed over 20 bars by moves from {d20['min'] * 100:.1f}% to {d20['max'] * 100:.1f}% (median {d20['median'] * 100:.1f}%); the base rate for any period is a median of {b20['median'] * 100:.1f}% (n={b20['n']}). A comparison, not a forecast.",
                        "value": {"forward": d20, "base_rate": b20}, "method": METHOD, "role": "FACT"})
    return out, obs
