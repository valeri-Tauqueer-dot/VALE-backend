"""Portfolio view: several missions at once (blueprint: multi-mission management, mission scheduling, parallel coordination).

Each mission keeps its own state. The portfolio only looks across them: which missions are related or duplicates of each
other (so work is not repeated), which one should be looked at first (priority, then deadline, then age), and which
ones are overdue. It never moves a mission itself; the brain applies what it finds.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

from ..core.config import HeroicConfig
from ..core.enums import LEVELS, TERMINAL_MISSION, MissionState
from ..core.models import Mission
from ..core.registry import MissionRegistry
from ..core.util import jaccard

_DUR = re.compile(r"(\d+(?:\.\d+)?)\s*(second|sec|minute|min|hour|hr|day|week)s?\b")
_UNIT_S = {"second": 1, "sec": 1, "minute": 60, "min": 60, "hour": 3600, "hr": 3600, "day": 86400, "week": 604800}
_WORDS_S = {"tomorrow": 86400, "tonight": 43200, "next week": 604800, "end of day": 43200, "eod": 43200}


def parse_deadline_s(constraints: List[Tuple[str, str]]) -> float:
    """Seconds from creation to the deadline the user gave, or 0 when there is none HEROIC can read with confidence."""
    for kind, value in constraints:
        if kind != "deadline":
            continue
        v = str(value).lower()
        m = _DUR.search(v)
        if m:
            return float(m.group(1)) * _UNIT_S[m.group(2)]
        for w, secs in _WORDS_S.items():
            if w in v:
                return float(secs)
    return 0.0


class Portfolio:
    def __init__(self, registry: MissionRegistry, cfg: HeroicConfig) -> None:
        self.registry, self.cfg = registry, cfg

    def related(self, m: Mission, limit: int = 5) -> List[Dict[str, Any]]:
        """Other missions about the same thing. A near-identical live mission is a duplicate: reuse it, do not repeat the work."""
        mine = m.topic
        if not mine or m.intent is None:
            return []
        out: List[Dict[str, Any]] = []
        for o in self.registry.recent(64):
            if o.id == m.id or o.intent is None:
                continue
            j = jaccard(mine, o.topic)
            if j < 0.5:
                continue
            same = o.intent.mission_type == m.intent.mission_type
            rel = "DUPLICATE" if (j >= 0.85 and same and o.state not in TERMINAL_MISSION) else "RELATED"
            out.append({"mission_id": o.id, "similarity": round(j, 2), "relation": rel, "state": o.state.value,
                        "closed": bool(o.closed_ns), "parent": o.id == m.parent_id, "child": o.id in m.children})
        out.sort(key=lambda r: (-r["similarity"], r["mission_id"]))
        return out[:limit]

    def schedule(self, now_ns: int) -> List[Dict[str, Any]]:
        """Live missions, most important first: priority level, then the nearest deadline, then the oldest."""
        rows: List[Dict[str, Any]] = []
        for m in self.registry.active():
            lvl = m.priority.level if m.priority is not None and m.priority.level in LEVELS else "NORMAL"
            due_in = round((m.due_ns - now_ns) / 1e9, 1) if m.due_ns else None
            waiting = ""
            if m.state == MissionState.PAUSED:
                waiting = "paused"
            elif m.decision is not None:
                d = m.decision.decision.value
                waiting = {"CLARIFY": "the user", "WAIT": "an outside event", "BLOCK": "something that is unavailable",
                           "ESCALATE": "a human or another layer"}.get(d, "")
            rows.append({"mission_id": m.id, "state": m.state.value, "priority": lvl, "due_in_s": due_in,
                         "overdue": bool(m.due_ns and now_ns > m.due_ns), "waiting_on": waiting,
                         "_k": (LEVELS.index(lvl), m.due_ns or (1 << 62), m.created_ns)})
        rows.sort(key=lambda r: r["_k"])
        for r in rows:
            r.pop("_k")
        return rows

    def overdue(self, now_ns: int) -> List[Mission]:
        return [m for m in self.registry.active() if m.due_ns and now_ns > m.due_ns]
