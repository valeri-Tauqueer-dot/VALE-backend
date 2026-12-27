"""HEROIC - VALE's Mission Intelligence brain.

HEROIC turns a request into a structured mission: objectives, information needs, evidence requirements, a
dependency-safe plan, the smallest sufficient set of capabilities, priorities, risks and a decision about what to do
next. It plans, coordinates and judges whether the intended outcome was reached. It does not execute tasks, verify its
own claims or replace UNITY, ALPHA, SUPERVISOR or MCVL. Planned work is never reported as done.

This class wires the engines together and exposes the public API. The rules of how a mission moves live in
engines/lifecycle.py (the Mission Controller); each other engine has one job and one file. See HEROIC/engines.
"""
from __future__ import annotations

import threading
import weakref
from typing import Any, Callable, Dict, List, Optional

from vale_brain_interface import VALEBrainInterface

from .core.config import HeroicConfig
from .core.enums import (DONE_TASK, LEVELS, OPEN_INFO, TERMINAL_MISSION, Decision, InfoState, MissionState as MS,
                         TaskState as TS)
from .core.models import Mission
from .core.registry import MissionRegistry
from .core.statemachine import move_task
from .core.telemetry import Telemetry
from .core.util import mono_ns, norm, now_ns
from .engines.capabilities import CapabilityRegistry, CapabilitySelector
from .engines.context import Context, ContextController
from .engines.coordination import CoordinationController, canon
from .engines.decision import DecisionQualityAnalyzer, SufficiencyEngine
from .engines.evidence import ConflictEngine, EvidenceController
from .engines.information import InformationController, UncertaintyController
from .engines.intent import IntentEngine
from .engines.interfaces import EvolutionInterface, MissionMemory, build_contract, build_health
from .engines.lifecycle import Kernel, MissionController
from .engines.monitor import InterruptController, MissionMonitor, Replanner
from .engines.objectives import ObjectiveEngine
from .engines.outcome import CompletionController, EscalationController, ResponseController, collect_limitations
from .engines.planning import DependencyPlanner, ExecutionPlanBuilder, TaskPlanner
from .engines.portfolio import Portfolio
from .engines.priority import PriorityEngine
from .engines.results import ResultIngestor
from .engines.risk import CounterfactualPlanner, RiskAssessor, ScenarioPlanner

_AVAILABLE = (InfoState.AVAILABLE_VERIFIED, InfoState.AVAILABLE_UNVERIFIED)
_DOWN_SIGNATURES = frozenset({"consecutive_failures", "probe_failed", "not_ready", "not_registered",
                              "selected_but_unregistered", "isolated", "breaker_open"})
_DATA_SIGNATURES = frozenset({"stale_feed", "stale_data", "provider_unavailable", "search_error"})
_KNOWN_BRAINS = frozenset({"UNITY", "HEROIC", "ALPHA", "LEGEND", "MARCO", "FEELINGS", "COGNITIVE", "SUPERVISOR", "DRIVER"})


class HeroicBrain(VALEBrainInterface):
    VERSION = "2.0.0"
    ROLE = "MISSION_INTELLIGENCE"
    ARCHITECTURE_STAGE = "HEROIC_MISSION_ENGINE"
    RULES = (
        "No fabricated information, evidence, capabilities, results or system states.",
        "No blind agreement: a user's belief is a hypothesis until evidence supports it.",
        "No artificial balance: conclusions follow the evidence.",
        "No unnecessary activation: use the smallest sufficient set of capabilities.",
        "No premature completion: a stopped task is not a finished mission.",
        "No hidden uncertainty: critical uncertainty stays visible.",
        "No invalid dependencies: prerequisites come first.",
        "No uncontrolled replanning: valid work is kept and changes are explained.",
        "No role confusion: HEROIC is not UNITY, ALPHA, SUPERVISOR or MCVL.",
        "No unsupported execution claims: a planned action is not a completed action.",
        "No objective drift: every task serves a live objective.",
        "No forced conclusions: HEROIC can wait, ask, block or escalate.",
        "No unnecessary rewrites: working components and interfaces are preserved.",
    )

    def __init__(self, connector: Any = None, config: Optional[HeroicConfig] = None) -> None:
        super().__init__(brain_name="HEROIC", connector=connector)
        self.version = self.VERSION
        self.cfg = config or HeroicConfig.from_env()
        self.lock = threading.RLock()
        self.telemetry = Telemetry()
        self.memory = MissionMemory(self.cfg.archive_size)
        self.evolution = EvolutionInterface(self.cfg.learning_buffer)
        self.registry = MissionRegistry(self.cfg.max_missions, on_evict=self._on_evict)
        self.context = ContextController()
        self.intent = IntentEngine(self.cfg.intent_cache_size, self.cfg.max_request_chars)
        self.priority = PriorityEngine()
        self.objectives = ObjectiveEngine()
        self.info = InformationController(self.cfg)
        self.uncertainty = UncertaintyController()
        self.evidence = EvidenceController()
        self.conflicts = ConflictEngine()
        self.planner = TaskPlanner(self.cfg)
        self.deps = DependencyPlanner()
        self.exec_plan = ExecutionPlanBuilder()
        self.selector = CapabilitySelector()
        self.sufficiency = SufficiencyEngine(self.cfg, self.info, self.evidence, self.conflicts)
        self.quality = DecisionQualityAnalyzer()
        self.monitor = MissionMonitor(self.cfg)
        self.replanner = Replanner(self.cfg, self.planner, self.deps)
        self.interrupts = InterruptController()
        self.completion = CompletionController(self.objectives, self.evidence, self.conflicts, self.info)
        self.escalation = EscalationController()
        self.response = ResponseController(self.cfg, self.info)
        self.coordination = CoordinationController(self.cfg)
        self.ingestor = ResultIngestor(self.coordination)
        self.risk = RiskAssessor()
        self.scenario_planner = ScenarioPlanner()
        self.counterfactual = CounterfactualPlanner()
        self.portfolio = Portfolio(self.registry, self.cfg)
        self.kernel = Kernel(
            cfg=self.cfg, telemetry=self.telemetry, memory=self.memory, evolution=self.evolution, registry=self.registry,
            context=self.context, intent=self.intent, priority=self.priority, objectives=self.objectives, info=self.info,
            uncertainty=self.uncertainty, evidence=self.evidence, conflicts=self.conflicts, planner=self.planner,
            deps=self.deps, exec_plan=self.exec_plan, selector=self.selector, sufficiency=self.sufficiency,
            quality=self.quality, monitor=self.monitor, replanner=self.replanner, interrupts=self.interrupts,
            completion=self.completion, escalation=self.escalation, response=self.response,
            coordination=self.coordination, capabilities=self._capabilities)
        self.ctl = MissionController(self.kernel)
        self._last_tick_ns = 0
        self._watched: Dict[str, None] = {}              # missions whose answer has not been seen yet (insertion ordered)
        self._sweep_pos = 0
        self._caps_cache: Dict[Any, CapabilityRegistry] = {}

    # ================================================================== helpers
    def _prune_down(self, m: Mission) -> None:
        """A reported outage expires after a while unless it is reported again, so a stale outage never blocks forever."""
        if not m.down:
            return
        ttl = self.cfg.down_ttl_s * 1e9
        now = now_ns()
        for b in list(m.down):
            since = m.down_since.get(b)
            if since is not None and now - since > ttl:
                m.down.remove(b)
                m.down_since.pop(b, None)
                self.coordination.restored(m, b)
                m.log("brain_restored", b, "the reported outage expired")

    def _capabilities(self, ctx: Optional[Context] = None, m: Optional[Mission] = None) -> CapabilityRegistry:
        brains = ctx.registered if ctx is not None and ctx.registered else ()
        if not brains and m is not None and m.registered:
            brains = m.registered                      # what the network had registered when the mission started
        if not brains and self.network is not None:
            try:
                brains = self.network.brain_names()
            except Exception:
                brains = ()
        internet = ctx.internet_available if ctx is not None else None
        if internet is None and m is not None:
            internet = m.internet
        if internet is None:
            try:
                internet = bool(self.connector.internet_available())
            except Exception:
                internet = None
        extra = ctx.extra_caps if ctx is not None and ctx.extra_caps else ()
        if m is not None:
            if brains:
                m.registered = [str(b).upper() for b in brains]
            m.internet = internet
            if extra:
                m.extra_caps = sorted(extra)
            elif m.extra_caps:
                extra = m.extra_caps
            self._prune_down(m)
        key = (tuple(sorted(str(b).upper() for b in brains)), internet, tuple(sorted(m.down)) if m is not None else (),
               tuple(sorted(extra)))
        reg = self._caps_cache.get(key)
        if reg is None:
            if len(self._caps_cache) >= 64:
                self._caps_cache.clear()
            reg = self._caps_cache[key] = CapabilityRegistry(brains, internet, exclude=m.down if m is not None else (), extra=extra)
        return reg

    def _on_evict(self, m: Mission) -> None:
        self.ctl.on_evict(m)

    def _finding(self, m: Mission, kind: str, severity: str, subject: str, detail: str) -> None:
        MissionController._finding(m, kind, severity, subject, detail)

    # ================================================================== delivery observation (closing the request)
    def _watch(self, state: Any, m: Mission) -> None:
        try:
            m.state_ref = weakref.ref(state)
            self._watched[m.id] = None
            if len(self._watched) > self.cfg.watch_limit:
                self._watched.pop(next(iter(self._watched)), None)
        except TypeError:
            m.state_ref = None                         # a state that cannot be weakly referenced is simply not watched

    @staticmethod
    def _delivery_facts(state: Any) -> Dict[str, Any]:
        """What the state says about the delivered answer: whether there is one, and whether any source produced it."""
        try:
            text = state.get("final_response")
            events = list(getattr(state, "events", []) or [])
        except Exception:
            return {"delivered": False, "answered": None, "active": []}
        answered, active = None, []
        for ev in reversed(events[-80:]):
            if getattr(ev, "event_type", "") == "task_completed":
                p = getattr(ev, "payload", None) or {}
                if "voices" in p:
                    answered = bool(p.get("voices")) or bool(p.get("used_internet"))
                active = [str(b) for b in (p.get("active_brains") or [])]
                break
        return {"delivered": bool(text), "answered": answered, "active": active}

    def _sweep(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """Close the missions whose answers have been delivered since HEROIC last looked. Cheap; runs on every call."""
        out: List[Dict[str, Any]] = []
        ids = list(self._watched)
        if not ids:
            return out
        n = limit or self.cfg.sweep_limit
        start = self._sweep_pos % len(ids)
        self._sweep_pos = start + n                        # a rotating window: every watched mission is looked at in turn
        for mid in (ids[start:] + ids[:start])[:n]:
            m = self.registry.get(mid, touch=False)
            if m is None or m.closed_ns or m.state in TERMINAL_MISSION:
                self._watched.pop(mid, None)
                continue
            ref = m.state_ref
            state = ref() if ref is not None else None
            if state is None:
                if now_ns() - m.updated_ns > 5e9:      # the state was released before anyone saw the answer
                    out.append({"mission_id": m.id, **self.ctl.close_cycle(m, None, "state released", None)})
                    self._watched.pop(mid, None)
                continue
            try:
                done = state.get("final_response") is not None
            except Exception:
                done = False
            if done:
                out.append({"mission_id": m.id, **self._close_from_state(m, state, "answer delivered")})
                self._watched.pop(mid, None)
        return out

    def _close_from_state(self, m: Mission, state: Any, reason: str) -> Dict[str, Any]:
        facts = self._delivery_facts(state)
        try:
            ctx = self.context.build(state)
        except Exception:
            ctx = None
        out = self.ctl.close_cycle(m, ctx, reason, facts["delivered"], facts["answered"])
        self._watched.pop(m.id, None)
        self.telemetry.count("closed")
        return out

    def observe_delivery(self, state: Any) -> Dict[str, Any]:
        """Tell HEROIC the answer for this request has been delivered (or that none was). Optional: HEROIC also notices
        on its own the next time it is called."""
        try:
            with self.lock:
                mid = str(getattr(state, "task_id", "") or "")
                m = self.registry.get(mid, touch=False)
                if m is None:
                    return {"ok": False, "error": "UNKNOWN_MISSION", "mission_id": mid}
                out = self._close_from_state(m, state, "delivery reported")
                self._publish(state, m, self._result(m, None, "closed"), progress_only=True)
                return {"ok": True, **out}
        except Exception as exc:
            self.telemetry.error("observe_delivery", exc)
            return {"ok": False, "error": type(exc).__name__, "detail": str(exc)[:200]}

    # ================================================================== closing the loop with the other brains
    def reconcile(self, state: Any, results: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Hand the brains' results back to HEROIC. Called by the brain network after the selected brains have run.

        HEROIC reads what they report (task reports, search facts, verification, disagreements) and updates the mission.
        The plan it handed over is left exactly as published; where the mission now stands goes to heroic_progress and,
        when the network passed its own result dict, to results["HEROIC"]["progress"].
        """
        t0 = mono_ns()
        try:
            with self.lock:
                mid = str(getattr(state, "task_id", "") or "")
                m = self.registry.get(mid)
                if m is None:
                    return {"ok": False, "error": "UNKNOWN_MISSION", "mission_id": mid}
                if m.state in TERMINAL_MISSION or m.closed_ns:
                    return {"ok": True, "note": "the mission is already finished", "status": self._status(m)}
                ctx = self.context.build(state)
                if results is None:
                    results = self.ingestor.results_from_state(state, sorted(_KNOWN_BRAINS - {"HEROIC"}))
                summary = self.ingestor.ingest(m, ctx, results, self.ctl)
                self.ctl.advance(m, ctx)
                for kind, sev, subject, detail in self.coordination.sweep(m, False):
                    self._finding(m, kind, sev, subject, detail)
                result = self._result(m, ctx, "reconciled")
                m.last_ctx_sig = ctx.sig
                self.telemetry.count("reconciled")
            self._publish(state, m, result, progress_only=True)
            if isinstance(results, dict) and isinstance(results.get("HEROIC"), dict):
                results["HEROIC"]["progress"] = result      # the plan stays in ["result"]; where the mission stands is added
            return {"ok": True, "status": result["status"], "mission_state": m.state.value, "ingested": summary,
                    "decision": result["decision"]["decision"] if result.get("decision") else None}
        except Exception as exc:
            self.telemetry.error("reconcile", exc)
            return {"ok": False, "error": type(exc).__name__, "detail": str(exc)[:200]}
        finally:
            self.telemetry.observe("reconcile", mono_ns() - t0)

    # ================================================================== VALE interface
    def think(self, state: Any) -> Dict[str, Any]:
        if state is None:
            raise ValueError("HEROIC.think() requires a VALEBrainState")
        t0 = mono_ns()
        try:
            with self.lock:
                self._sweep()
                ctx = self.context.build(state)
                mid = str(getattr(state, "task_id", "") or "") or f"m-{self.telemetry.counters.get('missions', 0) + 1}"
                m = self.registry.get(mid)
                cache = "miss"
                changed = bool(m is not None and ctx.request and norm(ctx.request) != norm(m.request))
                if m is not None and (m.state in TERMINAL_MISSION or m.closed_ns) and changed:
                    self.registry.remove(mid)
                    m = None
                if m is None:
                    m = Mission(id=mid, request=ctx.request, media=ctx.media)
                    self._watch(state, m)
                    self.registry.put(m)
                    self.telemetry.count("missions")
                    self.ctl.plan(m, ctx)
                    self._relate(m)
                elif changed:
                    self.ctl.apply_update(m, ctx)
                elif ctx.sig != m.last_ctx_sig:
                    self.ctl.refresh(m, ctx)
                else:
                    cache = "hit"
                result = self._result(m, ctx, cache)
                m.last_ctx_sig = ctx.sig
            result["timing_ms"]["total"] = round((mono_ns() - t0) / 1e6, 4)
            self._publish(state, m, result)
        except Exception as exc:
            self.telemetry.error("think", exc)
            result = self._error_result(state, exc)
        finally:
            self.telemetry.observe("think", mono_ns() - t0)
        return result

    def _relate(self, m: Mission) -> None:
        rel = self.portfolio.related(m)
        m.related = [r["mission_id"] for r in rel]
        m.analysis["related"] = rel
        for r in rel:
            if r["relation"] == "DUPLICATE":
                self._finding(m, "DUPLICATE_MISSION", "INFO", r["mission_id"],
                              f"This request matches live mission {r['mission_id']}; reuse its results if they are fresh instead of repeating the work")

    def _publish(self, state: Any, m: Mission, result: Dict[str, Any], progress_only: bool = False) -> None:
        """Write the result into the shared state.

        heroic_result / heroic_status / heroic_mission / heroic_activation are the plan HEROIC hands to the other brains
        (ALPHA, LEGEND, MARCO read them before they run), so only planning writes them. What happens afterwards is
        published as heroic_progress / heroic_progress_status, which never changes what the other brains were given.
        """
        try:
            if not progress_only:
                state.set("heroic_status", result["status"])
                state.set("heroic_mission", result["mission"])
                state.set("heroic_result", result)
                state.set("heroic_activation", m.activation)
            state.set("heroic_progress", result)
            state.set("heroic_progress_status", result["status"])
            state.event("heroic_mission_state_updated", self.brain_name, payload={
                "mission_id": m.id, "mission_state": m.state.value,
                "plan_state": m.plan.state.value if m.plan else None,
                "decision": m.decision.decision.value if m.decision else None,
                "stage": "progress" if progress_only else "plan"})
        except Exception as exc:                      # publishing must never break planning
            self.telemetry.error("publish", exc)

    def _status(self, m: Mission) -> str:
        if m.state == MS.PAUSED:
            return "PLAN_BLOCKED"
        if m.state == MS.BLOCKED:
            return "NEEDS_INFORMATION" if m.decision and m.decision.decision == Decision.CLARIFY else "PLAN_BLOCKED"
        if m.state in (MS.ESCALATED, MS.COMPLETED, MS.FAILED, MS.CANCELLED):
            return m.state.value
        return "PLAN_READY" if m.state in (MS.READY, MS.EXECUTING, MS.VERIFYING, MS.REPLANNING) else "PLAN_DRAFT"

    def _analysis(self, m: Mission, ctx: Optional[Context]) -> Dict[str, Any]:
        """Risks, scenarios and alternatives for the plan as it now stands. Cached until something that matters changes."""
        sig = (f"{m.plan.id if m.plan else '-'}:{m.plan.version if m.plan else 0}|{m.state.value}|"
               f"{m.decision.decision.value if m.decision else ''}|{self.sufficiency.marker(m)}|{len(m.down)}")
        if m.analysis_sig == sig and "risk" in m.analysis:
            return m.analysis
        caps = self._capabilities(ctx, m)
        m.risks = self.risk.assess(m)
        m.analysis["risk"] = self.risk.summary(m.risks)
        m.analysis["scenarios"] = self.scenario_planner.scenarios(m, caps)
        m.analysis["alternatives"] = self.counterfactual.alternatives(m, caps)
        m.analysis_sig = sig
        return m.analysis

    def _provenance(self, m: Mission, limit: int = 40) -> List[Dict[str, Any]]:
        rows = sorted(m.provenance, key=lambda r: r[0])[-limit:]
        return [{"kind": k, "subject": s, "reason": r} for _, k, s, r in rows]

    def _result(self, m: Mission, ctx: Optional[Context], cache: str) -> Dict[str, Any]:
        rep = self.completion.evaluate(m)
        quality = self.quality.analyze(m)
        m.quality = quality
        self.monitor.check(m)
        for kind, sev, subject, detail in self.coordination.sweep(m, m.final_pass):
            self._finding(m, kind, sev, subject, detail)
        analysis = self._analysis(m, ctx)
        plan = m.plan
        primary = m.primary()
        started = any(t.state in (TS.RUNNING, TS.COMPLETED, TS.FAILED) for t in m.tasks.values())
        verified = any(e.status in ("VERIFIED", "REFUTED") for e in m.evidence)
        stage = "FINAL" if m.state in TERMINAL_MISSION else "DELIVERED" if m.closed_ns else "IN_PROGRESS" if started else "PLANNED"
        now = now_ns()
        out: Dict[str, Any] = {
            "brain": self.brain_name, "version": self.VERSION, "role": self.ROLE, "status": self._status(m),
            "planning_status": plan.state.value if plan else None, "task_id": m.id, "mission_id": m.id,
            "mission": m.to_dict(), "intent": m.intent.to_dict() if m.intent else None,
            "objective": primary.to_dict() if primary else None,
            "objectives": [o.to_dict() for o in m.objectives.values()],
            "tasks": [t.to_dict() for t in m.tasks.values()],
            "plan": plan.to_dict() if plan else None,
            "execution_plan": self.exec_plan.build(m) if plan else None,
            "activation": m.activation, "priority": m.priority.to_dict() if m.priority else None,
            "information": self.info.summary(m),
            "uncertainty": [u.to_dict() for u in m.uncertainties if not u.resolved],
            "evidence": [e.to_dict() for e in m.evidence], "conflicts": [c.to_dict() for c in m.conflicts],
            "decision": m.decision.to_dict() if m.decision else None, "limitations": rep.limitations,
            "response": self.response.build(m, rep), "findings": [f.to_dict() for f in m.findings],
            "quality": {k: quality[k] for k in ("process_score", "failed_checks", "outcome_flag")},
            "stage": stage, "planning_performed": plan is not None, "execution_performed": started,
            "verification_performed": verified, "planning_error": None,
            "timing_ms": {k: round(v, 4) for k, v in m.stage_ms.items()}, "cache": cache,
            # ---- added in 2.0 (every key above is unchanged, so existing readers keep working)
            "paused": m.state == MS.PAUSED, "closed": bool(m.closed_ns), "delivered": bool(m.delivered_ns),
            "answer_established": m.answer_established,
            "language": m.intent.language if m.intent else None, "flags": list(m.flags),
            "coordination": self.coordination.summary(m),
            "risk": analysis.get("risk"), "scenarios": analysis.get("scenarios"), "alternatives": analysis.get("alternatives"),
            "related": analysis.get("related", []),
            "schedule": {"due_in_s": round((m.due_ns - now) / 1e9, 1) if m.due_ns else None,
                         "overdue": bool(m.due_ns and now > m.due_ns and m.state not in TERMINAL_MISSION)},
            "provenance": self._provenance(m),
        }
        v = self.response.voice(m)
        if v:
            out["voice"] = v
        return out

    def _error_result(self, state: Any, exc: BaseException) -> Dict[str, Any]:
        return {"brain": self.brain_name, "version": self.VERSION, "role": self.ROLE, "status": "PLANNING_ERROR",
                "planning_status": None, "task_id": str(getattr(state, "task_id", "")), "mission": None,
                "objective": None, "tasks": [], "plan": None, "execution_plan": None,
                "planning_performed": False, "execution_performed": False, "verification_performed": False,
                "planning_error": f"{type(exc).__name__}: {str(exc)[:200]}"}

    # ================================================================== mission API
    def create_mission(self, request: str, mission_id: Optional[str] = None, parent_id: Optional[str] = None) -> Dict[str, Any]:
        t0 = mono_ns()
        try:
            with self.lock:
                ctx = self.context.from_text(request)
                mid = mission_id or f"m-{self.telemetry.counters.get('missions', 0) + 1}"
                old = self.registry.get(mid)
                if old is not None:
                    return {"ok": False, "error": "MISSION_EXISTS", "mission_id": mid}
                m = Mission(id=mid, request=ctx.request, parent_id=parent_id, media=ctx.media)
                self.registry.put(m)
                self.telemetry.count("missions")
                self.ctl.plan(m, ctx)
                if parent_id:
                    parent = self.registry.get(parent_id, touch=False)
                    if parent is not None and mid not in parent.children and len(parent.children) < self.cfg.max_children:
                        parent.children.append(mid)
                self._relate(m)
                return self._result(m, ctx, "miss")
        except Exception as exc:
            self.telemetry.error("create_mission", exc)
            return {"ok": False, "error": type(exc).__name__, "detail": str(exc)[:200]}
        finally:
            self.telemetry.observe("create_mission", mono_ns() - t0)

    def get_mission(self, mission_id: str) -> Optional[Mission]:
        return self.registry.get(mission_id, touch=False)

    def get_mission_state(self, task_id: str) -> Optional[Dict[str, Any]]:
        m = self.registry.get(task_id, touch=False)
        if m is not None:
            d = m.to_dict()
            d["tasks"] = [t.to_dict() for t in m.tasks.values()]
            d["plan"] = m.plan.to_dict() if m.plan else None
            return d
        return self.memory.recall(task_id)

    def _ok(self, m: Mission, **extra: Any) -> Dict[str, Any]:
        d = {"ok": True, "mission": m.summary(), "decision": m.decision.to_dict() if m.decision else None}
        d.update(extra)
        return d

    def _api(self, op: str, mission_id: str, fn: Callable[[Mission], Dict[str, Any]]) -> Dict[str, Any]:
        t0 = mono_ns()
        try:
            with self.lock:
                m = self.registry.get(mission_id)
                if m is None:
                    return {"ok": False, "error": "UNKNOWN_MISSION", "mission_id": mission_id}
                return fn(m)
        except Exception as exc:
            self.telemetry.error(op, exc)
            return {"ok": False, "error": type(exc).__name__, "detail": str(exc)[:200]}
        finally:
            self.telemetry.observe(op, mono_ns() - t0)

    # ---- handlers (used by the public methods and by receive_message) -----------
    def _h_task_started(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        t = m.find_task(str(p.get("task", "")))
        if t is None:
            return {"ok": False, "error": "UNKNOWN_TASK", "task": p.get("task")}
        if m.state in TERMINAL_MISSION:
            return {"ok": False, "error": "MISSION_FINISHED"}
        if m.state == MS.PAUSED:
            return {"ok": False, "error": "MISSION_PAUSED", "reason": m.pause_reason}
        if t.state != TS.READY:
            return {"ok": False, "error": "TASK_NOT_READY", "state": t.state.value, "blocked_by": list(t.blocked_by)}
        move_task(m, t, TS.RUNNING, f"started by {src or 'executor'}")
        self.coordination.activated(m, [t.target or src], now_ns())
        self.ctl.advance(m)
        return self._ok(m, task=t.to_dict())

    def _h_task_result(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        t = m.find_task(str(p.get("task", "")))
        if t is None:
            return {"ok": False, "error": "UNKNOWN_TASK", "task": p.get("task")}
        if m.state in TERMINAL_MISSION:
            return {"ok": False, "error": "MISSION_FINISHED"}
        if m.state == MS.PAUSED:
            return {"ok": False, "error": "MISSION_PAUSED", "reason": m.pause_reason}
        if t.state in (TS.PENDING, TS.BLOCKED):
            return {"ok": False, "error": "PREREQUISITES_INCOMPLETE", "blocked_by": list(t.blocked_by)}
        if t.state in (TS.COMPLETED, TS.SKIPPED, TS.CANCELLED):
            return {"ok": False, "error": "TASK_ALREADY_FINAL", "state": t.state.value}
        who = str(p.get("brain") or src or t.target or "")
        self.ctl.task_result(m, t, bool(p.get("success", True)), str(p.get("summary", "")), str(p.get("failure") or ""), who)
        self.coordination.reported(m, who or t.target, t.id, now_ns())
        self.ctl.advance(m)
        return self._ok(m, task=t.to_dict())

    def _h_info_update(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        try:
            st = InfoState(str(p.get("state", "")).upper())
        except ValueError:
            return {"ok": False, "error": "INVALID_STATE", "allowed": [s.value for s in InfoState]}
        ok, why = self.info.update(m, str(p.get("key", "")), st, str(p.get("source") or src), p.get("observed_at_ns"), str(p.get("note", "")))
        if not ok:
            return {"ok": False, "error": "UNKNOWN_REQUIREMENT", "detail": why}
        self.ctl.advance(m)
        return self._ok(m)

    def _h_verification(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        ok, why = self.ctl.verification(m, str(p.get("claim", "all")), p.get("verified"), str(p.get("source") or src),
                                        list(p.get("refs") or []), str(p.get("note", "")))
        if not ok:
            return {"ok": False, "error": "REJECTED", "detail": why}
        self.ctl.advance(m)
        return self._ok(m, status=why)

    def _h_brain_results(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        found = self.ctl.scan_results(m, p.get("results") or {})
        self.ctl.advance(m)
        return self._ok(m, conflicts_found=[c.to_dict() for c in found])

    def _h_conflict(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        c = self.conflicts.report(m, str(p.get("kind", "BRAIN_OUTPUT")), list(p.get("parties") or [src]), str(p.get("text", "")), str(p.get("cause", "UNKNOWN")))
        self.uncertainty._add(m, "CONFLICTING", f"conflict:{c.id}", "HIGH", c.text)
        self.ctl.advance(m)
        return self._ok(m, conflict=c.to_dict())

    def _h_resolve_conflict(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        cid, basis = str(p.get("id", "")), str(p.get("basis", ""))
        ok = self.conflicts.preserve(m, cid, basis) if p.get("preserve") else self.conflicts.resolve(m, cid, basis)
        if ok:
            self.uncertainty.resolve(m, next((u.id for u in m.uncertainties if u.source == f"conflict:{cid}"), ""), basis)
        self.ctl.advance(m)
        return self._ok(m) if ok else {"ok": False, "error": "UNKNOWN_CONFLICT"}

    def _mark_down(self, m: Mission, brain: str, reason: str, notify: bool = True) -> Dict[str, Any]:
        action = self.interrupts.classify(m, "BRAIN_UNAVAILABLE", {"brain": brain})
        if brain and brain not in m.down:
            m.down.append(brain)
        m.down_since[brain] = now_ns()
        self.coordination.unavailable(m, brain, reason)
        out: Dict[str, Any] = {}
        if action.replan:
            out = self.ctl.replan(m, f"{brain} is unavailable", self.context.from_text(m.request), self._capabilities(None, m))
        if notify:
            self.escalation.escalate(m, "OPERATIONAL", f"{brain} is unavailable: {reason or 'no reason given'}", "HIGH")
        self.ctl.advance(m)
        return {"replan": out, "affected_tasks": action.notes}

    def _h_brain_unavailable(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        brain = canon(p.get("brain", ""))
        return self._ok(m, **self._mark_down(m, brain, str(p.get("reason", ""))))

    def _h_brain_available(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        brain = canon(p.get("brain", ""))
        if brain in m.down:
            m.down.remove(brain)
            m.down_since.pop(brain, None)
            self.coordination.restored(m, brain)
            m.log("brain_restored", brain, str(p.get("reason", "reported available"))[:100])
            if m.intent is not None:
                self.ctl.replan(m, f"{brain} is available again", self.context.from_text(m.request), self._capabilities(None, m))
        self.ctl.advance(m)
        return self._ok(m)

    def _h_constraint(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        kind, value = str(p.get("kind", "")), str(p.get("value", ""))
        m.constraints.append((kind, value))
        action = self.interrupts.classify(m, "NEW_CONSTRAINT", {"kind": kind})
        urg = self.priority.urgency_for(kind, value)
        if urg is not None and m.priority is not None:
            m.priority.urgency = max(m.priority.urgency, urg)
            m.priority.level = self.priority.level_for(m.priority.importance, m.priority.urgency,
                                                       m.intent.mission_type if m.intent else "OTHER", bool(m.intent and m.intent.crisis))
            m.priority.reasons.append(f"{kind}:{value}")
            m.why("priority_assigned", m.priority.level, f"constraint {kind}:{value} raised the urgency")
        out: Dict[str, Any] = {}
        if action.replan and m.intent is not None:
            out = self.ctl.replan(m, f"new constraint {kind}", self.context.from_text(m.request), self._capabilities(None, m))
        self.priority.apply_to_tasks(m)
        self.ctl.advance(m)
        return self._ok(m, replan=out)

    def _h_priority(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        level = str(p.get("level", "")).upper()
        if level not in LEVELS or m.priority is None:
            return {"ok": False, "error": "INVALID_LEVEL", "allowed": list(LEVELS)}
        m.priority.level = level
        m.priority.reasons.append(f"changed_by:{src or 'api'}")
        m.why("priority_assigned", level, f"changed by {src or 'the API'}")
        self.priority.apply_to_tasks(m)
        m.touch()
        return self._ok(m)

    def _h_update_request(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        if m.state in TERMINAL_MISSION:
            return {"ok": False, "error": "MISSION_FINISHED"}
        ctx = self.context.from_text(str(p.get("text", "")))
        if not ctx.request:
            return {"ok": False, "error": "EMPTY_REQUEST"}
        if m.closed_ns:                                # a closed request cycle is reopened by a new request
            m.closed_ns, m.final_pass, m.delivered_ns, m.finalized_ns = 0, False, 0, 0
        out = self.ctl.apply_update(m, ctx)
        return self._ok(m, update=out)

    def _h_cancel(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        out = self.ctl.cancel(m, str(p.get("reason", "cancelled")))
        return self._ok(m) if out.get("ok") else out

    def _h_pause(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        out = self.ctl.pause(m, str(p.get("reason", "")))
        return self._ok(m, **out) if out.get("ok") else out

    def _h_resume(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        out = self.ctl.resume(m)
        return self._ok(m, **out) if out.get("ok") else out

    def _h_escalate(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        out = self.ctl.escalate(m, str(p.get("reason", "")), str(p.get("severity", "HIGH")).upper(), str(p.get("destination", "")))
        return self._ok(m, **out) if out.get("ok") else out

    def _h_resolve_escalation(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        return self._ok(m, **self.ctl.resolve_escalation(m, str(p.get("note", ""))))

    def _h_close(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        delivered = p.get("delivered")
        out = self.ctl.close_cycle(m, None, str(p.get("reason", "closed on request")),
                                   None if delivered is None else bool(delivered), p.get("answered"))
        return self._ok(m, **out) if out.get("ok") else out

    def _h_evaluate(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        self.ctl.advance(m)
        return self._ok(m, completion=self.completion.evaluate(m).to_dict())

    def _h_replan(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        if m.intent is None:
            return {"ok": False, "error": "NOTHING_TO_REPLAN"}
        out = self.ctl.replan(m, str(p.get("reason", "requested")), self.context.from_text(m.request), self._capabilities(None, m))
        self.ctl.advance(m)
        return self._ok(m, replan=out)

    def _h_status(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        return self._ok(m, tasks=[{"id": t.id, "key": t.key, "state": t.state.value, "target": t.target} for t in m.tasks.values()])

    def _h_explain(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        subject = str(p.get("subject", "")).lower()
        merged = sorted(list(m.provenance) + list(m.ledger), key=lambda r: r[0])
        rows = [{"at_ns": a, "kind": k, "subject": s, "reason": r} for a, k, s, r in merged
                if not subject or subject in s.lower() or subject in r.lower() or subject in k.lower()]
        return self._ok(m, explanation=rows[-80:])

    def _h_audit(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        return self._ok(m, audit=self.audit_mission(m))

    def _h_outcome(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        m.external_success = bool(p.get("success"))
        m.quality = self.quality.analyze(m)
        return self._ok(m, quality=m.quality)

    def _h_risk(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        return self._ok(m, risk=self._analysis(m, None).get("risk"))

    def _h_scenarios(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        return self._ok(m, scenarios=self._analysis(m, None).get("scenarios"))

    def _h_alternatives(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        return self._ok(m, alternatives=self._analysis(m, None).get("alternatives"))

    def _h_link(self, m: Mission, p: Dict[str, Any], src: str) -> Dict[str, Any]:
        return self._link(str(p.get("parent") or m.id), str(p.get("child") or ""))

    _COMMANDS = {
        "task_started": "_h_task_started", "task_result": "_h_task_result", "info_update": "_h_info_update",
        "verification_result": "_h_verification", "brain_results": "_h_brain_results", "conflict": "_h_conflict",
        "resolve_conflict": "_h_resolve_conflict", "brain_unavailable": "_h_brain_unavailable",
        "brain_available": "_h_brain_available", "constraint": "_h_constraint", "priority": "_h_priority",
        "update_request": "_h_update_request", "cancel": "_h_cancel", "pause": "_h_pause", "resume": "_h_resume",
        "escalate": "_h_escalate", "resolve_escalation": "_h_resolve_escalation", "close": "_h_close",
        "evaluate": "_h_evaluate", "replan": "_h_replan", "status": "_h_status", "explain": "_h_explain",
        "audit": "_h_audit", "outcome": "_h_outcome", "risk": "_h_risk", "scenarios": "_h_scenarios",
        "alternatives": "_h_alternatives", "link": "_h_link",
    }
    # commands that act on the shared state or on every live mission rather than on one mission
    _STATE_COMMANDS = ("reconcile", "delivery_observed", "supervisor_alert")

    def apply_event(self, mission_id: str, command: str, payload: Optional[Dict[str, Any]] = None, source: str = "") -> Dict[str, Any]:
        name = self._COMMANDS.get(str(command).lower())
        if name is None:
            return {"ok": False, "error": "UNKNOWN_COMMAND", "allowed": sorted(self._COMMANDS)}
        fn = getattr(self, name)
        return self._api(str(command).lower(), mission_id, lambda m: fn(m, payload or {}, source))

    # convenience wrappers
    def report_task_started(self, mission_id: str, task: str, source: str = "") -> Dict[str, Any]:
        return self.apply_event(mission_id, "task_started", {"task": task}, source)

    def report_task_result(self, mission_id: str, task: str, success: bool = True, summary: str = "",
                           failure: str = "", source: str = "") -> Dict[str, Any]:
        return self.apply_event(mission_id, "task_result", {"task": task, "success": success, "summary": summary, "failure": failure}, source)

    def report_information(self, mission_id: str, key: str, state: str, source: str = "", note: str = "") -> Dict[str, Any]:
        return self.apply_event(mission_id, "info_update", {"key": key, "state": state, "source": source, "note": note}, source)

    def report_verification(self, mission_id: str, claim: str, verified: Optional[bool], source: str, refs: Optional[List[str]] = None) -> Dict[str, Any]:
        return self.apply_event(mission_id, "verification_result", {"claim": claim, "verified": verified, "source": source, "refs": refs or []}, source)

    def report_brain_unavailable(self, mission_id: str, brain: str, reason: str = "") -> Dict[str, Any]:
        return self.apply_event(mission_id, "brain_unavailable", {"brain": brain, "reason": reason})

    def update_request(self, mission_id: str, text: str) -> Dict[str, Any]:
        return self.apply_event(mission_id, "update_request", {"text": text})

    def cancel_mission(self, mission_id: str, reason: str = "") -> Dict[str, Any]:
        return self.apply_event(mission_id, "cancel", {"reason": reason})

    def pause_mission(self, mission_id: str, reason: str = "") -> Dict[str, Any]:
        return self.apply_event(mission_id, "pause", {"reason": reason})

    def resume_mission(self, mission_id: str) -> Dict[str, Any]:
        return self.apply_event(mission_id, "resume")

    def escalate_mission(self, mission_id: str, reason: str, severity: str = "HIGH", destination: str = "") -> Dict[str, Any]:
        return self.apply_event(mission_id, "escalate", {"reason": reason, "severity": severity, "destination": destination})

    def resolve_escalation(self, mission_id: str, note: str = "") -> Dict[str, Any]:
        return self.apply_event(mission_id, "resolve_escalation", {"note": note})

    def close_mission(self, mission_id: str, delivered: Optional[bool] = True, answered: Optional[bool] = None, reason: str = "") -> Dict[str, Any]:
        return self.apply_event(mission_id, "close", {"delivered": delivered, "answered": answered, "reason": reason})

    def evaluate(self, mission_id: str) -> Dict[str, Any]:
        return self.apply_event(mission_id, "evaluate")

    def explain(self, mission_id: str, subject: str = "") -> Dict[str, Any]:
        return self.apply_event(mission_id, "explain", {"subject": subject})

    def audit(self, mission_id: str) -> Dict[str, Any]:
        return self.apply_event(mission_id, "audit")

    def risks(self, mission_id: str) -> Dict[str, Any]:
        return self.apply_event(mission_id, "risk")

    def scenarios(self, mission_id: str) -> Dict[str, Any]:
        return self.apply_event(mission_id, "scenarios")

    def alternatives(self, mission_id: str) -> Dict[str, Any]:
        return self.apply_event(mission_id, "alternatives")

    # ================================================================== portfolio: many missions at once
    def _link(self, parent_id: str, child_id: str) -> Dict[str, Any]:
        parent, child = self.registry.get(parent_id, touch=False), self.registry.get(child_id, touch=False)
        if parent is None or child is None:
            return {"ok": False, "error": "UNKNOWN_MISSION"}
        if parent.id == child.id:
            return {"ok": False, "error": "SELF_LINK"}
        up, seen = parent, set()
        while up is not None and up.id not in seen:    # a mission can never be its own ancestor
            if up.id == child.id:
                return {"ok": False, "error": "CIRCULAR_LINK"}
            seen.add(up.id)
            up = self.registry.get(up.parent_id, touch=False) if up.parent_id else None
        if child.id not in parent.children:
            if len(parent.children) >= self.cfg.max_children:
                return {"ok": False, "error": "TOO_MANY_CHILDREN", "limit": self.cfg.max_children}
            parent.children.append(child.id)
        child.parent_id = parent.id
        parent.why("missions_linked", child.id, f"{child.id} is a child mission of {parent.id}")
        return {"ok": True, "parent": parent.id, "child": child.id}

    def link_missions(self, parent_id: str, child_id: str) -> Dict[str, Any]:
        with self.lock:
            return self._link(parent_id, child_id)

    def schedule(self) -> List[Dict[str, Any]]:
        """Live missions in the order they deserve attention."""
        with self.lock:
            return self.portfolio.schedule(now_ns())

    def tick(self, limit: Optional[int] = None) -> Dict[str, Any]:
        """Continuous monitoring across live missions: answers delivered, information gone stale, deadlines missed,
        outages that expired, missions nobody touched. Safe to call at any time and as often as wanted."""
        t0 = mono_ns()
        try:
            with self.lock:
                now = now_ns()
                events: List[Dict[str, Any]] = [{"kind": "CLOSED", **c} for c in self._sweep()]
                live = self.registry.active()
                if limit:
                    live = live[-limit:]
                for m in live:
                    if m.closed_ns or m.state in TERMINAL_MISSION or m.state == MS.PAUSED:
                        continue
                    before_down = list(m.down)
                    self._prune_down(m)
                    before = {k: r.state for k, r in m.info.items()}
                    self.info.refresh(m, None)
                    changed = [k for k, r in m.info.items() if before.get(k) != r.state]
                    if changed or before_down != m.down:
                        self.ctl.advance(m)
                        events.append({"kind": "INFORMATION_CHANGED", "mission_id": m.id, "keys": changed})
                    if m.due_ns and now > m.due_ns:
                        if not any(f.kind == "DEADLINE_MISSED" for f in m.findings):
                            self._finding(m, "DEADLINE_MISSED", "WARNING", m.id, "The deadline the user gave has passed and the mission is not finished")
                            events.append({"kind": "DEADLINE_MISSED", "mission_id": m.id})
                    ref = m.state_ref
                    if (ref is None or ref() is None) and now - m.updated_ns > self.cfg.abandon_after_s * 1e9:
                        self.ctl.close_cycle(m, None, "abandoned: nothing touched it", None)
                        events.append({"kind": "ABANDONED", "mission_id": m.id})
                self._last_tick_ns = now
                return {"ok": True, "checked": len(live), "events": events}
        except Exception as exc:
            self.telemetry.error("tick", exc)
            return {"ok": False, "error": type(exc).__name__, "detail": str(exc)[:200]}
        finally:
            self.telemetry.observe("tick", mono_ns() - t0)

    def related(self, mission_id: str) -> List[Dict[str, Any]]:
        with self.lock:
            m = self.registry.get(mission_id, touch=False)
            return self.portfolio.related(m) if m is not None else []

    # ================================================================== messages from other brains
    def _on_supervisor_alert(self, payload: Dict[str, Any], source: str) -> Dict[str, Any]:
        """SUPERVISOR reported an incident. Missions that depend on the affected component must plan without it, wait, or say so."""
        inc = payload.get("incident") if isinstance(payload.get("incident"), dict) else {}
        comp, sig = canon(inc.get("component", "")), str(inc.get("signature", "")).lower()
        itype, sev = str(inc.get("type", "")).upper(), str(inc.get("severity", "")).upper()
        applied: List[Dict[str, Any]] = []
        with self.lock:
            live = [m for m in self.registry.active() if m.state != MS.PAUSED]
            if comp in _KNOWN_BRAINS and itype == "HEALTH" and (sig in _DOWN_SIGNATURES or sev in ("HIGH", "CRITICAL")):
                for m in live:
                    if any(canon(t.target) == comp and t.state not in DONE_TASK and t.state != TS.CANCELLED for t in m.tasks.values()):
                        self._mark_down(m, comp, str(inc.get("summary", "reported by SUPERVISOR")), notify=False)
                        applied.append({"mission_id": m.id, "action": "BRAIN_MARKED_DOWN", "brain": comp})
            elif comp in _KNOWN_BRAINS and itype == "TIMEOUT":
                for m in live:
                    if any(canon(t.target) == comp and t.state not in DONE_TASK for t in m.tasks.values()):
                        self._finding(m, "SLOW_PARTICIPANT", "INFO", comp, f"SUPERVISOR reports {comp} is responding slowly; timing is uncertain")
                        applied.append({"mission_id": m.id, "action": "SLOW_NOTED", "brain": comp})
            elif itype == "DATA_INTEGRITY" or sig in _DATA_SIGNATURES:
                state = InfoState.STALE if sig in ("stale_feed", "stale_data") else InfoState.UNAVAILABLE
                for m in live:
                    keys = [r.key for r in m.info.values() if r.resolvable == "TOOL" and
                            (r.state in _AVAILABLE if state == InfoState.STALE else r.state in OPEN_INFO and r.state != InfoState.UNAVAILABLE)]
                    for k in keys:
                        self.info.update(m, k, state, "SUPERVISOR", note=str(inc.get("summary", ""))[:120])
                    if keys:
                        self.ctl.advance(m)
                        applied.append({"mission_id": m.id, "action": f"INFORMATION_{state.value}", "keys": keys})
            self.telemetry.count("supervisor_alerts")
        return {"ok": True, "incident": inc.get("id"), "applied": applied, "missions_affected": len({a["mission_id"] for a in applied})}

    def receive_message(self, message: str, state: Any, source_brain: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        payload = payload if isinstance(payload, dict) else {}
        cmd = str(payload.get("type") or payload.get("command") or "").lower()
        mid = str(payload.get("mission_id") or getattr(state, "task_id", "") or "")
        base: Dict[str, Any] = {"brain": self.brain_name, "received": True, "from": source_brain, "message": message,
                                "command": cmd or None}
        t0 = mono_ns()
        try:
            if not cmd:
                return {**base, "ok": True, "note": "message recorded; no command was given"}
            if cmd == "supervisor_alert":
                return {**base, **self._on_supervisor_alert(payload, str(source_brain or ""))}
            if cmd == "reconcile":
                return {**base, **self.reconcile(state, payload.get("results"))}
            if cmd == "delivery_observed":
                return {**base, **self.observe_delivery(state)}
            return {**base, **self.apply_event(mid, cmd, payload, str(source_brain or ""))}
        except Exception as exc:
            self.telemetry.error("receive_message", exc)
            return {**base, "ok": False, "error": type(exc).__name__, "detail": str(exc)[:200]}
        finally:
            self.telemetry.observe("receive_message", mono_ns() - t0)

    # ================================================================== audit, health, identity
    def audit_mission(self, m: Mission) -> Dict[str, Any]:
        """Check a mission against HEROIC's own engineering rules. Returns the violations found."""
        v: List[str] = []
        tasks = list(m.tasks.values())
        for r in m.info.values():
            if r.state in _AVAILABLE and not r.source:
                v.append(f"fabricated_information: '{r.key}' is marked available with no source")
        if m.intent and m.intent.hypotheses and not any(t.key == "challenge_hypothesis" for t in tasks):
            v.append("blind_agreement: a user belief has no task that tests it")
        if m.state == MS.COMPLETED and any(t.mandatory and t.state not in DONE_TASK for t in tasks):
            v.append("premature_completion: mandatory work is not done")
        if m.state == MS.COMPLETED and any(r.state in OPEN_INFO and r.gap.value == "CRITICAL" for r in m.info.values()):
            v.append("forced_conclusion: the mission completed with a critical information gap open")
        for c in m.conflicts:
            if c.status == "RESOLVED" and not (c.resolution or "").strip():
                v.append(f"artificial_balance: conflict {c.id} was closed with no stated basis")
        lim = " ".join(collect_limitations(m)).lower()
        for r in m.info.values():
            if r.state in OPEN_INFO and r.gap.value in ("CRITICAL", "MATERIAL") and r.text.lower() not in lim:
                v.append(f"hidden_uncertainty: '{r.key}' gap is not in the limitations")
        if m.plan is not None and m.plan.issues:
            v.append("invalid_dependencies: " + "; ".join(m.plan.issues[:3]))
        for t in tasks:
            if t.observed:
                continue                               # observed in the real pipeline; recorded as such, not a planning fault
            if t.state in (TS.RUNNING, TS.COMPLETED) and any(m.tasks[d].state not in DONE_TASK for d in t.deps if d in m.tasks):
                v.append(f"invalid_readiness: {t.id} ran before its prerequisites")
            if t.state in (TS.RUNNING, TS.COMPLETED) and any(
                    (m.info.get(k) is not None and m.info[k].state not in _AVAILABLE) for k in t.needs):
                v.append(f"unauthorised_execution: {t.id} ran without its required information")
            if t.state == TS.COMPLETED and not t.started_ns and not t.preserved:
                v.append(f"unsupported_execution_claim: {t.id} is completed but was never started")
        for t in tasks:
            if t.target == "HEROIC":
                v.append(f"role_confusion: {t.id} is assigned to HEROIC")
        if m.replans > self.cfg.max_replans:
            v.append("uncontrolled_replanning")
        live = {o.id for o in m.objectives.values() if o.status != "DROPPED"}
        for t in tasks:
            if t.state not in (TS.CANCELLED, TS.SKIPPED) and live and not (set(t.serves) & live):
                v.append(f"objective_drift: {t.id} serves no live objective")
        tgt = {t.target for t in tasks if t.target}
        for b in m.activation.get("required_brains", []):
            if b not in tgt and b != "ALPHA":
                v.append(f"unnecessary_activation: {b}")
        if m.intent and m.intent.flags and not any(f.kind == "EMBEDDED_COMMAND_IGNORED" for f in m.findings):
            v.append("blind_agreement: an embedded command was not recorded as ignored")
        return {"ok": not v, "violations": v, "rules_checked": 12}

    def health(self) -> Dict[str, Any]:
        return build_health(self)

    def contract(self) -> Dict[str, Any]:
        return build_contract(self)

    def learning_signals(self) -> Dict[str, Any]:
        return self.evolution.signals()

    def status(self) -> Dict[str, Any]:
        h = self.health()
        return {"brain": self.brain_name, "version": self.VERSION, "status": h["status"], "ready": h["ready"],
                "missions_live": h["missions"]["live"], "think_p50_ms": h["latency"]["think"]["p50_ms"],
                "think_p95_ms": h["latency"]["think"]["p95_ms"]}

    def reset(self) -> Dict[str, Any]:
        with self.lock:
            n = self.registry.clear()
            self._watched.clear()
            self._caps_cache.clear()
            self.intent._cached.cache_clear()
        return {"ok": True, "missions_cleared": n}

    def identity(self) -> Dict[str, Any]:
        base = super().identity()
        base.update({
            "version": self.VERSION, "role": self.ROLE, "architecture_stage": self.ARCHITECTURE_STAGE,
            "central_question": "WHAT ACTUALLY NEEDS TO BE ACCOMPLISHED?",
            "principle": "Never optimise for producing an answer. Optimise for the best justified outcome.",
            "engines": ["mission_controller", "intent", "objectives", "context", "information", "capabilities", "task_planner",
                        "dependency_planner", "priority", "coordination", "evidence", "uncertainty", "conflict", "sufficiency",
                        "decision_quality", "execution_plan", "monitor", "replanner", "interrupts", "completion", "escalation",
                        "response", "mission_memory", "evolution_interface", "health_contract", "results", "risk", "scenarios",
                        "counterfactual", "portfolio"],
            "rules": list(self.RULES), "executes_tasks": False, "writes_user_text": self.cfg.speak,
            "limits": {"max_missions": self.cfg.max_missions, "max_tasks": self.cfg.max_tasks,
                       "max_replans": self.cfg.max_replans, "max_rounds": self.cfg.max_rounds}})
        return base
