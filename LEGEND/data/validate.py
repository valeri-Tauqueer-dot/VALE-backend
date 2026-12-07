"""Validation: ordering, duplicates, impossible prices, gaps, outliers, freshness, quality.

Nothing is repaired silently. A bad row is removed and counted, a suspect one is flagged and kept, and every result
says what the data can and cannot support. The quality score is a rubric (the share of weighted checks that passed),
not a probability.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from ..core.config import LegendConfig
from ..core.models import Bars
from ..core.stats import atr, log_returns, median, robust_z
from ..core.util import interval_name, iso
from .resample import infer_interval

_YEAR = 365.25 * 86400.0


def _gap_report(ts: List[float], interval: float, cfg: LegendConfig) -> Dict[str, Any]:
    gaps = []
    for i in range(1, len(ts)):
        d = ts[i] - ts[i - 1]
        if d > cfg.gap_factor * interval:
            gaps.append((i, ts[i - 1], ts[i], int(round(d / interval)) - 1))
    return {"gaps": gaps}


def _calendar(ts: List[float], interval: float, gaps: List[tuple]) -> Tuple[str, int, int]:
    """24x7 (crypto-like), SESSIONED (markets with closures) or UNKNOWN. Also: unexpected gaps and missing bars (24x7 only)."""
    n = len(ts)
    if n < 30 or interval >= 7 * 86400:
        return "UNKNOWN", 0, 0
    frac = len(gaps) / n
    if frac <= 0.005:
        return "24x7", len(gaps), sum(g[3] for g in gaps)
    # closures that repeat: weekend gaps (Friday -> Monday) or the same overnight window every day
    weekend = overnight = 0
    for _, a, b, _m in gaps:
        da = int((a // 86400 + 3) % 7)                        # Monday = 0 (1970-01-01 was a Thursday)
        db = int((b // 86400 + 3) % 7)
        if da >= 3 and db <= 1 and (b - a) <= 5 * 86400:      # Thursday..Sunday to Monday/Tuesday: a weekend, or a holiday weekend
            weekend += 1
        elif (b - a) < 86400 and interval < 86400:
            overnight += 1
    if (weekend + overnight) >= 0.6 * len(gaps):
        unexpected = [g for g in gaps if g[2] - g[1] > 5 * 86400]
        return "SESSIONED", len(unexpected), 0
    return "UNKNOWN", len(gaps), 0


def validate(bars: Bars, cfg: LegendConfig, now: Optional[float] = None, interval_hint: Optional[float] = None,
             source_known: bool = True, positional_columns: bool = False, tz_assumed: bool = False) -> Tuple[Bars, Dict[str, Any]]:
    n0 = len(bars)
    rep: Dict[str, Any] = {"rows_in": n0, "removed": {}, "flagged": {}}
    if n0 == 0:
        rep.update({"rating": "UNUSABLE", "score": 0.0, "limitations": ["There is no data."], "usable_for": {}})
        return bars, rep
    # 1. order and duplicates
    order = sorted(range(n0), key=lambda i: bars.ts[i])
    out_of_order = sum(1 for a, b in zip(range(n0), order) if a != b)
    keep: List[int] = []
    dups = 0
    for i in order:
        if keep and bars.ts[i] == bars.ts[keep[-1]]:
            keep[-1] = i                                       # the later row wins
            dups += 1
        else:
            keep.append(i)
    # 2. impossible values
    bad_price = bad_ohlc = bad_vol = 0
    good: List[int] = []
    for i in keep:
        o, h, l, c, v = bars.o[i], bars.h[i], bars.l[i], bars.c[i], bars.v[i]
        if min(o, h, l, c) <= 0 or any(x != x or math.isinf(x) for x in (o, h, l, c)):
            bad_price += 1
        elif not bars.close_only and (h < l or h < max(o, c) * (1 - 1e-9) or l > min(o, c) * (1 + 1e-9)):
            bad_ohlc += 1
        elif v < 0 or v != v:
            bad_vol += 1
        else:
            good.append(i)
    def pick(x): return [x[i] for i in good]
    cl = Bars(pick(bars.ts), pick(bars.o), pick(bars.h), pick(bars.l), pick(bars.c), pick(bars.v),
              pick(bars.bid) if bars.bid else None, pick(bars.ask) if bars.ask else None, pick(bars.oi) if bars.oi else None,
              bars.close_only, bars.has_volume)
    rep["removed"] = {k: v for k, v in {"duplicate_timestamps": dups, "non_positive_or_missing_prices": bad_price,
                                         "inconsistent_high_low": bad_ohlc, "negative_volume": bad_vol}.items() if v}
    rep["flagged"]["out_of_order_rows_sorted"] = out_of_order
    n = len(cl)
    if n < 3:
        rep.update({"rating": "UNUSABLE", "score": 0.0, "bars": n, "limitations": ["Too few valid candles remain."], "usable_for": {}})
        return cl, rep
    # 3. spacing, gaps, calendar
    interval, regular = infer_interval(cl.ts)
    if interval_hint and (not interval or abs(interval - interval_hint) > 0.01 * interval_hint):
        rep["flagged"]["interval_differs_from_hint"] = {"hint": interval_hint, "found": interval}
    rep.update({"interval_s": interval, "interval": interval_name(interval), "regularity": round(regular, 4)})
    gaps = _gap_report(cl.ts, interval, cfg)["gaps"] if interval else []
    calendar, unexpected, missing = _calendar(cl.ts, interval, gaps) if interval else ("UNKNOWN", 0, 0)
    rep.update({"calendar": calendar, "gap_count": len(gaps), "unexpected_gaps": unexpected, "missing_bars_estimate": missing,
                "largest_gaps": [{"from": iso(a), "to": iso(b), "missing_bars": m} for _, a, b, m in sorted(gaps, key=lambda g: -g[3])[:5]]})
    completeness = None
    if calendar == "24x7":
        completeness = n / (n + missing) if (n + missing) else 1.0
        rep["completeness"] = round(completeness, 4)
    # 4. outliers: kept, but flagged (a real crash and a bad print look alike)
    lr = log_returns(cl.c)
    z = robust_z(lr[1:])
    out_idx = [i + 1 for i, v in enumerate(z) if v == v and abs(v) > cfg.outlier_z]
    suspect = [i for i in out_idx if i + 1 < n and lr[i] * lr[i + 1] < 0 and abs(lr[i + 1] + lr[i]) < 0.25 * abs(lr[i])]
    rep["outliers"] = {"count": len(out_idx), "bad_tick_suspects": len(suspect),
                       "examples": [{"at": iso(cl.ts[i]), "return": round(lr[i], 4)} for i in out_idx[:5]],
                       "note": "kept in the data: a real shock and a bad print look alike"}
    # 5. volume
    zero_streak = 0
    if cl.has_volume:
        run = 0
        for x in cl.v:
            run = run + 1 if x == 0 else 0
            zero_streak = max(zero_streak, run)
        rep["zero_volume"] = {"share": round(sum(1 for x in cl.v if x == 0) / n, 4), "longest_run": zero_streak}
    rep["volume_available"] = cl.has_volume
    # 6. freshness
    fresh: Dict[str, Any] = {"as_of": iso(cl.ts[-1])}
    if now is not None and interval:
        age = max(0.0, now - cl.ts[-1])
        limit = cfg.fresh_factor * interval
        if calendar != "24x7":
            limit = max(limit, 4 * 86400 if interval >= 86400 else 3 * 86400)
        fresh.update({"age_s": round(age, 1), "limit_s": limit, "fresh": age <= limit, "historical": age > 30 * 86400})
        fresh["statement"] = ("current enough for a live question" if age <= limit else
                              "historical data: it does not describe the market now" if age > 30 * 86400 else
                              "older than the freshness limit: not current")
    else:
        fresh.update({"fresh": None, "statement": "freshness unknown: no reference time"})
    rep["freshness"] = fresh
    span = cl.ts[-1] - cl.ts[0]
    rep["coverage"] = {"start": iso(cl.ts[0]), "end": iso(cl.ts[-1]), "bars": n, "span_years": round(span / _YEAR, 3),
                       "span_days": round(span / 86400, 1)}
    # 7. what each kind of analysis may use this for
    mb = {"state": cfg.min_bars_state, "structure": cfg.min_bars_structure, "regime": cfg.min_bars_regime,
          "dna": cfg.min_bars_dna, "history": cfg.min_bars_history, "volatility": cfg.min_bars_state}
    usable = {k: {"ok": n >= m, "needs": f"at least {m} bars, found {n}"} for k, m in mb.items()}
    if cl.close_only:
        for k in ("structure",):
            usable[k] = {"ok": False, "needs": "highs and lows (only closes were supplied)"}
    usable["history"]["ok"] = bool(usable["history"]["ok"] and span >= 2 * _YEAR)
    if span < 2 * _YEAR:
        usable["history"]["needs"] = f"at least 2 years of data, found {span / _YEAR:.2f}"
    usable["liquidity"] = {"ok": cl.has_volume and n >= 50, "needs": "volume and at least 50 bars"}
    usable["participants"] = {"ok": cl.has_volume and n >= 50, "needs": "volume and at least 50 bars"}
    rep["usable_for"] = usable
    # 8. rubric
    checks = [
        ("ordered, no duplicates", out_of_order == 0 and dups == 0, 1.0),
        ("prices consistent", (bad_price + bad_ohlc) / n0 < 0.005, 2.0),
        ("regular spacing", regular >= 0.98 or calendar == "SESSIONED", 1.0),
        ("no unexpected gaps", unexpected == 0 and (completeness is None or completeness >= 0.99), 1.5),
        ("few outliers", len(out_idx) / n < 0.001, 1.0),
        ("volume present", cl.has_volume, 0.5),
        ("enough bars", n >= cfg.min_bars_state, 1.5),
        ("time zone stated", not tz_assumed, 0.5),
        ("columns named", not positional_columns, 0.5),
        ("source stated", source_known, 0.5),
    ]
    total = sum(w for _, _, w in checks)
    score = sum(w for _, ok, w in checks if ok) / total
    rep["score"] = round(score, 3)
    rep["rating"] = "GOOD" if score >= 0.9 else "FAIR" if score >= 0.7 else "POOR" if score >= 0.4 else "UNUSABLE"
    rep["failed_checks"] = [name for name, ok, _ in checks if not ok]
    lim: List[str] = []
    if cl.close_only:
        lim.append("Only closing prices: no ranges, ATR, wicks or true structure.")
    if not cl.has_volume:
        lim.append("No volume: liquidity and participation analysis is not possible.")
    if unexpected or (completeness is not None and completeness < 0.99):
        lim.append(f"Gaps in the data (about {missing} missing bars): results near the gaps are less reliable.")
    if tz_assumed:
        lim.append("The time zone was assumed to be UTC.")
    if out_idx:
        lim.append(f"{len(out_idx)} extreme price moves were kept; some may be bad prints.")
    if rep["removed"]:
        lim.append("Some rows were removed as invalid: " + ", ".join(f"{k} ({v})" for k, v in rep["removed"].items()) + ".")
    rep["limitations"] = lim
    rep["scoring_note"] = "rubric: share of weighted checks passed. It is not a probability."
    rep["bars"] = n
    return cl, rep
