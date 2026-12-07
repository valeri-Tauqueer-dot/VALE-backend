"""Market state: what the numbers say right now. Observations are facts; interpretations are labelled as such."""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

from ..core import stats as S
from ..core.util import iso, r
from .frame import Frame
from .regime import RANGE_ADX, RANGE_ER, TREND_ADX, TREND_ER

METHOD = "state@1.0"


def _ob(kind: str, text: str, value: Any) -> Dict[str, Any]:
    return {"kind": kind, "text": text, "value": value, "method": METHOD, "role": "FACT"}


def market_state(fr: Frame) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    b, cfg, n = fr.bars, fr.cfg, len(fr)
    obs: List[Dict[str, Any]] = []
    unavailable: List[str] = []
    out: Dict[str, Any] = {"timeframe": fr.name, "bars": n, "method": METHOD}
    if n < cfg.min_bars_state:
        return {**out, "available": False, "unavailable": [f"needs at least {cfg.min_bars_state} bars, found {n}"]}, obs
    i = n - 1
    c = b.c
    out["available"] = True
    out["last"] = {"time": iso(b.ts[i]), "open": r(b.o[i]), "high": r(b.h[i]), "low": r(b.l[i]), "close": r(c[i]),
                   "volume": r(b.v[i]) if b.has_volume else None}
    rets = {}
    for k in (1, 5, 20, 60, 250):
        if n > k and c[i - k] > 0:
            rets[str(k)] = r(c[i] / c[i - k] - 1.0, 5)
    out["returns"] = rets
    atr = fr.atr[i]
    atr_ok = atr == atr and atr > 0 and not b.close_only
    if atr_ok:
        out["atr"] = {"value": r(atr), "pct_of_price": r(atr / c[i], 5)}
        obs.append(_ob("atr", f"Average true range is {atr:,.4g} ({atr / c[i] * 100:.2f}% of price).", {"atr": r(atr), "pct": r(atr / c[i], 5)}))
    else:
        unavailable.append("range-based measures (needs highs and lows)")
    # trend measures
    trend: Dict[str, Any] = {}
    votes_up = votes_dn = 0
    for nn in (20, 50, 200):
        m = fr.sma(nn)[i]
        if m == m:
            dist = (c[i] - m) / (atr if atr_ok else c[i] * 0.01)
            trend[f"sma{nn}"] = {"value": r(m), "price_above": c[i] > m, "distance": r(dist, 2), "unit": "ATR" if atr_ok else "1% of price"}
            obs.append(_ob("sma", f"Close is {'above' if c[i] > m else 'below'} the {nn}-bar average ({m:,.4g}), {abs(dist):.1f} {'ATR' if atr_ok else '%'} away.",
                           {"n": nn, "above": c[i] > m}))
            votes_up += c[i] > m
            votes_dn += c[i] < m
        else:
            unavailable.append(f"{nn}-bar average (needs {nn} bars)")
    sl = S.rolling_slope(fr.sma(20), 10)[i] if fr.sma(20)[i] == fr.sma(20)[i] else float("nan")
    if sl == sl:
        norm = sl / (atr if atr_ok else c[i] * 0.01)
        trend["sma20_slope"] = {"per_bar": r(sl), "in_atr": r(norm, 3)}
        votes_up += sl > 0
        votes_dn += sl < 0
        obs.append(_ob("slope", f"The 20-bar average is {'rising' if sl > 0 else 'falling'} ({norm:+.2f} ATR per bar).", {"slope_atr": r(norm, 3)}))
    adx, pdi, mdi = fr.adx
    if adx[i] == adx[i]:
        trend["adx"] = {"value": r(adx[i], 1), "plus_di": r(pdi[i], 1), "minus_di": r(mdi[i], 1)}
        obs.append(_ob("adx", f"ADX is {adx[i]:.0f} ({'strong' if adx[i] >= TREND_ADX else 'weak' if adx[i] < RANGE_ADX else 'moderate'} directional movement); +DI {pdi[i]:.0f}, -DI {mdi[i]:.0f}.", trend["adx"]))
    er = fr.er[i]
    if er == er:
        trend["efficiency_ratio"] = r(er, 3)
        obs.append(_ob("efficiency", f"Over 20 bars the price covered {er * 100:.0f}% of its total path in a straight line.", {"er": r(er, 3)}))
    out["trend"] = trend
    # momentum
    mom: Dict[str, Any] = {}
    rs = fr.rsi[i]
    if rs == rs:
        mom["rsi14"] = r(rs, 1)
        zone = "above 70" if rs > 70 else "below 30" if rs < 30 else "between 30 and 70"
        obs.append(_ob("rsi", f"RSI(14) is {rs:.0f}, {zone}.", {"rsi": r(rs, 1)}))
    _, _, hist = fr.macd
    if hist[i] == hist[i]:
        prev = hist[i - 3] if i >= 3 and hist[i - 3] == hist[i - 3] else None
        mom["macd_hist"] = {"value": r(hist[i], 6), "rising": (hist[i] > prev) if prev is not None else None}
        obs.append(_ob("macd", f"The MACD histogram is {'positive' if hist[i] > 0 else 'negative'}" +
                       (f" and {'rising' if hist[i] > prev else 'falling'}." if prev is not None else "."), mom["macd_hist"]))
    out["momentum"] = mom
    # volatility context
    vol: Dict[str, Any] = {}
    mid, up, lo, bw, pb = fr.boll
    if bw[i] == bw[i]:
        rank = S.trailing_pct_rank(bw, 250, 40)[i]
        vol["bollinger"] = {"percent_b": r(pb[i], 3), "bandwidth": r(bw[i], 5), "bandwidth_rank": r(rank, 3)}
        if rank == rank:
            obs.append(_ob("bandwidth", f"Band width is wider than {rank * 100:.0f}% of the last {min(250, i + 1)} bars.", vol["bollinger"]))
    rv = fr.rv(20)[i]
    if rv == rv:
        rank = S.trailing_pct_rank(fr.rv(20), 500, 40)[i]
        vol["realized_vol_20"] = {"per_bar": r(rv, 5), "rank": r(rank, 3)}
    out["volatility"] = vol
    # volume
    if b.has_volume:
        w = b.v[max(0, i - 20):i]
        if len(w) >= 10 and S.stdev(w) and S.stdev(w) > 0:
            z = (b.v[i] - S.mean(w)) / S.stdev(w)
            out["volume"] = {"last": r(b.v[i]), "z_vs_20": r(z, 2)}
            obs.append(_ob("volume", f"The last bar's volume is {z:+.1f} standard deviations from its 20-bar average.", out["volume"]))
    else:
        unavailable.append("volume")
    # position in the recent range
    dh, dl = fr.donchian(20)
    if dh[i] == dh[i] and dh[i] > dl[i]:
        pos = (c[i] - dl[i]) / (dh[i] - dl[i])
        out["range_position_20"] = {"high": r(dh[i]), "low": r(dl[i]), "position": r(pos, 3)}
        obs.append(_ob("range_position", f"Price sits {pos * 100:.0f}% of the way up the last 20 bars' range.", out["range_position_20"]))
    # divergence between price and RSI over the last 40 bars (a fact about two series, not a forecast)
    div = _rsi_divergence(fr)
    if div:
        out["divergence"] = div
        obs.append(_ob("divergence", div["text"], div))
    # interpretations: clearly labelled, with the reasons that produced them
    interp: List[Dict[str, Any]] = []
    if votes_up + votes_dn:
        total = votes_up + votes_dn
        if votes_up >= 3 and votes_dn <= 1:
            lab = "UP"
        elif votes_dn >= 3 and votes_up <= 1:
            lab = "DOWN"
        else:
            lab = "MIXED"
        er_v = trend.get("efficiency_ratio")
        adx_v = (trend.get("adx") or {}).get("value")
        strength = None
        if er_v is not None and adx_v is not None:
            strength = "STRONG" if (er_v >= TREND_ER and adx_v >= TREND_ADX) else "WEAK" if (er_v < RANGE_ER and adx_v < RANGE_ADX) else "MODERATE"
        why = f"{votes_up} of {total} trend measures point up and {votes_dn} point down"
        if strength == "WEAK" and lab != "MIXED":
            why += "; directional movement is weak, so this may be noise inside a range"
        interp.append({"kind": "short_term_trend", "label": lab, "strength": strength, "role": "INTERPRETATION", "method": METHOD,
                       "reason": why, "note": "an interpretation of the measures above, not a forecast"})
    out["interpretations"] = interp
    out["unavailable"] = unavailable
    return out, obs


def _rsi_divergence(fr: Frame) -> Dict[str, Any]:
    b, n = fr.bars, len(fr)
    if n < 60 or b.close_only:
        return {}
    rs = fr.rsi
    w = 40
    seg_c, seg_r = b.c[n - w:], rs[n - w:]
    if any(x != x for x in seg_r):
        return {}
    half = w // 2
    c1, c2 = max(seg_c[:half]), max(seg_c[half:])
    r1, r2 = max(seg_r[:half]), max(seg_r[half:])
    if c2 > c1 * 1.002 and r2 < r1 - 3:
        return {"type": "bearish", "text": "Price made a higher high over the last 40 bars while RSI made a lower high.",
                "price_highs": [r(c1), r(c2)], "rsi_highs": [r(r1, 1), r(r2, 1)]}
    l1, l2 = min(seg_c[:half]), min(seg_c[half:])
    q1, q2 = min(seg_r[:half]), min(seg_r[half:])
    if l2 < l1 * 0.998 and q2 > q1 + 3:
        return {"type": "bullish", "text": "Price made a lower low over the last 40 bars while RSI made a higher low.",
                "price_lows": [r(l1), r(l2)], "rsi_lows": [r(q1, 1), r(q2, 1)]}
    return {}
