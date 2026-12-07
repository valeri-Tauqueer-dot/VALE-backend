"""Competing hypotheses and the checks that separate them.

Each hypothesis lists the checks it requires. A check SUPPORTS, OPPOSES or is UNTESTED. The balance is shown as counts
("4 of 7 testable checks support it, 1 opposes, 2 could not be tested"), never as a probability. A hypothesis is a
candidate explanation, kept apart from the facts that bear on it.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from ..analysis.frame import Frame
from ..core import stats as S
from ..core.util import r
from .evidence import INDEPENDENT_FAMILIES, EvidenceLedger, strength

TRENDS = ("UPTREND", "DOWNTREND")
RANGES = ("RANGE", "EXPANDING_RANGE", "CONTRACTING_RANGE", "MIXED")
EXPIRY_BARS = 20


# ---------------------------------------------------------------- signals
def gather(A: Dict[str, Any], HT: Dict[str, Dict[str, Any]], fr: Frame, quality: Dict[str, Any], freshness: Dict[str, Any]) -> Dict[str, Any]:
    st = A.get("state") or {}
    sc = A.get("structure") or {}
    rg = (A.get("regime") or {}).get("current") or {}
    ts = sc.get("trend_structure") or {}
    label = ts.get("label")
    brk = (ts.get("break") or {}).get("type")
    sig: Dict[str, Any] = {"label": label, "break": brk, "warning": ts.get("warning"), "regime": rg, "state": st, "quality": quality, "freshness": freshness,
                           "struct": sc, "vol": A.get("volatility") or {}, "parts": A.get("participants") or {}, "anom": A.get("anomalies") or {}}
    # the direction of the move that was under way before the latest developments: the major trend if one is established, else the minor one
    prior: Optional[int] = None
    ctx = "TREND"
    maj = sc.get("major_structure") or {}
    for scale in (maj, ts):
        est = scale.get("established")
        if est:
            prior = 1 if est["direction"] == "UP" else -1
            break
    if prior is None:
        for seg in reversed((A.get("regime") or {}).get("memory") or []):
            if seg["label"] in ("TRENDING_UP", "TRENDING_DOWN") and seg.get("bars_ago_end", 999) <= 60 and seg.get("bars", 0) >= 20:
                prior = 1 if seg["label"] == "TRENDING_UP" else -1
                break
    decisive = ((ts.get("break") or {}).get("assessment") == "a decisive break")
    if label in RANGES and brk in ("RANGE_BREAK_UP", "RANGE_BREAK_DOWN") and prior is None and decisive:
        prior, ctx = (1 if brk.endswith("UP") else -1), "RANGE_BREAK"
    sig["major"], sig["minor"] = maj, ts
    sig["prior"], sig["context"] = prior, ctx
    adx = fr.adx[0]
    n = len(fr)
    tail = [x for x in adx[max(0, n - 40):] if x == x]
    sig["adx_now"] = adx[n - 1] if adx[n - 1] == adx[n - 1] else None
    sig["adx_peak40"] = max(tail) if tail else None
    sig["adx_5_ago"] = adx[n - 6] if n > 6 and adx[n - 6] == adx[n - 6] else None
    rk = S.trailing_pct_rank(fr.rv(20), 500, 40)
    sig["rv_rank_now"] = rk[n - 1] if rk[n - 1] == rk[n - 1] else None
    sig["rv_rank_10_ago"] = rk[n - 11] if n > 11 and rk[n - 11] == rk[n - 11] else None
    bd = (sc.get("breakouts") or {}).get("by_direction") or {}
    sig["failed_up"], sig["held_up"] = (bd.get("UP") or {}).get("failed", 0), (bd.get("UP") or {}).get("held", 0)
    sig["failed_down"], sig["held_down"] = (bd.get("DOWN") or {}).get("failed", 0), (bd.get("DOWN") or {}).get("held", 0)
    htl = [((v.get("structure") or {}).get("trend_structure") or {}).get("label") for v in HT.values()]
    lr = [x for x in fr.ret[-121:] if x == x]
    def tstat(m: int) -> Optional[float]:
        w = lr[-m:]
        if len(w) < max(30, m // 2):
            return None
        sd = S.stdev(w, 1)
        return S.mean(w) / (sd / (len(w) ** 0.5)) if sd and sd > 0 else None
    sig["t120"], sig["t40"] = tstat(120), tstat(40)
    sig["htf_labels"] = [x for x in htl if x]
    sig["htf_regimes"] = [((v.get("regime") or {}).get("current") or {}).get("trend") for v in HT.values()]
    return sig


def _chk(cid: str, text: str, result: str, why: str, refs: List[str]) -> Dict[str, Any]:
    return {"id": cid, "text": text, "result": result, "why": why, "refs": refs}


def _struct_value(scale: Dict[str, Any], d: int, name: str, scale_name: str) -> Tuple[int, str]:
    est = scale.get("established")
    if not est:
        return 0, f"no established trend at the {scale_name} scale"
    same = (est["direction"] == "UP") == (d > 0)
    status = scale.get("status")
    if same:
        if status == "INTACT":
            return 1, f"the {scale_name} {name} is intact (invalidated by a close {'below' if d > 0 else 'above'} {est['invalidation_level']})"
        if status == "WEAKENING":
            if scale.get("weakening") == "DEEP_COUNTER_LEG":
                return -1, scale.get("warning") or f"a deep move against the {scale_name} {name} is under way"
            return 0, f"the {scale_name} {name} no longer shows a clean swing sequence, but it is not broken"
        if status == "BROKEN":
            return -1, f"the {scale_name} {name} has been broken (close beyond {est['invalidation_level']})"
    else:
        opp = "downtrend" if d > 0 else "uptrend"
        if status == "INTACT":
            return -1, f"a {scale_name} {opp} is intact"
        if status == "BROKEN":
            return 1, f"the {scale_name} {opp} has been broken, which favours the original direction"
    return 0, f"the {scale_name} structure is inconclusive"


def _features(sig: Dict[str, Any], d: int, L: EvidenceLedger) -> List[Tuple[str, str, int, str, List[str]]]:
    """(id, what is checked, value in {+1 favours continuation, -1 favours reversal, 0 untested}, why, refs)."""
    up = d > 0
    name = "uptrend" if up else "downtrend"
    f: List[Tuple[str, str, int, str, List[str]]] = []
    for sid, sname, scale, scale_name in (("structure_major", "major swing structure", sig["major"], "major"), ("structure", "minor swing structure", sig["minor"], "minor")):
        v, why = _struct_value(scale, d, name, scale_name)
        refs = L.ids("major_structure") if sid == "structure_major" else L.ids("structure_break", "structure")
        f.append((sid, sname, v, why, refs))
    an, ap, a5 = sig["adx_now"], sig["adx_peak40"], sig["adx_5_ago"]
    tr = (sig["state"] or {}).get("trend") or {}
    di = tr.get("adx") or {}
    if an is not None and ap is not None and ap >= 30 and an <= 0.6 * ap and an < 35:
        f.append(("trend_strength", "trend strength (ADX)", -1, f"ADX fell from {ap:.0f} to {an:.0f}, out of the trending zone: the trend is losing strength", L.ids("adx")))
    elif an is not None and a5 is not None and an >= 25 and an > a5 and di and ((up and di.get("plus_di", 0) > di.get("minus_di", 0)) or (not up and di.get("minus_di", 0) > di.get("plus_di", 0))):
        f.append(("trend_strength", "trend strength (ADX)", 1, f"ADX is {an:.0f} and rising with directional movement behind the {name}", L.ids("adx")))
    else:
        f.append(("trend_strength", "trend strength (ADX)", 0, "ADX neither confirms nor contradicts", L.ids("adx")))
    s50, s200 = (tr.get("sma50") or {}).get("price_above"), (tr.get("sma200") or {}).get("price_above")
    if s50 is not None:
        fav50 = (s50 == up)
        fav200 = None if s200 is None else (s200 == up)
        if fav50 and fav200 is not False:
            f.append(("averages", "price against the 50 and 200-bar averages", 1, f"price is on the {name} side of the 50-bar average" + ("" if fav200 is None else " and the 200-bar average"), L.ids("sma")))
        elif not fav50:
            f.append(("averages", "price against the 50 and 200-bar averages", -1, f"price has crossed to the other side of the 50-bar average" + ("" if fav200 is None else (" and the 200-bar average" if fav200 is False else "")), L.ids("sma")))
        else:
            f.append(("averages", "price against the 50 and 200-bar averages", 0, "price is between the averages", L.ids("sma")))
    else:
        f.append(("averages", "price against the 50 and 200-bar averages", 0, "not enough bars for the 50-bar average", []))
    fl, hd = (sig["failed_up"], sig["held_up"]) if up else (sig["failed_down"], sig["held_down"])
    tot = fl + hd
    if tot >= 4 and fl / tot >= 0.75:
        f.append(("breakouts", "recent breakouts in the direction of the trend", -1, f"{fl} of {tot} recent breakouts in the trend's direction failed", L.ids("breakouts")))
    elif tot >= 4 and hd / tot >= 0.75:
        f.append(("breakouts", "recent breakouts in the direction of the trend", 1, f"{hd} of {tot} recent breakouts in the trend's direction held", L.ids("breakouts")))
    else:
        f.append(("breakouts", "recent breakouts in the direction of the trend", 0, "too few or too mixed breakouts to say", L.ids("breakouts")))
    for cid, key, thr, label_ in (("drift_medium", "t120", 2.5, "the average return over the last 120 bars"), ("drift_recent", "t40", 2.0, "the average return over the last 40 bars")):
        tv = sig.get(key)
        if tv is None:
            f.append((cid, label_, 0, "not enough bars", []))
        elif tv * d >= thr:
            f.append((cid, label_, 1, f"is significantly {'positive' if up else 'negative'} (t {tv:+.1f}), in the direction of the {name}", []))
        elif tv * d <= -thr:
            f.append((cid, label_, -1, f"is significantly {'negative' if up else 'positive'} (t {tv:+.1f}), against the {name}", []))
        else:
            f.append((cid, label_, 0, f"is not significantly different from zero (t {tv:+.1f})", []))
    p = sig["parts"]
    if p.get("available"):
        obv = (p.get("obv_vs_price") or {}).get("divergence")
        ratio = (((p.get("up_down_volume") or {}).get("20")) or {}).get("ratio")
        if obv and ((up and "rising while" in obv and "falling" in obv.split("while")[1]) or (not up and "falling while" in obv and "rising" in obv.split("while")[1])):
            f.append(("volume", "volume behind the move (a proxy)", -1, f"{obv}", L.ids("obv_divergence")))
        elif ratio is not None and ((up and ratio >= 1.3) or (not up and ratio <= 0.77)):
            f.append(("volume", "volume behind the move (a proxy)", 1, f"volume is on the side of the {name} (up/down ratio {ratio:.2f})", L.ids("up_down_volume")))
        elif ratio is not None and ((up and ratio <= 0.77) or (not up and ratio >= 1.3)):
            f.append(("volume", "volume behind the move (a proxy)", -1, f"volume is on the other side (up/down ratio {ratio:.2f})", L.ids("up_down_volume")))
        else:
            f.append(("volume", "volume behind the move (a proxy)", 0, "volume does not clearly favour either side", L.ids("up_down_volume")))
    else:
        f.append(("volume", "volume behind the move (a proxy)", 0, "no volume was supplied", []))
    htl = sig["htf_labels"]
    if htl:
        agree = sum(1 for x in htl if x in TRENDS and ((x == "UPTREND") == up))
        oppose = sum(1 for x in htl if x in TRENDS and ((x == "UPTREND") != up))
        if agree > oppose:
            f.append(("higher_timeframe", "higher-timeframe structure", 1, f"{agree} higher timeframe(s) show the same {name}", L.ids("structure")))
        elif oppose > agree:
            f.append(("higher_timeframe", "higher-timeframe structure", -1, f"{oppose} higher timeframe(s) show the opposite trend", L.ids("structure")))
        else:
            f.append(("higher_timeframe", "higher-timeframe structure", 0, "higher timeframes show no clear trend", L.ids("structure")))
    else:
        f.append(("higher_timeframe", "higher-timeframe structure", 0, "no higher timeframe could be built from this data", []))
    rt = (sig["regime"] or {}).get("trend")
    if rt in ("TRENDING_UP", "TRENDING_DOWN"):
        f.append(("regime", "current regime", 1 if ((rt == "TRENDING_UP") == up) else -1,
                  f"the regime measures say {rt.replace('_', ' ').lower()}", L.ids("regime")))
    else:
        f.append(("regime", "current regime", 0, f"the regime is {str(rt).replace('_', ' ').lower() if rt else 'not available'}", L.ids("regime")))
    return f


def _range_features(sig: Dict[str, Any], L: EvidenceLedger) -> List[Tuple[str, str, int, str, List[str]]]:
    f: List[Tuple[str, str, int, str, List[str]]] = []
    label = sig["label"]
    ts_ = sig["minor"]
    if label in RANGES and not sig["break"]:
        f.append(("structure", "swing structure", 1, f"swings form a {label.replace('_', ' ').lower()}", L.ids("structure")))
    elif ts_.get("status") == "INTACT":
        f.append(("structure", "swing structure", -1, f"swings form a clean {str(label).lower()}", L.ids("structure")))
    else:
        f.append(("structure", "swing structure", 0, "structure is in transition", L.ids("structure")))
    rg = sig["regime"] or {}
    rt, lean = rg.get("trend"), rg.get("leaning")
    if rt == "RANGING" or lean == "RANGING":
        f.append(("regime", "current regime", 1, "the regime measures say ranging", L.ids("regime")))
    elif rt in ("TRENDING_UP", "TRENDING_DOWN"):
        f.append(("regime", "current regime", -1, "the regime measures say trending", L.ids("regime")))
    else:
        f.append(("regime", "current regime", 0, "the regime measures are mixed", L.ids("regime")))
    an = sig["adx_now"]
    f.append(("adx", "directional strength (ADX)", 0 if an is None else 1 if an < 23 else -1 if an >= 35 else 0,
              "ADX is not available" if an is None else f"ADX is {an:.0f}", L.ids("adx")))
    er = ((sig["state"] or {}).get("trend") or {}).get("efficiency_ratio")
    f.append(("efficiency", "efficiency of the movement", 0 if er is None else 1 if er < 0.20 else -1 if er >= 0.40 else 0,
              "not available" if er is None else f"price covered {er * 100:.0f}% of its path in a straight line", L.ids("efficiency")))
    tv = sig.get("t120")
    f.append(("drift_medium", "the average return over the last 120 bars", 0 if tv is None else 1 if abs(tv) < 1.5 else -1 if abs(tv) >= 2.5 else 0,
              "not enough bars" if tv is None else f"t {tv:+.1f}: {'no significant drift' if abs(tv) < 1.5 else 'a significant drift' if abs(tv) >= 2.5 else 'a weak drift'}", []))
    fu, fd, hu, hd = sig["failed_up"], sig["failed_down"], sig["held_up"], sig["held_down"]
    rep = (sig["anom"] or {}).get("repeated_failed_breakouts") or []
    if (fu >= 1 and fd >= 1) or rep:
        f.append(("breakouts", "breakouts from the range", 1, "attempts to break out have failed", L.ids("breakouts", "failed_breakouts")))
    elif (hu + hd) >= 1 and (fu + fd) == 0:
        f.append(("breakouts", "breakouts from the range", -1, "recent breakouts held", L.ids("breakouts")))
    else:
        f.append(("breakouts", "breakouts from the range", 0, "no clear pattern of breakouts", L.ids("breakouts")))
    vc = (sig["regime"] or {}).get("volatility_change")
    f.append(("volatility_change", "volatility contraction", 1 if vc == "CONTRACTION" else -1 if vc == "EXPANSION" else 0,
              f"band width is {'contracting' if vc == 'CONTRACTION' else 'expanding' if vc == 'EXPANSION' else 'unchanged'}", L.ids("volatility_regime")))
    htl = sig["htf_labels"]
    if htl:
        rngs = sum(1 for x in htl if x in RANGES)
        trs = sum(1 for x in htl if x in TRENDS)
        f.append(("higher_timeframe", "higher-timeframe structure", 1 if rngs > trs else -1 if trs > rngs else 0, f"{rngs} higher timeframe(s) range and {trs} trend", L.ids("structure")))
    else:
        f.append(("higher_timeframe", "higher-timeframe structure", 0, "no higher timeframe could be built", []))
    return f


def _vol_features(sig: Dict[str, Any], L: EvidenceLedger) -> List[Tuple[str, str, int, str, List[str]]]:
    f: List[Tuple[str, str, int, str, List[str]]] = []
    rg = sig["regime"] or {}
    vol, vc = rg.get("volatility"), rg.get("volatility_change")
    if vol in ("HIGH", "EXTREME") or vc == "EXPANSION":
        f.append(("elevated", "volatility is elevated", 1, f"volatility is {str(vol).lower()}" + (f" and {vc.lower()}" if vc else ""), L.ids("volatility_regime", "realised_vol")))
    elif vol:
        f.append(("elevated", "volatility is elevated", -1, f"volatility is {vol.lower()}: there is no burst to explain", L.ids("volatility_regime", "realised_vol")))
    else:
        f.append(("elevated", "volatility is elevated", 0, "volatility regime is not available", []))
    if sig["label"]:
        f.append(("no_break", "no break of structure", -1 if sig["break"] else 1,
                  "the structure has broken" if sig["break"] else "the swing structure has not broken", L.ids("structure_break", "structure")))
    else:
        f.append(("no_break", "no break of structure", 0, "structure not available", []))
    recent = [e for k, v in ((sig["anom"] or {}).get("recent") or {}).items() if k in ("volume_spike", "range_spike") for e in v if e.get("bars_ago", 99) <= 20]
    f.append(("spikes", "a recent spike in volume or range", 1 if recent else 0, "a spike occurred within the last 20 bars" if recent else "no recent spike", L.ids("anomaly_counts")))
    a, b = sig["rv_rank_now"], sig["rv_rank_10_ago"]
    if a is not None and b is not None:
        f.append(("cooling", "volatility is already cooling", 1 if a < b - 0.1 else -1 if a > b + 0.1 else 0,
                  f"volatility rank went from {b:.2f} to {a:.2f} over 10 bars", L.ids("realised_vol")))
    else:
        f.append(("cooling", "volatility is already cooling", 0, "not enough history", []))
    return f


def _artifact_features(sig: Dict[str, Any], L: EvidenceLedger) -> List[Tuple[str, str, int, str, List[str]]]:
    q, fr = sig["quality"] or {}, sig["freshness"] or {}
    bt = (q.get("outliers") or {}).get("bad_tick_suspects", 0) or 0
    oc = (q.get("outliers") or {}).get("count", 0) or 0
    f: List[Tuple[str, str, int, str, List[str]]] = []
    f.append(("bad_ticks", "bad prints in the data", 1 if bt else -1 if oc == 0 else 0, f"{bt} bad-tick suspect(s) and {oc} extreme move(s) were flagged", []))
    rating = q.get("rating")
    f.append(("quality", "data quality", 1 if rating in ("POOR", "FAIR") and (q.get("failed_checks")) else -1 if rating == "GOOD" else 0,
              f"data rating {rating}" + (f"; failed checks: {', '.join(q.get('failed_checks', [])[:3])}" if q.get("failed_checks") else ""), []))
    f.append(("freshness", "data is current", 1 if fr.get("fresh") is False else -1 if fr.get("fresh") else 0, str(fr.get("statement") or "freshness unknown"), []))
    f.append(("second_source", "a second data source agrees", 0, "no second source was supplied, so this cannot be tested", []))
    return f


def _status(sup: int, opp: int) -> str:
    tested = sup + opp
    if tested < 4:
        return "UNTESTED"
    if sup / tested >= 0.7 and opp <= 1:
        return "SUPPORTED"
    if opp / tested >= 0.7:
        return "WEAK"
    return "CONTESTED"


def _build(hid: str, title: str, statement: str, feats: List[Tuple[str, str, int, str, List[str]]], mode: str, invalidation: List[str],
           would: List[str], sig: Dict[str, Any], n_bars: int, tf_conflict: bool) -> Dict[str, Any]:
    checks = []
    for cid, text, v, why, refs in feats:
        res = "UNTESTED" if v == 0 else ("SUPPORTS" if (v > 0) == (mode == "pro") else "OPPOSES")
        checks.append(_chk(cid, text, res, why, refs))
    sup = sum(1 for c in checks if c["result"] == "SUPPORTS")
    opp = sum(1 for c in checks if c["result"] == "OPPOSES")
    unt = len(checks) - sup - opp
    h = {"id": hid, "title": title, "statement": statement, "checks": checks,
         "balance": {"supports": sup, "opposes": opp, "untested": unt, "tested": sup + opp,
                     "text": f"{sup} {'supports' if sup == 1 else 'support'} it, {opp} {'opposes' if opp == 1 else 'oppose'} it and {unt} could not be tested (of {len(checks)} checks)"},
         "status": _status(sup, opp), "invalidation": invalidation, "would_strengthen": would,
         "scope": {"instrument_timeframe": "the analysed timeframe", "note": "a statement about the evidence in this sample, not a forecast"},
         "expiry": {"bars": EXPIRY_BARS, "note": f"re-evaluate after {EXPIRY_BARS} bars or when an invalidation condition is met"}}
    indep = any(c["id"] in INDEPENDENT_FAMILIES and c["result"] == "SUPPORTS" for c in checks)
    h["independent_confirmation"] = indep
    h["strength"] = strength(h, (sig["quality"] or {}).get("rating"), n_bars, tf_conflict, False, indep)
    if not indep and sup >= 3:
        h["strength_note"] = "every supporting check comes from the same price series; there is no independent confirmation (volume, a higher timeframe or a second source), so the label is capped at LIMITED"
    return h


def generate(sig: Dict[str, Any], L: EvidenceLedger, n_bars: int, tf_conflict: bool) -> List[Dict[str, Any]]:
    """The set of competing hypotheses that fit what the structure and regime show."""
    out: List[Dict[str, Any]] = []
    ts = (sig["struct"] or {}).get("trend_structure") or {}
    hi, lo = ts.get("last_swing_high"), ts.get("last_swing_low")
    d = sig["prior"]
    if d is not None:
        up = d > 0
        name = "uptrend" if up else "downtrend"
        feats = _features(sig, d, L)
        if sig["context"] == "RANGE_BREAK":
            ct = f"Follow-through: the break {'up' if up else 'down'} continues"
            rt = "Failed break: price returns into the range"
            cs, rs = (f"The {'upward' if up else 'downward'} break of the range keeps going.", "The break was false and price goes back inside the range.")
        else:
            ct, rt = f"Continuation: the {name} resumes", f"Reversal: the {name} is turning {'down' if up else 'up'}"
            cs, rs = (f"The {name} is intact and continues.", f"The {name} has ended and the market is turning {'down' if up else 'up'}.")
        lvl_c = lo if up else hi
        lvl_r = hi if up else lo
        out.append(_build("CONTINUATION", ct, cs, feats, "pro", [f"a close {'below' if up else 'above'} {lvl_c}" if lvl_c else "a break of the last swing against the trend"],
                          ["a confirmed new swing in the trend's direction", "agreement of the higher timeframes"], sig, n_bars, tf_conflict))
        out.append(_build("REVERSAL", rt, rs, feats, "anti", [f"a close {'above' if up else 'below'} {lvl_r}" if lvl_r else "a new swing in the old trend's direction"],
                          [f"a lower high and a lower low ({'down' if up else 'up'} swing sequence) on the analysed timeframe", "a break of the last swing against the old trend, confirmed on a higher timeframe"],
                          sig, n_bars, tf_conflict))
    out.append(_build("RANGE_FORMATION", "Range formation: price is consolidating without a trend", "Price is moving sideways between a ceiling and a floor.",
                      _range_features(sig, L), "pro", [f"a decisive close above {hi} or below {lo}" if hi and lo else "a decisive close outside the recent swing high or low"],
                      ["more swings that stay between the same highs and lows", "contracting volatility"], sig, n_bars, tf_conflict))
    out.append(_build("TEMPORARY_VOLATILITY", "Temporary volatility: a burst without a change of direction", "The recent movement is a volatility burst that does not change the trend.",
                      _vol_features(sig, L), "pro", ["a break of the swing structure", "volatility staying elevated for many more bars"],
                      ["volatility rank falling back", "price returning inside the prior structure"], sig, n_bars, tf_conflict))
    q = sig["quality"] or {}
    if (q.get("outliers") or {}).get("count") or q.get("rating") in ("POOR", "FAIR") or (sig["freshness"] or {}).get("fresh") is False:
        out.append(_build("DATA_ARTIFACT", "Data artifact: the pattern comes from problems in the data", "Bad prints, gaps or stale data produce what looks like a market event.",
                          _artifact_features(sig, L), "pro", ["a second independent source that shows the same prices"], ["a second source that disagrees"], sig, n_bars, tf_conflict))
    return out


def lead(hyps: List[Dict[str, Any]], gate_ok: bool) -> Dict[str, Any]:
    """Which hypothesis, if any, the evidence currently favours. It is allowed to be none."""
    if not gate_ok:
        return {"leading": None, "reading": "A strong conclusion is blocked by missing, stale or unusable critical data.", "no_hypothesis_ahead": True}
    art = next((h for h in hyps if h["id"] == "DATA_ARTIFACT"), None)
    if art and art["status"] == "SUPPORTED":
        return {"leading": "DATA_ARTIFACT", "reading": "The data itself may explain what is seen; no market conclusion should be drawn until the data is checked.", "no_hypothesis_ahead": False}
    cand = [h for h in hyps if h["status"] == "SUPPORTED" and h["id"] != "DATA_ARTIFACT"]
    cand.sort(key=lambda h: (h["balance"]["supports"] - h["balance"]["opposes"], h["balance"]["tested"]), reverse=True)
    if not cand:
        return {"leading": None, "no_hypothesis_ahead": True,
                "reading": "No explanation is adequately supported yet. Evidence points in different directions or too few checks could be tested."}
    best = cand[0]
    if len(cand) > 1 and (cand[1]["balance"]["supports"] - cand[1]["balance"]["opposes"]) >= (best["balance"]["supports"] - best["balance"]["opposes"]):
        return {"leading": None, "no_hypothesis_ahead": True, "reading": f"Two explanations are about equally supported: {best['title']} and {cand[1]['title']}."}
    weaker = [h["title"] for h in hyps if h["status"] == "WEAK" and h["id"] != "DATA_ARTIFACT"]
    return {"leading": best["id"], "no_hypothesis_ahead": False,
            "reading": f"The evidence favours: {best['title']} ({best['strength']} evidence; {best['balance']['text']})." + (f" Weakened by the evidence: {'; '.join(weaker)}." if weaker else "")}
