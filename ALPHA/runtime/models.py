"""
VALE ALPHA - Runtime Models

File:
    ALPHA/runtime/models.py

Purpose:
    The shared vocabulary and light data containers of ALPHA's brain layer.

Everything ALPHA publishes to shared state or returns from ``think()`` is
built from these containers and is JSON-safe: only dict / list / str / int /
float / bool / None. No enums, sets, dataclasses or exceptions ever leak out.

The vocabulary is deliberately honest. In particular:

* ``Observed`` describes what ALPHA has EVIDENCE for. "Planned" and
  "awaiting" are never reported as "done".
* ``Outcome.COMPLETED_OBSERVED`` means the evidence shows the work finished.
  It never means "verified" or "correct" - that belongs to MCVL and the
  domain brains.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


# ============================================================================
# VOCABULARY (plain string constants: trivially JSON-safe)
# ============================================================================


class AlphaStatus:
    """What ALPHA itself reports about its own work."""

    NO_MISSION = "NO_MISSION"              # nothing to orchestrate
    PLAN_READY = "PLAN_READY"              # analysed and scheduled on paper; nothing executed
    PLAN_BLOCKED = "PLAN_BLOCKED"          # cannot proceed (upstream block, capability gap, ...)
    NEEDS_INFORMATION = "NEEDS_INFORMATION"
    MISSION_TERMINAL = "MISSION_TERMINAL"  # upstream says the mission already finished
    ERROR = "ERROR"                        # ALPHA itself faulted; nothing was claimed


class Outcome:
    """Execution progress for the mission, based on EVIDENCE only."""

    NONE = "NONE"                            # no mission
    PLANNED = "PLANNED"                      # no evidence of execution yet
    IN_PROGRESS = "IN_PROGRESS"              # some work observed done, rest pending
    COMPLETED_OBSERVED = "COMPLETED_OBSERVED"
    PARTIAL = "PARTIAL"                      # some done, some failed / unavailable
    FAILED = "FAILED"                        # nothing observable succeeded
    BLOCKED = "BLOCKED"                      # cannot proceed


class Structure:
    NONE = "NONE"
    SINGLE = "SINGLE"          # one task: no decomposition overhead
    SEQUENTIAL = "SEQUENTIAL"  # a chain: nothing can run together
    PARALLEL = "PARALLEL"      # independent tasks only
    HYBRID = "HYBRID"          # independent branches that converge


class Route:
    BRAIN = "BRAIN"      # a registered VALE brain
    TOOL = "TOOL"        # a tool behind the connector / built in
    SYSTEM = "SYSTEM"    # owned by the response layer (composed after the brains)
    SELF = "SELF"        # ALPHA's own work
    UNKNOWN = "UNKNOWN"  # target could not be resolved


class Observed:
    """Per-task state as ALPHA can actually see it."""

    PLANNED = "PLANNED"
    AWAITING_NETWORK_RUN = "AWAITING_NETWORK_RUN"      # the network will run the owning brain this pass
    NOT_ACTIVATED = "NOT_ACTIVATED"                    # owner exists but is not scheduled this pass
    DEFERRED_TO_RESPONSE_LAYER = "DEFERRED_TO_RESPONSE_LAYER"
    COMPLETED_OBSERVED = "COMPLETED_OBSERVED"
    FAILED_OBSERVED = "FAILED_OBSERVED"
    UNAVAILABLE = "UNAVAILABLE"                        # no capability can do this
    NOT_OBSERVABLE = "NOT_OBSERVABLE"                  # no completion signal exists for it
    NOT_RUN = "NOT_RUN"                                # never ran: a prerequisite failed, or it was skipped / cancelled


# Brains that are infrastructure rather than specialist work. They are never
# counted as "unnecessary activation".
INFRASTRUCTURE_BRAINS = ("UNITY", "HEROIC", "ALPHA", "SUPERVISOR")


# ============================================================================
# CONTAINERS
# ============================================================================


@dataclass
class MissionSnapshot:
    """What ALPHA read from the shared state, normalised."""

    source: str                                  # HEROIC | NETWORK_PLAN | NONE
    mission_id: str
    objective: str = ""
    upstream_status: Optional[str] = None        # e.g. HEROIC's PLAN_READY / NEEDS_INFORMATION
    executable: bool = False                     # may ALPHA schedule this mission?
    blocked_reason: Optional[str] = None
    needs_information: bool = False
    terminal: bool = False
    authorization_required: bool = False
    requires_verification: bool = False
    priority: str = "NORMAL"
    blueprint: Any = None                        # PlanningBlueprint (not JSON-safe; never published)
    tasks: List[Dict[str, Any]] = field(default_factory=list)          # normalised task facts
    dependencies: List[Dict[str, Any]] = field(default_factory=list)   # normalised dependency facts
    upstream_activation: Dict[str, Any] = field(default_factory=dict)  # HEROIC's own activation advice
    upstream_decision: Optional[str] = None
    warnings: List[str] = field(default_factory=list)
    signature: str = ""

    def brief(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "mission_id": self.mission_id,
            "objective": self.objective[:200],
            "upstream_status": self.upstream_status,
            "executable": self.executable,
            "blocked_reason": self.blocked_reason,
            "authorization_required": self.authorization_required,
            "requires_verification": self.requires_verification,
            "task_count": len(self.tasks),
            "dependency_count": len(self.dependencies),
        }


@dataclass(frozen=True)
class Resolution:
    """Who can perform a task's target, and what ALPHA knows about them."""

    target: Optional[str]
    route: str
    provider: Optional[str]
    available: bool
    reason: str
    scheduled_this_pass: Optional[bool] = None   # for brains: will the network run it now?
    already_ran: bool = False
    alternatives: tuple = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "target": self.target,
            "route": self.route,
            "provider": self.provider,
            "available": self.available,
            "reason": self.reason,
            "scheduled_this_pass": self.scheduled_this_pass,
            "already_ran": self.already_ran,
            "alternatives": list(self.alternatives),
        }


@dataclass
class TaskView:
    """One task, as ALPHA plans it and as ALPHA can observe it."""

    name: str
    task_id: str
    hero_id: Optional[str] = None
    kind: str = "CUSTOM"
    target: Optional[str] = None
    capability: Optional[str] = None
    priority: str = "NORMAL"
    mandatory: bool = True
    route: str = Route.UNKNOWN
    provider: Optional[str] = None
    available: bool = False
    availability_reason: str = ""
    layer: Optional[int] = None
    on_critical_path: bool = False
    depends_on: List[str] = field(default_factory=list)       # hard prerequisites (names)
    soft_depends_on: List[str] = field(default_factory=list)  # ordering preferences (names)
    verification: bool = False
    status: str = Observed.PLANNED
    basis: str = "planned"                                    # planned | observed
    evidence: List[str] = field(default_factory=list)
    degraded_by: List[str] = field(default_factory=list)
    brain_reported_status: Optional[str] = None
    unreachable_if_unavailable: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "task_id": self.task_id,
            "hero_id": self.hero_id,
            "kind": self.kind,
            "target": self.target,
            "capability": self.capability,
            "priority": self.priority,
            "mandatory": self.mandatory,
            "route": self.route,
            "provider": self.provider,
            "available": self.available,
            "availability_reason": self.availability_reason,
            "layer": self.layer,
            "on_critical_path": self.on_critical_path,
            "depends_on": list(self.depends_on),
            "soft_depends_on": list(self.soft_depends_on),
            "verification": self.verification,
            "status": self.status,
            "basis": self.basis,
            "evidence": list(self.evidence),
            "degraded_by": list(self.degraded_by),
            "brain_reported_status": self.brain_reported_status,
        }



# ============================================================================
# JSON SAFETY
# ============================================================================


def jsonable(value: Any, *, _depth: int = 0, max_depth: int = 8, max_items: int = 200, max_str: int = 600) -> Any:
    """
    Convert ``value`` into plain JSON-safe data, bounded in size.

    ALPHA publishes into shared state that other brains and the web layer
    read, so nothing exotic may ever leak out of it: sets become sorted
    lists, enums become their values, objects with ``to_dict`` are
    converted, exceptions and unknown objects become short strings, and
    oversized structures are truncated (never raised on).
    """

    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if value == value and value not in (float("inf"), float("-inf")) else None
    if isinstance(value, str):
        return value if len(value) <= max_str else value[:max_str] + "..."
    if _depth >= max_depth:
        return "<truncated>"

    def nxt(item: Any) -> Any:
        return jsonable(item, _depth=_depth + 1, max_depth=max_depth, max_items=max_items, max_str=max_str)

    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= max_items:
                out["..."] = f"{len(value) - max_items} more item(s) truncated"
                break
            out[str(key)] = nxt(item)
        return out
    if isinstance(value, (list, tuple)):
        items = [nxt(item) for item in list(value)[:max_items]]
        if len(value) > max_items:
            items.append(f"... {len(value) - max_items} more item(s) truncated")
        return items
    if isinstance(value, (set, frozenset)):
        try:
            ordered = sorted(value, key=str)
        except Exception:
            ordered = list(value)
        return [nxt(item) for item in ordered[:max_items]]
    enum_value = getattr(value, "value", None)
    if enum_value is not None and type(value).__mro__ and any(c.__name__ == "Enum" for c in type(value).__mro__):
        return nxt(enum_value)
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        try:
            return nxt(to_dict())
        except Exception:
            pass
    if isinstance(value, BaseException):
        return f"{type(value).__name__}: {value}"[:max_str]
    return str(value)[:max_str]


__all__ = [
    "jsonable",
    "AlphaStatus",
    "INFRASTRUCTURE_BRAINS",
    "MissionSnapshot",
    "Observed",
    "Outcome",
    "Resolution",
    "Route",
    "Structure",
    "TaskView",
]
