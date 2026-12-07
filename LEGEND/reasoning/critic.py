"""Self-critique and decision-process quality.

The critic looks for the ways LEGEND's own reasoning could be wrong: too little data, one timeframe, indicators that are
not independent, many tests run at once, overfitting, and look-ahead. The decision-quality rubric judges the PROCESS (was the
data qualified, were alternatives and counter-evidence considered, is uncertainty stated), never the market outcome that
followed: a lucky result does not make a decision sound.
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional

from ..analysis.frame import Frame
from ..analysis.regime import compute as regime_compute
from ..analysis.structure import zigzag
from ..core.config import LegendConfig
from ..core.models import Bars
from .evidence import INDEPENDENT_FAMILIES

_FORBIDDEN = re.compile(r"\b(buy now|sell now|strong buy|strong sell|go long|go short|i recommend (buying|selling)|you should (buy|sell)|will (rise|fall|go up|go down)|guaranteed)\b|\b\d{1,3}\s?%\s+(chance|probability|confidence|likely)", re.I)


# ---------------------------------------------------------------- look-ahead test
def _same(a: float, b: float) -> bool:
    if a != a and b != b:
        return True
    if a != a or b != b:
        return False
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)


def causality_test(bars: Bars, interval_s: Optional[float], cfg: LegendConfig, calendar: str = "UNKNOWN", tail: int = 800,
                   points=(0.6, 0.8, 0.95)) -> Dict[str, Any]:
    """Proves that an indicator at bar t does not change when the future is removed: it recomputes each one on data that stops at t."""
    b = bars.tail(tail) if len(bars) > tail else bars
    n = len(b)
    if n < 150:
        return {"passed": None, "note": "too few bars to run the check", "n": n}
    iv = interval_s or 3600.0
    full = Frame(b, iv, cfg, calendar)
    rg_full = regime_compute(full)
    sw_full, _ = zigzag(b.h, b.l, full.atr, cfg.swing_atr_mult)
    fails: List[str] = []
    checked = ["atr", "rsi", "adx", "ema20", "sma50", "macd", "efficiency_ratio", "realised_vol", "bollinger_width", "regime_label", "swings_known_by_t"]
    pts = []
    for p in points:
        t = int(n * p) - 1
        pts.append(t)
        pre = Frame(b.slice(0, t + 1), iv, cfg, calendar)
        pairs = {"atr": (full.atr, pre.atr), "rsi": (full.rsi, pre.rsi), "adx": (full.adx[0], pre.adx[0]), "ema20": (full.ema(20), pre.ema(20)),
                 "sma50": (full.sma(50), pre.sma(50)), "macd": (full.macd[0], pre.macd[0]), "efficiency_ratio": (full.er, pre.er),
                 "realised_vol": (full.rv(20), pre.rv(20)), "bollinger_width": (full.boll[3], pre.boll[3])}
        for name, (x, y) in pairs.items():
            if not _same(x[t], y[t]):
                fails.append(f"{name} at bar {t} changes when later bars are removed")
        if rg_full["trend"][t] != regime_compute(pre)["trend"][t]:
            fails.append(f"regime label at bar {t} changes when later bars are removed")
        sw_pre, _ = zigzag(pre.bars.h, pre.bars.l, pre.atr, cfg.swing_atr_mult)
        if [s for s in sw_full if s[3] <= t] != sw_pre:
            fails.append(f"the swings known by bar {t} change when later bars are removed")
    return {"passed": not fails, "checked": checked, "bars_tested": n, "points": pts, "failures": fails[:6]}


def indicator_is_causal(fn, series: List[float], points=(0.6, 0.8, 0.95)) -> Dict[str, Any]:
    """The same proof for any single indicator function: cut the series at t, recompute, and require the same value at t."""
    full = fn(series)
    fails = []
    for p in points:
        t = int(len(series) * p) - 1
        pre = fn(series[:t + 1])
        if not _same(full[t], pre[t]):
            fails.append(t)
    return {"causal": not fails, "failed_at": fails}


# ---------------------------------------------------------------- self-critique
def self_critique(ctx: Dict[str, Any]) -> Dict[str, Any]:
    f: List[Dict[str, Any]] = []
    def add(cid: str, concern: str, why: str, sev: str, action: str) -> None:
        f.append({"id": cid, "concern": concern, "why_it_matters": why, "severity": sev, "action": action})
    n, span = ctx.get("n_bars", 0), ctx.get("span_years", 0.0)
    tfs = ctx.get("timeframes") or []
    ran = set(ctx.get("analyses") or [])
    hyps = ctx.get("hypotheses") or []
    if len(tfs) < 2:
        add("single_timeframe", f"Only the {tfs[0] if tfs else 'one'} timeframe was analysed.", "a move can look different on a longer timeframe; one view can mislead", "MEDIUM",
            "supply enough data for a higher timeframe (a few hundred bars of it)")
    if n < 250:
        add("short_sample", f"Only {n} bars were available.", "patterns found in a short sample are often chance", "HIGH", "supply a longer history")
    elif n < 500:
        add("short_sample", f"Only {n} bars were available.", "regime statistics and behaviour profiles are noisy below about 500 bars", "MEDIUM", "supply a longer history")
    if span and span < 1.0:
        add("under_a_year", f"The data spans {span:.2f} years.", "seasonality, cycles and full-market-cycle claims need at least a year, usually many", "LOW", "do not draw cycle or seasonal conclusions from it")
    if n >= 500 and not ({"history", "dna"} & ran):
        add("recency", "The conclusions rest mainly on the most recent bars.", "behaviour over the longer past was not weighed", "LOW", "ask for the historical or behaviour analysis as well")
    lead = next((h for h in hyps if h["id"] == ctx.get("leading")), None)
    if lead:
        price_only = [c for c in lead["checks"] if c["result"] == "SUPPORTS" and c["id"] not in INDEPENDENT_FAMILIES]
        if len(price_only) >= 3:
            add("correlated_indicators", f"{len(price_only)} of the supporting checks come from the same price series.", "structure, ADX, averages, drift and regime are not independent confirmations of each other",
                "MEDIUM", "look for confirmation from volume, a longer timeframe, a second source or dated events")
        if lead["strength"] in ("STRONG", "MODERATE"):
            add("false_conviction_rate", f"The leading explanation has {lead['strength']} evidence.", "on driftless random data the same rules still produce a directional lead of this kind in roughly one run in eight "
                "(measured on synthetic data in LEGEND's self-test), so it is evidence to check, not a conclusion", "LOW", "treat it as a hypothesis until independently verified")
    tests = ctx.get("tests_run") or 0
    if tests >= 20:
        add("multiple_testing", f"About {tests} separate checks or tests were run.", "with many tests some will look significant by chance alone", "LOW", "hold findings to the corrected thresholds that were applied")
    bt = ctx.get("backtest")
    if bt and bt.get("available"):
        m = bt.get("metrics") or {}
        nt = m.get("trades", 0)
        if nt < ctx.get("min_trades", 30):
            add("few_trades", f"The backtest has only {nt} trades.", "a result from so few trades cannot be told apart from luck", "HIGH", "do not rely on the performance figures")
        oos = (bt.get("out_of_sample") or {}).get("degradation")
        if oos is not None and oos > 0.5:
            add("overfitting", "Performance dropped by more than half on data not used to choose the parameters.", "that is the signature of a strategy fitted to the past", "HIGH", "treat the in-sample result as unreliable")
        np_ = bt.get("parameter_count", 0)
        if nt and np_ and nt < 10 * np_:
            add("parameter_count", f"{np_} parameter(s) were chosen from {nt} trades.", "fewer than 10 trades per parameter invites overfitting", "MEDIUM", "use simpler rules or more data")
    if ctx.get("single_source", True):
        add("single_source", "The data comes from one source and was not cross-checked.", "an error in the source would flow straight into every conclusion", "LOW", "cross-check against a second source")
    if ctx.get("contradictions"):
        add("unresolved_contradictions", f"{len(ctx['contradictions'])} contradiction(s) remain unresolved.", "they are shown, not averaged away", "MEDIUM", "see the contradictions list")
    if ctx.get("rating") in ("POOR", "FAIR"):
        add("data_quality", f"Data quality is {ctx['rating']}.", "quality problems limit what can be concluded", "MEDIUM", "see the data limitations")
    la = ctx.get("look_ahead") or {}
    if la.get("passed") is False:
        add("look_ahead", "A look-ahead check failed.", "an indicator changed when later bars were removed, so results could be flattering the past", "HIGH", "; ".join(la.get("failures", [])[:2]))
    if ctx.get("decision_language"):
        add("decision_request", "The question asks for a buy, sell or prediction.", "LEGEND describes evidence and risk; it does not issue buy or sell calls or forecasts", "LOW", "use the evidence, risk and invalidation levels instead")
    order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    f.sort(key=lambda x: order[x["severity"]])
    return {"findings": f, "count": len(f), "high": sum(1 for x in f if x["severity"] == "HIGH")}


# ---------------------------------------------------------------- decision-process quality
def decision_quality(ctx: Dict[str, Any]) -> Dict[str, Any]:
    items: List[Dict[str, Any]] = []
    def add(cid: str, text: str, ok: Optional[bool], note: str = "") -> None:
        items.append({"id": cid, "text": text, "passed": ok, "note": note})
    hyps = ctx.get("hypotheses") or []
    add("data_qualified", "the data was validated and rated before analysis", bool(ctx.get("rating")))
    add("provenance_recorded", "every observation carries its source and method", bool(ctx.get("provenance_complete")))
    add("alternatives_considered", "at least two competing explanations were tested", len(hyps) >= 2)
    add("counter_evidence_sought", "each explanation was checked for evidence against it", bool(hyps) and all(any(c["result"] == "OPPOSES" or c["result"] == "UNTESTED" for c in h["checks"]) or h["balance"]["opposes"] == 0 and h["balance"]["tested"] >= 4 for h in hyps))
    add("uncertainty_stated", "uncertainty is listed", bool(ctx.get("uncertainty_count")) or not ctx.get("has_limits", True))
    add("limits_stated", "limitations are listed whenever limits exist", bool(ctx.get("limitations_count")) or not ctx.get("has_limits", True))
    add("contradictions_visible", "contradictions are shown rather than averaged", ctx.get("contradictions_reported", True))
    add("verification_routed", "material claims are packaged for independent verification", bool(ctx.get("verification_ready")))
    txt = ctx.get("final_text") or ""
    add("no_forbidden_output", "no buy/sell instruction, forecast or invented confidence figure", not _FORBIDDEN.search(txt))
    la = ctx.get("look_ahead") or {}
    add("no_look_ahead", "indicators do not change when future bars are removed", None if la.get("passed") is None else bool(la.get("passed")))
    judged = [i for i in items if i["passed"] is not None]
    score = sum(1 for i in judged if i["passed"]) / len(judged) if judged else None
    return {"score": round(score, 2) if score is not None else None, "items": items, "judges": "the quality of the reasoning process, not the market outcome that follows",
            "note": "a lucky outcome does not make a decision sound, and an unlucky one does not make it unsound"}
