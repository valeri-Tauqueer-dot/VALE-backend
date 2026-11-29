"""
VALE ALPHA - Structure Analyzer

File:
    ALPHA/runtime/structure.py

Purpose:
    Decide, from the dependency structure alone, HOW a mission can be
    executed: as a single task, a sequence, in parallel, or as a hybrid of
    independent branches that converge - and whether going parallel is
    actually worth its coordination overhead.

Spec points this serves (ALPHA architecture, sections 3.2 / 3.4 / 3.6):
    * single-task execution for simple requests (no decomposition overhead)
    * sequential execution when later tasks depend on earlier results
    * parallel execution only when tasks are genuinely independent
    * hybrid execution when branches run together and later converge
    * identify the critical path and likely bottlenecks
    * "parallel execution is retained only when it improves ... performance"

IMPORTANT - what the numbers mean:
    Costs here are RELATIVE units (LIGHT=1 ... CRITICAL=6, or HEROIC's own
    ``relative_cost`` when it supplied one). They are NOT measured latencies
    and are never presented as such. Real durations are measured by the
    coordinator after execution; the learning interface compares the two.

The same scheduler that runs a mission is used (in dry-run) to predict its
layers, so the prediction and the real behaviour cannot drift apart.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set

from ALPHA.Core.execution_models import ExecutionPlan, ResourceClass
from ALPHA.Planning.task_graph import TaskDependencyGraph
from ALPHA.Scheduling.scheduler_engine import AlphaScheduler

from .models import Structure

_COST_BY_CLASS: Dict[ResourceClass, float] = {
    ResourceClass.LIGHT: 1.0,
    ResourceClass.MEDIUM: 2.0,
    ResourceClass.HEAVY: 4.0,
    ResourceClass.CRITICAL: 6.0,
}

DEFAULT_MIN_PARALLEL_GAIN = 1.15


class StructureAnalyzer:
    """Pure analysis: no execution, no state, no side effects."""

    VERSION = "1.0.0"

    def analyze(
        self,
        plan: ExecutionPlan,
        *,
        unavailable_task_ids: Iterable[str] = (),
        min_parallel_gain: float = DEFAULT_MIN_PARALLEL_GAIN,
    ) -> Dict[str, Any]:
        graph = TaskDependencyGraph.from_plan(plan)
        order = list(graph.topological_order())
        names = {task_id: task.name for task_id, task in plan.tasks.items()}
        unavailable = {t for t in unavailable_task_ids if t in plan.tasks}

        hard = sum(1 for d in plan.dependencies if d.required)
        soft = len(plan.dependencies) - hard

        cost = {task_id: self._cost(plan, task_id) for task_id in order}

        # ---- predicted layers (the real scheduler, dry-run, unconstrained) ----
        simulation = AlphaScheduler.simulate_waves(plan, unavailable_task_ids=unavailable)
        layers = [[names[t] for t in wave] for wave in simulation["waves"]]
        widths = [len(layer) for layer in layers]
        max_parallelism = max(widths, default=0)

        # ---- cost-weighted critical path ---------------------------------
        finish: Dict[str, float] = {}
        back: Dict[str, Optional[str]] = {}
        for task_id in order:
            prerequisites = list(graph.prerequisites(task_id))
            start = max((finish[p] for p in prerequisites), default=0.0)
            back[task_id] = max(prerequisites, key=lambda p: finish[p]) if prerequisites else None
            finish[task_id] = start + cost[task_id]

        critical_cost = max(finish.values(), default=0.0)
        path: List[str] = []
        if finish:
            cursor: Optional[str] = max(order, key=lambda t: finish[t])
            while cursor is not None:
                path.append(cursor)
                cursor = back[cursor]
            path.reverse()

        total_cost = sum(cost.values())
        gain = (total_cost / critical_cost) if critical_cost > 0 else 1.0

        structure = self._classify(len(order), len(plan.dependencies), max_parallelism)

        recommended = max_parallelism > 1 and gain >= min_parallel_gain
        if structure in (Structure.SINGLE, Structure.SEQUENTIAL):
            reason = "no independent work: tasks form a single chain" if structure == Structure.SEQUENTIAL else "a single task needs no decomposition"
        elif recommended:
            reason = (
                f"relative gain {gain:.2f}x >= {min_parallel_gain:.2f}x threshold "
                "(estimated from relative cost classes, not measured latency)"
            )
        else:
            reason = (
                f"relative gain {gain:.2f}x is below the {min_parallel_gain:.2f}x threshold; "
                "coordination overhead is not expected to pay off (estimate, not measured)"
            )

        bottlenecks = self._bottlenecks(plan, graph, path, cost, names)

        return {
            "structure": structure,
            "task_count": len(order),
            "dependency_count": len(plan.dependencies),
            "hard_dependencies": hard,
            "soft_dependencies": soft,
            "layers": layers,
            "layer_widths": widths,
            "max_parallelism": max_parallelism,
            "critical_path": [names[t] for t in path],
            "critical_path_length": len(path),
            "total_relative_cost": round(total_cost, 3),
            "critical_relative_cost": round(critical_cost, 3),
            "relative_parallel_gain": round(gain, 3),
            "cost_basis": "relative units (not measured latency)",
            "parallel_recommended": recommended,
            "recommended_concurrency": max_parallelism if recommended else 1,
            "parallel_reason": reason,
            "bottlenecks": bottlenecks,
            "unreachable_if_unavailable": [names[t] for t in self._unreachable(simulation, unavailable)],
            "simulation_complete": bool(simulation["complete"]),
            "stuck": [names[t] for t in simulation["stuck"] if t in names],
            "critical_path_ids": path,
        }

    # ------------------------------------------------------------------

    @staticmethod
    def _classify(task_count: int, dependency_count: int, max_parallelism: int) -> str:
        if task_count <= 0:
            return Structure.NONE
        if task_count == 1:
            return Structure.SINGLE
        if dependency_count == 0:
            return Structure.PARALLEL
        if max_parallelism <= 1:
            return Structure.SEQUENTIAL
        return Structure.HYBRID

    @staticmethod
    def _cost(plan: ExecutionPlan, task_id: str) -> float:
        task = plan.tasks[task_id]
        declared = task.metadata.get("relative_cost")
        if isinstance(declared, (int, float)) and not isinstance(declared, bool) and declared > 0:
            return float(declared)
        return _COST_BY_CLASS.get(task.resource_requirement.resource_class, 1.0)

    @staticmethod
    def _unreachable(simulation: Dict[str, Any], unavailable: Set[str]) -> List[str]:
        # Tasks the dry-run had to cancel because a required prerequisite is unavailable.
        return [t for t in simulation.get("unreachable", []) if t not in unavailable]

    @staticmethod
    def _bottlenecks(
        plan: ExecutionPlan,
        graph: TaskDependencyGraph,
        path: List[str],
        cost: Dict[str, float],
        names: Dict[str, str],
    ) -> List[Dict[str, Any]]:
        if not path:
            return []

        items: List[Dict[str, Any]] = []
        heaviest = max(path, key=lambda t: cost[t])

        for task_id in path:
            reasons: List[str] = []
            fan_out = len(graph.dependents(task_id))
            if fan_out >= 2:
                reasons.append(f"{fan_out} tasks wait on it")
            if plan.tasks[task_id].resource_requirement.resource_class in (ResourceClass.HEAVY, ResourceClass.CRITICAL):
                reasons.append("heavy resource class on the critical path")
            if task_id == heaviest and len(path) > 1 and cost[task_id] > min(cost[t] for t in path):
                reasons.append("most expensive task on the critical path")
            if reasons:
                items.append({"task": names[task_id], "reasons": reasons})

        return items


__all__ = ["DEFAULT_MIN_PARALLEL_GAIN", "StructureAnalyzer"]
