"""Coordination controller (blueprint capability 10): who owes the mission what, and did it arrive.

HEROIC coordinates through interfaces. For every plan it records the participants the plan needs (brains and tools),
what each one owes, the hand-offs HEROIC made (the execution plan to ALPHA), which brains the network actually
activated and which of them reported back. It never runs a task itself: it only keeps the books, so a brain that was
asked for something and stayed silent is visible instead of silently missing from the answer.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..core.config import HeroicConfig
from ..core.enums import DONE_TASK, TaskState
from ..core.models import Handoff, Mission, Participant

_ALIASES = {"FEELING": "FEELINGS", "FEEL": "FEELINGS"}
_ROLE_BY_CAP = {"verification": "VERIFIER", "orchestration": "ORCHESTRATOR", "system_monitoring": "MONITOR",
                "integration": "INTEGRATOR"}


def canon(name: Any) -> str:
    n = str(name or "").upper().strip()
    return _ALIASES.get(n, n)


class CoordinationController:
    def __init__(self, cfg: HeroicConfig) -> None:
        self.cfg = cfg

    # ------------------------------------------------------------------ participants
    @staticmethod
    def _role(t: Any) -> str:
        if t.target and str(t.target).startswith("TOOL:"):
            return "TOOL"
        if t.target == "EXTERNAL":
            return "EXECUTOR"
        return _ROLE_BY_CAP.get(t.capability, "SPECIALIST")

    def assign(self, m: Mission, required: Iterable[str] = ()) -> None:
        """(Re)derive the participants from the plan. What is already known about a participant is kept."""
        old = m.participants
        parts: Dict[str, Participant] = {}
        for t in m.tasks.values():
            if t.state == TaskState.CANCELLED or not t.target:
                continue
            key = canon(t.target) if not str(t.target).startswith("TOOL:") else str(t.target)
            p = parts.get(key)
            if p is None:
                p = parts[key] = Participant(key, self._role(t))
            p.owes.append(t.id)
        for b in required:                                   # e.g. ALPHA: needed to orchestrate, owns no task
            key = canon(b)
            if key not in parts and key not in ("HEROIC",):
                parts[key] = Participant(key, "ORCHESTRATOR" if key == "ALPHA" else "SPECIALIST")
        for key, p in parts.items():
            o = old.get(key)
            if o is not None:
                p.reported = [x for x in o.reported if x in p.owes]
                p.status, p.last_seen_ns, p.note = o.status, o.last_seen_ns, o.note
        m.participants = dict(list(parts.items())[: self.cfg.max_participants])

    def _get(self, m: Mission, brain: Any) -> Optional[Participant]:
        key = canon(brain) if not str(brain).startswith("TOOL:") else str(brain)
        return m.participants.get(key)

    def activated(self, m: Mission, brains: Iterable[Any], now: int) -> None:
        for b in brains:
            p = self._get(m, b)
            if p is not None and p.status == "EXPECTED":
                p.status, p.last_seen_ns = "ACTIVE", now

    def tool_used(self, m: Mission, tool: str, now: int) -> None:
        p = m.participants.get(tool)
        if p is not None and p.status in ("EXPECTED", "ACTIVE"):
            p.status, p.last_seen_ns = "ACTIVE", now

    def reported(self, m: Mission, brain: Any, task_id: str, now: int) -> None:
        p = self._get(m, brain)
        if p is None:
            return
        if task_id not in p.reported:
            p.reported.append(task_id)
        p.last_seen_ns = now
        p.status = "REPORTED" if all(t in p.reported for t in p.owes) else "ACTIVE"

    def unavailable(self, m: Mission, brain: Any, reason: str) -> None:
        p = self._get(m, brain)
        if p is not None:
            p.status, p.note = "UNAVAILABLE", reason[:120]

    def restored(self, m: Mission, brain: Any) -> None:
        p = self._get(m, brain)
        if p is not None and p.status == "UNAVAILABLE":
            p.status, p.note = "EXPECTED", ""

    # ------------------------------------------------------------------ hand-offs
    def handoff(self, m: Mission, to: str, what: str, ref: str, now: int) -> Handoff:
        for h in m.handoffs:
            if h.to == to and h.what == what and h.ref == ref:
                return h
        h = Handoff(m.next_id("h"), to, what, ref, now)
        m.handoffs.append(h)
        m.log("handoff", h.id, f"{what} -> {to} ({ref})")
        return h

    def acknowledge(self, m: Mission, to: str, now: int, note: str = "") -> int:
        n = 0
        for h in m.handoffs:
            if h.to == canon(to) and not h.acknowledged:
                h.acknowledged, h.ack_ns, h.note = True, now, note[:120]
                n += 1
        return n

    # ------------------------------------------------------------------ bookkeeping checks
    def outstanding(self, m: Mission) -> Dict[str, List[str]]:
        out: Dict[str, List[str]] = {}
        for name, p in m.participants.items():
            left = [tid for tid in p.owes if tid not in p.reported and tid in m.tasks
                    and m.tasks[tid].state not in DONE_TASK and m.tasks[tid].state != TaskState.CANCELLED]
            if left:
                out[name] = left
        return out

    def sweep(self, m: Mission, final: bool) -> List[Tuple[str, str, str, str]]:
        """Findings about participants. Only meaningful once the pass has ended (final)."""
        found: List[Tuple[str, str, str, str]] = []
        if not final:
            return found
        left = self.outstanding(m)
        for name, p in m.participants.items():
            if name.startswith("TOOL:") or p.role in ("TOOL", "MONITOR"):
                continue
            tasks = [tid for tid in left.get(name, []) if m.tasks[tid].mandatory]
            if not tasks or p.status in ("UNAVAILABLE",):
                continue
            if p.status == "EXPECTED":
                p.status = "NOT_ACTIVATED"
                found.append(("NOT_ACTIVATED", "WARNING", name,
                              f"{name} owes {len(tasks)} mandatory task(s) but the network did not run it in this request"))
            elif p.status == "ACTIVE":
                p.status = "SILENT"
                found.append(("SILENT_PARTICIPANT", "WARNING", name,
                              f"{name} ran but reported on none of its {len(tasks)} outstanding mandatory task(s)"))
        for h in m.handoffs:
            if not h.acknowledged and h.to not in ("USER",):
                found.append(("HANDOFF_UNACKNOWLEDGED", "INFO", h.to,
                              f"{h.what} ({h.ref}) was handed to {h.to} and no acknowledgement was seen"))
        return found

    def summary(self, m: Mission) -> Dict[str, Any]:
        return {"participants": [p.to_dict() for p in m.participants.values()],
                "handoffs": [h.to_dict() for h in m.handoffs],
                "outstanding": self.outstanding(m),
                "silent": [n for n, p in m.participants.items() if p.status in ("SILENT", "NOT_ACTIVATED")]}
