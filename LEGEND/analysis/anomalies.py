"""Anomalies and manipulation hypotheses (method anomalies@1.0).

It reports what is observable: volume spikes, range spikes, gaps, wick rejections, spike-and-reverse bars and repeated
failed breakouts. A manipulation HYPOTHESIS is raised only when two or more different kinds of anomaly occur together, and
it always comes with the ordinary explanations, what would tell them apart, and the evidence that would be needed.
Manipulation, hidden intent or coordination is never asserted from price movement alone.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from ..core import stats as S
from ..core.util import iso, r
from .frame import Frame

METHOD = "anomalies@1.0"
WINDOW = 500
CO_WINDOW = 5

ALTERNATIVES = [
    {"name": "ordinary volatility", "looks_like": "a large move that fits the market's normal volatility",
     "tells_apart": "compare the move with the usual size of moves (the ATR and the volatility rank)"},
    {"name": "news or a scheduled event", "looks_like": "a sharp move at a known release or headline",
     "tells_apart": "a dated news or calendar entry at the same time; without one this stays untested"},
    {"name": "forced liquidations or stop runs by many ordinary traders", "looks_like": "a fast move through a round level, then a reversal",
     "tells_apart": "liquidation and open-interest data for the same period; candles alone cannot show it"},
    {"name": "thin liquidity", "looks_like": "a large range on low volume",
     "tells_apart": "volume and spread around the event; a thin market moves on little trading"},
    {"name": "a data error or bad print", "looks_like": "one extreme tick that reverses at once",
     "tells_apart": "a second data source for the same time; the validation report lists bad-tick suspects"},
]
NEEDED = ["trade-by-trade or order-book data for the time of the event", "the same event on a second venue or data source",
          "dated news, filings or announcements around the event", "liquidation and open-interest data, where it exists"]


def _kind_events(fr: Frame, lo: int) -> Dict[str, List[Dict[str, Any]]]:
    b, n = fr.bars, len(fr)
    atr, tr = fr.atr, fr.tr
    ev: Dict[str, List[Dict[str, Any]]] = {"volume_spike": [], "range_spike": [], "gap": [], "wick_rejection": [], "spike_and_reverse": []}
    if b.has_volume:
        lv = [math.log(x) if x > 0 else float("nan") for x in b.v[lo:n]]
        z = S.robust_z(lv)
        for k, v in enumerate(z):
            if v == v and v > 4.0:
                ev["volume_spike"].append({"i": lo + k, "z": r(v, 1)})
    for i in range(max(lo, 15), n):
        a = atr[i - 1]
        if not (a == a and a > 0):
            continue
        if tr[i] > 3.0 * a:
            ev["range_spike"].append({"i": i, "range_atr": r(tr[i] / a, 1)})
        if abs(b.o[i] - b.c[i - 1]) > 1.0 * a:
            ev["gap"].append({"i": i, "gap_atr": r(abs(b.o[i] - b.c[i - 1]) / a, 1), "direction": "UP" if b.o[i] > b.c[i - 1] else "DOWN"})
        rng = b.h[i] - b.l[i]
        if rng > 1.2 * a and not b.close_only:
            up_w = (b.h[i] - max(b.o[i], b.c[i])) / rng
            dn_w = (min(b.o[i], b.c[i]) - b.l[i]) / rng
            if up_w >= 0.6:
                ev["wick_rejection"].append({"i": i, "side": "UPPER", "wick_share": r(up_w, 2)})
            elif dn_w >= 0.6:
                ev["wick_rejection"].append({"i": i, "side": "LOWER", "wick_share": r(dn_w, 2)})
        body = b.c[i] - b.o[i]
        if abs(body) > 2.0 * a and i + 1 < n:
            back = (b.c[i + 1] - b.c[i]) * (1 if body > 0 else -1)
            if back <= -0.7 * abs(body):
                ev["spike_and_reverse"].append({"i": i, "move_atr": r(abs(body) / a, 1), "reversed_share": r(-back / abs(body), 2)})
    return ev


def _failed_breakouts(fr: Frame, lo: int) -> List[Dict[str, Any]]:
    """Repeated failed probes of the same level: a new 20-bar extreme that closes back inside and stays there."""
    b, n = fr.bars, len(fr)
    dh, dl = fr.donchian(20)
    atr = fr.atr
    probes: List[Tuple[str, float, int]] = []
    for i in range(max(lo, 22), n - 3):
        a = atr[i - 1]
        if not (a == a and a > 0) or dh[i - 1] != dh[i - 1]:
            continue
        if b.h[i] > dh[i - 1] and all(b.c[j] < dh[i - 1] for j in range(i, i + 4)):
            probes.append(("UP", dh[i - 1], i))
        elif b.l[i] < dl[i - 1] and all(b.c[j] > dl[i - 1] for j in range(i, i + 4)):
            probes.append(("DOWN", dl[i - 1], i))
    out: List[Dict[str, Any]] = []
    for side in ("UP", "DOWN"):
        pts = sorted((lv, i) for s_, lv, i in probes if s_ == side)
        grp: List[Tuple[float, int]] = []
        for lv, i in pts:
            a = atr[i - 1]
            if grp and lv - grp[-1][0] > 0.3 * a:
                if len(grp) >= 3:
                    out.append({"side": side, "level": r(S.mean([g[0] for g in grp])), "attempts": len(grp), "last": iso(b.ts[max(g[1] for g in grp)])})
                grp = []
            grp.append((lv, i))
        if len(grp) >= 3:
            out.append({"side": side, "level": r(S.mean([g[0] for g in grp])), "attempts": len(grp), "last": iso(b.ts[max(g[1] for g in grp)])})
    return out


def anomalies(fr: Frame, bad_tick_suspects: int = 0) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    b, n = fr.bars, len(fr)
    base: Dict[str, Any] = {"timeframe": fr.name, "method": METHOD, "bars": n}
    if n < 60:
        return {**base, "available": False, "unavailable": [f"needs at least 60 bars, found {n}"]}, []
    lo = max(1, n - WINDOW)
    ev = _kind_events(fr, lo)
    fails = _failed_breakouts(fr, lo)
    counts = {k: len(v) for k, v in ev.items()}
    counts["repeated_failed_breakouts"] = len(fails)
    # a cluster of wick rejections in a short stretch counts as one kind of anomaly
    wr = [e["i"] for e in ev["wick_rejection"]]
    wick_cluster = [wr[k] for k in range(len(wr) - 2) if wr[k + 2] - wr[k] <= 20]
    counts["wick_rejection_cluster"] = len(set(wick_cluster))
    out: Dict[str, Any] = {**base, "available": True, "window_bars": n - lo, "counts": counts, "repeated_failed_breakouts": fails,
                           "recent": {k: [{**e, "time": iso(b.ts[e["i"]]), "bars_ago": n - 1 - e["i"]} for e in v[-3:]] for k, v in ev.items() if v},
                           "bad_tick_suspects": bad_tick_suspects}
    for k in out["recent"]:
        for e in out["recent"][k]:
            e.pop("i", None)
    obs: List[Dict[str, Any]] = []
    kinds_now = {k: v for k, v in counts.items() if v and k != "wick_rejection"}
    if kinds_now:
        obs.append({"kind": "anomaly_counts", "text": "Unusual bars in the last " + f"{n - lo} bars: " + ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in kinds_now.items()) + ".",
                    "value": counts, "method": METHOD, "role": "FACT"})
    else:
        obs.append({"kind": "anomaly_counts", "text": f"No unusual bars stood out in the last {n - lo} bars.", "value": counts, "method": METHOD, "role": "FACT"})
    for f in fails:
        obs.append({"kind": "failed_breakouts", "text": f"{f['attempts']} failed {f['side'].lower()}side attempts near {f['level']} (last {f['last'][:10]}).", "value": f, "method": METHOD, "role": "FACT"})
    # co-occurrence of different kinds within a few bars: the only trigger for a hypothesis
    pos: List[Tuple[int, str]] = []
    for k, v in ev.items():
        if k in ("gap",):
            continue
        pos += [(e["i"], k) for e in v]
    pos.sort()
    best: Optional[Tuple[int, List[str]]] = None
    for a in range(len(pos)):
        kinds = {pos[a][1]}
        for c_ in range(a + 1, len(pos)):
            if pos[c_][0] - pos[a][0] > CO_WINDOW:
                break
            kinds.add(pos[c_][1])
        if len(kinds) >= 2 and (best is None or len(kinds) > len(best[1]) or (len(kinds) == len(best[1]) and pos[a][0] > best[0])):
            best = (pos[a][0], sorted(kinds))
    hyp: Optional[Dict[str, Any]] = None
    if best:
        i0, kinds = best
        hyp = {"status": "HYPOTHESIS_NOT_ESTABLISHED", "at": iso(b.ts[i0]), "bars_ago": n - 1 - i0, "observed_together": kinds,
               "statement": (f"Around {iso(b.ts[i0])[:16].replace('T', ' ')} several unusual features occurred together ({', '.join(k.replace('_', ' ') for k in kinds)}). "
                             "That is unusual enough to investigate. It does not show manipulation."),
               "alternatives": ALTERNATIVES, "evidence_needed": NEEDED, "bad_tick_suspects_in_data": bad_tick_suspects,
               "never_asserted": "price movement alone cannot show manipulation, hidden intent or coordination"}
        obs.append({"kind": "manipulation_hypothesis", "text": hyp["statement"], "value": {"at": hyp["at"], "kinds": kinds, "status": hyp["status"]}, "method": METHOD, "role": "HYPOTHESIS"})
    out["manipulation_hypothesis"] = hyp
    out["limitations"] = ["Candles cannot show who traded or why.", "Each anomaly kind has several ordinary explanations."]
    return out, obs
