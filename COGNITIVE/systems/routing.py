"""
VALE COGNITIVE — Routing System (blueprint section 3.4)

Directs a task, request, event or capability call to the appropriate brain or
service based on ownership, capability, policy, availability and context.

    Capability map     capability -> eligible brains and services, taken from
                       the live BrainNetwork plus the cognitive services
    Ownership          a capability can only be served by its owner(s); a
                       brain that merely claims it is rejected
    Availability       health() is consulted; DOWN targets are rejected,
                       DEGRADED ones are allowed but flagged, unknown health is
                       said to be unknown
    Compatibility      a target on an incompatible contract MAJOR is rejected
    Call paths         an optional allow-list of who may route to whom
    Fallback           ONLY when the caller allows it AND the policy names an
                       explicit fallback. Nothing is substituted silently.
    Escalation         ONLY where the policy names an escalation target
    Explanation        every decision records what was chosen, what was
                       rejected and why

Boundary: routing is not mission planning. HEROIC decides what must be
accomplished, ALPHA decides efficient execution, UNITY owns integration-level
coordination. The router answers one question: who may and can serve this
capability right now?

Standard library only. Thread-safe.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, Iterable, List, Mapping, Optional, Sequence

from .contracts import CONTRACT_VERSION, Failure, clip, iso, versions_compatible

ROUTED, NO_ROUTE, BLOCKED, ESCALATE = "ROUTED", "NO_ROUTE", "BLOCKED", "ESCALATE"

_DOWN = {"DOWN", "OFFLINE", "FAILED", "ERROR", "UNAVAILABLE", "STOPPED", "CRITICAL"}
_DEGRADED = {"DEGRADED", "PARTIAL", "LIMITED", "WARNING", "IMPAIRED"}


def _norm(name: Any) -> str:
    return str(name or "").strip().lower().replace("-", "_").replace(" ", "_")


@dataclass
class RouteDecision:
    capability: str
    status: str
    source: Optional[str] = None
    selected: List[str] = field(default_factory=list)
    rejected: List[Dict[str, str]] = field(default_factory=list)
    considered: List[str] = field(default_factory=list)
    fallback_used: bool = False
    escalated_to: Optional[str] = None
    warnings: List[str] = field(default_factory=list)
    reason: str = ""
    at: str = field(default_factory=iso)

    @property
    def target(self) -> Optional[str]:
        return self.selected[0] if self.selected else None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "capability": self.capability, "status": self.status, "source": self.source, "selected": list(self.selected),
            "target": self.target, "rejected": list(self.rejected), "considered": list(self.considered),
            "fallback_used": self.fallback_used, "escalated_to": self.escalated_to, "warnings": list(self.warnings),
            "reason": self.reason, "at": self.at,
        }

    def explain(self) -> str:
        lines = [f"capability '{self.capability}': {self.status}. {self.reason}"]

        if self.selected:
            lines.append("selected: " + ", ".join(self.selected))

        for item in self.rejected:
            lines.append(f"rejected {item['target']}: {item['reason']}")

        if self.escalated_to:
            lines.append(f"escalated to {self.escalated_to}")

        return "\n".join(lines)


@dataclass
class RoutingPolicy:
    ownership: Dict[str, frozenset] = field(default_factory=dict)
    call_paths: Dict[str, frozenset] = field(default_factory=dict)
    fallbacks: Dict[str, List[str]] = field(default_factory=dict)
    escalations: Dict[str, str] = field(default_factory=dict)
    required_input: Dict[str, List[str]] = field(default_factory=dict)

    @classmethod
    def default(cls) -> "RoutingPolicy":
        """Ownership as frozen by the blueprint: each brain keeps its bounded responsibility."""

        def own(owner: str, *names: str) -> Dict[str, frozenset]:
            return {_norm(n): frozenset({owner}) for n in names}

        ownership: Dict[str, frozenset] = {}
        ownership.update(own("HEROIC", "mission", "mission_planning", "objective_intelligence", "objectives", "mission_coordination"))
        ownership.update(own("ALPHA", "orchestration", "execution_planning", "execution", "performance", "task_planning"))
        ownership.update(own("LEGEND", "trading_intelligence", "market_intelligence", "market_data", "strategy_intelligence", "market_analysis"))
        ownership.update(own("MARCO", "general_intelligence", "cross_domain_reasoning", "general_reasoning", "synthesis_support"))
        ownership.update({_norm(n): frozenset({"FEELINGS", "FEELING"}) for n in ("human_experience", "emotional_context", "creative_context", "empathy")})
        ownership.update(own("SUPERVISOR", "system_supervision", "system_monitoring", "recovery", "operational_health"))
        ownership.update(own("UNITY", "integration", "coordination", "system_integration"))
        ownership.update(own("COGNITIVE", "verification", "cognitive_support", "mcvl", "memory", "knowledge", "reasoning", "evolution"))

        return cls(ownership=ownership)


class CapabilityRouter:
    def __init__(self, network: Any = None, policy: Optional[RoutingPolicy] = None, max_history: int = 200) -> None:
        self._network = network
        self.policy = policy or RoutingPolicy.default()
        self._lock = threading.RLock()
        self._services: Dict[str, Dict[str, Any]] = {}
        self._history: Deque[Dict[str, Any]] = deque(maxlen=max_history)
        self._stats = {"routed": 0, "no_route": 0, "blocked": 0, "escalated": 0, "fallbacks": 0, "rejections": 0}

    def attach_network(self, network: Any) -> None:
        self._network = network

    # ------------------------------------------------------------------
    def register_service(self, name: str, capabilities: Iterable[str], *, handler: Optional[Callable[..., Any]] = None,
                         health: Optional[Callable[[], Any]] = None, contract_version: str = CONTRACT_VERSION,
                         owner: Optional[str] = None) -> None:
        """
        `owner` is the brain this service belongs to (for example the MEMORY
        service belongs to COGNITIVE). Ownership checks accept a service whose
        owner owns the capability.
        """

        with self._lock:
            self._services[str(name).upper()] = {
                "capabilities": {_norm(c) for c in capabilities}, "handler": handler, "health": health,
                "contract_version": contract_version, "owner": str(owner or name).upper(),
            }

    # ------------------------------------------------------------------
    def _candidates(self, capability: str) -> List[str]:
        names: List[str] = []
        network = self._network

        mapping = getattr(network, "CAPABILITY_TO_BRAINS", None) if network is not None else None

        if isinstance(mapping, Mapping):
            for key, brains in mapping.items():
                if _norm(key) == capability:
                    names.extend(str(b).upper() for b in brains)

        # Brains that advertise the capability through a UNITY-style manifest
        if network is not None:
            try:
                for brain_name in network.brain_names():
                    brain = network.get_brain(brain_name)
                    manifest = getattr(brain, "unity_manifest", None)

                    if callable(manifest):
                        declared = manifest()

                        if isinstance(declared, Mapping) and capability in {_norm(c) for c in declared.get("capabilities", [])}:
                            names.append(str(brain_name).upper())
            except Exception:
                pass

        with self._lock:
            names.extend(n for n, s in self._services.items() if capability in s["capabilities"])

        # a capability that policy assigns to an owner is always at least a candidate for that owner
        for owner in self.policy.ownership.get(capability, ()):
            names.append(owner)

        return list(dict.fromkeys(names))

    def _status(self, name: str) -> Dict[str, Any]:
        """Availability and compatibility of one target."""

        info: Dict[str, Any] = {"exists": False, "level": "UNKNOWN", "note": "", "compatible": True}

        with self._lock:
            service = self._services.get(name)

        if service is not None:
            info["exists"] = True
            health = service.get("health")
            contract = service.get("contract_version", CONTRACT_VERSION)
            info["compatible"] = versions_compatible(contract, CONTRACT_VERSION)

            if callable(health):
                self._read_health(info, health)
            else:
                info["note"] = "no health check declared"

            return info

        brain = None

        if self._network is not None:
            try:
                brain = self._network.get_brain(name)
            except Exception:
                brain = None

        if brain is None:
            return info

        info["exists"] = True
        manifest = getattr(brain, "unity_manifest", None)

        if callable(manifest):
            try:
                declared = manifest()

                if isinstance(declared, Mapping) and declared.get("contract_version") is not None:
                    info["compatible"] = versions_compatible(declared["contract_version"], CONTRACT_VERSION)
            except Exception:
                pass

        health = getattr(brain, "health", None)

        if callable(health):
            self._read_health(info, health)
        else:
            info["note"] = "health unknown: the target reports none"

        return info

    @staticmethod
    def _read_health(info: Dict[str, Any], health: Callable[[], Any]) -> None:
        try:
            raw = health()
        except Exception as exc:
            info["level"], info["note"] = "DOWN", f"health check raised {type(exc).__name__}"
            return

        if not isinstance(raw, Mapping):
            info["note"] = "health did not return a mapping"
            return

        status = str(raw.get("status") or "").strip().upper()

        if raw.get("live") is False or status in _DOWN:
            info["level"], info["note"] = "DOWN", f"reports {status or 'not live'}"
        elif raw.get("degraded") is True or raw.get("ready") is False or status in _DEGRADED:
            info["level"], info["note"] = "DEGRADED", f"reports {status or 'not ready'}"
        else:
            info["level"], info["note"] = "ONLINE", f"reports {status or 'live'}"

    # ------------------------------------------------------------------
    def route(self, capability: str, *, source: Optional[str] = None, allow_fallback: bool = False,
              allow_escalation: bool = False, context: Optional[Mapping[str, Any]] = None,
              require_ready: bool = False) -> RouteDecision:
        """Decide who serves `capability`. Never raises, never substitutes silently."""

        cap = _norm(capability)
        origin = str(source).upper() if source else None
        decision = RouteDecision(capability=cap, status=NO_ROUTE, source=origin)

        try:
            self._route(decision, cap, origin, allow_fallback, allow_escalation, dict(context or {}), require_ready)
        except Exception as exc:
            decision.status = BLOCKED
            decision.reason = f"{Failure.INVALID}: routing failed: {type(exc).__name__}: {clip(exc, 120)}"

        with self._lock:
            key = {ROUTED: "routed", NO_ROUTE: "no_route", BLOCKED: "blocked", ESCALATE: "escalated"}[decision.status]
            self._stats[key] += 1
            self._stats["rejections"] += len(decision.rejected)
            self._stats["fallbacks"] += int(decision.fallback_used)
            self._history.append(decision.to_dict())

        return decision

    def _route(self, d: RouteDecision, cap: str, origin: Optional[str], allow_fallback: bool,
               allow_escalation: bool, context: Dict[str, Any], require_ready: bool) -> None:
        required = self.policy.required_input.get(cap, [])
        missing = [k for k in required if k not in context]

        if missing:
            d.status = BLOCKED
            d.reason = f"required input is missing: {', '.join(missing)}"
            return

        owners = self.policy.ownership.get(cap)
        allowed_targets = self.policy.call_paths.get(origin) if origin else None
        candidates = self._candidates(cap)
        d.considered = list(candidates)

        def evaluate(names: Sequence[str], enforce_owner: bool) -> List[str]:
            ok: List[str] = []

            for name in names:
                with self._lock:
                    service = self._services.get(name)

                identity = {name} | ({service["owner"]} if service else set())

                if enforce_owner and owners and not (identity & owners):
                    d.rejected.append({"target": name, "reason": f"does not own '{cap}' (owner: {', '.join(sorted(owners))})"})
                    continue

                if allowed_targets is not None and name not in allowed_targets:
                    d.rejected.append({"target": name, "reason": f"{origin} is not permitted to call {name}"})
                    continue

                status = self._status(name)

                if not status["exists"]:
                    d.rejected.append({"target": name, "reason": "not registered"})
                    continue

                if not status["compatible"]:
                    d.rejected.append({"target": name, "reason": "incompatible contract version"})
                    continue

                if status["level"] == "DOWN":
                    d.rejected.append({"target": name, "reason": f"unavailable: {status['note']}"})
                    continue

                if status["level"] == "DEGRADED":
                    if require_ready:
                        d.rejected.append({"target": name, "reason": f"degraded and readiness was required: {status['note']}"})
                        continue

                    d.warnings.append(f"{name} is degraded ({status['note']})")

                if status["level"] == "UNKNOWN":
                    d.warnings.append(f"{name}: {status['note'] or 'health unknown'}")

                ok.append(name)

            return ok

        chosen = evaluate(candidates, enforce_owner=True)

        if chosen:
            d.status, d.selected = ROUTED, chosen
            d.reason = f"{len(chosen)} eligible target(s) for '{cap}'"
            return

        if allow_fallback:
            fallbacks = self.policy.fallbacks.get(cap, [])

            if fallbacks:
                chosen = evaluate([f.upper() for f in fallbacks], enforce_owner=False)

                if chosen:
                    d.status, d.selected, d.fallback_used = ROUTED, chosen, True
                    d.reason = f"no owner of '{cap}' is available; explicit fallback used"
                    d.warnings.append("a fallback served this request; it is not the capability's owner")
                    return
            else:
                d.warnings.append("fallback was allowed but the policy names none for this capability")

        if allow_escalation:
            target = self.policy.escalations.get(cap)

            if target:
                d.status, d.escalated_to = ESCALATE, target.upper()
                d.reason = f"no eligible target for '{cap}'; escalating to {d.escalated_to} as policy requires"
                return

        d.status = NO_ROUTE
        d.reason = (f"no eligible target for '{cap}'" if candidates else f"nothing is known to provide '{cap}'")

    # ------------------------------------------------------------------
    def dispatch(self, decision: RouteDecision, message: str, state: Any, payload: Optional[Dict[str, Any]] = None,
                 source: str = "COGNITIVE") -> Dict[str, Any]:
        """Send to the selected target. A routing failure is returned as a failure, never as success."""

        if decision.status != ROUTED or not decision.target:
            return {"success": False, "status": decision.status, "error": decision.reason or "no route", "decision": decision.to_dict()}

        target = decision.target

        with self._lock:
            service = self._services.get(target)

        started = time.monotonic()

        try:
            if service is not None:
                handler = service.get("handler")

                if not callable(handler):
                    return {"success": False, "status": "NO_HANDLER", "error": f"{target} has no handler", "decision": decision.to_dict()}

                reply = handler(message=message, state=state, source_brain=source, payload=payload or {})
            else:
                reply = self._network.ask(source, target, message, state, payload or {})

            return {"success": bool(isinstance(reply, Mapping) and (reply.get("success") is True or reply.get("ok") is True)),
                    "reply": reply, "target": target, "elapsed_ms": round((time.monotonic() - started) * 1000, 3),
                    "decision": decision.to_dict()}
        except Exception as exc:
            return {"success": False, "status": "ERROR", "error": f"{type(exc).__name__}: {clip(exc, 160)}",
                    "target": target, "decision": decision.to_dict()}

    def history(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._history)[-max(1, int(limit)):]

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            return {**self._stats, "services": sorted(self._services), "history": len(self._history)}


__all__ = ["CapabilityRouter", "RoutingPolicy", "RouteDecision", "ROUTED", "NO_ROUTE", "BLOCKED", "ESCALATE"]
