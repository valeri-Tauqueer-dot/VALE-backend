"""Regime detection (method regime@1.0).

A regime label is a description of what the measures say, defined by written rules. It is not a forecast. The label at
bar t uses only data up to bar t, and a new label must hold for three bars before it takes effect (so a one-bar flicker
never changes the regime, and nothing is smoothed with future data).
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

from ..core import stats as S
from ..core.util import iso, r
from .frame import Frame

METHOD = "regime@1.0"
MIN_RUN = 3
# Thresholds are calibrated against driftless random walks: each trend threshold is about the 85th percentile of the same
# measure on such a market, so a market with no trend at all is labelled TRENDING on roughly one bar in eight. (The first
# draft thresholds, ER 0.30 / ADX 22 / slope 0.06, labelled a pure random walk as trending on half of its bars.)
TREND_ER, TREND_ADX, TREND_SLOPE = 0.40, 35.0, 0.22
RANGE_ER, RANGE_ADX, RANGE_SLOPE = 0.20, 23.0, 0.10
DEFINITIONS = {
    "trend_votes": f"efficiency ratio(20) >= {TREND_ER}, ADX(14) >= {TREND_ADX:g}, |20-bar slope| >= {TREND_SLOPE} ATR per bar. Two or more votes = TRENDING.",
    "range_rule": f"efficiency ratio < {RANGE_ER} and ADX < {RANGE_ADX:g} and |20-bar slope| < {RANGE_SLOPE} ATR per bar (all three below the median of a random walk) = RANGING.",
    "transition": "anything between the two sets of rules.",
    "calibration": "trend thresholds are about the 85th percentile of each measure on driftless random walks; such a market is labelled TRENDING on about 12% of bars.",
    "volatility": "realised volatility(20) rank among the last 500 bars: < 0.25 LOW, > 0.75 HIGH, > 0.95 EXTREME, else NORMAL.",
    "expansion_contraction": "Bollinger band width rank (250 bars) changed by more than 0.25 over 10 bars.",
    "smoothing": f"a new label takes effect only after it has held for {MIN_RUN} bars; only past bars are used.",
}


def _smooth(raw: List[Optional[str]], min_run: int = MIN_RUN) -> List[Optional[str]]:
    out: List[Optional[str]] = [None] * len(raw)
    cur: Optional[str] = None
    cand: Optional[str] = None
    run = 0
    for t, lab in enumerate(raw):
        if lab is None:
            out[t] = cur
            continue
        if cur is None:
            cur = lab
        elif lab != cur:
            if lab == cand:
                run += 1
            else:
                cand, run = lab, 1
            if run >= min_run:
                cur, cand, run = lab, None, 0
        else:
            cand, run = None, 0
        out[t] = cur
    return out


def compute(fr: Frame) -> Dict[str, Any]:
    """Per-bar regime series for a frame (cached on the frame)."""
    def build() -> Dict[str, Any]:
        b, n = fr.bars, len(fr)
        c = b.c
        atr = fr.atr
        er = fr.er
        adx = fr.adx[0]
        slope = S.rolling_slope(c, 20)
        sma50 = fr.sma(50)
        rv_rank = S.trailing_pct_rank(fr.rv(20), 500, 40)
        bw_rank = S.trailing_pct_rank(fr.boll[3], 250, 40)
        raw_t: List[Optional[str]] = [None] * n
        raw_v: List[Optional[str]] = [None] * n
        vc: List[Optional[str]] = [None] * n
        votes = [0] * n
        negs = [0] * n
        for t in range(n):
            e, a, sl, at = er[t], adx[t], slope[t], atr[t]
            if e == e and a == a and sl == sl and at == at and at > 0:
                sa = abs(sl) / at
                v = (e >= TREND_ER) + (a >= TREND_ADX) + (sa >= TREND_SLOPE)
                ng = (e < RANGE_ER) + (a < RANGE_ADX) + (sa < RANGE_SLOPE)
                votes[t], negs[t] = v, ng
                if v >= 2:
                    raw_t[t] = "TRENDING_UP" if sl > 0 else "TRENDING_DOWN"
                elif ng == 3:
                    raw_t[t] = "RANGING"
                else:
                    raw_t[t] = "TRANSITION"
            q = rv_rank[t]
            if q == q:
                raw_v[t] = "EXTREME" if q > 0.95 else "HIGH" if q > 0.75 else "LOW" if q < 0.25 else "NORMAL"
            if t >= 10 and bw_rank[t] == bw_rank[t] and bw_rank[t - 10] == bw_rank[t - 10]:
                d = bw_rank[t] - bw_rank[t - 10]
                vc[t] = "EXPANSION" if d > 0.25 else "CONTRACTION" if d < -0.25 else None
        return {"trend": _smooth(raw_t), "raw_trend": raw_t, "vol": _smooth(raw_v), "vc": vc, "votes": votes, "negs": negs,
                "er": er, "adx": adx, "slope": slope, "sma50": sma50}
    return fr._get(("regime_series", METHOD), build)


def _segments(lab: List[Optional[str]]) -> List[Tuple[str, int, int]]:
    segs: List[Tuple[str, int, int]] = []
    for t, x in enumerate(lab):
        if x is None:
            continue
        if segs and segs[-1][0] == x and segs[-1][2] == t - 1:
            segs[-1] = (x, segs[-1][1], t)
        else:
            segs.append((x, t, t))
    return segs


def detect_regime(fr: Frame) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    b, cfg, n = fr.bars, fr.cfg, len(fr)
    base: Dict[str, Any] = {"timeframe": fr.name, "method": METHOD, "bars": n}
    if n < cfg.min_bars_regime:
        return {**base, "available": False, "unavailable": [f"needs at least {cfg.min_bars_regime} bars, found {n}"]}, []
    z = compute(fr)
    lab = z["trend"]
    t = n - 1
    cur = lab[t]
    if cur is None:
        return {**base, "available": False, "unavailable": ["the measures are not defined yet at the latest bar"]}, []
    segs = _segments(lab)
    age = t - segs[-1][1] + 1
    votes, negs = z["votes"][t], z["negs"][t]
    fit = (votes / 3.0 if cur.startswith("TRENDING") else negs / 3.0 if cur == "RANGING" else max(votes, negs) / 3.0)
    leaning = None
    if cur == "TRANSITION":
        leaning = "TRENDING" if votes > negs else "RANGING" if negs > votes else None
    unclear = cur == "TRANSITION" and fit <= 0.5
    c, atr = b.c, fr.atr[t]
    sl_atr = abs(z["slope"][t]) / atr if atr == atr and atr > 0 else float("nan")
    price_vs_sma50 = None
    if z["sma50"][t] == z["sma50"][t]:
        price_vs_sma50 = "above" if c[t] >= z["sma50"][t] else "below"
    measures = {
        "efficiency_ratio": {"value": r(z["er"][t], 3), "trend_vote": bool(z["er"][t] >= TREND_ER), "range_vote": bool(z["er"][t] < RANGE_ER)},
        "adx": {"value": r(z["adx"][t], 1), "trend_vote": bool(z["adx"][t] >= TREND_ADX), "range_vote": bool(z["adx"][t] < RANGE_ADX)},
        "slope_atr_per_bar": {"value": r(sl_atr, 3), "trend_vote": bool(sl_atr >= TREND_SLOPE), "range_vote": bool(sl_atr < RANGE_SLOPE)},
        "price_vs_sma50": price_vs_sma50,
    }
    # history of completed segments of each label (the current, unfinished segment is excluded from the statistics)
    done = segs[:-1]
    by: Dict[str, List[int]] = {}
    for k, a0, a1 in done:
        by.setdefault(k, []).append(a1 - a0 + 1)
    total_bars = sum(1 for x in lab if x is not None)
    seg_stats = {}
    for k in ("TRENDING_UP", "TRENDING_DOWN", "RANGING", "TRANSITION"):
        L = by.get(k, [])
        cnt_bars = sum(1 for x in lab if x == k)
        seg_stats[k] = {"completed_segments": len(L), "median_length": r(S.median(L), 1) if L else None,
                        "share_of_time": r(cnt_bars / total_bars, 3) if total_bars else None}
    same = by.get(cur, [])
    age_rank = r(sum(1 for L in same if L < age) / len(same), 2) if len(same) >= 5 else None
    trans: Dict[str, Dict[str, Any]] = {}
    seq = [s[0] for s in segs]
    pairs = Counter(zip(seq, seq[1:]))
    rows = Counter(a for a, _ in pairs.elements())
    for (a, bb), cnt in pairs.items():
        trans.setdefault(a, {"n": rows[a], "next": {}})["next"][bb] = r(cnt / rows[a], 3)
    vol = z["vol"][t]
    vc = z["vc"][t]
    memory = [{"label": k, "start": iso(b.ts[a0]), "end": iso(b.ts[a1]), "bars": a1 - a0 + 1, "bars_ago_end": t - a1} for k, a0, a1 in segs[-12:]]
    out = {**base, "available": True,
           "current": {"trend": cur, "raw_trend_at_latest_bar": z["raw_trend"][t], "leaning": leaning, "volatility": vol, "volatility_change": vc, "age_bars": age, "age_rank_among_same_label": age_rank,
                       "fit": r(fit, 2), "unclear": unclear, "since": iso(b.ts[segs[-1][1]]), "measures": measures},
           "definitions": DEFINITIONS, "segments_by_label": seg_stats,
           "transitions": {"table": trans, "note": "how past regimes in this sample were followed by the next one; it describes this sample and does not forecast"},
           "memory": memory,
           "limitations": (["Only closes were supplied: ATR and ADX are computed from closes."] if b.close_only else []),
           "note": "a regime label describes what the measures say now; it is not a forecast"}
    obs: List[Dict[str, Any]] = []
    txt = {"TRENDING_UP": "trending up", "TRENDING_DOWN": "trending down", "RANGING": "ranging", "TRANSITION": "in transition (the measures disagree)"}[cur]
    obs.append({"kind": "regime", "text": f"Regime ({fr.name}): {txt} for {age} bars; {votes} of 3 trend measures and {negs} of 3 range measures agree.",
                "value": out["current"], "method": METHOD, "role": "FACT"})
    if vol:
        obs.append({"kind": "volatility_regime", "text": f"Volatility regime is {vol.lower()}" + (f" and {vc.lower()}" if vc else "") + ".",
                    "value": {"volatility": vol, "change": vc}, "method": METHOD, "role": "FACT"})
    return out, obs
