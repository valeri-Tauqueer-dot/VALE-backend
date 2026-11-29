"""
VALE ALPHA - Mission Intake Adapter

File:
    ALPHA/runtime/intake.py

Purpose:
    Turn what HEROIC (or, failing that, the brain network) put into shared
    state into ONE normalised, validated mission that ALPHA can plan.

Architectural boundary:
    HEROIC owns the mission and its objectives. ALPHA never rewrites the
    goal: this adapter READS HEROIC's handoff and preserves its intent
    (names, targets, priorities, mandatory flags, dependency strength).

What it does:
    * reads ``heroic_result`` (the published handoff) from shared state;
    * GATES on HEROIC's own status - ALPHA will not schedule a mission that
      HEROIC says needs information, is blocked, is a draft, was escalated
      or has already finished;
    * converts HEROIC's ``alpha_blueprint`` into a ``PlanningBlueprint``,
      mapping HEROIC's ``mandatory`` flag onto ``metadata["optional"]`` so
      recovery can skip genuinely optional work;
    * tolerates malformed input: unknown enum strings fall back to safe
      defaults WITH a warning, dangling dependencies are dropped WITH a
      warning, and nothing here ever raises on bad data;
    * falls back to a reduced-fidelity plan built from the network's own
      ``task_plan`` when HEROIC has not run.

What it does NOT do:
    * it does not import HEROIC code (only its published state), so changes
      inside HEROIC cannot break this module at import time;
    * it does not decide what the mission is, invent tasks HEROIC did not
      plan, or execute anything.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional, Sequence, Tuple, Type

from ALPHA.Core.execution_models import (
    DependencyType,
    ResourceClass,
    ResourceRequirement,
    TaskKind,
    TaskPriority,
)
from ALPHA.Planning.execution_planner import (
    DependencySpecification,
    PlanningBlueprint,
    TaskSpecification,
)

from .models import INFRASTRUCTURE_BRAINS, MissionSnapshot, jsonable


# HEROIC's own status vocabulary (heroic_result["status"]).
_READY = "PLAN_READY"
_NEEDS_INFO = "NEEDS_INFORMATION"
_BLOCKED = ("PLAN_BLOCKED", "PLAN_DRAFT", "ESCALATED", "PLANNING_ERROR")
_TERMINAL = ("COMPLETED", "FAILED", "CANCELLED")

# HEROIC plan states in which a plan can no longer be (re)scheduled.
_DEAD_PLAN_STATES = ("BLOCKED", "FAILED", "CANCELLED", "COMPLETED", "DRAFT", "CREATED")


def _enum(enum_cls: Type, value: Any, default: Any, warnings: List[str], what: str) -> Any:
    """Parse ``value`` into ``enum_cls``; fall back to ``default`` WITH a warning."""

    if value is None:
        return default
    try:
        return enum_cls(str(value).strip().upper())
    except ValueError:
        warnings.append(f"unrecognised {what} {value!r}; using {default.value}")
        return default


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


class MissionIntake:
    """Reads and normalises the mission ALPHA is asked to orchestrate."""

    VERSION = "1.0.0"

    # ------------------------------------------------------------------
    # PUBLIC
    # ------------------------------------------------------------------

    def read(self, state: Any) -> MissionSnapshot:
        """
        Build a ``MissionSnapshot`` from shared state. Never raises.
        """

        try:
            return self._read(state)
        except Exception as exc:  # intake must degrade to an honest "no mission", never crash think()
            return MissionSnapshot(
                source="NONE",
                mission_id=str(getattr(state, "task_id", "") or ""),
                executable=False,
                blocked_reason=f"intake failed: {type(exc).__name__}: {exc}",
                warnings=[f"intake fault: {type(exc).__name__}: {exc}"],
            )

    # ------------------------------------------------------------------
    # SOURCES
    # ------------------------------------------------------------------

    def _read(self, state: Any) -> MissionSnapshot:
        result = state.get("heroic_result") if hasattr(state, "get") else None

        if isinstance(result, dict):
            plan = _as_dict(result.get("execution_plan"))
            blueprint = _as_dict(plan.get("alpha_blueprint"))
            if _as_list(blueprint.get("tasks")):
                return self._from_heroic(state, result, plan, blueprint)
            return self._heroic_without_plan(state, result)

        task_plan = state.get("task_plan") if hasattr(state, "get") else None
        if isinstance(task_plan, dict) and task_plan.get("required_brains"):
            return self._from_network_plan(state, task_plan)

        return MissionSnapshot(
            source="NONE",
            mission_id=str(getattr(state, "task_id", "") or ""),
            executable=False,
            blocked_reason="no mission found in shared state (neither a HEROIC handoff nor a network task plan)",
        )

    # --- HEROIC handoff ------------------------------------------------

    def _gate(self, status: str, plan_state: Optional[str], snapshot: MissionSnapshot) -> None:
        """Decide whether ALPHA may schedule this mission, from HEROIC's own status."""

        if status == _READY:
            snapshot.executable = True
        elif status == _NEEDS_INFO:
            snapshot.needs_information = True
            snapshot.blocked_reason = (
                "HEROIC needs more information before this mission can be executed"
            )
        elif status in _TERMINAL:
            snapshot.terminal = True
            snapshot.blocked_reason = f"HEROIC reports the mission already finished ({status})"
        elif status in _BLOCKED:
            snapshot.blocked_reason = f"HEROIC reports the plan is not executable ({status})"
        else:
            snapshot.blocked_reason = f"unrecognised upstream status {status!r}; not scheduling"

        if snapshot.executable and plan_state in _DEAD_PLAN_STATES:
            snapshot.executable = False
            snapshot.blocked_reason = (
                f"HEROIC status is {status} but its plan state is {plan_state}; "
                "treating the plan as not executable"
            )
            snapshot.warnings.append("upstream status and plan state disagree")

    def _heroic_without_plan(self, state: Any, result: Dict[str, Any]) -> MissionSnapshot:
        status = str(result.get("status") or "")
        snapshot = MissionSnapshot(
            source="HEROIC",
            mission_id=str(result.get("mission_id") or result.get("task_id") or getattr(state, "task_id", "")),
            objective=self._objective_text(result),
            upstream_status=status or None,
            upstream_activation=jsonable(_as_dict(result.get("activation"))),
            upstream_decision=self._decision_text(result),
        )
        self._gate(status, None, snapshot)
        snapshot.executable = False
        if snapshot.blocked_reason is None or status == _READY:
            snapshot.blocked_reason = (
                f"HEROIC (status={status or 'unknown'}) published no executable plan"
            )
        return snapshot

    def _from_heroic(
        self,
        state: Any,
        result: Dict[str, Any],
        plan: Dict[str, Any],
        blueprint: Dict[str, Any],
    ) -> MissionSnapshot:
        status = str(result.get("status") or "")
        plan_state = str(plan.get("state") or "") or None

        snapshot = MissionSnapshot(
            source="HEROIC",
            mission_id=str(result.get("mission_id") or result.get("task_id") or getattr(state, "task_id", "")),
            objective=self._objective_text(result),
            upstream_status=status or None,
            authorization_required=bool(plan.get("authorization_required")),
            requires_verification=bool(plan.get("requires_verification")),
            priority=str(result.get("priority") or "NORMAL"),
            upstream_activation=jsonable(_as_dict(result.get("activation"))),
            upstream_decision=self._decision_text(result),
        )
        self._gate(status, plan_state, snapshot)

        # HEROIC's per-task relative cost lives in execution_plan["tasks"], keyed by name.
        costs = {
            str(t.get("name")): t.get("relative_cost")
            for t in _as_list(plan.get("tasks"))
            if isinstance(t, dict) and t.get("name") is not None
        }

        specs, facts = self._parse_tasks(_as_list(blueprint.get("tasks")), costs, snapshot.warnings)
        known = {fact["name"] for fact in facts}
        dependencies, dep_facts = self._parse_dependencies(
            _as_list(blueprint.get("dependencies")), known, snapshot.warnings
        )

        for fact in facts:
            fact["deps"] = [d["prerequisite"] for d in dep_facts if d["dependent"] == fact["name"] and d["required"]]
            fact["soft_deps"] = [d["prerequisite"] for d in dep_facts if d["dependent"] == fact["name"] and not d["required"]]

        snapshot.requires_verification = snapshot.requires_verification or any(f["verification"] for f in facts)
        snapshot.tasks = facts
        snapshot.dependencies = dep_facts
        snapshot.blueprint = PlanningBlueprint(
            tasks=tuple(specs),
            dependencies=tuple(dependencies),
            metadata={
                "source": "HEROIC",
                "mission_id": snapshot.mission_id,
                **{k: v for k, v in _as_dict(blueprint.get("metadata")).items() if k != "mission_id"},
            },
        )

        if not specs:
            snapshot.executable = False
            snapshot.blocked_reason = snapshot.blocked_reason or "HEROIC's blueprint contained no usable tasks"

        snapshot.signature = self._signature(snapshot)
        return snapshot

    # --- network fallback ---------------------------------------------

    def _from_network_plan(self, state: Any, task_plan: Dict[str, Any]) -> MissionSnapshot:
        required = [str(b).upper() for b in _as_list(task_plan.get("required_brains"))]
        specialists = [b for b in required if b not in INFRASTRUCTURE_BRAINS]
        verifier = "COGNITIVE" if "COGNITIVE" in specialists else None
        workers = [b for b in specialists if b != verifier]

        snapshot = MissionSnapshot(
            source="NETWORK_PLAN",
            mission_id=str(getattr(state, "task_id", "") or ""),
            objective=str(task_plan.get("objective") or getattr(state, "user_message", "") or "")[:500],
            upstream_status="NETWORK_PLAN",
            requires_verification=bool(task_plan.get("verification_required")),
            warnings=[
                "No HEROIC mission was found; this plan was derived from the network's task plan "
                "(reduced fidelity: no dependency or priority detail from HEROIC)."
            ],
        )

        if not specialists:
            snapshot.blocked_reason = "the network plan contains no specialist work for ALPHA to orchestrate"
            snapshot.signature = self._signature(snapshot)
            return snapshot

        specs: List[TaskSpecification] = []
        facts: List[Dict[str, Any]] = []
        for brain in workers:
            name = f"run_{brain.lower()}"
            specs.append(TaskSpecification(
                name=name, task_kind=TaskKind.BRAIN, description=f"Run {brain} for this request",
                target=brain, priority=TaskPriority.NORMAL,
                metadata={"origin": "NETWORK_PLAN", "optional": False},
            ))
            facts.append(self._fact(name, None, brain, None, TaskKind.BRAIN, TaskPriority.NORMAL, True, False, None))

        dependencies: List[DependencySpecification] = []
        dep_facts: List[Dict[str, Any]] = []
        if verifier:
            specs.append(TaskSpecification(
                name="verify_results", task_kind=TaskKind.VERIFICATION,
                description="Check the specialist results for provenance and contradictions",
                target=verifier, capability="verification", priority=TaskPriority.HIGH,
                metadata={"origin": "NETWORK_PLAN", "optional": False, "verification": True},
            ))
            facts.append(self._fact("verify_results", None, verifier, "verification", TaskKind.VERIFICATION, TaskPriority.HIGH, True, True, None))
            for worker in workers:
                dependencies.append(DependencySpecification(
                    dependent_task_name="verify_results", prerequisite_task_name=f"run_{worker.lower()}",
                    dependency_type=DependencyType.VERIFICATION, required=True,
                    description="verification follows the work it verifies",
                ))
                dep_facts.append({"dependent": "verify_results", "prerequisite": f"run_{worker.lower()}", "required": True, "type": "VERIFICATION"})

        for fact in facts:
            fact["deps"] = [d["prerequisite"] for d in dep_facts if d["dependent"] == fact["name"] and d["required"]]
            fact["soft_deps"] = []

        snapshot.executable = True
        snapshot.tasks = facts
        snapshot.dependencies = dep_facts
        snapshot.blueprint = PlanningBlueprint(
            tasks=tuple(specs), dependencies=tuple(dependencies),
            metadata={"source": "NETWORK_PLAN", "mission_id": snapshot.mission_id},
        )
        snapshot.signature = self._signature(snapshot)
        return snapshot

    # ------------------------------------------------------------------
    # PARSING
    # ------------------------------------------------------------------

    def _parse_tasks(
        self,
        raw_tasks: Sequence[Any],
        costs: Dict[str, Any],
        warnings: List[str],
    ) -> Tuple[List[TaskSpecification], List[Dict[str, Any]]]:
        specs: List[TaskSpecification] = []
        facts: List[Dict[str, Any]] = []
        seen: set = set()

        for raw in raw_tasks:
            if not isinstance(raw, dict):
                warnings.append("ignored a blueprint task that was not an object")
                continue

            name = str(raw.get("name") or "").strip()
            if not name:
                warnings.append("ignored a blueprint task with no name")
                continue
            if name in seen:
                warnings.append(f"ignored duplicate task name {name!r}")
                continue
            seen.add(name)

            metadata = dict(_as_dict(raw.get("metadata")))
            mandatory = bool(metadata.get("mandatory", True))
            verification = bool(metadata.get("verification"))
            hero_id = metadata.get("task_id")
            kind = _enum(TaskKind, raw.get("task_kind"), TaskKind.CUSTOM, warnings, f"task kind for {name}")
            priority = _enum(TaskPriority, raw.get("priority"), TaskPriority.NORMAL, warnings, f"priority for {name}")
            resource_class = _enum(ResourceClass, raw.get("resource_class"), ResourceClass.LIGHT, warnings, f"resource class for {name}")
            target = raw.get("target")
            capability = raw.get("capability")
            relative_cost = costs.get(name)

            metadata.update({
                "origin": "HEROIC",
                "hero_id": hero_id,
                "optional": not mandatory,
                "relative_cost": relative_cost,
            })

            specs.append(TaskSpecification(
                name=name,
                task_kind=kind,
                description=str(raw.get("description") or ""),
                target=str(target) if target else None,
                capability=str(capability) if capability else None,
                priority=priority,
                resource_requirement=ResourceRequirement(resource_class=resource_class),
                input_data=dict(_as_dict(raw.get("input_data"))),
                metadata=metadata,
            ))
            facts.append(self._fact(
                name, hero_id, target, capability, kind, priority, mandatory,
                verification or kind == TaskKind.VERIFICATION, relative_cost,
            ))

        return specs, facts

    def _parse_dependencies(
        self,
        raw_dependencies: Sequence[Any],
        known: set,
        warnings: List[str],
    ) -> Tuple[List[DependencySpecification], List[Dict[str, Any]]]:
        specs: List[DependencySpecification] = []
        facts: List[Dict[str, Any]] = []
        seen: set = set()

        for raw in raw_dependencies:
            if not isinstance(raw, dict):
                warnings.append("ignored a dependency that was not an object")
                continue

            dependent = str(raw.get("dependent_task_name") or "").strip()
            prerequisite = str(raw.get("prerequisite_task_name") or "").strip()

            if dependent not in known or prerequisite not in known:
                warnings.append(f"dropped dependency {prerequisite!r} -> {dependent!r}: unknown task")
                continue
            if dependent == prerequisite:
                warnings.append(f"dropped self-dependency on {dependent!r}")
                continue
            if (dependent, prerequisite) in seen:
                continue
            seen.add((dependent, prerequisite))

            dependency_type = _enum(DependencyType, raw.get("dependency_type"), DependencyType.REQUIRES, warnings, "dependency type")
            required = bool(raw.get("required", True))

            specs.append(DependencySpecification(
                dependent_task_name=dependent,
                prerequisite_task_name=prerequisite,
                dependency_type=dependency_type,
                required=required,
                description=str(raw.get("description") or ""),
            ))
            facts.append({"dependent": dependent, "prerequisite": prerequisite, "required": required, "type": dependency_type.value})

        return specs, facts

    # ------------------------------------------------------------------
    # HELPERS
    # ------------------------------------------------------------------

    @staticmethod
    def _fact(
        name: str, hero_id: Any, target: Any, capability: Any, kind: TaskKind,
        priority: TaskPriority, mandatory: bool, verification: bool, relative_cost: Any,
    ) -> Dict[str, Any]:
        return {
            "name": name,
            "hero_id": hero_id,
            "target": str(target) if target else None,
            "capability": str(capability) if capability else None,
            "kind": kind.value,
            "priority": priority.value,
            "mandatory": mandatory,
            "verification": bool(verification),
            "relative_cost": relative_cost,
            "deps": [],
            "soft_deps": [],
        }

    @staticmethod
    def _objective_text(result: Dict[str, Any]) -> str:
        objective = result.get("objective")
        if isinstance(objective, dict):
            return str(objective.get("text") or "")[:500]
        return str(objective or "")[:500]

    @staticmethod
    def _decision_text(result: Dict[str, Any]) -> Optional[str]:
        decision = result.get("decision")
        if isinstance(decision, dict):
            value = decision.get("decision") or decision.get("type")
            return str(value) if value else None
        return str(decision) if decision else None

    @staticmethod
    def _signature(snapshot: MissionSnapshot) -> str:
        """
        Stable hash of the plan CONTENT (not the mission id), so identical
        plans can share cached analysis.
        """

        payload = {
            "tasks": [
                [t["name"], t["target"], t["capability"], t["kind"], t["priority"], t["mandatory"], t["verification"], sorted(t["deps"]), sorted(t["soft_deps"])]
                for t in snapshot.tasks
            ],
            "status": snapshot.upstream_status,
            "executable": snapshot.executable,
            "verification": snapshot.requires_verification,
            "authorization": snapshot.authorization_required,
        }
        raw = json.dumps(payload, sort_keys=True, default=str)
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


__all__ = ["MissionIntake"]
