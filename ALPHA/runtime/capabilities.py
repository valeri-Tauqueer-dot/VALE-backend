"""
VALE ALPHA - Capability Registry and Activation Selector

File:
    ALPHA/runtime/capabilities.py

Purpose:
    Answer, from FACTS, two questions the ALPHA spec makes central:

        1. Who can actually perform each task, right now?
        2. What is the smallest sufficient set of brains this mission needs,
           and how does that compare with what the network is activating?

Architectural boundary:
    ALPHA owns capability SELECTION and activation analysis. The brain
    network remains the authoritative runtime that actually runs brains, and
    HEROIC owns which capabilities a mission needs. This module reads the
    registry the network already maintains; it never registers, replaces or
    re-wires anything.

Facts it uses (and nothing else):
    * ``network.brain_names()``           brains that are really registered
    * ``network.CAPABILITY_TO_BRAINS``    the network's own capability map
    * ``connector.capabilities()``        what the connector is configured for
    * shared state: ``selected_brains`` and the ``brain_think_*`` events

Honesty rules:
    * an unregistered brain is UNAVAILABLE - never assumed to respond;
    * connector capability flags describe CONFIGURATION, not reachability;
      real outcomes are taken from events by the observer, not from here;
    * a task owned by the response layer is reported as such, not as work
      ALPHA will perform.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .models import (
    INFRASTRUCTURE_BRAINS,
    MissionSnapshot,
    Resolution,
    Route,
    TaskView,
)

TOOL_PREFIX = "TOOL:"

# Spelling variants of the same brain across the codebase.
_ALIASES = {"FEELING": "FEELINGS", "FEELINGS": "FEELING"}


# ============================================================================
# EVIDENCE HELPERS
# ============================================================================


def brain_runs(state: Any) -> Tuple[Set[str], Set[str], Set[str]]:
    """
    Which brains the network has already run in this pass.

    Returns ``(started, completed, errored)`` from the ``brain_think_*``
    events - real evidence, not assumptions.
    """

    started: Set[str] = set()
    completed: Set[str] = set()
    errored: Set[str] = set()

    try:
        events = list(getattr(state, "events", []) or [])
    except Exception:
        events = []

    for event in events:
        kind = getattr(event, "event_type", "")
        source = str(getattr(event, "source", "") or "").upper()
        if not source:
            continue
        if kind == "brain_think_started":
            started.add(source)
        elif kind == "brain_think_completed":
            completed.add(source)
        elif kind == "brain_think_error":
            errored.add(source)

    return started, completed, errored


def selected_brains(state: Any) -> List[str]:
    try:
        raw = state.get("selected_brains") or []
    except Exception:
        raw = []
    return [str(b).upper() for b in raw] if isinstance(raw, (list, tuple, set)) else []


# ============================================================================
# CAPABILITY REGISTRY
# ============================================================================


class CapabilityRegistry:
    """
    A read-only view of what VALE can really do at this moment.

    Built cheaply for every think() so it can never be stale.
    """

    VERSION = "1.0.0"

    def __init__(self, network: Any = None, connector: Any = None) -> None:
        self.network = network
        self.connector = connector

    # --- brains -------------------------------------------------------

    def registered_brains(self) -> Set[str]:
        if self.network is None:
            return set()
        try:
            return {str(name).upper() for name in self.network.brain_names()}
        except Exception:
            return set()

    def capability_map(self) -> Dict[str, Tuple[str, ...]]:
        mapping = getattr(self.network, "CAPABILITY_TO_BRAINS", None) if self.network is not None else None
        if not isinstance(mapping, dict):
            return {}
        return {
            str(capability): tuple(sorted(str(b).upper() for b in brains))
            for capability, brains in mapping.items()
            if isinstance(brains, (set, list, tuple, frozenset))
        }

    def providers_for(self, capability: Optional[str], *, exclude: Iterable[str] = ()) -> Tuple[str, ...]:
        """Registered brains that the network says provide ``capability``."""

        if not capability:
            return ()
        excluded = {str(e).upper() for e in exclude}
        registered = self.registered_brains()
        return tuple(
            brain for brain in self.capability_map().get(str(capability), ())
            if brain in registered and brain not in excluded
        )

    # --- tools --------------------------------------------------------

    def connector_flags(self) -> Dict[str, bool]:
        if self.connector is None:
            return {}
        try:
            return {str(k): bool(v) for k, v in dict(self.connector.capabilities()).items()}
        except Exception:
            return {}

    def tool_availability(self, tool: str) -> Tuple[bool, str, Optional[str]]:
        """``(available, reason, provider)`` for a ``TOOL:<name>`` target."""

        name = tool.lower()

        if name == "response_layer":
            return True, "composed by the VALE response layer after the brains have run", "RESPONSE_LAYER"

        if name == "web_search":
            if not self.connector_flags().get("internet_search", False):
                return False, "internet search is not configured on the connector", None
            return True, "internet search is configured (real outcomes come from network events)", "CONNECTOR"

        if name == "knowledge_base":
            return True, "built-in knowledge; no separate executor reports completion", "VALE_KNOWLEDGE"

        return False, f"unknown tool {tool!r}", None

    # --- resolution ---------------------------------------------------

    def resolve(self, target: Optional[str], capability: Optional[str], state: Any) -> Resolution:
        """Resolve one task's target (falling back to its capability)."""

        chosen = (target or "").strip()

        if not chosen:
            providers = self.providers_for(capability)
            if providers:
                return self._brain(providers[0], capability, state, note="resolved from capability")
            return Resolution(
                target=None, route=Route.UNKNOWN, provider=None, available=False,
                reason=f"no target given and no registered brain provides capability {capability!r}",
            )

        if chosen.upper().startswith(TOOL_PREFIX):
            tool = chosen[len(TOOL_PREFIX):]
            available, reason, provider = self.tool_availability(tool)
            route = Route.SYSTEM if tool.lower() == "response_layer" else Route.TOOL
            return Resolution(target=chosen, route=route, provider=provider, available=available, reason=reason)

        return self._brain(chosen.upper(), capability, state)

    def _brain(self, name: str, capability: Optional[str], state: Any, note: str = "") -> Resolution:
        if name == "ALPHA":
            return Resolution(target=name, route=Route.SELF, provider="ALPHA", available=True, reason="ALPHA's own work")

        registered = self.registered_brains()
        provider = name if name in registered else (_ALIASES.get(name) if _ALIASES.get(name) in registered else None)

        if provider is None:
            alternatives = self.providers_for(capability, exclude=[name])
            return Resolution(
                target=name, route=Route.BRAIN, provider=None, available=False,
                reason=f"brain {name} is not registered in the network",
                alternatives=alternatives,
            )

        _, completed, errored = brain_runs(state)
        return Resolution(
            target=name, route=Route.BRAIN, provider=provider, available=True,
            reason=("registered" + (f" ({note})" if note else "")),
            scheduled_this_pass=provider in selected_brains(state),
            already_ran=provider in completed or provider in errored,
            alternatives=self.providers_for(capability, exclude=[provider]),
        )

    # --- cache key ----------------------------------------------------

    def signature(self) -> str:
        """Hash of the availability facts a cached analysis depends on."""

        payload = {
            "brains": sorted(self.registered_brains()),
            "connector": dict(sorted(self.connector_flags().items())),
        }
        return hashlib.sha1(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:12]


# ============================================================================
# ACTIVATION SELECTOR
# ============================================================================


class ActivationSelector:
    """
    Computes the smallest sufficient activation set for a mission and
    compares it with what the network is actually doing.

    The network decides what runs; ALPHA reports the gap precisely so
    HEROIC, UNITY and Supervisor can act on it.
    """

    VERSION = "1.0.0"

    def select(
        self,
        views: Sequence[TaskView],
        *,
        state: Any,
        registry: CapabilityRegistry,
        upstream_activation: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        selected = selected_brains(state)
        selected_set = set(selected)
        _, completed, errored = brain_runs(state)
        ran = completed | errored

        needed: Dict[str, List[str]] = {}
        mandatory: Dict[str, bool] = {}
        tools: Dict[str, Dict[str, Any]] = {}
        unavailable: Dict[str, Dict[str, Any]] = {}

        for view in views:
            if view.route == Route.BRAIN and view.provider:
                needed.setdefault(view.provider, []).append(view.name)
                mandatory[view.provider] = mandatory.get(view.provider, False) or view.mandatory

            elif view.route in (Route.TOOL, Route.SYSTEM):
                key = (view.target or "").replace("TOOL:", "") or "unknown"
                slot = tools.setdefault(key, {"available": view.available, "route": view.route, "tasks": [], "reason": view.availability_reason})
                slot["tasks"].append(view.name)

            if not view.available:
                key = view.target or view.capability or "unknown"
                slot = unavailable.setdefault(key, {
                    "target": view.target, "capability": view.capability,
                    "tasks": [], "reason": view.availability_reason, "alternatives": [],
                    "mandatory": False,
                })
                slot["tasks"].append(view.name)
                slot["mandatory"] = slot["mandatory"] or view.mandatory
                registered = registry.registered_brains()
                alternatives = registry.providers_for(view.capability, exclude=[view.target or ""])
                slot["alternatives"] = [b for b in alternatives if b in registered]

        gaps = [
            {
                "brain": brain,
                "tasks": names,
                "mandatory": mandatory.get(brain, False),
                "reason": "required by the plan but not selected by the network for this pass",
            }
            for brain, names in sorted(needed.items())
            if brain not in selected_set and brain not in ran and brain not in INFRASTRUCTURE_BRAINS
        ]

        specialists_selected = [b for b in selected if b not in INFRASTRUCTURE_BRAINS]
        over_activation = [b for b in specialists_selected if b not in needed]

        smallest_sufficient = not gaps and not over_activation and not unavailable

        upstream = upstream_activation or {}
        upstream_required = {
            str(b).upper() for b in (upstream.get("required_brains") or [])
            if isinstance(b, str) and str(b).upper() not in INFRASTRUCTURE_BRAINS
        }
        mine = {b for b in needed if b not in INFRASTRUCTURE_BRAINS}
        cross_check: Dict[str, Any] = {"compared": bool(upstream)}
        if upstream:
            cross_check.update({
                "agrees": upstream_required == mine,
                "heroic_requires": sorted(upstream_required),
                "plan_requires": sorted(mine),
                "only_in_heroic_advice": sorted(upstream_required - mine),
                "only_in_plan": sorted(mine - upstream_required),
            })

        return {
            "needed_brains": [
                {"brain": brain, "tasks": names, "mandatory": mandatory.get(brain, False)}
                for brain, names in sorted(needed.items())
            ],
            "selected_by_network": selected,
            "activation_gaps": gaps,
            "over_activation": over_activation,
            "unavailable": list(unavailable.values()),
            "tools": tools,
            "smallest_sufficient": smallest_sufficient,
            "cross_check_heroic": cross_check,
            "notes": self._notes(gaps, over_activation, unavailable, selected),
        }

    @staticmethod
    def _notes(gaps: List[Dict[str, Any]], over: List[str], unavailable: Dict[str, Any], selected: List[str]) -> List[str]:
        notes: List[str] = []
        if gaps:
            notes.append(
                "the plan needs brain(s) the network did not select: "
                + ", ".join(g["brain"] for g in gaps)
            )
        if over:
            notes.append("the network selected brain(s) the plan does not need: " + ", ".join(over))
        if unavailable:
            notes.append(
                "capability unavailable for: "
                + ", ".join(sorted(str(k) for k in unavailable))
                + " (never treated as having responded)"
            )
        if not selected:
            notes.append("the network has not published a brain selection")
        return notes


# ============================================================================
# PLAN -> TASK VIEWS
# ============================================================================


def build_views(
    snapshot: MissionSnapshot,
    plan: Any,
    registry: CapabilityRegistry,
    state: Any,
) -> Tuple[List[TaskView], Dict[str, Resolution]]:
    """
    Combine a normalised mission, ALPHA's Core plan and live capability
    resolution into one ``TaskView`` per task (in the mission's own order).

    Returns ``(views, resolutions_by_task_name)``.
    """

    facts = {fact["name"]: fact for fact in snapshot.tasks}
    views: List[TaskView] = []
    resolutions: Dict[str, Resolution] = {}

    for task in plan.tasks.values():
        fact = facts.get(task.name, {})
        resolution = registry.resolve(task.target, task.capability, state)
        resolutions[task.name] = resolution

        views.append(TaskView(
            name=task.name,
            task_id=task.task_id,
            hero_id=fact.get("hero_id"),
            kind=task.task_kind.value,
            target=task.target,
            capability=task.capability,
            priority=task.priority.value,
            mandatory=bool(fact.get("mandatory", True)),
            route=resolution.route,
            provider=resolution.provider,
            available=resolution.available,
            availability_reason=resolution.reason,
            depends_on=list(fact.get("deps", [])),
            soft_depends_on=list(fact.get("soft_deps", [])),
            verification=bool(fact.get("verification")) or task.task_kind.value == "VERIFICATION",
        ))

    return views, resolutions


__all__ = [
    "ActivationSelector",
    "build_views",
    "CapabilityRegistry",
    "TOOL_PREFIX",
    "brain_runs",
    "selected_brains",
]
