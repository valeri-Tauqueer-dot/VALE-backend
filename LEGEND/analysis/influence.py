"""Influence mapping (method influence@1.0): do dated events or other markets line up with price behaviour?

Association only. An event window is compared with the market's own normal behaviour and with random windows
("placebo" dates) so that a move that happens often anyway is not credited to the event. Causation is never established
here, and missing context is reported as missing.
"""
from __future__ import annotations

import math
from bisect import bisect_left
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from ..core import stats as S
from ..core.config import LegendConfig
from ..core.util import iso, r
from .frame import Frame

METHOD = "influence@1.0"


def _to_ts(x: Any) -> Optional[float]:
    if isinstance(x, (int, float)):
        v = float(x)
        return v / 1000.0 if v > 1e11 else v
    if isinstance(x, str):
        t = x.strip().replace("Z", "+00:00")
        try:
            d = datetime.fromisoformat(t)
        except ValueError:
            try:
                d = datetime.strptime(t[:10], "%Y-%m-%d")
            except ValueError:
                return None
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.timestamp()
    return None


def _window_z(lr: List[float], t0: int, k: int, pre: int = 60) -> Optional[float]:
    """Abnormal return over bars t0..t0+k-1 in standard deviations, against the 60 bars before t0."""
    if t0 - pre < 1 or t0 + k > len(lr):
        return None
    base = [x for x in lr[t0 - pre:t0] if x == x]
    if len(base) < 30:
        return None
    mu, sd = S.mean(base), S.stdev(base, 1)
    seg = [x for x in lr[t0:t0 + k] if x == x]
    if len(seg) < k or not sd:
        return None
    return (sum(seg) - mu * k) / (sd * math.sqrt(k))


def influence(fr: Frame, cfg: LegendConfig, events: Optional[List[Dict[str, Any]]] = None,
              others: Optional[Dict[str, Frame]] = None, window_bars: int = 3) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    b, n = fr.bars, len(fr)
    base: Dict[str, Any] = {"timeframe": fr.name, "method": METHOD}
    events = [e for e in (events or []) if isinstance(e, dict)]
    others = others or {}
    if not events and not others:
        return {**base, "available": False, "missing": ["context_events"],
                "unavailable": ["no dated events and no other markets were supplied, so no influence is assessed"],
                "note": "a move that happens near an event in time is not shown to be caused by it"}, []
    obs: List[Dict[str, Any]] = []
    out: Dict[str, Any] = {**base, "available": True, "status": "association only; causation is not established"}
    lr = fr.ret
    if events:
        rows: List[Dict[str, Any]] = []
        zs: List[float] = []
        skipped = 0
        for e in events[:200]:
            ts = _to_ts(e.get("time") or e.get("date") or e.get("timestamp"))
            if ts is None or ts < b.ts[0] or ts > b.ts[-1] + (fr.interval_s or 0):
                skipped += 1
                continue
            t0 = bisect_left(b.ts, ts)
            z = _window_z(lr, t0, window_bars)
            if z is None:
                skipped += 1
                continue
            zs.append(z)
            rows.append({"event": str(e.get("label") or e.get("name") or "event")[:80], "time": iso(b.ts[t0]), "abnormal_z": r(z, 2)})
        ev: Dict[str, Any] = {"events_supplied": len(events), "events_assessed": len(zs), "skipped": skipped, "window_bars": window_bars, "rows": rows[:10]}
        if len(zs) >= 3:
            rnd = S.rng(cfg.seed)
            means = sorted(S.mean([zs[rnd.randrange(len(zs))] for _ in zs]) for _ in range(500))
            ev["mean_abnormal_z"] = r(S.mean(zs), 2)
            ev["mean_abnormal_z_interval_95"] = [r(S.quantile(means, 0.025), 2), r(S.quantile(means, 0.975), 2)]
            # placebo: the same statistic on random dates
            valid = [t for t in range(61, n - window_bars)]
            pl = []
            for _ in range(min(500, len(valid))):
                z = _window_z(lr, valid[rnd.randrange(len(valid))], window_bars)
                if z is not None:
                    pl.append(abs(z))
            if pl:
                typical = sum(1 for x in pl if x >= abs(S.mean(zs))) / len(pl)
                ev["placebo"] = {"random_windows": len(pl), "share_at_least_as_large": r(typical, 3),
                                 "reading": "a move this large happens often at random dates, so it is weak evidence of an event effect" if typical > 0.2 else
                                            "a move this large is uncommon at random dates, which makes the event windows noteworthy (still association only)"}
            obs.append({"kind": "event_windows", "text": f"Across {len(zs)} events the average abnormal move over {window_bars} bars was {S.mean(zs):+.2f} standard deviations "
                                                         f"(95% interval {ev['mean_abnormal_z_interval_95'][0]} to {ev['mean_abnormal_z_interval_95'][1]}); association only, causation not established.",
                        "value": ev, "method": METHOD, "role": "FACT"})
        else:
            ev["note"] = "fewer than 3 events could be assessed; no summary is drawn"
        out["events"] = ev
    if others:
        xs: Dict[str, Any] = {}
        mine = {b.ts[i]: lr[i] for i in range(1, n) if lr[i] == lr[i]}
        for name, of in list(others.items())[:6]:
            ot = {of.bars.ts[i]: of.ret[i] for i in range(1, len(of)) if of.ret[i] == of.ret[i]}
            common = sorted(set(mine) & set(ot))
            if len(common) < 60:
                xs[name] = {"available": False, "note": f"only {len(common)} timestamps in common"}
                continue
            a = [mine[t] for t in common]
            c = [ot[t] for t in common]
            res = {"n": len(common), "corr_same_bar": r(S.corr(a, c), 3)}
            lead = {}
            for lag in (-3, -2, -1, 1, 2, 3):
                if lag > 0:
                    cc = S.corr(a[lag:], c[:-lag])          # the other market earlier by `lag` bars
                else:
                    cc = S.corr(a[:lag], c[-lag:])          # this market earlier
                lead[str(lag)] = r(cc, 3)
            res["lead_lag"] = lead
            res["se_of_zero_correlation"] = r(1 / math.sqrt(len(common)), 3)
            res["note"] = "positive lag = the other market moved first. Correlation is not causation, and correlations in returns change over time."
            xs[name] = res
            obs.append({"kind": "cross_market", "text": f"Return correlation with {name}: {res['corr_same_bar']} over {len(common)} shared bars (noise level about +/-{res['se_of_zero_correlation']}).",
                        "value": res, "method": METHOD, "role": "FACT"})
        out["cross_market"] = xs
    return out, obs
