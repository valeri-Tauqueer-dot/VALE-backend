"""
VALE ALPHA - Execution State Store

File:
    ALPHA/runtime/store.py

Purpose:
    Remember ALPHA's own record of each mission it has seen: the analysis it
    produced, the latest observed task states, and a short history - so that
    repeated think() calls for the same mission are consistent, observable
    and cheap.

This is ALPHA's PRIVATE working memory. It is not shared cognitive state:
what other brains may see is only what ALPHA publishes under its own
``alpha_*`` keys. The store is bounded (least-recently-used eviction) so a
long-running service can never grow without limit.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from .models import TaskView


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class AlphaRun:
    key: str
    signature: str
    source: str
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    think_count: int = 0
    analysis: Dict[str, Any] = field(default_factory=dict)
    views: List[TaskView] = field(default_factory=list)
    brief: Dict[str, Any] = field(default_factory=dict)
    status: str = ""
    outcome: str = ""
    history: List[Dict[str, Any]] = field(default_factory=list)
    executions: List[Dict[str, Any]] = field(default_factory=list)
    reported: Set[str] = field(default_factory=set)      # tasks already reported upstream

    MAX_HISTORY = 20
    MAX_EXECUTIONS = 5

    def touch(self, status: str, outcome: str) -> None:
        self.updated_at = _now()
        self.think_count += 1
        self.status, self.outcome = status, outcome
        self.history.append({"at": self.updated_at, "status": status, "outcome": outcome})
        if len(self.history) > self.MAX_HISTORY:
            del self.history[: len(self.history) - self.MAX_HISTORY]

    def add_execution(self, summary: Dict[str, Any]) -> None:
        self.executions.append(summary)
        if len(self.executions) > self.MAX_EXECUTIONS:
            del self.executions[: len(self.executions) - self.MAX_EXECUTIONS]


class RunStore:
    """Bounded LRU store of ``AlphaRun`` records."""

    def __init__(self, *, max_runs: int = 100) -> None:
        if max_runs < 1:
            raise ValueError("max_runs must be at least 1.")
        self.max_runs = max_runs
        self._runs: "OrderedDict[str, AlphaRun]" = OrderedDict()
        self._lock = threading.RLock()
        self.evictions = 0

    def get(self, key: str) -> Optional[AlphaRun]:
        with self._lock:
            run = self._runs.get(key)
            if run is not None:
                self._runs.move_to_end(key)
            return run

    def put(self, run: AlphaRun) -> AlphaRun:
        with self._lock:
            self._runs[run.key] = run
            self._runs.move_to_end(run.key)
            while len(self._runs) > self.max_runs:
                self._runs.popitem(last=False)
                self.evictions += 1
            return run

    def latest(self) -> Optional[AlphaRun]:
        with self._lock:
            return next(reversed(self._runs.values()), None)

    def keys(self) -> List[str]:
        with self._lock:
            return list(self._runs.keys())

    def clear(self) -> None:
        with self._lock:
            self._runs.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._runs)

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            return {"runs": len(self._runs), "max_runs": self.max_runs, "evictions": self.evictions}


__all__ = ["AlphaRun", "RunStore"]
