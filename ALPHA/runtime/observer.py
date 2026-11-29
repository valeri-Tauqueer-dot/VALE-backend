"""
VALE ALPHA - Evidence Observer

File:
    ALPHA/runtime/observer.py

Purpose:
    Work out what has ACTUALLY happened to each planned task, using only
    evidence that exists in shared state, and state it without inflation.

The rule this module exists to enforce (HEROIC calls it the same thing):
    PLANNED WORK IS NEVER REPORTED AS DONE.

Evidence used (all produced by the brain network itself):
    * ``brain_think_started / completed / error`` events  -> did a brain run?
    * ``internet_research_*`` events and the keys
      ``internet_research_performed``, ``internet_results``,
      ``external_information_required``                    -> did research run?
    * ``selected_brains``                                  -> will a brain run?

Honest limits:
    * ``brain_think_completed`` proves a brain's think() RAN, not that a
      specific task's expected output exists or is correct. Every such
      observation is labelled as brain-level evidence, and the observer never
      judges result quality - that belongs to MCVL and the domain brains.
    * A built-in tool with no completion signal (the knowledge base) is
      reported NOT_OBSERVABLE, never guessed.
    * A task owned by the response layer is reported as deferred to it.
    * A missing prerequisite does not change a task's status (the network
      runs its brains regardless); it is recorded as ``degraded_by`` so
      HEROIC / UNITY can see the result rests on missing input.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Optional, Sequence, Set

from .models import Observed, Outcome, Route, TaskView

_BAD = (Observed.UNAVAILABLE, Observed.FAILED_OBSERVED, Observed.NOT_ACTIVATED)


class EvidenceObserver:
    VERSION = "1.0.0"

    # ------------------------------------------------------------------
    # PUBLIC
    # ------------------------------------------------------------------

    def observe(self, views: Sequence[TaskView], state: Any) -> Dict[str, Any]:
        """
        Update every view in place from evidence in ``state`` and return a
        summary including the honest mission-level outcome.
        """

        events = self._events(state)
        selected = self._selected(state)
        started, completed, errored = self._brain_events(events)

        by_name = {v.name: v for v in views}

        for view in views:
            view.degraded_by = []
            try:
                self._observe_one(view, state, events, selected, completed, errored)
            except Exception as exc:  # one odd task must never break observation of the rest
                view.status = Observed.PLANNED
                view.basis = "planned"
                view.evidence = [f"observation fault ({type(exc).__name__}); status not inferred"]

        self._propagate_degradation(views, by_name)

        return self._summary(views)

    @staticmethod
    def _propagate_degradation(views: Sequence[TaskView], by_name: Dict[str, TaskView]) -> None:
        """
        Flag every task whose result rests, at ANY depth upstream, on input
        that is unavailable / failed / not activated. Only the root causes are
        listed. The task's own status is never changed: the network runs its
        brains regardless; the flag tells HEROIC / UNITY the result is built
        on missing input.
        """

        roots: Dict[str, Set[str]] = {}

        def upstream_roots(name: str, trail: Set[str]) -> Set[str]:
            if name in roots:
                return roots[name]
            found: Set[str] = set()
            for prerequisite in by_name[name].depends_on:
                other = by_name.get(prerequisite)
                if other is None or prerequisite in trail:
                    continue
                if other.status in _BAD:
                    found.add(prerequisite)
                else:
                    found |= upstream_roots(prerequisite, trail | {name})
            roots[name] = found
            return found

        for view in views:
            if view.status == Observed.NOT_ACTIVATED:
                continue
            view.degraded_by = sorted(upstream_roots(view.name, set()))

    # ------------------------------------------------------------------
    # PER-TASK RULES
    # ------------------------------------------------------------------

    def _observe_one(
        self,
        view: TaskView,
        state: Any,
        events: List[Any],
        selected: Set[str],
        completed: Set[str],
        errored: Set[str],
    ) -> None:
        if view.route == Route.SYSTEM:
            self._set(view, Observed.DEFERRED_TO_RESPONSE_LAYER, "observed",
                      "owned by the response layer, which composes the answer after the brains have run")
            return

        if view.route == Route.SELF:
            self._set(view, Observed.PLANNED, "planned", "ALPHA's own planning step")
            return

        if view.route == Route.TOOL:
            tool = (view.target or "").split(":", 1)[-1].lower()
            if tool == "web_search":
                self._web_search(view, state, events)
            elif tool == "knowledge_base":
                self._set(view, Observed.NOT_OBSERVABLE, "planned",
                          "built-in knowledge lookup: no completion signal exists, so ALPHA does not guess")
            else:
                self._set(view, Observed.UNAVAILABLE, "planned", view.availability_reason or f"unknown tool {view.target!r}")
            return

        if view.route == Route.BRAIN:
            self._brain(view, state, events, selected, completed, errored)
            return

        self._set(view, Observed.UNAVAILABLE, "planned", view.availability_reason or "target could not be resolved")

    def _brain(self, view: TaskView, state: Any, events: List[Any], selected: Set[str], completed: Set[str], errored: Set[str]) -> None:
        provider = view.provider

        if not view.available or provider is None:
            self._set(view, Observed.UNAVAILABLE, "planned", view.availability_reason or "brain is not registered")
            return

        if provider in errored:
            detail = self._error_detail(events, provider)
            self._set(view, Observed.FAILED_OBSERVED, "observed", f"brain_think_error from {provider}" + (f": {detail}" if detail else ""))
            return

        if provider in completed:
            note = self._contribution_note(state, provider)
            self._set(
                view, Observed.COMPLETED_OBSERVED, "observed",
                f"brain_think_completed from {provider} (brain-level evidence: its think() ran; "
                "ALPHA does not judge result quality)",
            )
            if note:
                view.evidence.append(note)
            return

        if provider in selected:
            self._set(view, Observed.AWAITING_NETWORK_RUN, "planned", f"{provider} is selected by the network and has not run yet")
            return

        self._set(view, Observed.NOT_ACTIVATED, "planned", f"{provider} is registered but the network did not select it for this pass")

    def _web_search(self, view: TaskView, state: Any, events: List[Any]) -> None:
        if not view.available:
            self._set(view, Observed.UNAVAILABLE, "planned", view.availability_reason)
            return

        performed = bool(state.get("internet_research_performed"))
        results = state.get("internet_results")
        count = len(results) if isinstance(results, (list, tuple)) else 0
        kinds = {getattr(e, "event_type", "") for e in events}

        if performed:
            query = state.get("internet_research_query")
            if count > 0:
                self._set(view, Observed.COMPLETED_OBSERVED, "observed",
                          f"internet research performed by the network: {count} result(s)" + (f" for query {str(query)[:80]!r}" if query else ""))
            else:
                self._set(view, Observed.FAILED_OBSERVED, "observed",
                          "internet research ran but returned no results; nothing was retrieved")
            return

        error = state.get("internet_error")
        if "internet_research_error" in kinds or error:
            self._set(view, Observed.FAILED_OBSERVED, "observed", f"internet research failed: {str(error)[:160] if error else 'error event observed'}")
            return

        if "internet_research_skipped" in kinds:
            reason = self._event_reason(events, "internet_research_skipped")
            self._set(view, Observed.UNAVAILABLE, "observed", "internet research was skipped by the network" + (f": {reason}" if reason else ""))
            return

        if "internet_research_not_required" in kinds or not state.get("external_information_required"):
            self._set(view, Observed.NOT_ACTIVATED, "observed",
                      "the network did not consider external information necessary for this request, so it did not search")
            return

        self._set(view, Observed.AWAITING_NETWORK_RUN, "planned", "external information is required and research has not run yet")

    # ------------------------------------------------------------------
    # SUMMARY
    # ------------------------------------------------------------------

    def _summary(self, views: Sequence[TaskView]) -> Dict[str, Any]:
        def names(*statuses: str) -> List[str]:
            return [v.name for v in views if v.status in statuses]

        done = names(Observed.COMPLETED_OBSERVED)
        failed = names(Observed.FAILED_OBSERVED)
        unavailable = names(Observed.UNAVAILABLE)
        awaiting = names(Observed.AWAITING_NETWORK_RUN)
        planned = names(Observed.PLANNED)
        not_activated = names(Observed.NOT_ACTIVATED)
        deferred = names(Observed.DEFERRED_TO_RESPONSE_LAYER)
        not_observable = names(Observed.NOT_OBSERVABLE)

        judged = len(done) + len(failed) + len(unavailable) + len(awaiting) + len(planned) + len(not_activated)
        pending = len(awaiting) + len(planned)
        bad = len(failed) + len(unavailable) + len(not_activated)

        if judged == 0:
            outcome = Outcome.PLANNED
        elif len(done) == judged:
            outcome = Outcome.COMPLETED_OBSERVED
        elif not done and not failed and not unavailable:
            outcome = Outcome.PLANNED
        elif pending:
            outcome = Outcome.IN_PROGRESS
        elif done:
            outcome = Outcome.PARTIAL
        else:
            outcome = Outcome.FAILED

        return {
            "outcome": outcome,
            "counts": dict(Counter(v.status for v in views)),
            "observed_completed": done,
            "observed_failed": failed,
            "unavailable": unavailable,
            "awaiting_network_run": awaiting,
            "planned_only": planned,
            "not_activated": not_activated,
            "deferred_to_response_layer": deferred,
            "not_observable": not_observable,
            "degraded": {v.name: list(v.degraded_by) for v in views if v.degraded_by},
            "evidence_sources": ["brain_think_* events", "internet_research_* events and keys", "selected_brains"],
            "note": (
                "COMPLETED_OBSERVED means the evidence shows the work ran; it does not mean the result "
                "is correct or verified."
            ),
            "unobserved_by_design": bad == 0 and pending == 0 and bool(deferred or not_observable),
        }

    # ------------------------------------------------------------------
    # EVIDENCE EXTRACTION
    # ------------------------------------------------------------------

    @staticmethod
    def _set(view: TaskView, status: str, basis: str, evidence: str) -> None:
        view.status = status
        view.basis = basis
        view.evidence = [evidence]

    @staticmethod
    def _events(state: Any) -> List[Any]:
        try:
            return list(getattr(state, "events", []) or [])
        except Exception:
            return []

    @staticmethod
    def _selected(state: Any) -> Set[str]:
        try:
            raw = state.get("selected_brains") or []
        except Exception:
            return set()
        return {str(b).upper() for b in raw} if isinstance(raw, (list, tuple, set)) else set()

    @staticmethod
    def _brain_events(events: List[Any]):
        started: Set[str] = set()
        completed: Set[str] = set()
        errored: Set[str] = set()
        for event in events:
            kind = getattr(event, "event_type", "")
            source = str(getattr(event, "source", "") or "").upper()
            if kind == "brain_think_started":
                started.add(source)
            elif kind == "brain_think_completed":
                completed.add(source)
            elif kind == "brain_think_error":
                errored.add(source)
        return started, completed, errored

    @staticmethod
    def _error_detail(events: List[Any], provider: str) -> Optional[str]:
        for event in reversed(events):
            if getattr(event, "event_type", "") == "brain_think_error" and str(getattr(event, "source", "")).upper() == provider:
                payload = getattr(event, "payload", None)
                if isinstance(payload, dict):
                    text = payload.get("error") or payload.get("message")
                    if text:
                        return str(text)[:160]
        return None

    @staticmethod
    def _event_reason(events: List[Any], kind: str) -> Optional[str]:
        for event in reversed(events):
            if getattr(event, "event_type", "") == kind:
                payload = getattr(event, "payload", None)
                if isinstance(payload, dict):
                    text = payload.get("reason") or payload.get("error") or payload.get("message")
                    if text:
                        return str(text)[:160]
        return None

    @staticmethod
    def _contribution_note(state: Any, provider: str) -> Optional[str]:
        try:
            count = len(state.contributions_from(provider))
        except Exception:
            return None
        return f"{count} contribution(s) recorded by {provider}" if count else None


__all__ = ["EvidenceObserver"]
