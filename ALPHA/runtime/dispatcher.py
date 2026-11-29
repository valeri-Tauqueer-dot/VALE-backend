"""
VALE ALPHA - Dispatcher (routing adapter)

File:
    ALPHA/runtime/dispatcher.py

Purpose:
    The single place where an ALPHA task is physically handed to a brain or
    a tool - and ONLY through the interfaces VALE already provides:

        brains  ->  ``BrainNetwork.run_brain(name, state)``
        search  ->  ``VALEConnector.search_web(query)``

ALPHA never builds a private channel to a brain (spec section 3.7): it uses
the network that is already wired to the AI core.

Safety rules:
    * A brain's think() serves the WHOLE request, so a brain is run at most
      ONCE per execution; every task that targets it shares that single run
      (and is told so in its provenance). Six LEGEND tasks do not mean six
      LEGEND runs.
    * If the network has already run a brain in this pass, ALPHA does NOT run
      it again (no double execution). The task is reported as observed, with
      no fabricated payload.
    * Each brain is serialised behind its own lock: brain objects are not
      promised to be thread-safe, so two tasks can never be inside the same
      brain at once.
    * An unavailable target is an explicit failure ("NOT executed"), never a
      pretended success.
    * The response layer owns answer composition; ALPHA refuses to execute it.
    * The knowledge base has no executor, so ALPHA refuses to invent one.
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional, Set

from ALPHA.Parallel.parallel_executor import TaskExecutionInput, TaskExecutionOutput

from .capabilities import CapabilityRegistry
from .models import Route

_SEARCH_RESULTS = 5


class Dispatcher:
    VERSION = "1.0.0"

    def __init__(self, *, network: Any, connector: Any, allow_rerun_of_network_brains: bool = False) -> None:
        self.network = network
        self.connector = connector
        self.allow_rerun = allow_rerun_of_network_brains

        self._state: Any = None
        self._guard = threading.Lock()
        self._brain_locks: Dict[str, threading.Lock] = {}
        self._brain_runs: Dict[str, Dict[str, Any]] = {}
        self._dispatched: List[str] = []

    # ------------------------------------------------------------------
    # LIFECYCLE
    # ------------------------------------------------------------------

    def bind(self, state: Any) -> None:
        """Start a fresh execution against ``state`` (clears shared brain runs)."""

        with self._guard:
            self._state = state
            self._brain_runs = {}
            self._dispatched = []

    @property
    def dispatched_brains(self) -> List[str]:
        with self._guard:
            return list(self._dispatched)

    def registry(self) -> CapabilityRegistry:
        return CapabilityRegistry(self.network, self.connector)

    def has_route(self, task: Any) -> bool:
        """Can this dispatcher actually perform ``task``?"""

        resolution = self.registry().resolve(task.target, task.capability, self._state)
        if not resolution.available:
            return False
        if resolution.route == Route.BRAIN:
            return True
        if resolution.route == Route.TOOL:
            return (task.target or "").lower().endswith("web_search")
        return False

    # ------------------------------------------------------------------
    # EXECUTOR HANDLER
    # ------------------------------------------------------------------

    def handler(self, request: TaskExecutionInput) -> TaskExecutionOutput:
        """Default handler for ParallelExecutor / AlphaExecutionCoordinator."""

        task = request.task
        task_id = task.task_id

        if request.cancelled:
            return self._fail(task_id, "cancelled before dispatch", {"cancelled": True})

        resolution = self.registry().resolve(task.target, task.capability, self._state)

        if not resolution.available:
            return self._fail(
                task_id,
                f"NOT executed: {resolution.reason}",
                {"unavailable": True, "route": resolution.route, "alternatives": list(resolution.alternatives)},
            )

        if resolution.route == Route.BRAIN:
            return self._run_brain(task_id, resolution.provider or "", resolution.already_ran)

        if resolution.route == Route.TOOL:
            tool = (task.target or "").split(":", 1)[-1].lower()
            if tool == "web_search":
                return self._web_search(task_id, task)
            return self._fail(
                task_id,
                f"NOT executed: ALPHA has no executor for tool {task.target!r}; it will not fabricate a result",
                {"unavailable": True, "route": resolution.route},
            )

        if resolution.route == Route.SYSTEM:
            return self._fail(
                task_id,
                "NOT executed: answer composition is owned by the response layer, not ALPHA",
                {"unavailable": True, "route": resolution.route, "owner": "RESPONSE_LAYER"},
            )

        if resolution.route == Route.SELF:
            return TaskExecutionOutput(
                task_id=task_id, success=True,
                value={"note": "ALPHA-owned orchestration step"},
                metadata={"route": Route.SELF, "provenance": {"by": "ALPHA"}},
            )

        return self._fail(task_id, f"NOT executed: unroutable target {task.target!r}", {"unavailable": True})

    # ------------------------------------------------------------------
    # ROUTES
    # ------------------------------------------------------------------

    def _run_brain(self, task_id: str, provider: str, already_ran: bool) -> TaskExecutionOutput:
        if self._state is None:
            return self._fail(task_id, "NOT executed: dispatcher is not bound to a state", {"unavailable": True})

        if already_ran and not self.allow_rerun:
            return TaskExecutionOutput(
                task_id=task_id, success=True,
                value={"observed_only": True, "brain": provider},
                metadata={
                    "route": Route.BRAIN, "brain": provider, "observed_only": True,
                    "provenance": {
                        "via": "brain_think_completed event",
                        "note": f"{provider} already ran in this pass; ALPHA did not run it again and holds no payload from it",
                    },
                },
            )

        with self._guard:
            lock = self._brain_locks.setdefault(provider, threading.Lock())

        with lock:
            with self._guard:
                cached = self._brain_runs.get(provider)

            if cached is None:
                wrapper = self._call_network(provider)
                with self._guard:
                    self._brain_runs[provider] = wrapper
                    if provider not in self._dispatched:
                        self._dispatched.append(provider)
                shared = False
            else:
                wrapper, shared = cached, True

        if not wrapper.get("success"):
            error = str(wrapper.get("error") or "brain run failed")
            return self._fail(
                task_id, error,
                {
                    "route": Route.BRAIN, "brain": provider,
                    "unavailable": "not registered" in error.lower(),
                    "shared_brain_run": shared,
                },
            )

        result = wrapper.get("result")
        reported = result.get("status") if isinstance(result, dict) and isinstance(result.get("status"), str) else None
        return TaskExecutionOutput(
            task_id=task_id, success=True,
            value={"brain": provider, "result": result, "brain_reported_status": reported},
            metadata={
                "route": Route.BRAIN, "brain": provider, "shared_brain_run": shared,
                "brain_reported_status": reported,
                "provenance": {"via": "BrainNetwork.run_brain", "brain": provider, "shared_by_tasks": shared},
            },
        )

    def _call_network(self, provider: str) -> Dict[str, Any]:
        try:
            wrapper = self.network.run_brain(provider, self._state)
        except Exception as exc:  # the network normally catches; never let a surprise escape
            return {"success": False, "brain": provider, "error": f"{type(exc).__name__}: {exc}"}
        return wrapper if isinstance(wrapper, dict) else {"success": False, "brain": provider, "error": "network returned an unexpected result"}

    def _web_search(self, task_id: str, task: Any) -> TaskExecutionOutput:
        data = task.input_data if isinstance(task.input_data, dict) else {}
        query = str(data.get("query") or data.get("objective") or task.description or "").strip()
        if not query:
            return self._fail(task_id, "NOT executed: no search query could be derived for this task", {"unavailable": True})

        # Exceptions are deliberately NOT caught here: the executor classifies the
        # real exception type (a ConnectionError stays transient and retryable).
        results = self.connector.search_web(query, _SEARCH_RESULTS)

        if not isinstance(results, list) or not results:
            return self._fail(task_id, "search returned no results; nothing was retrieved", {"route": Route.TOOL, "tool": "web_search"})

        return TaskExecutionOutput(
            task_id=task_id, success=True,
            value={"query": query, "results": results},
            metadata={
                "route": Route.TOOL, "tool": "web_search", "result_count": len(results),
                "provenance": {"via": "VALEConnector.search_web", "query": query[:120], "results": len(results)},
            },
        )

    @staticmethod
    def _fail(task_id: str, error: str, metadata: Optional[Dict[str, Any]] = None) -> TaskExecutionOutput:
        return TaskExecutionOutput(task_id=task_id, success=False, error=error, metadata=dict(metadata or {}))


__all__ = ["Dispatcher"]
