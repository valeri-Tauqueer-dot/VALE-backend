"""A bounded explainability timeline: what was observed, concluded and changed, in order."""
from __future__ import annotations

import time
from collections import deque
from typing import Any, Deque, Dict, List, Optional


class Timeline:
    def __init__(self, keep: int = 300) -> None:
        self._q: Deque[Dict[str, Any]] = deque(maxlen=max(10, keep))
        self._n = 0

    def add(self, kind: str, text: str, refs: Optional[List[str]] = None, **extra: Any) -> Dict[str, Any]:
        self._n += 1
        e = {"seq": self._n, "at": round(time.time(), 3), "kind": kind, "text": str(text)[:240], "refs": list(refs or [])}
        e.update(extra)
        self._q.append(e)
        return e

    def tail(self, n: int = 20) -> List[Dict[str, Any]]:
        return list(self._q)[-n:]

    def changed(self, key: str, old: Any, new: Any, reason: str, refs: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
        """Record an interpretation that changed and the evidence that caused it."""
        if old == new:
            return None
        return self.add("interpretation_changed", f"{key}: {old} -> {new}. {reason}", refs, key=key, old=old, new=new)

    def __len__(self) -> int:
        return len(self._q)

    def clear(self) -> None:
        self._q.clear()
