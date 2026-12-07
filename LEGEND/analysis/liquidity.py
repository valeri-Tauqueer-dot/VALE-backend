"""Liquidity (method liquidity@1.0). From candles only: spread ESTIMATES, turnover, thin moves and gaps.

Order-book depth is not in candle data, so it is never claimed. Every number here is an estimate or a proxy.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Tuple

from ..core import stats as S
from ..core.util import iso, r
from .frame import Frame

METHOD = "liquidity@1.0"
_K = 3.0 - 2.0 * math.sqrt(2.0)


def corwin_schultz(h: List[float], l: List[float], lo: int, hi: int) -> float:
    """Average estimated proportional spread over bars lo..hi-1, from two-bar high/low ranges (Corwin and Schultz, 2012)."""
    vals: List[float] = []
    for i in range(max(lo, 1), hi):
        if min(h[i], l[i], h[i - 1], l[i - 1]) <= 0 or h[i] < l[i] or h[i - 1] < l[i - 1]:
            continue
        beta = math.log(h[i] / l[i]) ** 2 + math.log(h[i - 1] / l[i - 1]) ** 2
        gamma = math.log(max(h[i], h[i - 1]) / min(l[i], l[i - 1])) ** 2
        alpha = (math.sqrt(2 * beta) - math.sqrt(beta)) / _K - math.sqrt(gamma / _K)
        e = math.exp(alpha)
        vals.append(max(0.0, 2 * (e - 1) / (1 + e)))
    return sum(vals) / len(vals) if vals else float("nan")


def roll_spread(c: List[float], lo: int, hi: int) -> float:
    """Roll (1984): 2 * sqrt(-cov of successive price changes). Undefined (nan) when the covariance is not negative."""
    d = [math.log(c[i] / c[i - 1]) for i in range(max(lo, 1), hi) if c[i] > 0 and c[i - 1] > 0]
    if len(d) < 30:
        return float("nan")
    m = sum(d) / len(d)
    cov = sum((d[i] - m) * (d[i - 1] - m) for i in range(1, len(d))) / (len(d) - 1)
    return 2.0 * math.sqrt(-cov) if cov < 0 else float("nan")


def liquidity(fr: Frame) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    b, cfg, n = fr.bars, fr.cfg, len(fr)
    base: Dict[str, Any] = {"timeframe": fr.name, "method": METHOD, "bars": n}
    if n < 50:
        return {**base, "available": False, "unavailable": [f"needs at least 50 bars, found {n}"]}, []
    obs: List[Dict[str, Any]] = []
    out: Dict[str, Any] = {**base, "available": True,
                           "order_book_depth": "not available from candles: depth, resting orders and hidden liquidity are not observed"}
    lo = max(1, n - 100)
    if not b.close_only:
        cs = corwin_schultz(b.h, b.l, lo, n)
        out["spread_estimate_corwin_schultz"] = {"fraction_of_price": r(cs, 6), "bps": r(cs * 1e4, 2) if cs == cs else None, "window_bars": n - lo,
                                                 "note": "estimated from highs and lows; it is not an observed bid-ask spread"}
        if cs == cs:
            obs.append({"kind": "spread_estimate", "text": f"Estimated effective spread is about {cs * 1e4:.1f} bps of price (from highs and lows, not an observed spread).",
                        "value": out["spread_estimate_corwin_schultz"], "method": METHOD, "role": "ESTIMATE"})
    rs = roll_spread(b.c, lo, n)
    out["spread_estimate_roll"] = {"fraction_of_price": r(rs, 6), "estimable": rs == rs,
                                   "note": "needs negative serial covariance of price changes; otherwise it is not estimable"}
    if b.bid and b.ask:
        sp = [(a - bd) / ((a + bd) / 2) for a, bd in zip(b.ask[-200:], b.bid[-200:]) if a == a and bd == bd and a > 0 and bd > 0 and a >= bd]
        if sp:
            out["quoted_spread"] = {"mean_bps": r(S.mean(sp) * 1e4, 2), "latest_bps": r(sp[-1] * 1e4, 2), "n": len(sp), "source": "bid and ask columns supplied with the data"}
            obs.append({"kind": "quoted_spread", "text": f"The quoted spread averaged {S.mean(sp) * 1e4:.1f} bps over {len(sp)} bars (bid and ask were supplied).",
                        "value": out["quoted_spread"], "method": METHOD, "role": "FACT"})
    if b.has_volume:
        vols = b.v
        vr = S.trailing_pct_rank(vols, 250, 40)[n - 1]
        v20 = S.mean(vols[-20:])
        out["turnover"] = {"avg_volume_20": r(v20), "latest_volume": r(vols[-1]), "latest_volume_rank_250": r(vr, 3)}
        am: List[float] = []
        for i in range(max(1, n - 250), n):
            dv = b.c[i] * vols[i]
            if dv > 0 and b.c[i - 1] > 0:
                am.append(abs(math.log(b.c[i] / b.c[i - 1])) / dv)
        if len(am) >= 40:
            cur = S.mean(am[-20:])
            rk = sum(1 for x in am if x <= cur) / len(am)
            out["amihud"] = {"rank_vs_last_250": r(rk, 3), "note": "price impact per unit traded; only the rank is meaningful (its units depend on how volume is quoted). Higher = thinner."}
            obs.append({"kind": "amihud", "text": f"Price impact per unit traded is higher than in {rk * 100:.0f}% of the last {len(am)} bars (higher means thinner trading).",
                        "value": out["amihud"], "method": METHOD, "role": "ESTIMATE"})
        if vr == vr:
            obs.append({"kind": "volume_rank", "text": f"The latest bar's volume is higher than {vr * 100:.0f}% of the last {min(250, n)} bars.",
                        "value": out["turnover"], "method": METHOD, "role": "FACT"})
        # thin moves: a wide bar on low volume
        atr = fr.atr
        vrank = S.trailing_pct_rank(vols, 100, 30)
        thin = [i for i in range(max(1, n - 250), n) if atr[i - 1] == atr[i - 1] and atr[i - 1] > 0 and fr.tr[i] > 1.5 * atr[i - 1]
                and vrank[i] == vrank[i] and vrank[i] < 0.30]
        wide = sum(1 for i in range(max(1, n - 250), n) if atr[i - 1] == atr[i - 1] and atr[i - 1] > 0 and fr.tr[i] > 1.5 * atr[i - 1])
        out["thin_moves"] = {"count_last_250": len(thin), "wide_bars_last_250": wide,
                             "recent": [{"time": iso(b.ts[i]), "range_atr": r(fr.tr[i] / atr[i - 1], 2), "volume_rank": r(vrank[i], 2)} for i in thin[-4:]],
                             "meaning": "wide bars on low volume: moves that few trades produced, which tend to be less reliable"}
        if thin:
            obs.append({"kind": "thin_moves", "text": f"{len(thin)} of {wide} wide bars in the last 250 happened on low volume (thin moves).",
                        "value": out["thin_moves"], "method": METHOD, "role": "PROXY"})
    else:
        out["unavailable"] = ["volume-based liquidity measures (no volume was supplied)"]
    # gaps between one close and the next open
    atr = fr.atr
    gaps = [i for i in range(max(1, n - 250), n) if atr[i - 1] == atr[i - 1] and atr[i - 1] > 0 and abs(b.o[i] - b.c[i - 1]) > 0.5 * atr[i - 1]]
    out["gaps"] = {"count_last_250": len(gaps), "share": r(len(gaps) / min(250, n - 1), 3),
                   "largest_atr": r(max((abs(b.o[i] - b.c[i - 1]) / atr[i - 1] for i in gaps), default=0.0), 2)}
    if gaps:
        obs.append({"kind": "gaps", "text": f"{len(gaps)} opening gaps larger than half an ATR in the last {min(250, n - 1)} bars.", "value": out["gaps"], "method": METHOD, "role": "FACT"})
    out["limitations"] = ["Candle data cannot show order-book depth or hidden liquidity.", "Spread figures are estimates, not observed quotes."]
    return out, obs
