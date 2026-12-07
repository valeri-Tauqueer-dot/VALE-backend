"""Bounded market knowledge: lessons, an outcome ledger and a versioned method registry.

Lessons carry their source, date, asset, regime and applicability, and none is ever permanently valid: each has a review
date and is shown as STALE after it. The outcome ledger compares earlier hypotheses with what happened afterwards, and the
method registry only accepts a method change when enough scored outcomes support it, with rollback. One lucky or unlucky
outcome never changes anything. This is not a second global memory: VALE's own Memory and Knowledge layers stay separate.
"""
from __future__ import annotations

import math
import time
from collections import deque
from typing import Any, Deque, Dict, List, Optional

from ..core.models import Bars


def wilson(k: int, n: int, z: float = 1.96) -> Optional[List[float]]:
    if n <= 0:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0.0, c - h), 3), round(min(1.0, c + h), 3)]


class LessonStore:
    def __init__(self, cap: int = 200) -> None:
        self._q: Deque[Dict[str, Any]] = deque(maxlen=max(10, cap))
        self._n = 0

    def add(self, text: str, source: str, asset: Optional[str] = None, regime: Optional[str] = None, applies_when: Optional[str] = None,
            as_of: Optional[float] = None, review_days: int = 365) -> Dict[str, Any]:
        if not text or not source:
            raise ValueError("a lesson needs its text and its source")
        self._n += 1
        t = as_of if as_of is not None else time.time()
        les = {"id": f"L{self._n}", "text": str(text)[:400], "source": str(source)[:200], "asset": asset, "regime": regime, "applies_when": applies_when,
               "as_of": t, "review_after": t + review_days * 86400, "scope": "an asset-specific observation" if asset else "a general principle"}
        self._q.append(les)
        return les

    def relevant(self, asset: Optional[str] = None, regime: Optional[str] = None, now: Optional[float] = None, limit: int = 5) -> List[Dict[str, Any]]:
        now = now if now is not None else time.time()
        out = []
        for les in self._q:
            if les["asset"] and asset and les["asset"] != asset:
                continue
            if les["asset"] and not asset:
                continue
            if les["regime"] and regime and les["regime"] != regime:
                continue
            out.append({**les, "status": "STALE" if now > les["review_after"] else "CURRENT"})
        out.sort(key=lambda x: (x["status"] == "STALE", -x["as_of"]))
        return out[:limit]

    def export(self) -> List[Dict[str, Any]]:
        return list(self._q)

    def load(self, items: List[Dict[str, Any]]) -> int:
        k = 0
        for x in items or []:
            if isinstance(x, dict) and x.get("text") and x.get("source"):
                self._n += 1
                self._q.append({**x, "id": x.get("id") or f"L{self._n}"})
                k += 1
        return k

    def __len__(self) -> int:
        return len(self._q)


class OutcomeLedger:
    """Hypotheses recorded when made, scored later against what the market did. Scoring is about the claim, not about profit."""
    MIN_SCORED = 30

    def __init__(self, cap: int = 300) -> None:
        self._items: Deque[Dict[str, Any]] = deque(maxlen=cap)
        self._n = 0

    def record(self, hid: str, instrument: Optional[str], statement: str, direction: int, horizon_bars: int, invalidation: Optional[float],
               created_ts: float, ref_price: float, method_versions: Optional[Dict[str, str]] = None) -> str:
        self._n += 1
        i = f"O{self._n}"
        self._items.append({"id": i, "hypothesis": hid, "instrument": instrument, "statement": statement, "direction": direction, "horizon_bars": horizon_bars,
                            "invalidation": invalidation, "created_ts": created_ts, "ref_price": ref_price, "status": "OPEN", "methods": method_versions or {}})
        return i

    def score(self, bars: Bars) -> Dict[str, int]:
        """Score open items against later candles. An item stays OPEN until its whole horizon has been observed (or it is invalidated)."""
        moved = {"CONFIRMED": 0, "REFUTED": 0}
        for it in self._items:
            if it["status"] != "OPEN" or it["direction"] == 0:
                continue
            idx = [k for k, t in enumerate(bars.ts) if t > it["created_ts"]]
            if not idx:
                continue
            seg = idx[:it["horizon_bars"]]
            d, lvl = it["direction"], it["invalidation"]
            hit = next((k for k in seg if lvl is not None and ((d > 0 and bars.c[k] < lvl) or (d < 0 and bars.c[k] > lvl))), None)
            if hit is not None:
                it["status"] = "REFUTED"
                it["scored_note"] = "the invalidation level was crossed inside the horizon"
                moved["REFUTED"] += 1
            elif len(seg) >= it["horizon_bars"]:
                net = (bars.c[seg[-1]] / it["ref_price"] - 1.0) * d
                it["status"] = "CONFIRMED" if net > 0 else "REFUTED"
                it["scored_note"] = f"net move over the horizon was {net * 100:+.2f}% in the claimed direction"
                moved[it["status"]] += 1
        return moved

    def summary(self) -> Dict[str, Any]:
        sc = [x for x in self._items if x["status"] in ("CONFIRMED", "REFUTED")]
        k = sum(1 for x in sc if x["status"] == "CONFIRMED")
        out: Dict[str, Any] = {"recorded": len(self._items), "scored": len(sc), "confirmed": k, "refuted": len(sc) - k, "open": sum(1 for x in self._items if x["status"] == "OPEN"),
                               "hit_rate": round(k / len(sc), 3) if sc else None, "hit_rate_interval_95": wilson(k, len(sc))}
        out["verdict"] = ("no method change is justified: fewer than %d scored outcomes" % self.MIN_SCORED) if len(sc) < self.MIN_SCORED else "enough scored outcomes to evaluate a method change"
        return out

    def export(self) -> List[Dict[str, Any]]:
        return list(self._items)

    def load(self, items: List[Dict[str, Any]]) -> int:
        k = 0
        for x in items or []:
            if isinstance(x, dict) and "hypothesis" in x and "created_ts" in x:
                self._n += 1
                self._items.append({**x, "id": x.get("id") or f"O{self._n}"})
                k += 1
        return k


class MethodRegistry:
    def __init__(self) -> None:
        self.methods: Dict[str, Dict[str, Any]] = {}
        self.history: List[Dict[str, Any]] = []

    def register(self, name: str, version: str, note: str = "") -> None:
        self.methods[name] = {"active": version, "versions": {version: {"note": note, "at": time.time()}}, "previous": []}

    def active(self) -> Dict[str, str]:
        return {k: v["active"] for k, v in self.methods.items()}

    def propose(self, name: str, new_version: str, note: str, old_hits: int, old_n: int, new_hits: int, new_n: int, min_scored: int = 30) -> Dict[str, Any]:
        """A method changes only if both versions have enough scored outcomes and the new one's 95% lower bound beats the old one's rate."""
        if name not in self.methods:
            return {"accepted": False, "reason": "unknown method"}
        if old_n < min_scored or new_n < min_scored:
            r = {"accepted": False, "reason": f"needs at least {min_scored} scored outcomes for each version (have {old_n} and {new_n})"}
        else:
            lo = (wilson(new_hits, new_n) or [0.0])[0]
            old_rate = old_hits / old_n
            if lo > old_rate:
                m = self.methods[name]
                m["previous"].append(m["active"])
                m["active"] = new_version
                m["versions"][new_version] = {"note": note, "at": time.time()}
                r = {"accepted": True, "reason": f"the new version's lower bound {lo:.2f} beats the old rate {old_rate:.2f}"}
            else:
                r = {"accepted": False, "reason": f"the new version's lower bound {lo:.2f} does not beat the old rate {old_rate:.2f}"}
        self.history.append({"method": name, "proposed": new_version, **r, "at": time.time()})
        return r

    def rollback(self, name: str) -> Dict[str, Any]:
        m = self.methods.get(name)
        if not m or not m["previous"]:
            return {"rolled_back": False, "reason": "no earlier version to return to"}
        cur = m["active"]
        m["active"] = m["previous"].pop()
        self.history.append({"method": name, "rolled_back_from": cur, "to": m["active"], "at": time.time()})
        return {"rolled_back": True, "active": m["active"]}
