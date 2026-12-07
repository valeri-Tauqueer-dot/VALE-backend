"""Interval inference and resampling to higher timeframes."""
from __future__ import annotations

from typing import List, Optional, Tuple

from ..core.models import Bars
from ..core.stats import median
from ..core.util import INTERVALS


def infer_interval(ts: List[float]) -> Tuple[Optional[float], float]:
    """The bar spacing (snapped to a known interval when within 1%) and how regular the spacing is (0..1)."""
    if len(ts) < 3:
        return None, 0.0
    d = [b - a for a, b in zip(ts, ts[1:]) if b > a]
    if not d:
        return None, 0.0
    m = median(d)
    snapped = m
    for v in INTERVALS.values():
        if abs(m - v) <= 0.01 * v:
            snapped = float(v)
            break
    regular = sum(1 for x in d if abs(x - snapped) <= 0.01 * snapped) / len(d)
    return snapped, regular


def _bucket(ts: float, target: int) -> float:
    if target == 604800:                                   # weeks start on Monday (1970-01-01 was a Thursday)
        return ((ts + 3 * 86400) // 604800) * 604800 - 3 * 86400
    return (ts // target) * target


def resample(bars: Bars, interval_s: float, target_s: int, drop_partial_last: bool = True) -> Tuple[Bars, dict]:
    """Aggregate to a larger timeframe: open of the first bar, highest high, lowest low, close of the last, summed volume."""
    info = {"from": interval_s, "to": target_s, "buckets": 0, "incomplete_buckets": 0, "partial_last_dropped": False}
    if not interval_s or target_s <= interval_s or target_s % int(interval_s) != 0 or len(bars) == 0:
        return bars, {**info, "note": "no resampling was needed or possible"}
    expected = int(target_s // interval_s)
    ts, o, h, l, c, v = [], [], [], [], [], []
    cur = None
    cnt = 0
    for i in range(len(bars)):
        b = _bucket(bars.ts[i], target_s)
        if b != cur:
            if cur is not None:
                info["incomplete_buckets"] += 1 if cnt < expected else 0
            cur, cnt = b, 0
            ts.append(b); o.append(bars.o[i]); h.append(bars.h[i]); l.append(bars.l[i]); c.append(bars.c[i]); v.append(bars.v[i])
        else:
            h[-1] = max(h[-1], bars.h[i]); l[-1] = min(l[-1], bars.l[i]); c[-1] = bars.c[i]; v[-1] += bars.v[i]
        cnt += 1
    if cur is not None:
        info["incomplete_buckets"] += 1 if cnt < expected else 0
    if drop_partial_last and ts and cnt < expected and bars.ts[-1] + interval_s < ts[-1] + target_s:
        for x in (ts, o, h, l, c, v):
            x.pop()
        info["partial_last_dropped"] = True
    info["buckets"] = len(ts)
    out = Bars(ts, o, h, l, c, v, None, None, None, bars.close_only, bars.has_volume)
    return out, info
