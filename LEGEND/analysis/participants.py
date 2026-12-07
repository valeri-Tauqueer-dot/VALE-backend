"""Participant behaviour (method participants@1.0). Every figure is a PROXY built from candles and volume.

Candles cannot show who traded or why. This module reports patterns in volume and price and never names a participant,
an institution or an intention.
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

from ..core import stats as S
from ..core.util import r
from .frame import Frame

METHOD = "participants@1.0"


def participants(fr: Frame) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    b, n = fr.bars, len(fr)
    base: Dict[str, Any] = {"timeframe": fr.name, "method": METHOD, "bars": n, "role": "PROXY"}
    if not b.has_volume or n < 50:
        return {**base, "available": False, "unavailable": ["needs volume and at least 50 bars"]}, []
    obs: List[Dict[str, Any]] = []
    v, c, o = b.v, b.c, b.o
    out: Dict[str, Any] = {**base, "available": True,
                           "attribution": "none: candles cannot show who traded or why, so no participant, institution or intention is named"}
    w = v[-250:]
    k = max(1, len(w) // 10)
    share = sum(sorted(w, reverse=True)[:k]) / sum(w) if sum(w) > 0 else float("nan")
    out["volume_concentration"] = {"top_decile_share": r(share, 3), "bars": len(w), "even_split_would_be": 0.1,
                                   "reading": "concentrated in a few bars" if share > 0.30 else "spread across many bars"}
    obs.append({"kind": "volume_concentration", "text": f"The busiest 10% of the last {len(w)} bars carried {share * 100:.0f}% of the volume (an even spread would be 10%).",
                "value": out["volume_concentration"], "method": METHOD, "role": "PROXY"})
    ud: Dict[str, Any] = {}
    for nn in (20, 100):
        if n > nn:
            up = sum(v[i] for i in range(n - nn, n) if c[i] > o[i])
            dn = sum(v[i] for i in range(n - nn, n) if c[i] < o[i])
            ud[str(nn)] = {"up_volume": r(up), "down_volume": r(dn), "ratio": r(up / dn, 3) if dn > 0 else None}
    out["up_down_volume"] = {**ud, "note": "volume of rising bars against falling bars: a rough proxy for buying and selling pressure, not the aggressor side"}
    if "20" in ud and ud["20"]["ratio"] is not None:
        obs.append({"kind": "up_down_volume", "text": f"Over 20 bars, rising bars carried {ud['20']['ratio']:.2f} times the volume of falling bars.", "value": ud["20"], "method": METHOD, "role": "PROXY"})
    # on-balance volume against price over the last 50 bars
    obv = [0.0] * n
    for i in range(1, n):
        obv[i] = obv[i - 1] + (v[i] if c[i] > c[i - 1] else -v[i] if c[i] < c[i - 1] else 0.0)
    m = 50
    vbar = S.mean(v[-m:]) or 1.0
    s_obv = S.rolling_slope(obv, m)[n - 1] / vbar
    atr = fr.atr[n - 1]
    s_px = S.rolling_slope(c, m)[n - 1] / (atr if atr == atr and atr > 0 else c[-1] * 0.01)
    div = None
    if s_obv == s_obv and s_px == s_px:
        if s_px > 0.05 and s_obv < -0.02:
            div = "price is rising while on-balance volume is falling"
        elif s_px < -0.05 and s_obv > 0.02:
            div = "price is falling while on-balance volume is rising"
    out["obv_vs_price"] = {"obv_slope_per_bar_in_avg_volumes": r(s_obv, 4), "price_slope_atr_per_bar": r(s_px, 4), "window": m, "divergence": div}
    if div:
        obs.append({"kind": "obv_divergence", "text": f"Over {m} bars {div} (a volume divergence proxy).", "value": out["obv_vs_price"], "method": METHOD, "role": "PROXY"})
    # effort against result
    vr = S.trailing_pct_rank(v, 100, 30)
    tr, a = fr.tr, fr.atr
    hi_eff = lo_res = lo_eff = hi_res = 0
    span = range(max(1, n - 100), n)
    for i in span:
        if a[i - 1] != a[i - 1] or a[i - 1] <= 0 or vr[i] != vr[i]:
            continue
        if vr[i] >= 0.8 and tr[i] < 0.8 * a[i - 1]:
            hi_eff += 1
        if vr[i] <= 0.3 and tr[i] > 1.3 * a[i - 1]:
            lo_eff += 1
    out["effort_vs_result"] = {"high_volume_small_range": hi_eff, "low_volume_large_range": lo_eff, "bars": len(span),
                               "readings": {"high_volume_small_range": "much trading with little progress: absorption, a balanced fight, or noise",
                                            "low_volume_large_range": "a large move on little trading: a thin market or a gap-like move"}}
    if hi_eff or lo_eff:
        obs.append({"kind": "effort_result", "text": f"In the last {len(span)} bars: {hi_eff} with heavy volume but little movement, {lo_eff} with large movement on light volume.",
                    "value": out["effort_vs_result"], "method": METHOD, "role": "PROXY"})
    if b.oi:
        d = [(c[i] - c[i - 1], b.oi[i] - b.oi[i - 1]) for i in range(max(1, n - 50), n) if b.oi[i] == b.oi[i] and b.oi[i - 1] == b.oi[i - 1]]
        if d:
            tab = {"price_up_oi_up": 0, "price_up_oi_down": 0, "price_down_oi_up": 0, "price_down_oi_down": 0}
            for dp, do in d:
                if dp == 0 or do == 0:
                    continue
                tab[f"price_{'up' if dp > 0 else 'down'}_oi_{'up' if do > 0 else 'down'}"] += 1
            out["open_interest"] = {"counts_last_50": tab, "note": "open interest was supplied with the data; the pairing is a proxy for positioning, not a statement about who holds the positions"}
    else:
        out["open_interest"] = None
        out["unavailable"] = ["direct positioning data (open interest, institutional disclosures) was not supplied"]
    out["limitations"] = ["All figures are proxies.", "A price move cannot be attributed to a named participant."]
    return out, obs
