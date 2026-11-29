"""
VALE ALPHA - Scheduler Engine

File:
    ALPHA/Scheduling/scheduler_engine.py

Purpose:
    ALPHA's deterministic, dependency-aware scheduling intelligence.

Architectural boundary:
    HEROIC decides WHAT VALE needs to accomplish.
    ALPHA decides HOW and WHEN that work should run.

This module is responsible for:
    - maintaining scheduler state for ONE execution
    - discovering dependency-ready tasks (hard AND soft dependencies)
    - ranking ready work with an explainable lexicographic ordering
    - respecting concurrency capacity and declared resource needs
    - serialising exclusive / non-parallel-safe work
    - surfacing deadline pressure and unreachable work explicitly
    - producing auditable scheduling decisions with reasons

This module does NOT:
    - execute task handlers (see ALPHA/Parallel)
    - decide whether a result is true (MCVL / domain brains)
    - replace HEROIC, UNITY or Supervisor
    - invent resource telemetry (capacity is supplied by the caller)
    - remove verification requirements

Scheduling model
----------------
Dependencies come in two strengths (see ``TaskDependency.required``):

    hard  (required=True)   the prerequisite must COMPLETE before the
                            dependent may run. If the prerequisite fails
                            or is cancelled the dependent can never run
                            and is reported as UNREACHABLE (cancelled with
                            ``requires_replanning=True``).

    soft  (required=False)  ordering preference. The dependent waits while
                            the prerequisite is still pending/active, but a
                            FAILED or CANCELLED soft prerequisite does not
                            block it.

Ready candidates are ordered lexicographically (lower sorts first):

    1. priority rank (CRITICAL < HIGH < NORMAL < LOW < BACKGROUND), with
       starvation aging that promotes long-waiting tasks
    2. has an explicit deadline
    3. earliest absolute deadline
    4. on the plan's critical path
    5. more downstream work unblocked
    6. cheaper estimated cost
    7. original plan order (deterministic tie-break)

Every dispatched task is moved to the scheduler's "active" set inside
``schedule()`` so a second call can never dispatch it twice.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from threading import RLock
from time import monotonic
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from ALPHA.Core.execution_models import (
    ExecutionPlan,
    ExecutionTask,
    ResourceClass,
    TaskDependency,
    TaskKind,
    TaskPriority,
    TaskStatus,
)
from ALPHA.Planning.task_graph import TaskDependencyGraph

from .scheduler_models import (
    DispatchBatch,
    DispatchCandidate,
    QueueState,
    SchedulerCapacity,
    SchedulerCycleResult,
    SchedulerInput,
    SchedulerPolicy,
    SchedulerQueueEntry,
    SchedulerState,
    SchedulerStatus,
    SchedulingDeadline,
    SchedulingDecision,
    SchedulingDecisionType,
    SchedulingPriority,
    SchedulingReason,
    SchedulingResourceProfile,
)


# ============================================================================
# EXCEPTIONS
# ============================================================================


class SchedulerError(RuntimeError):
    """Base exception for scheduler failures."""


class SchedulerStateError(SchedulerError):
    """Raised when scheduler state is internally inconsistent."""


class SchedulerPlanError(SchedulerError):
    """Raised when the execution plan cannot be scheduled safely."""


# ============================================================================
# ORDERING KEY
# ============================================================================


@dataclass(frozen=True)
class SchedulerOrderingKey:
    """
    Deterministic ordering key. Lower tuple values are dispatched first.
    """

    blocked: int
    priority: int
    deadline_missing: int
    deadline_timestamp: float
    critical_path: int
    dependency_depth: int
    estimated_cost: float
    sequence: int
    task_id: str

    def as_tuple(self) -> Tuple:
        return (
            self.blocked,
            self.priority,
            self.deadline_missing,
            self.deadline_timestamp,
            self.critical_path,
            self.dependency_depth,
            self.estimated_cost,
            self.sequence,
            self.task_id,
        )


# ============================================================================
# STATIC TABLES
# ============================================================================

_PRIORITY_RANK: Dict[TaskPriority, int] = {
    TaskPriority.CRITICAL: 0,
    TaskPriority.HIGH: 1,
    TaskPriority.NORMAL: 2,
    TaskPriority.LOW: 3,
    TaskPriority.BACKGROUND: 4,
}

_PRIORITY_WEIGHT: Dict[TaskPriority, float] = {
    TaskPriority.CRITICAL: 1.0,
    TaskPriority.HIGH: 0.8,
    TaskPriority.NORMAL: 0.5,
    TaskPriority.LOW: 0.25,
    TaskPriority.BACKGROUND: 0.1,
}

# Relative (unit-less) cost classes. These are NOT measured latencies.
_RESOURCE_COST: Dict[ResourceClass, float] = {
    ResourceClass.LIGHT: 0.1,
    ResourceClass.MEDIUM: 0.4,
    ResourceClass.HEAVY: 0.7,
    ResourceClass.CRITICAL: 1.0,
}

# A ready-but-undispatched task is promoted one priority level for every
# STARVATION_CYCLES scheduler cycles it has waited.
STARVATION_CYCLES = 3

_MAX_RECORDED_DECISIONS = 2000

# Reasons a task can never run again.
_DEAD_END = (TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.TIMED_OUT, TaskStatus.SKIPPED)


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


# ============================================================================
# SCHEDULER
# ============================================================================


class AlphaScheduler:
    """
    Deterministic, dependency-aware scheduler for one ALPHA execution.

    Lifecycle::

        scheduler.load_plan(plan)
        loop:
            cycle = scheduler.schedule()
            run the tasks in cycle.dispatch_task_ids   (executor)
            scheduler.mark_completed(id) / mark_failed(id) / mark_retry(id)
        until scheduler.is_finished()

    The scheduler never executes anything and never assumes a task finished:
    it only changes a task's state when told to.
    """

    VERSION = "1.0.0"

    def __init__(
        self,
        *,
        policy: Optional[SchedulerPolicy] = None,
        capacity: Optional[SchedulerCapacity] = None,
    ) -> None:
        self.policy = policy or SchedulerPolicy()
        self.capacity = capacity or SchedulerCapacity()
        self.state = SchedulerState(capacity=self.capacity)

        self._lock = RLock()
        self._plan: Optional[ExecutionPlan] = None
        self._graph: Optional[TaskDependencyGraph] = None

        self._deps_by_dependent: Dict[str, List[TaskDependency]] = {}
        self._topological: List[str] = []
        self._descendants: Dict[str, int] = {}
        self._downstream_depth: Dict[str, int] = {}
        self._critical: Set[str] = set()
        self._max_downstream: int = 0

        self._wait_cycles: Dict[str, int] = {}
        self._timed_out: Set[str] = set()
        self._cancel_reasons: Dict[str, str] = {}
        self._holds: Dict[str, float] = {}      # task_id -> monotonic release time (retry backoff)
        self._retried: Set[str] = set()
        self._loaded_at: float = monotonic()

    # ------------------------------------------------------------------
    # PLAN LIFECYCLE
    # ------------------------------------------------------------------

    def load_plan(
        self,
        plan: ExecutionPlan,
        execution_id: Optional[str] = None,
    ) -> None:
        """
        Load a new execution plan. Any previous queue state is discarded.

        Tasks whose Core status is already terminal (e.g. when resuming a
        partially executed plan) are registered as terminal.
        """

        if plan is None:
            raise SchedulerPlanError("Execution plan cannot be None.")

        if not plan.tasks:
            raise SchedulerPlanError("Execution plan contains no tasks.")

        try:
            graph = TaskDependencyGraph.from_plan(plan)
            graph.validate()
        except Exception as exc:
            raise SchedulerPlanError(
                f"Execution plan failed dependency validation: {exc}"
            ) from exc

        with self._lock:
            self._plan = plan
            self._graph = graph
            self._loaded_at = monotonic()

            by_dependent: Dict[str, List[TaskDependency]] = defaultdict(list)
            for dependency in graph.dependencies():
                by_dependent[dependency.dependent_task_id].append(dependency)
            self._deps_by_dependent = dict(by_dependent)

            self._analyze_structure()

            self._wait_cycles = {}
            self._timed_out = set()
            self._cancel_reasons = {}
            self._holds = {}
            self._retried = set()

            self.state = SchedulerState(
                status=SchedulerStatus.READY,
                execution_id=execution_id or plan.plan_id,
                capacity=self.capacity,
            )

            for sequence, task in enumerate(plan.tasks.values()):
                self.state.register_task(
                    self._build_queue_entry(task, sequence)
                )

            for task in plan.tasks.values():
                if task.status == TaskStatus.COMPLETED:
                    self.state.mark_completed(task.task_id)
                elif task.status in (TaskStatus.FAILED, TaskStatus.TIMED_OUT):
                    self.state.mark_failed(task.task_id)
                elif task.status in (TaskStatus.CANCELLED, TaskStatus.SKIPPED):
                    self.state.mark_cancelled(task.task_id)

    def clear(self) -> None:
        """Reset the scheduler and unload the current plan."""

        with self._lock:
            self._plan = None
            self._graph = None
            self._deps_by_dependent = {}
            self._topological = []
            self._descendants = {}
            self._downstream_depth = {}
            self._critical = set()
            self._wait_cycles = {}
            self._timed_out = set()
            self._cancel_reasons = {}
            self._holds = {}
            self._retried = set()
            self.state = SchedulerState(capacity=self.capacity)

    # ------------------------------------------------------------------
    # PUBLIC SCHEDULING API
    # ------------------------------------------------------------------

    def schedule(
        self,
        scheduler_input: Optional[SchedulerInput] = None,
    ) -> SchedulerCycleResult:
        """
        Run ONE scheduling cycle and return what may be dispatched now.

        ``scheduler_input`` is optional. When supplied it may synchronise
        externally observed completions/failures and a fresh capacity
        snapshot. The scheduler's own policy stays authoritative.
        """

        with self._lock:
            if self._plan is None or self._graph is None:
                raise SchedulerStateError(
                    "No execution plan is loaded into the scheduler."
                )

            if scheduler_input is not None:
                self._synchronize(scheduler_input)

            now = monotonic()
            self.state.begin_cycle()
            self.state.status = SchedulerStatus.RUNNING

            decisions: List[SchedulingDecision] = []
            ready: List[str] = []
            waiting: List[Tuple[str, str, List[str]]] = []

            # Evaluate in topological order so an unreachable task cascades
            # to its dependents within the same cycle.
            for task_id in self._topological:
                if task_id in self.state.terminal_task_ids():
                    continue
                if task_id in self.state.active_task_ids:
                    continue

                verdict, unmet_hard, unmet_soft = self._evaluate(task_id)

                if verdict == "UNREACHABLE":
                    decisions.append(self._cancel_unreachable(task_id, unmet_hard))
                elif verdict == "READY" and self._is_held(task_id, now):
                    self.state.mark_deferred(task_id)
                    decisions.append(
                        SchedulingDecision(
                            task_id=task_id,
                            decision=SchedulingDecisionType.DEFER,
                            reason=SchedulingReason.RETRY_REQUIRED,
                            scheduler_version=self.VERSION,
                            metadata={
                                "backoff": True,
                                "hold_remaining_ms": round(
                                    max(0.0, self._holds[task_id] - now) * 1000.0, 1
                                ),
                            },
                        )
                    )
                elif verdict == "READY":
                    ready.append(task_id)
                else:
                    waiting.append((task_id, verdict, unmet_hard + unmet_soft))

            candidates = [self._build_candidate(task_id, now) for task_id in ready]
            ranked = self._rank(candidates, now)

            dispatch_decisions, deferred_decisions = self._admit(ranked, now)

            decisions.extend(dispatch_decisions)
            decisions.extend(deferred_decisions)

            for task_id, verdict, blockers in waiting:
                self.state.mark_blocked(task_id)
                decisions.append(
                    SchedulingDecision(
                        task_id=task_id,
                        decision=SchedulingDecisionType.WAIT,
                        reason=SchedulingReason.DEPENDENCY_BLOCKED,
                        scheduler_version=self.VERSION,
                        metadata={
                            "blocked_by": list(blockers),
                            "strength": "hard" if verdict == "BLOCKED" else "soft",
                        },
                    )
                )

            # Aging: ready tasks that were not dispatched wait one more cycle.
            dispatched_ids = {d.task_id for d in dispatch_decisions}
            for task_id in ready:
                if task_id in dispatched_ids:
                    self._wait_cycles.pop(task_id, None)
                else:
                    self._wait_cycles[task_id] = self._wait_cycles.get(task_id, 0) + 1

            batch = DispatchBatch(
                decisions=list(dispatch_decisions),
                max_parallelism=self._slot_limit(),
                metadata={
                    "ready_count": len(ready),
                    "waiting_count": len(waiting),
                    "scheduler_version": self.VERSION,
                },
            )

            self.state.record_batch(batch)
            for decision in decisions:
                self.state.record_decision(decision)
            if len(self.state.decisions) > _MAX_RECORDED_DECISIONS:
                del self.state.decisions[: len(self.state.decisions) - _MAX_RECORDED_DECISIONS]

            return SchedulerCycleResult(
                execution_id=self.state.execution_id or "",
                decisions=decisions,
                dispatch_batch=batch,
                metadata={
                    "cycle": self.state.scheduling_cycle_count,
                    "finished": self.is_finished(),
                    "pending": sorted(self.state.pending_task_ids()),
                },
            )

    # ------------------------------------------------------------------
    # TASK STATE UPDATES (told to us by the execution layer)
    # ------------------------------------------------------------------

    def mark_active(self, task_id: str) -> None:
        with self._lock:
            self._require(task_id)
            self.state.mark_active(task_id)

    def mark_completed(self, task_id: str) -> None:
        with self._lock:
            self._require(task_id)
            self.state.mark_completed(task_id)
            self._wait_cycles.pop(task_id, None)

    def mark_failed(self, task_id: str) -> None:
        with self._lock:
            self._require(task_id)
            self.state.mark_failed(task_id)

    def mark_cancelled(self, task_id: str, reason: Optional[str] = None) -> None:
        with self._lock:
            self._require(task_id)
            self.state.mark_cancelled(task_id)
            if reason:
                self._cancel_reasons[task_id] = reason

    def mark_timed_out(self, task_id: str) -> None:
        """A timeout is a failure for scheduling purposes; remembered for reports."""

        with self._lock:
            self._require(task_id)
            self._timed_out.add(task_id)
            self.state.mark_failed(task_id)

    def mark_retry(self, task_id: str) -> None:
        """
        Make a failed / timed-out / active task eligible for dispatch again.

        Used by recovery after it has decided a retry is justified.
        """

        with self._lock:
            self._require(task_id)
            self.state.active_task_ids.discard(task_id)
            self.state.failed_task_ids.discard(task_id)
            self.state.cancelled_task_ids.discard(task_id)
            self.state.blocked_task_ids.discard(task_id)
            self.state.deferred_task_ids.discard(task_id)
            self._timed_out.discard(task_id)
            self._wait_cycles[task_id] = 0
            self._retried.add(task_id)
            entry = self.state.queue_entries[task_id]
            entry.mark_ready()

    def hold_until(self, task_id: str, release_at_monotonic: float) -> None:
        """
        Keep a (retried) task out of dispatch until ``monotonic()`` reaches
        ``release_at_monotonic``. Used for retry backoff: other ready work
        keeps flowing while this task waits.
        """

        with self._lock:
            self._require(task_id)
            self._holds[task_id] = float(release_at_monotonic)

    def release_hold(self, task_id: str) -> None:
        with self._lock:
            self._holds.pop(task_id, None)

    def held_task_ids(self) -> Set[str]:
        with self._lock:
            now = monotonic()
            return {t for t, until in self._holds.items() if until > now}

    def next_hold_expiry(self) -> Optional[float]:
        """Earliest pending hold release time (monotonic seconds), or None."""

        with self._lock:
            now = monotonic()
            pending = [until for task_id, until in self._holds.items()
                       if until > now and task_id not in self.state.terminal_task_ids()]
            return min(pending) if pending else None

    def update_capacity(self, capacity: SchedulerCapacity) -> None:
        with self._lock:
            self.capacity = capacity
            self.state.capacity = capacity

    # ------------------------------------------------------------------
    # INSPECTION
    # ------------------------------------------------------------------

    def available_slots(self) -> Optional[int]:
        """Free concurrency slots right now. ``None`` means unbounded."""

        with self._lock:
            limit = self._slot_limit()
            if limit is None:
                return None
            active = max(len(self.state.active_task_ids), self.capacity.active_tasks)
            return max(0, limit - active)

    def is_finished(self) -> bool:
        with self._lock:
            if self._plan is None:
                return True
            return not self.state.pending_task_ids()

    def pending_task_ids(self) -> Set[str]:
        with self._lock:
            return set(self.state.pending_task_ids())

    def timed_out_task_ids(self) -> Set[str]:
        with self._lock:
            return set(self._timed_out)

    def cancel_reason(self, task_id: str) -> Optional[str]:
        with self._lock:
            return self._cancel_reasons.get(task_id)

    def critical_path_ids(self) -> Set[str]:
        with self._lock:
            return set(self._critical)

    def current_plan(self) -> Optional[ExecutionPlan]:
        return self._plan

    def current_graph(self) -> Optional[TaskDependencyGraph]:
        return self._graph

    def queue_snapshot(self) -> Dict[str, SchedulerQueueEntry]:
        with self._lock:
            return dict(self.state.queue_entries)

    def snapshot(self) -> Dict[str, object]:
        with self._lock:
            data = dict(self.state.snapshot())
            data["version"] = self.VERSION
            data["critical_path"] = sorted(self._critical)
            data["timed_out"] = sorted(self._timed_out)
            data["queue_states"] = {
                task_id: str(entry.state)
                for task_id, entry in self.state.queue_entries.items()
            }
            return data

    # ------------------------------------------------------------------
    # DRY-RUN
    # ------------------------------------------------------------------

    @classmethod
    def simulate_waves(
        cls,
        plan: ExecutionPlan,
        *,
        policy: Optional[SchedulerPolicy] = None,
        capacity: Optional[SchedulerCapacity] = None,
        unavailable_task_ids: Iterable[str] = (),
        max_cycles: int = 1000,
    ) -> Dict[str, object]:
        """
        Predict the dispatch waves for ``plan`` WITHOUT executing anything.

        Runs the real scheduling logic on a throw-away scheduler, assuming
        every dispatched task completes in the same wave. Tasks listed in
        ``unavailable_task_ids`` are assumed to fail immediately, which
        shows which dependents become unreachable.

        This is a structural prediction, not a latency estimate.
        """

        scheduler = cls(policy=policy, capacity=capacity)
        scheduler.load_plan(plan)

        unavailable = set(unavailable_task_ids)
        waves: List[List[str]] = []
        unreachable: List[str] = []
        deferred_events = 0

        for _ in range(max_cycles):
            if scheduler.is_finished():
                break

            cycle = scheduler.schedule()
            wave = cycle.dispatch_task_ids

            for decision in cycle.decisions:
                if decision.decision == SchedulingDecisionType.CANCEL:
                    unreachable.append(decision.task_id)
                elif decision.decision == SchedulingDecisionType.DEFER:
                    deferred_events += 1

            if not wave:
                if scheduler.is_finished():
                    break
                # Nothing dispatchable and nothing running: the rest is stuck.
                stuck = sorted(scheduler.pending_task_ids())
                return {
                    "waves": waves,
                    "unreachable": unreachable,
                    "stuck": stuck,
                    "deferred_events": deferred_events,
                    "complete": False,
                }

            waves.append(list(wave))
            for task_id in wave:
                if task_id in unavailable:
                    scheduler.mark_failed(task_id)
                else:
                    scheduler.mark_completed(task_id)

        return {
            "waves": waves,
            "unreachable": unreachable,
            "stuck": [],
            "deferred_events": deferred_events,
            "complete": scheduler.is_finished(),
        }

    # ==================================================================
    # INTERNALS
    # ==================================================================

    def _require(self, task_id: str) -> None:
        if self._plan is None:
            raise SchedulerStateError("No execution plan is loaded into the scheduler.")
        if task_id not in self.state.queue_entries:
            raise SchedulerStateError(f"Unknown task for this scheduler: {task_id}")

    def _synchronize(self, scheduler_input: SchedulerInput) -> None:
        if scheduler_input.capacity is not None:
            self.capacity = scheduler_input.capacity
            self.state.capacity = scheduler_input.capacity

        for task_id in scheduler_input.completed_task_ids:
            if task_id in self.state.queue_entries and not self.state.is_completed(task_id):
                self.state.mark_completed(task_id)

        for task_id in scheduler_input.failed_task_ids:
            if task_id in self.state.queue_entries and not self.state.is_failed(task_id):
                self.state.mark_failed(task_id)

    # --- structure ----------------------------------------------------

    def _analyze_structure(self) -> None:
        graph = self._graph
        assert graph is not None

        self._topological = list(graph.topological_order())

        descendants: Dict[str, Set[str]] = {}
        depth: Dict[str, int] = {}

        for task_id in reversed(self._topological):
            below: Set[str] = set()
            longest = 0
            for child in graph.dependents(task_id):
                below.add(child)
                below |= descendants.get(child, set())
                longest = max(longest, 1 + depth.get(child, 0))
            descendants[task_id] = below
            depth[task_id] = longest

        self._descendants = {k: len(v) for k, v in descendants.items()}
        self._downstream_depth = depth
        self._max_downstream = max(depth.values()) if depth else 0

        longest_chain = 0
        totals: Dict[str, int] = {}
        for task_id in self._topological:
            totals[task_id] = graph.dependency_depth(task_id) + depth[task_id]
            longest_chain = max(longest_chain, totals[task_id])
        self._critical = {t for t, total in totals.items() if total == longest_chain}

    # --- readiness ----------------------------------------------------

    def _evaluate(self, task_id: str) -> Tuple[str, List[str], List[str]]:
        """Return (verdict, unmet_hard, unmet_soft). Verdict is READY, BLOCKED,
        SOFT_WAIT or UNREACHABLE."""

        unmet_hard: List[str] = []
        unmet_soft: List[str] = []

        for dependency in self._deps_by_dependent.get(task_id, ()):
            prerequisite = dependency.prerequisite_task_id

            if self.state.is_completed(prerequisite):
                continue

            dead = self.state.is_failed(prerequisite) or self.state.is_cancelled(prerequisite)

            if dead:
                if dependency.required:
                    return "UNREACHABLE", [prerequisite], []
                continue  # a dead SOFT prerequisite never blocks

            (unmet_hard if dependency.required else unmet_soft).append(prerequisite)

        if unmet_hard:
            return "BLOCKED", unmet_hard, unmet_soft
        if unmet_soft:
            return "SOFT_WAIT", [], unmet_soft
        return "READY", [], []

    def _is_held(self, task_id: str, now: float) -> bool:
        until = self._holds.get(task_id)
        if until is None:
            return False
        if now >= until:
            del self._holds[task_id]
            return False
        return True

    def _cancel_unreachable(self, task_id: str, blockers: Sequence[str]) -> SchedulingDecision:
        reason = f"required prerequisite did not complete: {', '.join(blockers)}"
        self.state.mark_cancelled(task_id)
        self._cancel_reasons[task_id] = reason
        return SchedulingDecision(
            task_id=task_id,
            decision=SchedulingDecisionType.CANCEL,
            reason=SchedulingReason.DEPENDENCY_BLOCKED,
            scheduler_version=self.VERSION,
            requires_replanning=self.policy.adaptive_replanning_enabled,
            metadata={"unreachable": True, "blocked_by": list(blockers), "explanation": reason},
        )

    # --- priority / ordering -----------------------------------------

    def _task(self, task_id: str) -> ExecutionTask:
        assert self._plan is not None
        return self._plan.tasks[task_id]

    def _deadline_pressure(self, entry: SchedulerQueueEntry, now: float) -> Tuple[float, bool]:
        deadline_ms = entry.deadline.deadline_ms
        if deadline_ms is None or not self.policy.deadline_awareness_enabled:
            return 0.0, False
        elapsed_ms = (now - (entry.deadline.created_at_monotonic or self._loaded_at)) * 1000.0
        if deadline_ms <= 0:
            return 1.0, True
        return _clamp01(elapsed_ms / deadline_ms), elapsed_ms >= deadline_ms

    def _priority_for(self, task: ExecutionTask, entry: SchedulerQueueEntry, now: float) -> SchedulingPriority:
        total = max(1, len(self.state.queue_entries) - 1)
        descendants_fraction = self._descendants.get(task.task_id, 0) / total
        path_ratio = (
            self._downstream_depth.get(task.task_id, 0) / self._max_downstream
            if self._max_downstream else 0.0
        )
        deadline_pressure, _ = self._deadline_pressure(entry, now)
        importance = _PRIORITY_WEIGHT[task.priority]

        return SchedulingPriority(
            task_priority=task.priority,
            urgency=_clamp01(max(deadline_pressure, 0.8 if task.priority == TaskPriority.CRITICAL else 0.0)),
            importance=_clamp01(importance),
            deadline_pressure=_clamp01(deadline_pressure),
            dependency_pressure=_clamp01(0.5 * descendants_fraction + 0.5 * path_ratio),
            resource_cost=_clamp01(_RESOURCE_COST[task.resource_requirement.resource_class]),
            starvation_protection=_clamp01(self._wait_cycles.get(task.task_id, 0) / (STARVATION_CYCLES * 4)),
        )

    def _profile_for(self, task: ExecutionTask) -> SchedulingResourceProfile:
        requirement = task.resource_requirement
        return SchedulingResourceProfile(
            resource_class=requirement.resource_class,
            cpu_units=requirement.cpu_units,
            memory_mb=requirement.memory_mb,
            gpu_required=requirement.gpu_required,
            network_required=requirement.network_required,
            exclusive=requirement.exclusive,
            estimated_cost=requirement.estimated_cost,
        )

    def _build_queue_entry(self, task: ExecutionTask, sequence: int) -> SchedulerQueueEntry:
        deadline = SchedulingDeadline(
            deadline_ms=task.constraints.deadline_ms,
            timeout_ms=task.constraints.timeout_ms,
            created_at_monotonic=self._loaded_at,
        )
        entry = SchedulerQueueEntry(
            task_id=task.task_id,
            priority=SchedulingPriority(task_priority=task.priority),
            resource_profile=self._profile_for(task),
            deadline=deadline,
            enqueue_sequence=sequence,
        )
        has_prerequisites = bool(self._deps_by_dependent.get(task.task_id))
        entry.state = QueueState.WAITING if has_prerequisites else QueueState.READY
        entry.priority = self._priority_for(task, entry, self._loaded_at)
        return entry

    def _build_candidate(self, task_id: str, now: float) -> DispatchCandidate:
        task = self._task(task_id)
        entry = self.state.queue_entries[task_id]
        entry.mark_ready()
        entry.priority = self._priority_for(task, entry, now)

        profile = entry.resource_profile
        parallel_safe = (
            self.policy.allow_parallel
            and task.constraints.allow_parallel
            and not profile.exclusive
        )

        return DispatchCandidate(
            task_id=task_id,
            priority=entry.priority,
            resource_profile=profile,
            deadline=entry.deadline,
            dependency_ready=True,
            resource_available=True,
            verification_ready=True,
            parallel_safe=parallel_safe,
            metadata={
                "task_name": task.name,
                "task_kind": task.task_kind.value,
                "verification_required": task.constraints.verification.required
                or task.task_kind == TaskKind.VERIFICATION,
                "critical_path": task_id in self._critical,
            },
        )

    def _ordering_key(self, candidate: DispatchCandidate, now: float) -> SchedulerOrderingKey:
        task = self._task(candidate.task_id)
        entry = self.state.queue_entries[candidate.task_id]

        rank = _PRIORITY_RANK[task.priority] if self.policy.priority_enabled else 0
        if self.policy.starvation_protection_enabled and self.policy.priority_enabled:
            promotion = self._wait_cycles.get(candidate.task_id, 0) // STARVATION_CYCLES
            rank = max(0, rank - promotion)

        deadline_ms = entry.deadline.deadline_ms
        has_deadline = deadline_ms is not None and self.policy.deadline_awareness_enabled
        deadline_ts = (
            (entry.deadline.created_at_monotonic or self._loaded_at) + deadline_ms / 1000.0
            if has_deadline else math.inf
        )

        estimated = candidate.resource_profile.estimated_cost
        if estimated is None:
            estimated = _RESOURCE_COST[candidate.resource_profile.resource_class]

        return SchedulerOrderingKey(
            blocked=0,
            priority=rank,
            deadline_missing=0 if has_deadline else 1,
            deadline_timestamp=deadline_ts,
            critical_path=0 if candidate.task_id in self._critical else 1,
            dependency_depth=-self._downstream_depth.get(candidate.task_id, 0),
            estimated_cost=float(estimated),
            sequence=entry.enqueue_sequence,
            task_id=candidate.task_id,
        )

    def _rank(self, candidates: List[DispatchCandidate], now: float) -> List[DispatchCandidate]:
        return sorted(candidates, key=lambda c: self._ordering_key(c, now).as_tuple())

    # --- capacity / admission ----------------------------------------

    def _slot_limit(self) -> Optional[int]:
        limits: List[int] = []
        if self.capacity.max_concurrent_tasks is not None:
            limits.append(self.capacity.max_concurrent_tasks)
        if self.policy.max_parallel_tasks is not None:
            limits.append(self.policy.max_parallel_tasks)
        if not self.policy.allow_parallel:
            limits.append(1)
        return min(limits) if limits else None

    def _admit(
        self,
        ranked: List[DispatchCandidate],
        now: float,
    ) -> Tuple[List[SchedulingDecision], List[SchedulingDecision]]:
        dispatched: List[SchedulingDecision] = []
        deferred: List[SchedulingDecision] = []

        active_ids = set(self.state.active_task_ids)
        active_count = max(len(active_ids), self.capacity.active_tasks)
        exclusive_active = self.capacity.exclusive_resource_in_use or any(
            self.state.queue_entries[t].resource_profile.exclusive
            or not self._task(t).constraints.allow_parallel
            for t in active_ids
            if t in self.state.queue_entries
        )

        limit = self._slot_limit()
        batch_count = 0
        batch_cpu = 0.0
        batch_memory = 0
        batch_serial = False

        for candidate in ranked:
            profile = candidate.resource_profile
            task = self._task(candidate.task_id)
            entry = self.state.queue_entries[candidate.task_id]
            _, overdue = self._deadline_pressure(entry, now)

            reason: Optional[str] = None
            escalate = False

            needs_alone = (not candidate.parallel_safe) or profile.exclusive

            if exclusive_active or batch_serial:
                reason = SchedulingReason.EXCLUSIVE_RESOURCE
            elif needs_alone and (active_count + batch_count) > 0:
                reason = SchedulingReason.EXCLUSIVE_RESOURCE
            elif limit is not None and (active_count + batch_count) >= limit:
                reason = SchedulingReason.CAPACITY_LIMIT
            elif profile.network_required and self.capacity.network_available is False:
                reason = SchedulingReason.RESOURCE_UNAVAILABLE
            elif profile.gpu_required and self.capacity.gpu_available is False:
                reason = SchedulingReason.RESOURCE_UNAVAILABLE
            elif (
                self.policy.resource_awareness_enabled
                and self.capacity.available_cpu_units is not None
                and profile.cpu_units is not None
                and batch_cpu + profile.cpu_units > self.capacity.available_cpu_units
            ):
                reason = SchedulingReason.RESOURCE_UNAVAILABLE
            elif (
                self.policy.resource_awareness_enabled
                and self.capacity.available_memory_mb is not None
                and profile.memory_mb is not None
                and batch_memory + profile.memory_mb > self.capacity.available_memory_mb
            ):
                reason = SchedulingReason.RESOURCE_UNAVAILABLE

            if reason == SchedulingReason.RESOURCE_UNAVAILABLE and active_count == 0 and batch_count == 0:
                # Even an idle system cannot satisfy this task: never starve silently.
                escalate = True

            if reason is None:
                self.state.mark_active(candidate.task_id)
                batch_count += 1
                batch_cpu += profile.cpu_units or 0.0
                batch_memory += profile.memory_mb or 0
                if needs_alone:
                    batch_serial = True
                dispatched.append(
                    SchedulingDecision(
                        task_id=candidate.task_id,
                        decision=SchedulingDecisionType.DISPATCH,
                        reason=(
                            SchedulingReason.DEADLINE_PRESSURE
                            if overdue
                            else SchedulingReason.FAILURE_RECOVERY
                            if candidate.task_id in self._retried
                            else SchedulingReason.READY
                        ),
                        scheduler_version=self.VERSION,
                        priority=candidate.priority,
                        resource_profile=profile,
                        requires_escalation=overdue,
                        metadata={
                            "task_name": task.name,
                            "overdue": overdue,
                            "critical_path": candidate.task_id in self._critical,
                            "wait_cycles": self._wait_cycles.get(candidate.task_id, 0),
                        },
                    )
                )
            else:
                self.state.mark_deferred(candidate.task_id)
                deferred.append(
                    SchedulingDecision(
                        task_id=candidate.task_id,
                        decision=(
                            SchedulingDecisionType.ESCALATE if escalate
                            else SchedulingDecisionType.DEFER
                        ),
                        reason=reason,
                        scheduler_version=self.VERSION,
                        priority=candidate.priority,
                        resource_profile=profile,
                        requires_escalation=escalate or overdue,
                        metadata={
                            "task_name": task.name,
                            "overdue": overdue,
                            "wait_cycles": self._wait_cycles.get(candidate.task_id, 0) + 1,
                        },
                    )
                )

        return dispatched, deferred


__all__ = [
    "AlphaScheduler",
    "SchedulerError",
    "SchedulerOrderingKey",
    "SchedulerPlanError",
    "SchedulerStateError",
    "STARVATION_CYCLES",
]
