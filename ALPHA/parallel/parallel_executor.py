"""
VALE ALPHA - Parallel Execution Engine

File:
    ALPHA/Parallel/parallel_executor.py

Purpose:
    Physically run a batch of dependency-ready, scheduler-authorised ALPHA
    tasks concurrently, collect honest results and record them in the
    execution context.

Architectural boundary:
    HEROIC            decides WHAT must be accomplished.
    ALPHA Planner     structures the work.
    ALPHA Scheduler   decides WHAT may run now.
    ALPHA Executor    (this module) runs it, concurrently, and reports
                      exactly what happened.
    Brains / tools    perform the actual intelligence (via handlers).
    MCVL              verifies. This module never marks anything verified.

This module does NOT:
    - determine truth or verify results
    - invent handlers or pretend an unavailable capability responded
    - run tasks the scheduler did not dispatch
    - ignore a result that does not belong to the dispatched task
    - hide failures: a failed / timed-out / cancelled task is always
      recorded as exactly that

Concurrency model
-----------------
A bounded number of **daemon** worker threads is created per batch. The
calling thread is the only one that touches the ``ExecutionContext``
(which is not thread-safe); workers only run handlers and hand results
back through a queue.

Timeouts are real but cooperative: when a task exceeds its timeout the
batch stops waiting for it, records TIMED_OUT, sets the task's
``cancel_event`` and moves on. Python cannot kill a thread, so a handler
that ignores ``cancel_event`` may keep running in the background; its late
result is discarded and flagged ``abandoned``. Because workers are daemon
threads a hung handler can never block the batch or process shutdown.

Handler resolution (first match wins)
-------------------------------------
    1. handler registered for the exact ``task_id``
    2. handler registered for ``task.name``
    3. handler registered for ``task.target``       (e.g. "LEGEND", "TOOL:web_search")
    4. handler registered for ``task.capability``
    5. the default handler, if set and ``require_explicit_handlers`` is False
    6. otherwise the task FAILS with an explicit "no handler" error
"""

from __future__ import annotations

import inspect
import queue
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from time import monotonic
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

from ALPHA.Core.execution_context import ExecutionContext
from ALPHA.Core.execution_models import (
    ExecutionFailure,
    ExecutionResult,
    ExecutionStatus,
    ExecutionTask,
    FailureType,
    TaskStatus,
)
from ALPHA.Scheduling.scheduler_models import DispatchBatch


# ============================================================================
# EXCEPTIONS
# ============================================================================


class ParallelExecutionError(RuntimeError):
    """Base exception for parallel execution failures."""


class ExecutorConfigurationError(ParallelExecutionError):
    """Raised when executor configuration is invalid."""


class TaskHandlerNotFoundError(ParallelExecutionError):
    """No handler could be resolved for a task."""


class UnsafeParallelExecutionError(ParallelExecutionError):
    """A batch contains work that must not be executed."""


# ============================================================================
# CONFIGURATION / CONTRACTS
# ============================================================================


@dataclass(frozen=True)
class ParallelExecutionConfig:
    """
    Executor configuration.

    max_workers is an execution limit, not a claim about machine capacity.
    """

    max_workers: int = 4

    thread_name_prefix: str = "vale-alpha"

    # Stop starting new tasks (and ask running ones to stop) after the
    # first failure in a batch.
    fail_fast: bool = False

    # Retained for API compatibility. Results are NEVER discarded because
    # failures must stay visible; partial batches are always reported.
    allow_partial_results: bool = True

    # True  -> only explicitly registered handlers may run a task.
    # False -> a default handler (e.g. ALPHA's dispatcher) may be used.
    require_explicit_handlers: bool = True

    preserve_result_order: bool = True

    # Applied to tasks that declare no ``constraints.timeout_ms``.
    # None means "no executor-level timeout".
    default_task_timeout_seconds: Optional[float] = None

    def __post_init__(self) -> None:
        if self.max_workers < 1:
            raise ExecutorConfigurationError("max_workers must be at least 1.")
        if (
            self.default_task_timeout_seconds is not None
            and self.default_task_timeout_seconds <= 0
        ):
            raise ExecutorConfigurationError(
                "default_task_timeout_seconds must be positive."
            )


@dataclass
class TaskExecutionInput:
    """
    Everything a handler receives.

    ``context`` is for READING (e.g. shared data, trace). Handlers must not
    mutate it: the executor records the outcome itself, on its own thread.
    Long-running handlers should poll ``cancel_event`` and stop when set.
    """

    task: ExecutionTask
    context: ExecutionContext
    dependency_results: Dict[str, ExecutionResult] = field(default_factory=dict)
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    cancel_event: Optional[threading.Event] = None

    @property
    def cancelled(self) -> bool:
        return bool(self.cancel_event is not None and self.cancel_event.is_set())


@dataclass
class TaskExecutionOutput:
    """
    Normalised handler output.

    A handler may return an ExecutionResult, a TaskExecutionOutput, or any
    other Python value (treated as a successful output).
    """

    task_id: str
    value: Any = None
    success: bool = True
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


TaskHandler = Callable[[TaskExecutionInput], Any]


@dataclass
class ParallelExecutionReport:
    """Result of one batch."""

    started_at: datetime
    completed_at: datetime

    task_ids: List[str]

    completed_task_ids: List[str] = field(default_factory=list)
    failed_task_ids: List[str] = field(default_factory=list)
    timed_out_task_ids: List[str] = field(default_factory=list)
    cancelled_task_ids: List[str] = field(default_factory=list)

    results: Dict[str, ExecutionResult] = field(default_factory=dict)
    errors: Dict[str, str] = field(default_factory=dict)

    worker_count: int = 0
    duration_ms: Optional[float] = None

    @property
    def success(self) -> bool:
        """True only when every task in the batch completed."""

        return not (
            self.failed_task_ids
            or self.timed_out_task_ids
            or self.cancelled_task_ids
        )

    @property
    def partial_success(self) -> bool:
        return bool(
            self.completed_task_ids
            and (self.failed_task_ids or self.timed_out_task_ids)
        )

    @property
    def task_count(self) -> int:
        return len(self.task_ids)


# Failure types that are plausibly transient.
_TRANSIENT = (FailureType.TIMEOUT, FailureType.COMMUNICATION, FailureType.RESOURCE)

_TIMEOUT_NAMES = {"Timeout", "ReadTimeout", "ConnectTimeout", "TimeoutException", "TimeoutError"}
_COMMUNICATION_NAMES = {"ConnectionError", "ConnectError", "ProxyError", "SSLError", "ChunkedEncodingError"}


def classify_exception(exc: BaseException) -> FailureType:
    """
    Classify a handler exception from its REAL type. Nothing is guessed:
    anything not recognised stays a generic EXECUTION failure, which
    recovery will not blindly retry (a deterministic bug stays a bug).

    Works for builtin exceptions and, by class name, for common HTTP client
    exceptions (e.g. requests) without importing them.
    """

    names = {klass.__name__ for klass in type(exc).__mro__}

    if isinstance(exc, TimeoutError) or names & _TIMEOUT_NAMES:
        return FailureType.TIMEOUT
    if isinstance(exc, ConnectionError) or names & _COMMUNICATION_NAMES:
        return FailureType.COMMUNICATION
    if isinstance(exc, MemoryError):
        return FailureType.RESOURCE
    return FailureType.EXECUTION


# ============================================================================
# EXECUTOR
# ============================================================================


class ParallelExecutor:
    """
    Runs scheduler-authorised tasks concurrently and records honest results.
    """

    def __init__(self, *, config: Optional[ParallelExecutionConfig] = None) -> None:
        self.config = config or ParallelExecutionConfig()
        self._handlers: Dict[str, TaskHandler] = {}
        self._default_handler: Optional[TaskHandler] = None
        self._lock = threading.RLock()
        self._running: set = set()
        self._cancel_events: Dict[str, threading.Event] = {}

    # ------------------------------------------------------------------
    # HANDLER REGISTRATION
    # ------------------------------------------------------------------

    def register_handler(self, key: str, handler: TaskHandler) -> None:
        """Register a handler for a task_id, name, target or capability."""

        if not key or not str(key).strip():
            raise ValueError("handler key cannot be empty.")
        if not callable(handler):
            raise TypeError("handler must be callable.")
        with self._lock:
            self._handlers[str(key)] = handler

    def register_handlers(self, handlers: Mapping[str, TaskHandler]) -> None:
        for key, handler in handlers.items():
            self.register_handler(key, handler)

    def unregister_handler(self, key: str) -> None:
        with self._lock:
            self._handlers.pop(str(key), None)

    def clear_handlers(self) -> None:
        with self._lock:
            self._handlers.clear()
            self._default_handler = None

    def set_default_handler(self, handler: Optional[TaskHandler]) -> None:
        """
        Set a fallback handler. Only used when ``require_explicit_handlers``
        is False and no specific handler matches.
        """

        if handler is not None and not callable(handler):
            raise TypeError("default handler must be callable.")
        with self._lock:
            self._default_handler = handler

    def has_handler(self, key_or_task: Any) -> bool:
        """True if a specific (non-default) handler exists for the key/task."""

        with self._lock:
            if isinstance(key_or_task, ExecutionTask):
                return self._lookup(key_or_task) is not None
            return str(key_or_task) in self._handlers

    def resolve_handler(self, task: ExecutionTask) -> Optional[TaskHandler]:
        """The handler that WOULD run this task, or None."""

        with self._lock:
            handler = self._lookup(task)
            if handler is not None:
                return handler
            if not self.config.require_explicit_handlers:
                return self._default_handler
            return None

    def _lookup(self, task: ExecutionTask) -> Optional[TaskHandler]:
        for key in (task.task_id, task.name, task.target, task.capability):
            if key and key in self._handlers:
                return self._handlers[key]
        return None

    # ------------------------------------------------------------------
    # PUBLIC EXECUTION API
    # ------------------------------------------------------------------

    def execute(
        self,
        *,
        dispatch_batch: DispatchBatch,
        context: ExecutionContext,
        on_task_finished: Optional[Callable[[str, ExecutionResult], Sequence[str]]] = None,
    ) -> ParallelExecutionReport:
        """
        Execute every task the scheduler selected for dispatch.

        Only tasks present in ``dispatch_batch`` are eligible.
        """

        if dispatch_batch is None:
            raise ValueError("Dispatch batch cannot be None.")

        return self.execute_tasks(
            task_ids=dispatch_batch.dispatch_task_ids,
            context=context,
            on_task_finished=on_task_finished,
        )

    def execute_tasks(
        self,
        *,
        task_ids: Sequence[str],
        context: ExecutionContext,
        on_task_finished: Optional[Callable[[str, ExecutionResult], Sequence[str]]] = None,
    ) -> ParallelExecutionReport:
        """
        Execute the given (already authorised) task ids concurrently.

        ``on_task_finished(task_id, result)`` is optional. It is invoked on the
        calling thread after each task's outcome is recorded, and may return
        more authorised task ids to start immediately (streaming execution).
        """

        if context is None:
            raise ValueError("Execution context cannot be None.")

        task_ids = list(task_ids)
        started_wall = self._utc_now()
        started_mono = monotonic()

        report = ParallelExecutionReport(
            started_at=started_wall,
            completed_at=started_wall,
            task_ids=list(task_ids),
        )

        if not task_ids:
            report.duration_ms = 0.0
            return report

        tasks = self._validate_batch(task_ids, context)

        context.runtime_metadata["parallel_executor_worker_limit"] = self.config.max_workers
        context.runtime_metadata["parallel_executor_started_at"] = started_wall.isoformat()
        context.set_status(ExecutionStatus.RUNNING)

        with self._lock:
            self._running.update(task_ids)

        try:
            for task in tasks:
                context.mark_task_active(task.task_id)

            self._run_batch(tasks, context, report, on_task_finished)
        finally:
            with self._lock:
                self._running.difference_update(report.task_ids)
                for task_id in report.task_ids:
                    self._cancel_events.pop(task_id, None)

        report.completed_at = self._utc_now()
        report.duration_ms = max(0.0, (monotonic() - started_mono) * 1000.0)
        context.runtime_metadata["parallel_executor_completed_at"] = report.completed_at.isoformat()

        if self.config.preserve_result_order:
            report.results = {
                task_id: report.results[task_id]
                for task_id in report.task_ids
                if task_id in report.results
            }

        return report

    def cancel_running(self, reason: str = "cancelled") -> int:
        """
        Ask every currently running task to stop (cooperative).

        Returns how many tasks were signalled.
        """

        with self._lock:
            events = list(self._cancel_events.values())
        for event in events:
            event.set()
        return len(events)

    def running_task_ids(self) -> List[str]:
        with self._lock:
            return sorted(self._running)

    # ------------------------------------------------------------------
    # BATCH VALIDATION
    # ------------------------------------------------------------------

    def _validate_batch(
        self,
        task_ids: Sequence[str],
        context: ExecutionContext,
    ) -> List[ExecutionTask]:
        if context.plan is None:
            raise UnsafeParallelExecutionError(
                "Cannot execute tasks before an execution plan is attached."
            )

        if len(set(task_ids)) != len(task_ids):
            raise UnsafeParallelExecutionError("Dispatch batch contains duplicate task ids.")

        tasks: List[ExecutionTask] = []

        for task_id in task_ids:
            task = context.plan.tasks.get(task_id)

            if task is None:
                raise UnsafeParallelExecutionError(
                    f"Dispatch batch references unknown task: {task_id}"
                )

            if task.status not in (TaskStatus.CREATED, TaskStatus.READY, TaskStatus.QUEUED):
                raise UnsafeParallelExecutionError(
                    f"Task is not executable in its current state: {task_id} ({task.status.value})"
                )

            with self._lock:
                if task_id in self._running:
                    raise UnsafeParallelExecutionError(
                        f"Task is already running in this executor: {task_id}"
                    )

            missing = [
                prerequisite
                for prerequisite in context.plan.prerequisites_for(task_id)
                if prerequisite not in context.completed_task_ids
                and self._is_hard_prerequisite(context, task_id, prerequisite)
            ]
            if missing:
                raise UnsafeParallelExecutionError(
                    f"Task {task_id} dispatched before its required prerequisites completed: {missing}"
                )

            tasks.append(task)

        return tasks

    @staticmethod
    def _is_hard_prerequisite(context: ExecutionContext, task_id: str, prerequisite: str) -> bool:
        assert context.plan is not None
        for dependency in context.plan.dependencies_for(task_id):
            if dependency.prerequisite_task_id == prerequisite:
                return dependency.required
        return True

    # ------------------------------------------------------------------
    # BATCH RUN
    # ------------------------------------------------------------------

    def _task_timeout_seconds(self, task: ExecutionTask) -> Optional[float]:
        if task.constraints.timeout_ms is not None:
            return task.constraints.timeout_ms / 1000.0
        return self.config.default_task_timeout_seconds

    def _run_batch(
        self,
        tasks: List[ExecutionTask],
        context: ExecutionContext,
        report: ParallelExecutionReport,
        on_task_finished: Optional[Callable[[str, ExecutionResult], Sequence[str]]] = None,
    ) -> None:
        """
        Run tasks on daemon workers and collect outcomes on THIS thread.

        When ``on_task_finished`` is given it is called (on this thread, after
        the outcome has been written to the context) and may return further,
        already-authorised task ids. Those start immediately in the same pool,
        which is how dependents begin the moment their prerequisites finish
        instead of waiting for slower siblings.
        """

        work_queue: "queue.Queue[tuple]" = queue.Queue()   # (task, attempt)
        done_queue: "queue.Queue[tuple]" = queue.Queue()   # (task_id, attempt, kind, result, failure)

        stop_all = threading.Event()
        started_at: Dict[str, float] = {}
        timing_lock = threading.Lock()

        pool_lock = threading.Lock()
        live_workers = [0]
        abandoned: set = set()          # {(task_id, attempt)} whose worker may still be running
        attempt_no: Dict[str, int] = {}  # current attempt number per task
        spawned = [0]

        cancel_events: Dict[str, threading.Event] = {}
        dependency_snapshot: Dict[str, Dict[str, ExecutionResult]] = {}
        by_id: Dict[str, ExecutionTask] = {}
        pending: set = set()

        def enroll(new_tasks: List[ExecutionTask]) -> None:
            # Runs on the collector thread; the context is only touched here.
            for task in new_tasks:
                attempt_no[task.task_id] = attempt_no.get(task.task_id, 0) + 1
                with timing_lock:
                    started_at.pop(task.task_id, None)
                cancel_events[task.task_id] = threading.Event()
                dependency_snapshot[task.task_id] = self._dependency_results(task, context)
                by_id[task.task_id] = task
                pending.add(task.task_id)
            with self._lock:
                self._cancel_events.update({t.task_id: cancel_events[t.task_id] for t in new_tasks})

        def worker() -> None:
            while True:
                with pool_lock:
                    try:
                        task, attempt = work_queue.get_nowait()
                    except queue.Empty:
                        live_workers[0] -= 1
                        return

                if stop_all.is_set():
                    done_queue.put((task.task_id, attempt, "NOT_STARTED", None, None))
                    continue

                with timing_lock:
                    started_at[task.task_id] = monotonic()

                try:
                    outcome = self._run_one(
                        task,
                        context,
                        dependency_snapshot[task.task_id],
                        cancel_events[task.task_id],
                    )
                except BaseException as exc:  # never lose a result: the batch would hang
                    outcome = self._failed(
                        task, monotonic(), threading.current_thread().name,
                        error=f"{type(exc).__name__}: {exc}",
                        failure_type=FailureType.INTERNAL,
                        exception_type=type(exc).__name__,
                    )

                if self.config.fail_fast and not outcome[0].success:
                    # Raise the flag HERE, before pulling another task. Waiting
                    # for the collector thread would let this worker race ahead
                    # and start work that fail_fast promised not to start.
                    stop_all.set()
                    for event in list(cancel_events.values()):
                        event.set()

                done_queue.put((task.task_id, attempt, "DONE", outcome[0], outcome[1]))

                with pool_lock:
                    if (task.task_id, attempt) in abandoned:
                        # The collector already gave up on this task and replaced
                        # this worker; retire it so the pool never exceeds its cap.
                        return

        def submit(new_tasks: List[ExecutionTask]) -> None:
            if not new_tasks:
                return
            with pool_lock:
                for task in new_tasks:
                    work_queue.put((task, attempt_no[task.task_id]))
                need = min(len(new_tasks), self.config.max_workers - live_workers[0])
                need = max(0, need)
                live_workers[0] += need
            for _ in range(need):
                thread = threading.Thread(
                    target=worker,
                    name=f"{self.config.thread_name_prefix}-{spawned[0]}",
                    daemon=True,
                )
                spawned[0] += 1
                thread.start()
            report.worker_count = max(report.worker_count, min(self.config.max_workers, spawned[0]))

        def replace_abandoned(task_ids: List[str]) -> None:
            # An abandoned handler may still occupy its worker thread.
            # Free its slot so queued tasks can never be starved by a hang.
            with pool_lock:
                abandoned.update((task_id, attempt_no[task_id]) for task_id in task_ids)
                live_workers[0] = max(0, live_workers[0] - len(task_ids))
                waiting = work_queue.qsize()
                need = max(0, min(waiting, self.config.max_workers - live_workers[0]))
                live_workers[0] += need
            for _ in range(need):
                thread = threading.Thread(
                    target=worker,
                    name=f"{self.config.thread_name_prefix}-{spawned[0]}",
                    daemon=True,
                )
                spawned[0] += 1
                thread.start()

        def adopt(extra_ids: Sequence[str]) -> None:
            # Never re-adopt something that is still pending; DO allow a task
            # that already finished in this batch (a retry or reroute).
            extra_ids = [t for t in dict.fromkeys(extra_ids) if t not in pending]
            if not extra_ids:
                return
            with self._lock:
                self._running.difference_update(extra_ids)
            fresh = self._validate_batch(extra_ids, context)
            with self._lock:
                self._running.update(extra_ids)
            for task in fresh:
                context.mark_task_active(task.task_id)
                # The earlier attempt is superseded: drop its verdict from this
                # report (the failure itself stays in context.failures).
                for bucket in (report.failed_task_ids, report.timed_out_task_ids, report.completed_task_ids):
                    if task.task_id in bucket:
                        bucket.remove(task.task_id)
                report.errors.pop(task.task_id, None)
                report.results.pop(task.task_id, None)
                if task.task_id not in report.task_ids:
                    report.task_ids.append(task.task_id)
            enroll(fresh)
            submit(fresh)

        def notify(task_id: str, result: ExecutionResult) -> None:
            if on_task_finished is None or stop_all.is_set():
                return
            try:
                extra = on_task_finished(task_id, result)
                if extra:
                    adopt(list(extra))
            except Exception as exc:  # a coordinator bug must not hang the batch
                report.errors["__on_task_finished__"] = f"{type(exc).__name__}: {exc}"

        # ---- initial wave -------------------------------------------------
        enroll(tasks)
        submit(tasks)

        # ---- collector loop ----------------------------------------------
        while pending:
            wait = self._next_wait_seconds(pending, by_id, started_at, timing_lock)

            try:
                task_id, attempt, kind, result, failure = done_queue.get(timeout=wait)
            except queue.Empty:
                expired = self._expire_timeouts(
                    pending, by_id, started_at, timing_lock, cancel_events,
                    context, report, stop_all,
                )
                if expired:
                    replace_abandoned([task_id for task_id, _ in expired])
                    for task_id, timed_out_result in expired:
                        notify(task_id, timed_out_result)
                continue

            if task_id not in pending or attempt != attempt_no.get(task_id):
                continue  # late result of an abandoned / superseded attempt: discard

            pending.discard(task_id)

            if kind == "NOT_STARTED":
                self._record_cancelled(task_id, "batch stopped before this task started (fail_fast)", context, report)
                continue

            self._record_outcome(task_id, result, failure, context, report)

            if (not result.success) and self.config.fail_fast:
                stop_all.set()
                for event in list(cancel_events.values()):
                    event.set()

            notify(task_id, result)

    # --- per-task run (runs on a worker thread) ------------------------

    def _run_one(
        self,
        task: ExecutionTask,
        context: ExecutionContext,
        dependency_results: Dict[str, ExecutionResult],
        cancel_event: threading.Event,
    ):
        started = monotonic()
        worker_name = threading.current_thread().name
        handler = self.resolve_handler(task)

        if handler is None:
            return self._failed(
                task, started, worker_name,
                error=(
                    "No execution handler is available for this task "
                    f"(name={task.name!r}, target={task.target!r}, capability={task.capability!r}). "
                    "The task was NOT executed."
                ),
                failure_type=FailureType.VALIDATION,
                exception_type=TaskHandlerNotFoundError.__name__,
                metadata={"unavailable": True},
            )

        execution_input = TaskExecutionInput(
            task=task,
            context=context,
            dependency_results=dependency_results,
            cancel_event=cancel_event,
        )

        try:
            raw = handler(execution_input)

            if inspect.isawaitable(raw):
                if inspect.iscoroutine(raw):
                    raw.close()
                return self._failed(
                    task, started, worker_name,
                    error="Handler returned an awaitable; async handlers are not supported here.",
                    failure_type=FailureType.VALIDATION,
                    exception_type="AsyncHandlerNotSupported",
                )

            return self._normalize(task, raw, started, worker_name)

        except Exception as exc:  # handler failure must never crash the batch
            return self._failed(
                task, started, worker_name,
                error=f"{type(exc).__name__}: {exc}",
                failure_type=classify_exception(exc),
                exception_type=type(exc).__name__,
            )

    def _normalize(self, task: ExecutionTask, raw: Any, started: float, worker: str):
        completed = monotonic()

        if isinstance(raw, ExecutionResult):
            if raw.task_id != task.task_id:
                return self._failed(
                    task, started, worker,
                    error=(
                        "Handler returned a result for a different task "
                        f"({raw.task_id!r} != {task.task_id!r}); result rejected."
                    ),
                    failure_type=FailureType.VALIDATION,
                    exception_type="ResultTaskMismatch",
                )
            result = raw
            result.success = bool(result.success)
            if result.status not in (TaskStatus.TIMED_OUT, TaskStatus.CANCELLED):
                result.status = TaskStatus.COMPLETED if result.success else TaskStatus.FAILED
            if result.started_at_monotonic is None:
                result.started_at_monotonic = started
            if result.completed_at_monotonic is None:
                result.completed_at_monotonic = completed
            if result.worker_id is None:
                result.worker_id = worker
            if not result.success and result.failure_type is None:
                result.failure_type = FailureType.EXECUTION
            if not result.success and not result.error:
                result.error = "Handler reported failure without an error message."
            result.retry_count = task.retry_count
            result.finalize_timing()
        elif isinstance(raw, TaskExecutionOutput):
            if raw.task_id and raw.task_id != task.task_id:
                return self._failed(
                    task, started, worker,
                    error=(
                        "Handler output belongs to a different task "
                        f"({raw.task_id!r} != {task.task_id!r}); result rejected."
                    ),
                    failure_type=FailureType.VALIDATION,
                    exception_type="ResultTaskMismatch",
                )
            result = ExecutionResult(
                task_id=task.task_id,
                success=bool(raw.success),
                status=TaskStatus.COMPLETED if raw.success else TaskStatus.FAILED,
                output=raw.value,
                error=None if raw.success else (raw.error or "Handler reported failure."),
                failure_type=None if raw.success else self._output_failure_type(raw),
                retry_count=task.retry_count,
                started_at_monotonic=started,
                completed_at_monotonic=completed,
                worker_id=worker,
                metadata=dict(raw.metadata),
            )
            result.finalize_timing()
        else:
            result = ExecutionResult(
                task_id=task.task_id,
                success=True,
                status=TaskStatus.COMPLETED,
                output=raw,
                retry_count=task.retry_count,
                started_at_monotonic=started,
                completed_at_monotonic=completed,
                worker_id=worker,
            )
            result.finalize_timing()

        failure = None
        if not result.success:
            failure = self._failure_for(task, result, exception_type=None)
        return result, failure

    @staticmethod
    def _output_failure_type(output: "TaskExecutionOutput") -> FailureType:
        """
        Type a handler-reported failure from what the handler declared:
        an unavailable capability is a VALIDATION-class failure (not retryable,
        eligible for rerouting); a cancellation is CANCELLATION; anything else
        stays a generic EXECUTION failure.
        """

        metadata = output.metadata or {}
        if metadata.get("unavailable"):
            return FailureType.VALIDATION
        if metadata.get("cancelled"):
            return FailureType.CANCELLATION
        return FailureType.EXECUTION

    def _failed(
        self,
        task: ExecutionTask,
        started: float,
        worker: str,
        *,
        error: str,
        failure_type: FailureType,
        exception_type: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ):
        result = ExecutionResult(
            task_id=task.task_id,
            success=False,
            status=TaskStatus.FAILED,
            output=None,
            error=error,
            failure_type=failure_type,
            retry_count=task.retry_count,
            started_at_monotonic=started,
            completed_at_monotonic=monotonic(),
            worker_id=worker,
            metadata=dict(metadata or {}),
        )
        result.finalize_timing()
        return result, self._failure_for(task, result, exception_type=exception_type)

    @staticmethod
    def _failure_for(
        task: ExecutionTask,
        result: ExecutionResult,
        *,
        exception_type: Optional[str],
    ) -> ExecutionFailure:
        failure_type = result.failure_type or FailureType.EXECUTION
        return ExecutionFailure(
            task_id=task.task_id,
            failure_type=failure_type,
            message=result.error or "Task failed.",
            retryable=failure_type in _TRANSIENT,
            retry_count=task.retry_count,
            source=task.target or task.capability or task.name,
            exception_type=exception_type,
            metadata=dict(result.metadata),
        )

    # --- main-thread bookkeeping --------------------------------------

    def _record_outcome(
        self,
        task_id: str,
        result: ExecutionResult,
        failure: Optional[ExecutionFailure],
        context: ExecutionContext,
        report: ParallelExecutionReport,
    ) -> None:
        report.results[task_id] = result

        if result.success:
            context.mark_task_completed(result)
            report.completed_task_ids.append(task_id)
        else:
            context.mark_task_failed(result, failure)
            report.failed_task_ids.append(task_id)
            report.errors[task_id] = result.error or "Task failed."

    def _record_timeout(
        self,
        task: ExecutionTask,
        started: float,
        seconds: float,
        context: ExecutionContext,
        report: ParallelExecutionReport,
    ) -> None:
        now = monotonic()
        message = f"Task exceeded its {seconds:.3f}s timeout and was abandoned."
        result = ExecutionResult(
            task_id=task.task_id,
            success=False,
            status=TaskStatus.TIMED_OUT,
            error=message,
            failure_type=FailureType.TIMEOUT,
            retry_count=task.retry_count,
            started_at_monotonic=started,
            completed_at_monotonic=now,
            metadata={"abandoned": True, "timeout_seconds": seconds},
        )
        result.finalize_timing()
        failure = self._failure_for(task, result, exception_type="TimeoutError")

        context.results[task.task_id] = result
        context.failures.append(failure)
        context.mark_task_timed_out(task.task_id, message)

        report.results[task.task_id] = result
        report.timed_out_task_ids.append(task.task_id)
        report.errors[task.task_id] = message

    def _record_cancelled(
        self,
        task_id: str,
        reason: str,
        context: ExecutionContext,
        report: ParallelExecutionReport,
    ) -> None:
        context.mark_task_cancelled(task_id, reason)
        report.cancelled_task_ids.append(task_id)
        report.errors[task_id] = reason

    def _next_wait_seconds(
        self,
        pending: set,
        by_id: Dict[str, ExecutionTask],
        started_at: Dict[str, float],
        timing_lock: threading.Lock,
    ) -> Optional[float]:
        now = monotonic()
        soonest: Optional[float] = None
        with timing_lock:
            for task_id in pending:
                begun = started_at.get(task_id)
                limit = self._task_timeout_seconds(by_id[task_id])
                if begun is None or limit is None:
                    continue
                remaining = max(0.0, begun + limit - now)
                soonest = remaining if soonest is None else min(soonest, remaining)
        # Poll at least every second so "not started yet" tasks that begin
        # later still get their timeout clock observed.
        if soonest is None:
            return 1.0
        return min(max(soonest, 0.001), 1.0)

    def _expire_timeouts(
        self,
        pending: set,
        by_id: Dict[str, ExecutionTask],
        started_at: Dict[str, float],
        timing_lock: threading.Lock,
        cancel_events: Dict[str, threading.Event],
        context: ExecutionContext,
        report: ParallelExecutionReport,
        stop_all: threading.Event,
    ) -> List[tuple]:
        """Record timeouts. Returns [(task_id, timed_out_result), ...]."""

        now = monotonic()
        expired: List[tuple] = []
        with timing_lock:
            for task_id in list(pending):
                begun = started_at.get(task_id)
                limit = self._task_timeout_seconds(by_id[task_id])
                if begun is not None and limit is not None and now - begun >= limit:
                    expired.append((task_id, begun, limit))

        outcomes: List[tuple] = []
        for task_id, begun, limit in expired:
            pending.discard(task_id)
            cancel_events[task_id].set()
            self._record_timeout(by_id[task_id], begun, limit, context, report)
            outcomes.append((task_id, report.results[task_id]))
            if self.config.fail_fast:
                stop_all.set()
                for event in list(cancel_events.values()):
                    event.set()

        return outcomes

    # --- dependency data ----------------------------------------------

    @staticmethod
    def _dependency_results(
        task: ExecutionTask,
        context: ExecutionContext,
    ) -> Dict[str, ExecutionResult]:
        if context.plan is None:
            return {}
        return {
            prerequisite: context.results[prerequisite]
            for prerequisite in context.plan.prerequisites_for(task.task_id)
            if prerequisite in context.results
        }

    @staticmethod
    def _utc_now() -> datetime:
        return datetime.now(timezone.utc)


__all__ = [
    "ExecutorConfigurationError",
    "ParallelExecutionConfig",
    "ParallelExecutionError",
    "ParallelExecutionReport",
    "ParallelExecutor",
    "TaskExecutionInput",
    "TaskExecutionOutput",
    "TaskHandler",
    "TaskHandlerNotFoundError",
    "UnsafeParallelExecutionError",
]
