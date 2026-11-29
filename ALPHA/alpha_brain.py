"""
VALE ALPHA BRAIN

File:
    ALPHA/alpha_brain.py

Role (from the ALPHA master architecture):
    ALPHA is VALE's execution-orchestration and performance brain.
    HEROIC decides WHAT must be accomplished; ALPHA decides HOW it is
    executed with the least unnecessary cost and delay, while meeting the
    required accuracy and reliability.

    "How should VALE execute this task with the least unnecessary cost and
     delay while meeting the required accuracy and reliability?"

Connection contract (UNCHANGED - this is what ai_core / the network rely on):
    module path      ALPHA.alpha_brain
    class            AlphaBrain(VALEBrainInterface)
    constructor      AlphaBrain(connector)         (config is optional)
    brain name       "ALPHA"
    network calls    think(state)
                     receive_message(message=, state=, source_brain=, payload=)

What ALPHA does in the shared pass (``think``):
    * reads HEROIC's handoff (``heroic_result.execution_plan.alpha_blueprint``);
    * GATES on HEROIC's own status - it will not schedule a mission HEROIC
      says needs information, is blocked or has finished;
    * plans: dependency graph, execution structure (single / sequential /
      parallel / hybrid), layers, critical path, bottlenecks, and whether
      parallelism is actually worth its overhead;
    * resolves every task's owner against the LIVE brain network and reports
      unavailable capabilities, activation gaps, over-activation and
      fallbacks (smallest sufficient activation set);
    * plans verification checkpoints (never claims anything is "verified");
    * OBSERVES what really happened, from network events - planned work is
      never reported as done;
    * publishes ``alpha_*`` shared-state keys and measures itself honestly.

What ALPHA does NOT do in the shared pass:
    * it does not run the other brains - the brain network remains the
      authoritative runtime, so nothing is executed twice;
    * it does not change the objective, replace HEROIC, UNITY or Supervisor,
      or substitute for MCVL / domain brains;
    * it does not put orchestration text in any key the response layer reads
      (``response``, ``answer``, ``final_response``, ``synthesis``,
      ``message``, ``voice``) - the user never sees ALPHA's internals;
    * it does not write into other brains' state or shared-state keys.

Real execution is available explicitly through ``execute()`` (or the
``execute`` command): streaming parallel execution with bounded timeouts,
bounded retries with backoff, rerouting, optional-task skipping, escalation
to Supervisor, cancellation and honest COMPLETED / PARTIAL / FAILED /
BLOCKED / CANCELLED / TIMED_OUT outcomes.

Commands (``receive_message`` with ``payload["type"]``):
    plan, observe, execute, status, explain, contract, health, telemetry,
    learning, approve_proposal, reject_proposal, rollback_policy,
    report_to_heroic, cancel, reset
"""

from __future__ import annotations

import dataclasses
import json
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from time import perf_counter
from typing import Any, Callable, Dict, List, Optional

from vale_connector import VALEConnector  # noqa: F401  (kept: part of the original module's imports)
from vale_brain_interface import VALEBrainInterface

# ---------------------------------------------------------------------------
# Import guard
# ALPHA is imported by ai_core at server start-up. If anything in ALPHA's
# engine fails to import, the whole server must NOT crash: ALPHA degrades to
# an honest ERROR status and VALE keeps running.
# ---------------------------------------------------------------------------
_IMPORT_ERROR: Optional[str] = None


def jsonable(value: Any, **_: Any) -> Any:
    """
    Minimal JSON sanitiser used ONLY if ALPHA's runtime failed to import.
    (The full version in ALPHA.runtime replaces it when the import succeeds.)
    The degraded path must not depend on anything that may have failed.
    """

    try:
        return json.loads(json.dumps(value, default=str))
    except Exception:
        return str(value)[:600]


try:
    from ALPHA.Core.execution_models import ExecutionConstraints, ExecutionRequest, TaskPriority
    from ALPHA.Parallel.parallel_executor import ParallelExecutionConfig
    from ALPHA.Planning.execution_planner import ExecutionPlanner, PlanningBlueprint
    from ALPHA.Recovery.recovery_manager import RecoveryManagerConfig
    from ALPHA.Scheduling.scheduler_models import SchedulerCapacity
    from ALPHA.execution.execution_coordinator import (
        AlphaExecutionCoordinator,
        ExecutionCoordinatorConfig,
    )
    from ALPHA.runtime import (
        ActivationSelector,
        AlphaRun,
        AlphaStatus,
        CacheManager,
        CapabilityRegistry,
        Dispatcher,
        EvidenceObserver,
        Freshness,
        LearningInterface,
        MissionIntake,
        Observed,
        Outcome,
        PolicyError,
        PolicyStore,
        Route,
        RunStore,
        StructureAnalyzer,
        Telemetry,
        VerificationPlanner,
        jsonable,
    )
    from ALPHA.runtime.capabilities import build_views, selected_brains
except Exception as _exc:  # pragma: no cover - exercised by the import-guard test
    _IMPORT_ERROR = f"{type(_exc).__name__}: {_exc}"


# ============================================================================
# CONSTANTS
# ============================================================================

ALPHA_VERSION = "1.0.0"

# Keys the response layer / brain voices read from a brain's result. ALPHA's
# internals must never be able to reach the user through them.
FORBIDDEN_RESULT_KEYS = ("response", "answer", "final_response", "synthesis", "message", "voice")

# Who may ask ALPHA to execute, or to change its own policy, over the network.
EXECUTION_AUTHORITIES = ("HEROIC", "UNITY", "SUPERVISOR", "OWNER", "USER")
POLICY_AUTHORITIES = ("UNITY", "SUPERVISOR", "OWNER", "USER")

RULES = (
    "Never changes HEROIC's objective or silently rewrites the mission.",
    "Never reports planned work as done; status comes from evidence.",
    "Never treats an unavailable capability as if it had responded.",
    "Never claims a result is verified; verification belongs to MCVL / the verifier.",
    "Never runs a brain the network is already running (no double execution).",
    "Never invents a number: unmeasured metrics report null.",
    "Never writes into another brain's state or the response layer's keys.",
    "Never lets speed optimisation remove mandatory verification.",
    "Never applies a learned change without explicit approval; changes are versioned and reversible.",
    "Escalates operational incidents to Supervisor; does not handle them itself.",
)

LIMITATIONS = (
    "In the shared pass ALPHA plans and observes; the brain network executes the brains.",
    "COMPLETED_OBSERVED means evidence shows the work ran. It does not mean the result is correct or verified.",
    "Costs and parallel gain are relative estimates from cost classes, not measured latencies.",
    "brain_think_completed is brain-level evidence: it does not prove a specific task's output exists.",
)

COMMANDS = (
    "plan", "observe", "execute", "status", "explain", "contract", "health", "telemetry",
    "learning", "approve_proposal", "reject_proposal", "rollback_policy",
    "report_to_heroic", "cancel", "reset",
)


@dataclass(frozen=True)
class AlphaConfig:
    """Operational settings. Behaviour-shaping policy lives in ``PolicyStore``."""

    # Writing task results into HEROIC mutates a mission HEROIC may cache and
    # reuse for later, identical requests. OFF until that is coordinated.
    report_to_heroic: bool = False

    max_runs: int = 100
    plan_cache_entries: int = 256
    plan_cache_ttl_seconds: float = 120.0
    max_workers: int = 4
    publish_contribution: bool = True


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class _Prepared:
    """Everything one planning pass produced (internal)."""

    phase: str
    snap: Any
    registry: Any
    plan: Any = None
    plan_error: Optional[str] = None
    views: List[Any] = field(default_factory=list)
    resolutions: Dict[str, Any] = field(default_factory=dict)
    structure: Dict[str, Any] = field(default_factory=dict)
    verification: Dict[str, Any] = field(default_factory=dict)
    activation: Dict[str, Any] = field(default_factory=dict)
    observation: Dict[str, Any] = field(default_factory=dict)
    schedule: Dict[str, Any] = field(default_factory=dict)
    cache_info: Dict[str, Any] = field(default_factory=dict)
    blocking_gaps: List[str] = field(default_factory=list)
    timings: Dict[str, float] = field(default_factory=dict)
    status: str = ""
    outcome: str = ""
    blocked_reason: Optional[str] = None


# ============================================================================
# THE BRAIN
# ============================================================================


class AlphaBrain(VALEBrainInterface):
    """VALE's execution-orchestration and performance brain."""

    VERSION = ALPHA_VERSION

    def __init__(self, connector: Any = None, config: Optional["AlphaConfig"] = None) -> None:
        super().__init__(brain_name="ALPHA", connector=connector)

        self.config = config or AlphaConfig()
        self._lock = threading.RLock()
        self._started_at = _now()
        self._degraded: Optional[str] = _IMPORT_ERROR
        self._think_calls = 0
        self._think_errors = 0
        self._last_error: Optional[Dict[str, Any]] = None
        self._active: Dict[str, Any] = {}          # execution_id -> coordinator (for cancel)
        self._last_result: Optional[Dict[str, Any]] = None

        if self._degraded is not None:
            return

        self.planner = ExecutionPlanner()
        self.intake = MissionIntake()
        self.selector = ActivationSelector()
        self.analyzer = StructureAnalyzer()
        self.verifier = VerificationPlanner()
        self.observer = EvidenceObserver()
        self.cache = CacheManager(max_entries=self.config.plan_cache_entries)
        self.telemetry = Telemetry()
        self.policy = PolicyStore()
        self.learning = LearningInterface(self.policy)
        self.store = RunStore(max_runs=self.config.max_runs)

    # ------------------------------------------------------------------
    # IDENTITY / CONTRACT / HEALTH
    # ------------------------------------------------------------------

    def identity(self) -> Dict[str, Any]:
        data = dict(super().identity())
        data.update({
            "role": "execution orchestration and performance",
            "version": self.VERSION,
            "owns": ["execution planning", "capability and activation selection", "scheduling", "execution monitoring",
                     "failure handling and replanning", "verification planning", "orchestration performance"],
            "does_not_own": ["mission objectives (HEROIC)", "system integration (UNITY)", "operational incidents (SUPERVISOR)",
                             "market intelligence (LEGEND)", "general reasoning (MARCO)", "evidence verification (MCVL)"],
            "degraded": self._degraded,
        })
        return data

    def contract(self) -> Dict[str, Any]:
        """The data contract other brains can rely on."""

        statuses = [v for k, v in vars(AlphaStatus).items() if k.isupper()] if self._degraded is None else []
        return {
            "brain": "ALPHA",
            "version": self.VERSION,
            "reads": {
                "heroic_result": "HEROIC's published handoff: status, mission_id, execution_plan.alpha_blueprint, activation",
                "task_plan / selected_brains": "the brain network's plan and brain selection",
                "events": "brain_think_* and internet_research_* events (as evidence)",
                "internet_*": "research results and flags (as evidence)",
            },
            "publishes": {
                "alpha_status": "compact status: status, outcome, mission_id, structure, counts",
                "alpha_result": "the full think() result",
                "alpha_plan": "structure, layers, critical path, tasks",
                "alpha_activation": "needed brains, gaps, over-activation, unavailable, fallbacks",
                "alpha_observation": "evidence-based task states and mission outcome",
                "alpha_verification": "verification checkpoints and their honest status",
                "alpha_execution": "the final report of an explicit execute() (when one ran)",
                "alpha_dispatched_brains": "brains ALPHA itself ran during an explicit execute(dispatch=True)",
            },
            "status_values": statuses,
            "outcome_values": {
                "think": ["NONE", "PLANNED", "IN_PROGRESS", "COMPLETED_OBSERVED", "PARTIAL", "FAILED", "BLOCKED"],
                "execute": ["COMPLETED", "PARTIAL", "FAILED", "BLOCKED", "CANCELLED", "TIMED_OUT"],
            },
            "commands": list(COMMANDS),
            "execution_authorities": list(EXECUTION_AUTHORITIES),
            "policy_authorities": list(POLICY_AUTHORITIES),
            "never_emits_keys": list(FORBIDDEN_RESULT_KEYS),
            "rules": list(RULES),
            "limitations": list(LIMITATIONS),
        }

    def health(self) -> Dict[str, Any]:
        """ALPHA's OWN health only. It never reports system-wide health."""

        with self._lock:
            degraded = self._degraded
            recent_fault = bool(self._last_error and self._last_error.get("consecutive", 0) > 0)
            data: Dict[str, Any] = {
                "brain": "ALPHA",
                "status": "DEGRADED" if (degraded or recent_fault) else "OK",
                "scope": "ALPHA only; this is not a system-wide health report",
                "started_at": self._started_at,
                "think_calls": self._think_calls,
                "think_errors": self._think_errors,
                "last_error": self._last_error,
                "import_error": degraded,
                "network_attached": self.network is not None,
            }
            if degraded is None:
                data.update({
                    "runs_remembered": len(self.store),
                    "plan_cache": self.cache.stats(),
                    "policy_version": self.policy.version,
                    "active_executions": len(self._active),
                })
            return jsonable(data)

    def status(self) -> Dict[str, Any]:
        with self._lock:
            latest = self.store.latest() if self._degraded is None else None
            return jsonable({
                "brain": "ALPHA", "version": self.VERSION, "degraded": self._degraded,
                "think_calls": self._think_calls,
                "latest_mission": None if latest is None else {
                    "mission_id": latest.key, "status": latest.status, "outcome": latest.outcome,
                    "think_count": latest.think_count, "updated_at": latest.updated_at,
                },
            })

    def reset(self) -> None:
        """Forget ALPHA's working memory. Policy and its history are NOT reset."""

        if self._degraded is not None:
            return
        with self._lock:
            self.store.clear()
            self.cache.invalidate()
            self.telemetry.reset()
            self._think_calls = 0
            self._think_errors = 0
            self._last_error = None
            self._last_result = None

    # ------------------------------------------------------------------
    # THE SHARED PASS
    # ------------------------------------------------------------------

    def think(self, state: Any) -> Dict[str, Any]:
        """Plan and observe the current mission. Never raises."""

        return self._guarded(state, "pass")

    def observe(self, state: Any) -> Dict[str, Any]:
        """
        Re-reconcile ALPHA's view with the evidence now in ``state``. This is
        the hook UNITY (or any caller) can use AFTER the brains have run to
        learn what actually happened. Never raises.
        """

        return self._guarded(state, "post_pass_observation")

    def _guarded(self, state: Any, phase: str) -> Dict[str, Any]:
        started = perf_counter()

        if self._degraded is not None:
            return self._degraded_result()

        try:
            with self._lock:
                self._think_calls += 1
                result = self._run(state, phase)
                if self._last_error:
                    self._last_error["consecutive"] = 0
            return result
        except Exception as exc:  # ALPHA must never break the shared pass
            with self._lock:
                self._think_errors += 1
                consecutive = (self._last_error or {}).get("consecutive", 0) + 1
                self._last_error = {
                    "at": _now(), "type": type(exc).__name__, "message": str(exc)[:240], "phase": phase,
                    "consecutive": consecutive,
                }
            self._count("think_errors")
            result = self._error_result(exc, phase, (perf_counter() - started) * 1000.0)
            self._safe_publish_error(state, result)
            return result

    def _run(self, state: Any, phase: str) -> Dict[str, Any]:
        started = perf_counter()

        prep = self._prepare(state, phase)
        result = self._assemble(prep)
        run = self._remember(prep, result)

        if self.config.report_to_heroic and prep.snap.executable:
            result["reporting"] = self._report_to_heroic(state, prep, run)

        result["timing_ms"] = {
            **{name: round(value, 3) for name, value in prep.timings.items()},
            "basis": "measured wall-clock for this call (planning/observation only; no task was executed)",
        }

        publish_started = perf_counter()
        self._publish(state, prep, result)
        result["timing_ms"]["publish_ms"] = round((perf_counter() - publish_started) * 1000.0, 3)
        result["timing_ms"]["think_ms"] = round((perf_counter() - started) * 1000.0, 3)

        result = jsonable(result)
        self._refresh_published(state, result)
        self._record_metrics(prep, result)
        self._last_result = result
        return result

    # ------------------------------------------------------------------
    # PREPARE (read -> plan -> analyse -> observe)
    # ------------------------------------------------------------------

    def _prepare(self, state: Any, phase: str) -> "_Prepared":
        t0 = perf_counter()
        snap = self.intake.read(state)
        registry = CapabilityRegistry(self.network, self.connector)
        prep = _Prepared(phase=phase, snap=snap, registry=registry)
        prep.timings["intake_ms"] = (perf_counter() - t0) * 1000.0

        if snap.blueprint is None:
            self._decide(prep)
            return prep

        t1 = perf_counter()
        try:
            request = ExecutionRequest(
                objective=snap.objective or snap.mission_id or "mission",
                requester=snap.source or "HEROIC",
                priority=self._priority(snap.priority),
                metadata={"mission_id": snap.mission_id, "source": snap.source, "upstream_status": snap.upstream_status},
            )
            prep.plan = self.planner.create_plan(request, blueprint=snap.blueprint)
        except Exception as exc:
            prep.plan_error = f"{type(exc).__name__}: {exc}"
            self._decide(prep)
            return prep
        prep.timings["plan_ms"] = (perf_counter() - t1) * 1000.0

        t2 = perf_counter()
        prep.views, prep.resolutions = build_views(snap, prep.plan, registry, state)

        unavailable_ids = {v.task_id for v in prep.views if not v.available and v.route != Route.SYSTEM}
        self._analyse(prep, unavailable_ids)
        prep.timings["analysis_ms"] = (perf_counter() - t2) * 1000.0

        t3 = perf_counter()
        prep.activation = self.selector.select(
            prep.views, state=state, registry=registry, upstream_activation=snap.upstream_activation,
        )
        prep.timings["activation_ms"] = (perf_counter() - t3) * 1000.0

        prep.blocking_gaps = [
            f"{v.name} (needs {v.target or v.capability}: {v.availability_reason})"
            for v in prep.views if not v.available and v.mandatory and v.route != Route.SYSTEM
        ]

        t4 = perf_counter()
        if snap.executable:
            prep.observation = self.observer.observe(prep.views, state)
            prep.verification = self.verifier.evaluate(
                prep.verification, {v.name: v.status for v in prep.views},
            )
        else:
            for view in prep.views:
                view.status, view.basis = Observed.PLANNED, "planned"
                view.evidence = [f"not scheduled: {snap.blocked_reason or 'mission is not executable'}"]
            prep.observation = {
                "outcome": Outcome.BLOCKED,
                "counts": {Observed.PLANNED: len(prep.views)},
                "note": "the mission is not executable, so no task state was inferred",
            }
        prep.timings["observe_ms"] = (perf_counter() - t4) * 1000.0

        prep.schedule = self._schedule_section(prep, state)
        self._decide(prep)
        return prep

    def _analyse(self, prep: "_Prepared", unavailable_ids: set) -> None:
        """Structure + verification plan, cached by plan content and registry facts."""

        snap = prep.snap
        key = f"analysis:{snap.signature}"
        context_sig = prep.registry.signature()
        version = f"{self.VERSION}/policy{self.policy.version}"

        lookup = self.cache.get(key, context_sig=context_sig, source_version=version)
        if lookup.hit:
            analysis = lookup.value
            prep.cache_info = {"plan_analysis": "hit", "age_seconds": round(lookup.age_seconds or 0.0, 3)}
        else:
            structure = self.analyzer.analyze(
                prep.plan,
                unavailable_task_ids=unavailable_ids,
                min_parallel_gain=float(self.policy.get("parallel_min_gain")),
            )
            structure.pop("critical_path_ids", None)   # per-plan UUIDs: never cached
            verification = self.verifier.plan(
                prep.views, requires_verification=snap.requires_verification, registry=prep.registry,
            )
            analysis = {"structure": structure, "verification": verification}
            self.cache.put(
                key, analysis, freshness=Freshness.SESSION, ttl_seconds=self.config.plan_cache_ttl_seconds,
                context_sig=context_sig, source_version=version,
                provenance={"computed_by": "ALPHA.StructureAnalyzer + VerificationPlanner"},
            )
            prep.cache_info = {"plan_analysis": f"miss ({lookup.reason})"}

        structure = dict(analysis["structure"])
        if self.policy.is_sequential(snap.signature) and structure.get("parallel_recommended"):
            structure["parallel_recommended"] = False
            structure["recommended_concurrency"] = 1
            structure["parallel_reason"] = (
                f"{structure.get('parallel_reason', '')} | overridden by approved policy: "
                "measured speed-up for this plan was below threshold"
            )

        prep.structure = structure
        prep.verification = analysis["verification"]

        layer_of = {name: index for index, layer in enumerate(structure.get("layers", [])) for name in layer}
        critical = set(structure.get("critical_path", []))
        impacted = set(structure.get("unreachable_if_unavailable", []))
        for view in prep.views:
            view.layer = layer_of.get(view.name)
            view.on_critical_path = view.name in critical
            view.unreachable_if_unavailable = view.name in impacted

    def _schedule_section(self, prep: "_Prepared", state: Any) -> Dict[str, Any]:
        structure = prep.structure
        order = selected_brains(state)
        position = {brain: index for index, brain in enumerate(order)}
        by_name = {v.name: v for v in prep.views}

        conflicts: List[Dict[str, Any]] = []
        for view in prep.views:
            for prerequisite in view.depends_on:
                other = by_name.get(prerequisite)
                if other is None or view.route != Route.BRAIN or other.route != Route.BRAIN:
                    continue
                if view.provider == other.provider or view.provider not in position or other.provider not in position:
                    continue
                if position[view.provider] < position[other.provider]:
                    conflicts.append({
                        "task": view.name, "runs_on": view.provider,
                        "needs": prerequisite, "which_runs_on": other.provider,
                        "problem": (f"the network runs {view.provider} before {other.provider}, "
                                    f"but this task needs {prerequisite}'s output first"),
                    })

        return {
            "authority": "advisory",
            "note": "the brain network runs brains in its own order; this is the dependency-safe order and parallelism ALPHA would use",
            "layers": structure.get("layers", []),
            "dispatch_order": [name for layer in structure.get("layers", []) for name in layer],
            "recommended_concurrency": structure.get("recommended_concurrency"),
            "parallel_recommended": structure.get("parallel_recommended"),
            "parallel_reason": structure.get("parallel_reason"),
            "network_run_order": order,
            "order_conflicts": conflicts,
        }

    def _decide(self, prep: "_Prepared") -> None:
        """Brain-level status and mission outcome (honest, from the gates above)."""

        snap = prep.snap
        faulted = any(str(w).startswith("intake fault") for w in snap.warnings)

        if faulted:
            prep.status, prep.outcome = AlphaStatus.ERROR, Outcome.NONE
            prep.blocked_reason = snap.blocked_reason
        elif snap.source == "NONE":
            prep.status, prep.outcome = AlphaStatus.NO_MISSION, Outcome.NONE
            prep.blocked_reason = snap.blocked_reason
        elif snap.terminal:
            prep.status, prep.outcome = AlphaStatus.MISSION_TERMINAL, Outcome.NONE
            prep.blocked_reason = snap.blocked_reason
        elif snap.needs_information:
            prep.status, prep.outcome = AlphaStatus.NEEDS_INFORMATION, Outcome.BLOCKED
            prep.blocked_reason = snap.blocked_reason
        elif prep.plan_error:
            prep.status, prep.outcome = AlphaStatus.PLAN_BLOCKED, Outcome.BLOCKED
            prep.blocked_reason = f"the plan is not valid: {prep.plan_error}"
        elif not snap.executable:
            prep.status, prep.outcome = AlphaStatus.PLAN_BLOCKED, Outcome.BLOCKED
            prep.blocked_reason = snap.blocked_reason
        elif prep.blocking_gaps:
            prep.status, prep.outcome = AlphaStatus.PLAN_BLOCKED, Outcome.BLOCKED
            prep.blocked_reason = "mandatory capability unavailable: " + "; ".join(prep.blocking_gaps)
        else:
            prep.status = AlphaStatus.PLAN_READY
            prep.outcome = prep.observation.get("outcome", Outcome.PLANNED)
            prep.blocked_reason = None

    # ------------------------------------------------------------------
    # RESULT
    # ------------------------------------------------------------------

    def _assemble(self, prep: "_Prepared") -> Dict[str, Any]:
        snap = prep.snap
        warnings = list(snap.warnings)
        if prep.activation:
            warnings.extend(prep.activation.get("notes", []))
        if prep.verification:
            warnings.extend(prep.verification.get("gaps", []))
        if prep.schedule and prep.schedule.get("order_conflicts"):
            warnings.append(f"{len(prep.schedule['order_conflicts'])} task(s) need an owner that the network runs too late")
        if snap.authorization_required:
            warnings.append("HEROIC marked this mission as requiring authorisation; ALPHA will not execute it without that")

        plan_section: Dict[str, Any] = {}
        if prep.plan is not None:
            plan_section = {
                "plan_id": prep.plan.plan_id,
                "task_count": len(prep.views),
                "dependency_count": prep.structure.get("dependency_count"),
                "hard_dependencies": prep.structure.get("hard_dependencies"),
                "soft_dependencies": prep.structure.get("soft_dependencies"),
            }

        result: Dict[str, Any] = {
            "brain": "ALPHA",
            "version": self.VERSION,
            "role": "execution orchestration and performance",
            "phase": prep.phase,
            "status": prep.status,
            "outcome": prep.outcome,
            "blocked_reason": prep.blocked_reason,
            "execution_performed": False,
            "execution_authorized": bool(snap.executable and not snap.authorization_required),
            "mission": snap.brief(),
            "structure": {k: v for k, v in prep.structure.items() if k != "layers"} if prep.structure else {},
            "plan": plan_section,
            "tasks": [v.to_dict() for v in prep.views],
            "schedule": prep.schedule,
            "activation": prep.activation,
            "verification": prep.verification,
            "observation": prep.observation,
            "cache": {**prep.cache_info, "stats": self.cache.stats()},
            "policy": {"version": self.policy.version, "parallel_min_gain": self.policy.get("parallel_min_gain")},
            "warnings": warnings,
            "limitations": list(LIMITATIONS),
        }

        # Belt and braces: nothing ALPHA returns may ever reach the user's answer.
        for key in FORBIDDEN_RESULT_KEYS:
            result.pop(key, None)
        return result

    def _error_result(self, exc: BaseException, phase: str, elapsed_ms: float) -> Dict[str, Any]:
        return jsonable({
            "brain": "ALPHA", "version": self.VERSION, "phase": phase,
            "status": "ERROR", "outcome": "NONE", "execution_performed": False,
            "error": {"type": type(exc).__name__, "message": str(exc)[:240]},
            "note": "ALPHA faulted while planning; nothing was claimed and nothing was executed. "
                    "VALE continues without ALPHA's analysis for this pass.",
            "timing_ms": {"think_ms": round(elapsed_ms, 3)},
        })

    def _degraded_result(self) -> Dict[str, Any]:
        return {
            "brain": "ALPHA", "version": self.VERSION, "status": "ERROR", "outcome": "NONE",
            "degraded": True, "execution_performed": False,
            "error": {"type": "ImportError", "message": str(self._degraded)[:240]},
            "note": "ALPHA's engine failed to load; ALPHA is inactive. VALE continues without it.",
        }

    # ------------------------------------------------------------------
    # MEMORY / TELEMETRY / PUBLISH
    # ------------------------------------------------------------------

    def _remember(self, prep: "_Prepared", result: Dict[str, Any]) -> "AlphaRun":
        key = prep.snap.mission_id or "unknown"
        run = self.store.get(key)
        if run is None or run.signature != prep.snap.signature:
            run = AlphaRun(key=key, signature=prep.snap.signature, source=prep.snap.source)
        run.views = prep.views
        run.analysis = {"structure": prep.structure, "verification": prep.verification}
        run.brief = prep.snap.brief()
        run.touch(prep.status, prep.outcome)
        self.store.put(run)
        return run

    def _count(self, name: str, amount: int = 1, segment: Optional[str] = None) -> None:
        try:
            self.telemetry.count(name, amount, segment=segment)
        except Exception:
            pass

    def _record_metrics(self, prep: "_Prepared", result: Dict[str, Any]) -> None:
        try:
            segment = prep.structure.get("structure") if prep.structure else None
            timing = result.get("timing_ms", {})
            self.telemetry.record("think_ms", timing.get("think_ms"), segment=segment)
            for name in ("intake_ms", "plan_ms", "analysis_ms", "activation_ms", "observe_ms", "publish_ms"):
                if name in timing:
                    self.telemetry.record(name, timing[name])
            self.telemetry.count("think_calls")
            self.telemetry.count(f"status.{prep.status}")
            if prep.views:
                self.telemetry.count("tasks_planned", len(prep.views))
            activation = prep.activation or {}
            self.telemetry.count("activation_gaps", len(activation.get("activation_gaps", [])))
            self.telemetry.count("over_activation", len(activation.get("over_activation", [])))
            self.telemetry.count("unavailable_capabilities", len(activation.get("unavailable", [])))
            if prep.cache_info.get("plan_analysis"):
                self.telemetry.count("plan_cache." + ("hit" if prep.cache_info["plan_analysis"] == "hit" else "miss"))
        except Exception:
            pass

    def _publish(self, state: Any, prep: "_Prepared", result: Dict[str, Any]) -> None:
        """Publish ONLY under ``alpha_*`` keys. Publishing must never break the pass."""

        try:
            structure = prep.structure or {}
            compact = {
                "status": result["status"], "outcome": result["outcome"], "mission_id": prep.snap.mission_id,
                "source": prep.snap.source, "structure": structure.get("structure"),
                "task_count": len(prep.views), "execution_performed": False,
                "blocked_reason": prep.blocked_reason, "updated_at": _now(), "version": self.VERSION,
            }
            safe = jsonable(result)
            state.set("alpha_status", compact)
            state.set("alpha_result", safe)
            state.set("alpha_plan", {
                "structure": jsonable(structure), "layers": structure.get("layers", []),
                "tasks": safe.get("tasks", []), "schedule": safe.get("schedule", {}),
            })
            state.set("alpha_activation", safe.get("activation", {}))
            state.set("alpha_observation", safe.get("observation", {}))
            state.set("alpha_verification", safe.get("verification", {}))

            if prep.phase != "pass":
                event_name = "alpha_observation_updated"
            else:
                event_name = "alpha_plan_ready" if prep.status == AlphaStatus.PLAN_READY else "alpha_plan_not_ready"
            state.event(
                event_name,
                "ALPHA",
                payload={"status": prep.status, "outcome": prep.outcome, "mission_id": prep.snap.mission_id,
                         "tasks": len(prep.views),
                         "gaps": len(prep.activation.get("activation_gaps", [])) if prep.activation else 0},
            )

            already = any(c.kind == "execution_plan" for c in state.contributions_from("ALPHA"))
            if self.config.publish_contribution and prep.status == AlphaStatus.PLAN_READY and prep.phase == "pass" and not already:
                clean = not prep.blocking_gaps and not (prep.activation or {}).get("unavailable")
                self.contribute(
                    state, "execution_plan",
                    {"structure": structure.get("structure"), "tasks": len(prep.views), "outcome": prep.outcome,
                     "critical_path": structure.get("critical_path", [])[:12]},
                    confidence=0.9 if clean else 0.6, importance=0.6,
                    metadata={"confidence_meaning": "confidence that this plan analysis is complete and consistent with "
                              "the current capability registry - NOT confidence in any specialist's conclusions"},
                )
        except Exception as exc:
            self._count("publish_errors")
            if self._last_error is None:
                self._last_error = {"at": _now(), "type": type(exc).__name__, "message": f"publish: {exc}"[:240],
                                    "phase": "publish", "consecutive": 0}

    @staticmethod
    def _refresh_published(state: Any, result: Dict[str, Any]) -> None:
        """Re-publish ``alpha_result`` with its final timing included."""

        try:
            state.set("alpha_result", result)
        except Exception:
            pass

    def _safe_publish_error(self, state: Any, result: Dict[str, Any]) -> None:
        try:
            state.set("alpha_status", {"status": "ERROR", "outcome": "NONE", "updated_at": _now(), "version": self.VERSION})
            state.event("alpha_error", "ALPHA", payload={"error": result.get("error")})
        except Exception:
            pass

    @staticmethod
    def _priority(value: Any) -> Any:
        try:
            return TaskPriority(str(value).strip().upper())
        except Exception:
            return TaskPriority.NORMAL

    # ------------------------------------------------------------------
    # HEROIC REPORTING (OFF by default)
    # ------------------------------------------------------------------

    def _report_to_heroic(self, state: Any, prep: "_Prepared", run: "AlphaRun") -> Dict[str, Any]:
        """
        Report EVIDENCED task outcomes back to HEROIC through its own command
        interface. Only tasks with real evidence are reported, in plan order,
        once each. Disabled by default because HEROIC caches missions and a
        write here could surface stale results on a later identical request.
        """

        report: Dict[str, Any] = {"enabled": True, "reported": [], "rejected": []}
        if self.network is None:
            report["note"] = "not connected to a brain network"
            return report

        for view in prep.views:
            if not view.hero_id or view.name in run.reported:
                continue
            if view.status not in (Observed.COMPLETED_OBSERVED, Observed.FAILED_OBSERVED, Observed.UNAVAILABLE):
                continue

            success = view.status == Observed.COMPLETED_OBSERVED
            evidence = view.evidence[0] if view.evidence else view.status
            payload = {
                "type": "task_result", "mission_id": prep.snap.mission_id, "task": view.hero_id,
                "success": success, "summary": evidence[:200],
                "failure": None if success else evidence[:200], "source": "ALPHA",
            }
            try:
                reply = self.ask_brain("HEROIC", "ALPHA execution evidence", state, payload=payload)
            except Exception as exc:
                reply = {"success": False, "error": f"{type(exc).__name__}: {exc}"}

            accepted = bool(isinstance(reply, dict) and reply.get("success", False) and self._reply_ok(reply))
            entry = {"task": view.name, "hero_id": view.hero_id, "status": view.status}
            if accepted:
                run.reported.add(view.name)
                report["reported"].append(entry)
            else:
                entry["error"] = self._reply_error(reply)
                report["rejected"].append(entry)

        return jsonable(report)

    @staticmethod
    def _reply_ok(reply: Dict[str, Any]) -> bool:
        inner = reply.get("response", reply)
        if isinstance(inner, dict):
            if inner.get("ok") is False or inner.get("accepted") is False:
                return False
            if inner.get("error"):
                return False
        return True

    @staticmethod
    def _reply_error(reply: Any) -> str:
        if not isinstance(reply, dict):
            return "no reply"
        inner = reply.get("response", reply)
        if isinstance(inner, dict):
            return str(inner.get("error") or inner.get("reason") or reply.get("error") or "rejected")[:160]
        return str(reply.get("error") or "rejected")[:160]

    # ------------------------------------------------------------------
    # EXPLICIT EXECUTION
    # ------------------------------------------------------------------

    def execute(
        self,
        state: Any,
        *,
        handlers: Optional[Dict[str, Callable]] = None,
        dispatch: bool = False,
        authorized: bool = False,
        allow_rerun_of_network_brains: bool = False,
    ) -> Dict[str, Any]:
        """
        Really execute the current mission with ALPHA's own engine.

        ``handlers``  maps a task name / target / capability to a callable
                      ``handler(TaskExecutionInput) -> value``.
        ``dispatch``  also route unhandled tasks to the live brain network
                      and the connector (through ``Dispatcher``). A brain is
                      run at most once per execution; a brain the network
                      already ran is NOT run again. This is an EXPLICIT
                      request: if the caller also lets the network run the
                      same brains afterwards, they will run twice.
        ``authorized`` required when HEROIC marked the mission as needing
                      authorisation.

        Never raises. A refusal is a normal result with ``executed: False``.
        """

        if self._degraded is not None:
            return {**self._degraded_result(), "executed": False}

        try:
            return self._execute(state, handlers or {}, dispatch, authorized, allow_rerun_of_network_brains)
        except Exception as exc:
            self._count("execute_errors")
            return jsonable({
                "brain": "ALPHA", "executed": False, "status": "ERROR",
                "error": {"type": type(exc).__name__, "message": str(exc)[:240]},
                "note": "ALPHA faulted while executing; nothing further was claimed.",
            })

    def _execute(self, state: Any, handlers: Dict[str, Callable], dispatch: bool, authorized: bool, rerun: bool) -> Dict[str, Any]:
        with self._lock:
            prep = self._prepare(state, "execute")

        snap = prep.snap

        def refuse(reason: str, **extra: Any) -> Dict[str, Any]:
            self._count("execute_refused")
            return jsonable({"brain": "ALPHA", "executed": False, "status": prep.status or "REFUSED",
                             "refused_because": reason, "mission": snap.brief(), **extra})

        if prep.plan is None or not snap.executable:
            return refuse(prep.blocked_reason or snap.blocked_reason or "there is no executable mission")
        if snap.authorization_required and not authorized:
            return refuse("HEROIC marked this mission as requiring authorisation and none was given")
        if prep.blocking_gaps and not (dispatch or handlers):
            return refuse("mandatory capability unavailable: " + "; ".join(prep.blocking_gaps))

        runnable = self._executable_blueprint(prep)
        if runnable is None:
            return refuse("nothing in the plan is executable by ALPHA (everything is owned by the response layer)")

        violations = self.verifier.check_preserved(prep.verification, [t.name for t in runnable.tasks])
        if violations:
            return refuse("verification would be bypassed: " + "; ".join(violations))

        concurrency = int(prep.structure.get("recommended_concurrency") or 1)
        concurrency = max(1, min(concurrency, self.config.max_workers))
        config = ExecutionCoordinatorConfig(
            scheduler_capacity=SchedulerCapacity(max_concurrent_tasks=concurrency),
            parallel_config=ParallelExecutionConfig(max_workers=concurrency),
            require_registered_handlers=not dispatch,
            default_task_timeout_seconds=float(self.policy.get("default_task_timeout_seconds")),
            execution_timeout_seconds=float(self.policy.get("execution_timeout_seconds")),
            recovery_config=RecoveryManagerConfig(),
        )

        registry = prep.registry
        coordinator = AlphaExecutionCoordinator(
            config=config,
            fallback_resolver=lambda task, failure: next(
                iter(registry.providers_for(task.capability, exclude=[task.target or ""])), None
            ),
        )
        coordinator.register_handlers(handlers)

        dispatcher: Optional[Dispatcher] = None
        if dispatch:
            dispatcher = Dispatcher(network=self.network, connector=self.connector, allow_rerun_of_network_brains=rerun)
            dispatcher.bind(state)
            coordinator.set_default_handler(dispatcher.handler)

        request = ExecutionRequest(
            objective=snap.objective or snap.mission_id or "mission", requester=snap.source or "HEROIC",
            priority=self._priority(snap.priority),
            metadata={"mission_id": snap.mission_id, "source": snap.source},
        )

        execution_id = coordinator.prepare(request, runnable)
        with self._lock:
            self._active[execution_id] = coordinator
        try:
            report = coordinator.run(execution_id)
        finally:
            with self._lock:
                self._active.pop(execution_id, None)

        return self._finish_execution(state, prep, report, dispatcher, execution_id)

    def _executable_blueprint(self, prep: "_Prepared") -> Optional[Any]:
        """The mission's blueprint without tasks that belong to the response layer."""

        snap = prep.snap
        deferred = {v.name for v in prep.views if v.route == Route.SYSTEM}

        # A task that depends on a deferred task is deferred with it.
        changed = True
        while changed:
            changed = False
            for view in prep.views:
                if view.name not in deferred and any(d in deferred for d in view.depends_on):
                    deferred.add(view.name)
                    changed = True

        overrides = self.policy.get("target_timeouts") or {}
        tasks = []
        for spec in snap.blueprint.tasks:
            if spec.name in deferred:
                continue
            if spec.target in overrides:
                base = spec.constraints or ExecutionConstraints()
                if base.timeout_ms is None:
                    spec = dataclasses.replace(
                        spec, constraints=dataclasses.replace(base, timeout_ms=int(float(overrides[spec.target]) * 1000)),
                    )
            tasks.append(spec)

        if not tasks:
            return None

        names = {t.name for t in tasks}
        dependencies = tuple(
            d for d in snap.blueprint.dependencies
            if d.dependent_task_name in names and d.prerequisite_task_name in names
        )
        return PlanningBlueprint(tasks=tuple(tasks), dependencies=dependencies, metadata=dict(snap.blueprint.metadata))

    def _finish_execution(self, state: Any, prep: "_Prepared", report: Any, dispatcher: Optional[Any], execution_id: str) -> Dict[str, Any]:
        detail = report.to_dict()
        names = {task_id: info["name"] for task_id, info in detail["tasks"].items()}
        core_status = {info["name"]: info["status"] for info in detail["tasks"].values()}

        task_summary = []
        for info in detail["tasks"].values():
            entry = {
                "name": info["name"], "target": info.get("target"), "status": info["status"],
                "attempts": info["attempts"], "executed": info.get("executed"), "duration_ms": info.get("duration_ms"),
            }
            for optional in ("error", "failure_type", "rerouted_from", "reason"):
                if info.get(optional):
                    entry[optional] = info[optional]
            task_summary.append(entry)

        verification = self.verifier.evaluate(prep.verification, core_status)
        verification["note"] = (
            "execution ran the checkpoint task(s); the verifier's own verdict is not interpreted by ALPHA, "
            "and a checkpoint being executed does not mean the claims are true"
        )

        execution = {
            "brain": "ALPHA", "executed": True, "execution_performed": True,
            "execution_id": execution_id, "mission_id": prep.snap.mission_id,
            "outcome": report.outcome, "status": report.status.value, "reason": report.reason,
            "tasks": task_summary,
            "completed": [names[t] for t in report.completed_task_ids if t in names],
            "failed": [names[t] for t in report.failed_task_ids + report.timed_out_task_ids if t in names],
            "unreachable": [names[t] for t in report.unreachable_task_ids if t in names],
            "skipped_optional": [names[t] for t in report.skipped_task_ids if t in names],
            "cancelled": [names[t] for t in report.cancelled_task_ids if t in names],
            "blocked": [names[t] for t in report.blocked_task_ids if t in names],
            "deferred_to_response_layer": [v.name for v in prep.views if v.route == Route.SYSTEM],
            "recovery_log": detail["recovery_log"],
            "escalations": detail["escalations"],
            "verification": verification,
            "timing_ms": detail["timing_ms"],
            "dispatched_brains": dispatcher.dispatched_brains if dispatcher is not None else [],
            "note": ("a brain's think() ran at most once for this execution and is shared by all tasks that target it"
                     if dispatcher is not None else "only explicitly registered handlers ran"),
        }

        try:
            max_parallelism = int(prep.structure.get("max_parallelism") or 1)
            execution["learning_proposals_created"] = self.learning.observe_execution(
                detail, signature=prep.snap.signature, max_parallelism=max_parallelism,
            )
            timing = detail["timing_ms"]
            self.telemetry.record("execution_total_ms", timing.get("total_ms"))
            self.telemetry.record("execution_alpha_overhead_ms", timing.get("alpha_overhead_ms"))
            if timing.get("parallel_speedup") is not None:
                self.telemetry.record("parallel_speedup", timing["parallel_speedup"])
            self.telemetry.count(f"execution.{report.outcome}")
        except Exception:
            pass

        try:
            safe = jsonable(execution)
            state.set("alpha_execution", {key: safe[key] for key in (
                "execution_id", "outcome", "status", "reason", "completed", "failed", "unreachable",
                "cancelled", "blocked", "timing_ms", "dispatched_brains")})
            if dispatcher is not None and dispatcher.dispatched_brains:
                state.set("alpha_dispatched_brains", list(dispatcher.dispatched_brains))
            state.event("alpha_execution_finished", "ALPHA", payload={
                "outcome": report.outcome, "execution_id": execution_id,
                "completed": len(report.completed_task_ids), "failed": len(report.failed_task_ids)})
        except Exception:
            pass

        with self._lock:
            run = self.store.get(prep.snap.mission_id or "unknown")
            if run is not None:
                run.add_execution({"execution_id": execution_id, "outcome": report.outcome, "at": _now()})

        return jsonable(execution)

    def cancel(self, execution_id: Optional[str] = None, reason: str = "cancelled") -> Dict[str, Any]:
        """Cancel one running execution (or all of them when no id is given)."""

        with self._lock:
            targets = {execution_id: self._active.get(execution_id)} if execution_id else dict(self._active)
        cancelled = []
        for eid, coordinator in targets.items():
            if coordinator is not None and coordinator.cancel(eid, reason):
                cancelled.append(eid)
        return {"brain": "ALPHA", "cancelled": cancelled, "requested": list(targets.keys())}

    # ------------------------------------------------------------------
    # EXPLAIN
    # ------------------------------------------------------------------

    def explain(self, state: Any) -> Dict[str, Any]:
        """A short, human-readable account of ALPHA's current view (for audit)."""

        result = self.think(state)
        lines: List[str] = [f"ALPHA status: {result.get('status')} | mission outcome: {result.get('outcome')}"]
        if result.get("blocked_reason"):
            lines.append(f"Not scheduling: {result['blocked_reason']}")
        structure = result.get("structure") or {}
        if structure:
            lines.append(f"Structure: {structure.get('structure')} - {structure.get('task_count')} task(s), "
                         f"max parallelism {structure.get('max_parallelism')}")
            lines.append(f"Critical path: {' -> '.join(structure.get('critical_path', []))}")
            lines.append(f"Parallelism: {'worth it' if structure.get('parallel_recommended') else 'not recommended'} "
                         f"- {structure.get('parallel_reason')}")
        for index, layer in enumerate((result.get("schedule") or {}).get("layers", []), start=1):
            lines.append(f"Step {index}: " + ", ".join(layer))
        activation = result.get("activation") or {}
        for gap in activation.get("activation_gaps", []):
            lines.append(f"Activation gap: {gap['brain']} is needed for {', '.join(gap['tasks'])} but not selected")
        for item in activation.get("unavailable", []):
            lines.append(f"Unavailable: {item.get('target')} ({item.get('reason')}) -> {', '.join(item.get('tasks', []))}")
        verification = result.get("verification") or {}
        if verification.get("required"):
            lines.append(f"Verification: {verification.get('status')} ({len(verification.get('checkpoints', []))} checkpoint(s))")
        observation = result.get("observation") or {}
        if observation.get("observed_completed"):
            lines.append("Observed done: " + ", ".join(observation["observed_completed"]))
        if observation.get("awaiting_network_run"):
            lines.append("Awaiting the network: " + ", ".join(observation["awaiting_network_run"]))
        for warning in result.get("warnings", [])[:6]:
            lines.append(f"Warning: {warning}")
        return {"brain": "ALPHA", "lines": lines[:30]}

    # ------------------------------------------------------------------
    # COMMANDS
    # ------------------------------------------------------------------

    def receive_message(
        self,
        message: Optional[str] = None,
        state: Any = None,
        source_brain: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        ALPHA's command interface. ``payload["type"]`` selects the command.
        Never raises; every reply is JSON-safe with ``ok`` and ``command``.
        """

        source = str(source_brain or "").upper()
        data = payload if isinstance(payload, dict) else {}
        command = str(data.get("type") or data.get("command") or "").strip().lower()

        def reply(ok: bool, **fields: Any) -> Dict[str, Any]:
            return jsonable({"brain": "ALPHA", "ok": ok, "command": command or None, "from": source or None, **fields})

        if not command:
            return reply(False, error="NO_COMMAND", commands=list(COMMANDS), received=True,
                         note="send payload={'type': <command>}; a bare message is only acknowledged, never acted on")

        if command not in COMMANDS:
            return reply(False, error="UNKNOWN_COMMAND", commands=list(COMMANDS))

        if self._degraded is not None and command not in ("health", "contract", "status"):
            return reply(False, error="DEGRADED", detail=self._degraded)

        try:
            if command == "contract":
                return reply(True, result=self.contract())
            if command == "health":
                return reply(True, result=self.health())
            if command == "status":
                return reply(True, result=self.status())
            if command in ("plan", "observe", "explain", "execute", "report_to_heroic") and state is None:
                return reply(False, error="NO_STATE", detail="this command needs a state")

            if command == "plan":
                return reply(True, result=self.think(state))
            if command == "observe":
                return reply(True, result=self.observe(state))
            if command == "explain":
                return reply(True, result=self.explain(state))

            if command == "execute":
                if source not in EXECUTION_AUTHORITIES:
                    return reply(False, error="NOT_AUTHORIZED", detail=f"{source or 'unknown'} may not request execution")
                outcome = self.execute(state, dispatch=bool(data.get("dispatch")), authorized=bool(data.get("authorized")))
                return reply(bool(outcome.get("executed")), result=outcome)

            if command == "report_to_heroic":
                if source not in EXECUTION_AUTHORITIES:
                    return reply(False, error="NOT_AUTHORIZED")
                with self._lock:
                    prep = self._prepare(state, "report")
                    key = prep.snap.mission_id or "unknown"
                    run = self.store.get(key) or AlphaRun(key=key, signature=prep.snap.signature, source=prep.snap.source)
                    self.store.put(run)
                    return reply(True, result=self._report_to_heroic(state, prep, run))

            if command == "cancel":
                if source not in EXECUTION_AUTHORITIES:
                    return reply(False, error="NOT_AUTHORIZED")
                return reply(True, result=self.cancel(data.get("execution_id"), str(data.get("reason") or "cancelled")))

            if command == "telemetry":
                with self._lock:
                    return reply(True, result={**self.telemetry.snapshot(), "plan_cache": self.cache.stats(), "store": self.store.stats()})

            if command == "learning":
                return reply(True, result={
                    "summary": self.learning.summary(), "proposals": self.learning.list(data.get("status")),
                    "policy": self.policy.snapshot(), "policy_history": self.policy.history(),
                })

            if command in ("approve_proposal", "reject_proposal", "rollback_policy", "reset"):
                if source not in POLICY_AUTHORITIES:
                    return reply(False, error="NOT_AUTHORIZED",
                                 detail="changing ALPHA's policy or memory requires an authorised caller")
                if command == "approve_proposal":
                    return reply(True, result=self.learning.approve(str(data.get("proposal_id")), by=source))
                if command == "reject_proposal":
                    return reply(True, result=self.learning.reject(str(data.get("proposal_id")), by=source,
                                                                   reason=str(data.get("reason") or "")))
                if command == "rollback_policy":
                    return reply(True, result={"policy_version": self.policy.rollback(int(data.get("version")), by=source)})
                self.reset()
                return reply(True, result={"reset": True, "note": "working memory cleared; policy and its history are untouched"})

        except PolicyError as exc:
            return reply(False, error="POLICY_ERROR", detail=str(exc)[:200])
        except Exception as exc:
            self._count("command_errors")
            return reply(False, error="COMMAND_FAILED", detail=f"{type(exc).__name__}: {exc}"[:200])

        return reply(False, error="UNHANDLED")


__all__ = ["ALPHA_VERSION", "AlphaBrain", "AlphaConfig", "FORBIDDEN_RESULT_KEYS"]
