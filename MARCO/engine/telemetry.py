"""
VALE MARCO - Telemetry

File:
    MARCO/engine/telemetry.py

Purpose:
    A small, bounded, thread-safe measurement store for MARCO: counters and
    latency samples. Nothing is estimated and nothing is invented:

    * a latency statistic is ``None`` until at least one sample exists;
    * percentiles are computed from the actual window of samples (linear
      interpolation), not assumed;
    * counter names are restricted and capped, so user-controlled text can
      never grow the store without limit.

MARCO's architecture sets no numeric latency target, so none is reported
against. What is measured is what happened in this process since it started
(or since ``reset()``).
"""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from contextlib import contextmanager
from typing import Any, Deque, Dict, Iterator, Optional

from .models import jsonable

MAX_COUNTERS = 200
MAX_SERIES = 40
DEFAULT_WINDOW = 500
_NAME = re.compile(r"^[a-z0-9_.:\-]{1,60}$")


def percentile(sorted_values, p: float) -> Optional[float]:
    """Linear-interpolation percentile of an ALREADY SORTED sequence; None when empty."""

    if not sorted_values:
        return None
    pos = max(0.0, min(100.0, p)) / 100.0 * (len(sorted_values) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (pos - lo) * (sorted_values[hi] - sorted_values[lo])


class Telemetry:
    VERSION = "1.0.0"

    def __init__(self, window: int = DEFAULT_WINDOW) -> None:
        self._window = max(10, int(window))
        self._counters: Dict[str, int] = {}
        self._series: Dict[str, Deque[float]] = {}
        self._totals: Dict[str, Dict[str, float]] = {}
        self._started = time.time()
        self._lock = threading.Lock()

    @staticmethod
    def _clean(name: Any) -> str:
        text = str(name or "").strip().lower().replace(" ", "_")
        return text if _NAME.match(text) else "other"

    def incr(self, name: Any, n: int = 1) -> None:
        key = self._clean(name)
        with self._lock:
            if key not in self._counters and len(self._counters) >= MAX_COUNTERS:
                key = "other"
            self._counters[key] = self._counters.get(key, 0) + int(n)

    def observe(self, name: Any, value: Any) -> None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return
        if number != number or number in (float("inf"), float("-inf")):
            return
        key = self._clean(name)
        with self._lock:
            if key not in self._series and len(self._series) >= MAX_SERIES:
                return
            self._series.setdefault(key, deque(maxlen=self._window)).append(number)
            total = self._totals.setdefault(key, {"count": 0.0, "sum": 0.0, "max": number})
            total["count"] += 1
            total["sum"] += number
            total["max"] = max(total["max"], number)

    @contextmanager
    def timer(self, name: Any) -> Iterator[None]:
        started = time.perf_counter()
        try:
            yield
        finally:
            self.observe(name, (time.perf_counter() - started) * 1000.0)

    def stat(self, name: Any) -> Dict[str, Any]:
        key = self._clean(name)
        with self._lock:
            window = sorted(self._series.get(key, ()))
            total = dict(self._totals.get(key, {}))
        if not window:
            return {"count": 0, "p50": None, "p95": None, "p99": None, "max": None, "mean": None}
        return {"count": int(total["count"]), "window": len(window), "p50": round(percentile(window, 50), 3), "p95": round(percentile(window, 95), 3),
                "p99": round(percentile(window, 99), 3), "max": round(total["max"], 3), "mean": round(total["sum"] / total["count"], 3)}

    def counter(self, name: Any) -> int:
        with self._lock:
            return self._counters.get(self._clean(name), 0)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            counters = dict(self._counters)
            names = list(self._series)
        return jsonable({
            "counters": counters, "errors_total": sum(v for k, v in counters.items() if k.startswith("errors")),
            "latency_ms": {n: self.stat(n) for n in names}, "uptime_s": round(time.time() - self._started, 1), "window": self._window,
            "note": "measured in this process only; a statistic is None until it has been measured; no latency target is defined for MARCO",
        })

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
            self._series.clear()
            self._totals.clear()
            self._started = time.time()


__all__ = ["Telemetry", "percentile"]
