"""Small, thread-safe counters, latency statistics and an error log for LEGEND's own health report."""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Deque, Dict, List


class Telemetry:
    def __init__(self, keep: int = 512) -> None:
        self._lock = threading.Lock()
        self.started = time.time()
        self.counters: Dict[str, int] = {}
        self._lat: Dict[str, Deque[int]] = {}
        self.errors: Deque[Dict[str, Any]] = deque(maxlen=50)
        self.error_count = 0
        self.last_ok: float = 0.0
        self._keep = keep

    def count(self, name: str, n: int = 1) -> None:
        with self._lock:
            self.counters[name] = self.counters.get(name, 0) + n

    def observe(self, name: str, ns: int) -> None:
        with self._lock:
            self._lat.setdefault(name, deque(maxlen=self._keep)).append(ns)

    def ok(self) -> None:
        self.last_ok = time.time()

    def error(self, where: str, exc: BaseException) -> None:
        with self._lock:
            self.error_count += 1
            self.errors.append({"at": time.time(), "where": where, "type": type(exc).__name__, "message": str(exc)[:200]})

    def stats(self, name: str) -> Dict[str, Any]:
        with self._lock:
            v: List[int] = sorted(self._lat.get(name, ()))
        if not v:
            return {"n": 0, "p50_ms": None, "p95_ms": None, "max_ms": None}
        pick = lambda q: round(v[min(len(v) - 1, int(q * (len(v) - 1) + 0.5))] / 1e6, 3)
        return {"n": len(v), "p50_ms": pick(0.5), "p95_ms": pick(0.95), "max_ms": round(v[-1] / 1e6, 3)}

    def recent_errors(self, seconds: float = 60.0) -> int:
        cut = time.time() - seconds
        with self._lock:
            return sum(1 for e in self.errors if e["at"] >= cut)
