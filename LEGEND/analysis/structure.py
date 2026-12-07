"""Market structure (method structure@1.1): swings, trend structure at two scales, breakouts, zones and structural breaks.

A swing is confirmed only after price has reversed by a set number of ATRs, so it is known only afterwards (no look-ahead).
Trend labels need three consecutive rising (or falling) swing highs AND lows with real net progress; that rule was calibrated
on driftless random walks, where it labels about one bar in ten as trending (the first draft rule labelled about one in three).
A break is measured against the trend that was actually established, and against its invalidation level.
Support and resistance zones are estimates from past turning points. They are not barriers.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from ..core import stats as S
from ..core.util import iso, r
from .frame import Frame

METHOD = "structure@1.1"
MAJOR_MULT = 5.0
Swing = Tuple[int, float, str, int]


def zigzag(h: List[float], l: List[float], atr: List[float], mult: float) -> Tuple[List[Tuple[int, float, str, int]], Dict[str, Any]]:
    """Confirmed swings as (index, price, 'H' or 'L', index at which it became known) and the unconfirmed current leg."""
    n = len(h)
    swings: List[Tuple[int, float, str, int]] = []
    d = 0
    hi_i = lo_i = 0
    hi_v, lo_v = h[0], l[0]
    for t in range(1, n):
        a = atr[t] if atr[t] == atr[t] and atr[t] > 0 else None
        if a is None:
            if h[t] > hi_v: hi_i, hi_v = t, h[t]
            if l[t] < lo_v: lo_i, lo_v = t, l[t]
            continue
        thr = mult * a
        if d == 0:
            if h[t] > hi_v: hi_i, hi_v = t, h[t]
            if l[t] < lo_v: lo_i, lo_v = t, l[t]
            if hi_v - l[t] >= thr and hi_i > lo_i - 1 and hi_i != t:
                swings.append((hi_i, hi_v, "H", t)); d = -1; lo_i, lo_v = t, l[t]
            elif h[t] - lo_v >= thr and lo_i != t:
                swings.append((lo_i, lo_v, "L", t)); d = 1; hi_i, hi_v = t, h[t]
        elif d == 1:
            if h[t] > hi_v:
                hi_i, hi_v = t, h[t]
            elif hi_v - l[t] >= thr:
                swings.append((hi_i, hi_v, "H", t)); d = -1; lo_i, lo_v = t, l[t]
        else:
            if l[t] < lo_v:
                lo_i, lo_v = t, l[t]
            elif h[t] - lo_v >= thr:
                swings.append((lo_i, lo_v, "L", t)); d = 1; hi_i, hi_v = t, h[t]
    leg = {"direction": "UP" if d == 1 else "DOWN" if d == -1 else "NONE",
           "extreme_index": hi_i if d == 1 else lo_i if d == -1 else None,
           "extreme_price": hi_v if d == 1 else lo_v if d == -1 else None}
    return swings, leg


def _amp(sw: List[Swing]) -> float:
    pts = [p for _, p, _, _ in sw[-9:]]
    d = [abs(b - a) for a, b in zip(pts, pts[1:])]
    return sum(d) / len(d) if d else 0.0


def label_of(sw: List[Swing]) -> Tuple[str, str, List[str]]:
    """Label from the last three swing highs and lows. Needs at least three of each."""
    highs = [x[1] for x in sw if x[2] == "H"][-3:]
    lows = [x[1] for x in sw if x[2] == "L"][-3:]
    if len(highs) < 3 or len(lows) < 3:
        return "UNDEFINED", "fewer than three confirmed swing highs and lows", []
    amp = _amp(sw)
    seq = ["HH" if highs[2] > highs[1] else "LH", "HL" if lows[2] > lows[1] else "LL"]
    if amp > 0 and (max(highs) - min(highs)) <= amp and (max(lows) - min(lows)) <= amp:
        return "RANGE", "the last three swing highs and lows all sit within about one typical swing of each other", seq
    if highs[2] > highs[1] > highs[0] and lows[2] > lows[1] > lows[0] and (highs[2] - highs[0]) >= amp and (lows[2] - lows[0]) >= amp:
        return "UPTREND", "three consecutive higher swing highs and higher swing lows, with net progress of at least one typical swing", seq
    if highs[2] < highs[1] < highs[0] and lows[2] < lows[1] < lows[0] and (highs[0] - highs[2]) >= amp and (lows[0] - lows[2]) >= amp:
        return "DOWNTREND", "three consecutive lower swing highs and lower swing lows, with net progress of at least one typical swing", seq
    if highs[2] > highs[1] and lows[2] < lows[1]:
        return "EXPANDING_RANGE", "the latest swing high is higher and the latest swing low is lower", seq
    if highs[2] < highs[1] and lows[2] > lows[1]:
        return "CONTRACTING_RANGE", "the latest swing high is lower and the latest swing low is higher", seq
    return "MIXED", "the swing sequence is not clean in either direction", seq


def scan(swings: List[Swing], n: int) -> Dict[str, Any]:
    """Walk the swings in order, using only what was known at each step. Tracks the trend that was last established."""
    cur, reason, seq = "UNDEFINED", "fewer than three confirmed swing highs and lows", []
    hist: List[Dict[str, Any]] = []
    est: Optional[Dict[str, Any]] = None
    prev: Optional[str] = None
    for k in range(6, len(swings) + 1):
        part = swings[max(0, k - 12):k]
        lab, why, sq = label_of(part)
        cur, reason, seq = lab, why, sq
        if lab != prev:
            hist.append({"label": lab, "known_at_index": part[-1][3], "bars_ago": n - 1 - part[-1][3]})
            prev = lab
        if lab in ("UPTREND", "DOWNTREND"):
            up = lab == "UPTREND"
            kind = "L" if up else "H"
            lvl = next(x[1] for x in reversed(part) if x[2] == kind)
            est = {"dir": 1 if up else -1, "label": lab, "level": lvl, "known_at_index": part[-1][3],
                   "level_kind": "last higher low" if up else "last lower high"}
    if est is not None:
        est["bars_ago"] = n - 1 - est["known_at_index"]
        spacing = n / max(1, len(swings))
        est["live"] = est["bars_ago"] <= max(120.0, 8 * spacing)
    return {"label": cur, "reason": reason, "sequence": seq, "history": hist[-5:], "established": est}


def _status(sc: Dict[str, Any], close: float, a_last: Optional[float], leg: Dict[str, Any],
            swings: List[Swing]) -> Tuple[str, Optional[Dict[str, Any]], Optional[str], Optional[str]]:
    """(status, break, weakening kind, warning text). Status is NONE, INTACT, WEAKENING or BROKEN, judged against the established trend."""
    est = sc["established"]
    if not est or not est["live"]:
        return "NONE", None, None, None
    up = est["dir"] > 0
    crossed = close < est["level"] if up else close > est["level"]
    if crossed:
        brk: Dict[str, Any] = {"type": "BREAK_OF_STRUCTURE_DOWN" if up else "BREAK_OF_STRUCTURE_UP", "level": r(est["level"]),
                               "note": f"close is {'below' if up else 'above'} the {est['level_kind']} of the earlier {'uptrend' if up else 'downtrend'}"}
        if a_last:
            depth = abs(close - est["level"]) / a_last
            brk["depth_atr"] = r(depth, 2)
            brk["assessment"] = "a decisive break" if depth >= 0.5 else "a marginal break that may be noise"
        return "BROKEN", brk, None, None
    if sc["label"] != est["label"]:
        return "WEAKENING", None, "UNCLEAN_SEQUENCE", None
    # the label is still the trend, but an unconfirmed move against it may already be much deeper than a typical swing
    kind = "H" if up else "L"
    ref = next((x[1] for x in reversed(swings) if x[2] == kind), None)
    ex = leg.get("extreme_price")
    amp = _amp(swings)
    if ref is not None and ex is not None and amp > 0 and leg.get("direction") == ("DOWN" if up else "UP"):
        depth = (ref - ex) if up else (ex - ref)
        if depth >= 2.0 * amp:
            how = f"has already retraced {depth / a_last:.1f} ATR" if a_last else "is already deep"
            return "WEAKENING", None, "DEEP_COUNTER_LEG", (f"the current move against the {'uptrend' if up else 'downtrend'} {how}, "
                                                           "more than twice a typical swing, and no new swing has been confirmed yet")
    return "INTACT", None, None, None


def _pack(sc: Dict[str, Any], close: float, a_last: Optional[float], swings: List[Swing], n: int, leg: Dict[str, Any]) -> Dict[str, Any]:
    status, brk, wkind, leg_warn = _status(sc, close, a_last, leg, swings)
    est = sc["established"] if status != "NONE" else None
    highs = [(p, i) for i, p, k, _ in swings if k == "H"]
    lows = [(p, i) for i, p, k, _ in swings if k == "L"]
    if brk is None and sc["label"] in ("RANGE", "EXPANDING_RANGE", "CONTRACTING_RANGE", "MIXED") and highs and lows:
        if close > highs[-1][0]:
            brk = {"type": "RANGE_BREAK_UP", "level": r(highs[-1][0]), "note": "close is above the last swing high"}
        elif close < lows[-1][0]:
            brk = {"type": "RANGE_BREAK_DOWN", "level": r(lows[-1][0]), "note": "close is below the last swing low"}
        if brk and a_last:
            depth = abs(close - brk["level"]) / a_last
            brk["depth_atr"] = r(depth, 2)
            brk["assessment"] = "a decisive break" if depth >= 0.5 else "a marginal break that may be noise"
    direction = None
    if est and status in ("INTACT", "WEAKENING"):
        direction = "UP" if est["dir"] > 0 else "DOWN"
    warn = leg_warn
    if status == "WEAKENING" and warn is None:
        warn = f"the earlier {'uptrend' if est['dir'] > 0 else 'downtrend'} no longer shows a clean swing sequence; its {est['level_kind']} at {r(est['level'])} has not been broken"
    return {"label": sc["label"], "reason": sc["reason"], "sequence": sc["sequence"], "status": status, "weakening": wkind, "direction": direction, "warning": warn, "break": brk,
            "established": ({"direction": "UP" if est["dir"] > 0 else "DOWN", "invalidation_level": r(est["level"]), "level_kind": est["level_kind"],
                             "bars_ago": est["bars_ago"]} if est else None),
            "label_history": sc["history"], "swings": len(swings),
            "last_swing_high": r(highs[-1][0]) if highs else None, "last_swing_low": r(lows[-1][0]) if lows else None}


def _cluster(prices: List[Tuple[float, int]], tol: float) -> List[Dict[str, Any]]:
    zones: List[Dict[str, Any]] = []
    for p, idx in sorted(prices):
        if zones and p - zones[-1]["high"] <= tol:
            z = zones[-1]
            z["high"] = p
            z["members"].append((p, idx))
        else:
            zones.append({"low": p, "high": p, "members": [(p, idx)]})
    for z in zones:
        z["touches"] = len(z["members"])
        z["mid"] = sum(p for p, _ in z["members"]) / z["touches"]
        z["last_index"] = max(i for _, i in z["members"])
    return zones


def structure(fr: Frame) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    b, cfg, n = fr.bars, fr.cfg, len(fr)
    obs: List[Dict[str, Any]] = []
    out: Dict[str, Any] = {"timeframe": fr.name, "method": METHOD, "bars": n}
    if b.close_only:
        return {**out, "available": False, "unavailable": ["needs highs and lows (only closes were supplied)"]}, obs
    if n < cfg.min_bars_structure:
        return {**out, "available": False, "unavailable": [f"needs at least {cfg.min_bars_structure} bars, found {n}"]}, obs
    atr = fr.atr
    swings, leg = zigzag(b.h, b.l, atr, cfg.swing_atr_mult)
    major, major_leg = zigzag(b.h, b.l, atr, MAJOR_MULT)
    out["available"] = True
    out["swing_rule"] = f"a swing is confirmed after a reversal of {cfg.swing_atr_mult:g} ATR (minor) or {MAJOR_MULT:g} ATR (major)"
    out["swings_total"] = len(swings)
    last = swings[-8:]
    out["recent_swings"] = [{"time": iso(b.ts[i]), "price": r(p), "type": k, "confirmed_after_bars": t - i} for i, p, k, t in last]
    i = n - 1
    close = b.c[i]
    a_last = atr[i] if atr[i] == atr[i] and atr[i] > 0 else None
    ts = _pack(scan(swings, n), close, a_last, swings, n, leg)
    out["trend_structure"] = ts
    out["major_structure"] = _pack(scan(major, n), close, a_last, major, n, major_leg) if len(major) >= 6 else {"label": "UNDEFINED", "status": "NONE", "direction": None, "swings": len(major),
                                                                                                    "reason": "too few major swings (reversals of 5 ATR) to label"}
    out["current_leg"] = {**leg, "extreme_price": r(leg["extreme_price"]) if leg["extreme_price"] else None,
                          "extreme_time": iso(b.ts[leg["extreme_index"]]) if leg["extreme_index"] is not None else None, "note": "not a confirmed swing yet"}
    label, status, broken = ts["label"], ts["status"], ts["break"]
    est = ts["established"]
    if status == "INTACT":
        txt = f"Swing structure: {label.lower()} intact; it is invalidated by a close {'below' if est['direction'] == 'UP' else 'above'} {est['invalidation_level']} ({est['level_kind']})."
    elif status == "WEAKENING":
        txt = f"Swing structure: {ts['warning']}."
    elif status == "BROKEN":
        txt = f"Swing structure: the earlier {'uptrend' if est['direction'] == 'UP' else 'downtrend'} has been broken."
    else:
        txt = f"Swing structure: {label.replace('_', ' ').lower()} ({ts['reason']})."
    obs.append({"kind": "structure", "text": txt, "value": {k: ts[k] for k in ("label", "status", "direction", "established", "sequence")}, "method": METHOD, "role": "FACT"})
    if broken:
        obs.append({"kind": "structure_break", "text": f"{broken['type'].replace('_', ' ').lower().capitalize()}: {broken['note']} ({broken.get('assessment', 'depth not assessed')}).",
                    "value": broken, "method": METHOD, "role": "FACT"})
    mj = out["major_structure"]
    if mj.get("label") not in (None, "UNDEFINED"):
        obs.append({"kind": "major_structure", "text": f"Major swing structure ({MAJOR_MULT:g} ATR swings): {mj['label'].replace('_', ' ').lower()}"
                    + (f", {mj['status'].lower()}" if mj["status"] != "NONE" else "") + ".", "value": {k: mj.get(k) for k in ("label", "status", "direction", "established")},
                    "method": METHOD, "role": "FACT"})
    # breakouts and failed breakouts (Donchian 20, prior bars only)
    dh, dl = fr.donchian(20)
    events: List[Dict[str, Any]] = []
    for t in range(21, n):
        up_level, dn_level = dh[t - 1], dl[t - 1]
        a = atr[t] if atr[t] == atr[t] else 0.0
        if b.c[t] > up_level + 0.25 * a and b.c[t - 1] <= dh[t - 2]:
            events.append({"index": t, "dir": "UP", "level": up_level})
        elif b.c[t] < dn_level - 0.25 * a and b.c[t - 1] >= dl[t - 2]:
            events.append({"index": t, "dir": "DOWN", "level": dn_level})
    recent = [e for e in events if e["index"] >= n - 120]
    for e in recent:
        after = b.c[e["index"] + 1: e["index"] + 6]
        if not after:
            e["status"] = "UNCONFIRMED (latest bar)"
        elif e["dir"] == "UP":
            e["status"] = "FAILED" if min(after) < e["level"] else "HELD"
        else:
            e["status"] = "FAILED" if max(after) > e["level"] else "HELD"
    by_dir = {d_: {"failed": sum(1 for e in recent if e["dir"] == d_ and e["status"] == "FAILED"), "held": sum(1 for e in recent if e["dir"] == d_ and e["status"] == "HELD")} for d_ in ("UP", "DOWN")}
    out["breakouts"] = {"recent": [{"time": iso(b.ts[e["index"]]), "direction": e["dir"], "level": r(e["level"]), "status": e["status"]} for e in recent[-6:]],
                        "by_direction": by_dir,
                        "failed_in_last_120": sum(1 for e in recent if e["status"] == "FAILED"),
                        "held_in_last_120": sum(1 for e in recent if e["status"] == "HELD")}
    if recent:
        obs.append({"kind": "breakouts", "text": f"{out['breakouts']['failed_in_last_120']} of the last {len(recent)} 20-bar breakouts failed within 5 bars.",
                    "value": out["breakouts"], "method": METHOD, "role": "FACT"})
    # support and resistance zones from the last confirmed swings
    pts = [(p, idx) for idx, p, k, _ in swings[-24:]]
    zones: List[Dict[str, Any]] = []
    if pts and a_last:
        for z in _cluster(pts, 0.5 * a_last):
            age = n - 1 - z["last_index"]
            strength = ("STRONG" if z["touches"] >= 3 and age < 0.5 * n else "MODERATE" if z["touches"] >= 2 else "WEAK")
            zones.append({"low": r(z["low"]), "high": r(z["high"]), "mid": r(z["mid"]), "touches": z["touches"], "last_touch": iso(b.ts[z["last_index"]]),
                          "bars_since_touch": age, "strength": strength, "role": "SUPPORT" if z["mid"] < close else "RESISTANCE",
                          "distance_atr": r(abs(close - z["mid"]) / a_last, 2)})
        zones.sort(key=lambda z: z["distance_atr"])
    out["zones"] = {"nearest": zones[:6], "note": "estimates from past turning points; price can and does pass through them"}
    sup = [z for z in zones if z["role"] == "SUPPORT"]
    res = [z for z in zones if z["role"] == "RESISTANCE"]
    if sup:
        obs.append({"kind": "support", "text": f"Nearest support zone {sup[0]['low']}–{sup[0]['high']} ({sup[0]['touches']} touches, {sup[0]['distance_atr']} ATR away).", "value": sup[0], "method": METHOD, "role": "FACT"})
    if res:
        obs.append({"kind": "resistance", "text": f"Nearest resistance zone {res[0]['low']}–{res[0]['high']} ({res[0]['touches']} touches, {res[0]['distance_atr']} ATR away).", "value": res[0], "method": METHOD, "role": "FACT"})
    out["invalidation_levels"] = {
        "if_uptrend_is_wrong_below": (est["invalidation_level"] if est and est["direction"] == "UP" else ts["last_swing_low"]),
        "if_downtrend_is_wrong_above": (est["invalidation_level"] if est and est["direction"] == "DOWN" else ts["last_swing_high"])}
    return out, obs


def compare_timeframes(structs: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Flag timeframes whose trend structure points in opposite directions."""
    dirs: Dict[str, str] = {}
    for tf, s in structs.items():
        d = (s.get("trend_structure") or {}).get("direction")
        if d:
            dirs[tf] = d
    out = []
    keys = list(dirs)
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            if dirs[a] != dirs[b]:
                out.append({"timeframes": [a, b], "says": {a: dirs[a], b: dirs[b]},
                            "note": "the timeframes disagree; this is kept visible rather than averaged away"})
    return out
