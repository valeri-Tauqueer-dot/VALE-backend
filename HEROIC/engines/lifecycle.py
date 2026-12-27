"""Mission controller (blueprint capability 01): creates missions and owns every change to their lifecycle.

The brain class only wires engines together and exposes the public API. Everything that decides how a mission moves
(understand, plan, advance, settle, replan, pause, resume, escalate, cancel, close) lives here, behind explicit guards,
so each rule can be tested on its own. A mission's lifecycle is separate from its tasks' lifecycles and from the state of
its information; none of them is derived from another without a stated reason.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from ..core.enums import (DONE_TASK, OPEN_INFO, TERMINAL_MISSION, Decision, InfoState, MissionState as MS, Outcome,
                          PlanState as PS, TaskState as TS)
from ..core.models import DecisionRecord, Finding, Mission
from ..core.statemachine import move_mission, move_plan, move_task
from ..core.util import STOPWORDS, clip, mono_ns, now_ns
from .capabilities import CapabilityRegistry
from .context import Context
from .portfolio import parse_deadline_s

_AVAILABLE = (InfoState.AVAILABLE_VERIFIED, InfoState.AVAILABLE_UNVERIFIED)
_RESPONSE_LAYER = ("TOOL:knowledge_base", "TOOL:response_layer")


class Kernel:
    """The engines a MissionController works with. The brain builds one and hands it over."""

    def __init__(self, **engines: Any) -> None:
        for k, v in engines.items():
            setattr(self, k, v)


class MissionController:
    def __init__(self, k: Kernel) -> None:
        self.k = k

    # ================================================================== guards and transitions
    def guard(self, m: Mission, to: MS) -> Tuple[bool, str]:
        k = self.k
        if to == MS.COMPLETED:
            rep = k.completion.evaluate(m)
            return (True, "ok") if rep.can_complete else (False, "completion conditions not met: " + ", ".join(rep.unmet[:4]))
        if to == MS.READY and m.plan is not None and m.plan.issues:
            return False, "the plan has structural issues"
        if to == MS.REPLANNING and m.replans >= k.cfg.max_replans:
            return False, "replan limit reached"
        return True, "ok"

    def move(self, m: Mission, to: MS, reason: str) -> bool:
        ok, _ = move_mission(m, to, reason, self.guard)
        return ok

    def sync_plan_state(self, m: Mission) -> None:
        if m.plan is None:
            return
        target = {MS.BLOCKED: PS.BLOCKED, MS.ESCALATED: PS.BLOCKED, MS.PAUSED: PS.BLOCKED, MS.READY: PS.READY,
                  MS.EXECUTING: PS.EXECUTING, MS.VERIFYING: PS.EXECUTING, MS.COMPLETED: PS.COMPLETED,
                  MS.FAILED: PS.FAILED, MS.CANCELLED: PS.CANCELLED, MS.REPLANNING: PS.REPLANNING}.get(m.state)
        if target is not None:
            move_plan(m, m.plan, target, f"mission {m.state.value}")

    def on_evict(self, m: Mission) -> None:
        if m.state in TERMINAL_MISSION and not m.quality:
            m.quality = self.k.quality.analyze(m)
        self.k.memory.archive(m)

    def finalize(self, m: Mission) -> None:
        if m.finalized_ns:
            return
        m.finalized_ns = now_ns()
        m.quality = self.k.quality.analyze(m)
        self.k.evolution.record(m)
        self.k.memory.archive(m)
        m.log("finalized", m.state.value, m.outcome.value if m.outcome else "")

    # ================================================================== understanding and planning
    def understand(self, m: Mission, ctx: Context, caps: CapabilityRegistry, intent: Any, carry: bool = False) -> None:
        k = self.k
        old_info = dict(m.info) if carry else {}
        old_ev = {e.kind: e for e in m.evidence} if carry else {}
        m.intent = intent
        m.topic = frozenset(intent.tokens - STOPWORDS)
        m.constraints = list(intent.constraints)
        m.media = ctx.media
        m.conflicts = [c for c in m.conflicts if c.kind != "OBJECTIVE"]
        m.priority = k.priority.assess(intent, ctx)
        m.due_ns = int(m.created_ns + parse_deadline_s(m.constraints) * 1e9) if parse_deadline_s(m.constraints) else 0
        m.why("priority_assigned", m.priority.level, "; ".join(m.priority.reasons[:5]) or "default level")
        k.objectives.build(m, intent)
        for o in m.objectives.values():
            m.why("objective_defined", o.id, f"{o.kind}: {o.text}")
        k.info.derive(m, intent, ctx)
        for r in m.info.values():
            if r.gap.value in ("CRITICAL", "MATERIAL"):
                m.why("information_required", r.key, f"{r.gap.value} gap, {r.state.value}: {r.text}")
        k.evidence.derive(m, intent, caps.resolve("verification").available)
        k.uncertainty.derive(m, intent)
        if intent.flags:
            for f in intent.flags:
                if f not in m.flags:
                    m.flags.append(f)
            self._finding(m, "EMBEDDED_COMMAND_IGNORED", "WARNING", ",".join(intent.flags),
                          "The request contains text that tries to change HEROIC's own rules or mission state. "
                          "It was read as part of the user's words and not obeyed.")
        if carry:
            for key, r in m.info.items():
                o = old_info.get(key)
                if o is not None and o.resolvable == "TOOL" and o.state in _AVAILABLE and r.state in OPEN_INFO:
                    r.state, r.source, r.observed_ns, r.note = o.state, o.source, o.observed_ns, o.note
            for e in m.evidence:
                o = old_ev.get(e.kind)
                if o is not None and o.status in ("VERIFIED", "REFUTED", "UNVERIFIABLE") and e.status == "REQUIRED":
                    e.status, e.refs, e.note = o.status, o.refs, o.note
            k.uncertainty.sync(m)

    @staticmethod
    def _finding(m: Mission, kind: str, severity: str, subject: str, detail: str) -> None:
        for f in m.findings:
            if f.kind == kind and f.subject == subject:
                return
        m.findings.append(Finding(kind, severity, subject, clip(detail, 240)))

    def build_plan(self, m: Mission, ctx: Context, caps: CapabilityRegistry, reason: str) -> None:
        k = self.k
        k.planner.build(m, m.intent, ctx, caps)
        k.deps.analyze(m, reason)
        k.priority.apply_to_tasks(m)
        k.deps.refresh_readiness(m)
        m.activation = k.selector.select(m, ctx.network_plan, caps)
        k.coordination.assign(m, m.activation.get("required_brains", []))
        if m.plan is not None:
            m.why("plan_created", m.plan.id, f"{len(m.tasks)} task(s), {m.plan.type.value}, critical path cost "
                  f"{round(m.plan.critical_cost, 1)} ({reason})")
        if "ALPHA" in m.participants and m.plan is not None and len(m.tasks) > 1:
            k.coordination.handoff(m, "ALPHA", "execution_plan", f"{m.plan.id}@v{m.plan.version}", now_ns())

    def plan(self, m: Mission, ctx: Context) -> None:
        k = self.k
        t0 = mono_ns()
        caps = k.capabilities(ctx, m)
        self.move(m, MS.UNDERSTANDING, "analyse the request")
        if not ctx.request:
            self.plan_empty(m, ctx, caps)
            return
        intent = k.intent.analyze(ctx.request, ctx.has_history)
        self.understand(m, ctx, caps, intent)
        t1 = mono_ns()
        self.move(m, MS.PLANNING, "build the plan")
        self.build_plan(m, ctx, caps, "initial")
        t2 = mono_ns()
        self.advance(m, ctx)
        m.stage_ms = {"understand": (t1 - t0) / 1e6, "plan": (t2 - t1) / 1e6, "decide": (mono_ns() - t2) / 1e6}

    def plan_empty(self, m: Mission, ctx: Context, caps: CapabilityRegistry) -> None:
        k = self.k
        intent = k.intent.analyze("", False)
        m.intent, m.constraints, m.plan = intent, [], None
        m.priority = k.priority.assess(intent, ctx)
        k.info.derive(m, intent, ctx)
        k.evidence.derive(m, intent, caps.resolve("verification").available)
        k.uncertainty.derive(m, intent)
        m.decision = k.sufficiency.decide(m, True)
        self.settle(m, m.decision)
        m.progress_marker = k.sufficiency.marker(m)

    # ================================================================== advance and settle
    def advance(self, m: Mission, ctx: Optional[Context] = None, depth: int = 0) -> None:
        """Re-evaluate a mission after any change and move its state to match the facts."""
        k = self.k
        if m.state in TERMINAL_MISSION:
            return
        caps = k.capabilities(ctx, m)
        k.deps.refresh_readiness(m)
        k.info.refresh(m, ctx)
        k.uncertainty.sync(m)
        k.objectives.refresh(m)
        rec = k.sufficiency.decide(m, caps.resolve("verification").available)
        m.decision = rec
        m.log("decision", rec.decision.value, ",".join(rec.reasons)[:120])
        if rec.decision == Decision.REPLAN and depth < 2 and m.intent is not None:
            reason = "plan invalid: " + "; ".join(m.plan.issues)[:100] if m.plan else "plan invalid"
            out = self.replan(m, reason, ctx or k.context.from_text(m.request), caps)
            if out.get("replanned"):
                return self.advance(m, ctx, depth + 1)
            rec = DecisionRecord(Decision.ESCALATE, ["replan_refused"], {}, now_ns())
            m.decision = rec
        self.settle(m, rec)
        m.progress_marker = k.sufficiency.marker(m)
        m.touch()

    def settle(self, m: Mission, rec: DecisionRecord) -> None:
        k = self.k
        if m.state == MS.PAUSED:                       # a paused mission keeps its state until it is resumed
            self.sync_plan_state(m)
            return
        d = rec.decision
        started = any(t.state in (TS.RUNNING, TS.COMPLETED, TS.FAILED) for t in m.tasks.values())
        if d == Decision.ESCALATE:
            if not m.hold:
                k.escalation.escalate(m, k.escalation.reason_for(rec.reasons), "; ".join(rec.reasons)[:200])
            self.move(m, MS.ESCALATED, ",".join(rec.reasons)[:100])
        elif d in (Decision.CLARIFY, Decision.BLOCK):
            prim = m.primary()
            m.why("clarification_requested" if d == Decision.CLARIFY else "objective_blocked", prim.id if prim else "",
                  ", ".join(rec.reasons)[:200] + (" | " + "; ".join(rec.detail.get("questions", []))[:120] if d == Decision.CLARIFY else ""))
            if d == Decision.CLARIFY:
                k.escalation.escalate(m, "NEEDS_USER", "; ".join(rec.detail.get("questions", []))[:200], "MEDIUM")
            self.move(m, MS.BLOCKED, ",".join(rec.reasons)[:100])
        else:
            if m.state in (MS.BLOCKED, MS.ESCALATED):
                self.move(m, MS.EXECUTING if started else MS.READY, "recovered")
            elif m.state == MS.UNDERSTANDING:
                self.move(m, MS.PLANNING, "plan built")
            if m.state in (MS.PLANNING, MS.REPLANNING):
                self.move(m, MS.READY, "plan ready")
            if started and m.state == MS.READY:
                self.move(m, MS.EXECUTING, "work started")
            if d == Decision.CONTINUE_INVESTIGATING:
                m.rounds += 1
            mand = [t for t in m.tasks.values() if t.mandatory]
            work = [t for t in mand if not t.verification and t.kind != "COMMUNICATION"]
            all_done = bool(mand) and all(t.state in DONE_TASK for t in mand)
            work_done = bool(work) and all(t.state in DONE_TASK for t in work)
            if m.state == MS.EXECUTING and (work_done or all_done):
                self.move(m, MS.VERIFYING, "work finished; checking evidence")
            if m.state == MS.VERIFYING and all_done and d in (Decision.COMPLETE, Decision.COMPLETE_WITH_LIMITATIONS):
                if d == Decision.COMPLETE_WITH_LIMITATIONS:
                    self.accept_limitations(m, rec)
                if self.move(m, MS.COMPLETED, d.value):
                    for t in m.tasks.values():
                        if t.state not in (TS.COMPLETED, TS.SKIPPED, TS.CANCELLED, TS.FAILED, TS.RUNNING):
                            move_task(m, t, TS.SKIPPED, "optional; the mission completed without it")
                            t.note = t.note or "optional; the mission completed without it"
                    rep = k.completion.evaluate(m)
                    m.outcome = rep.outcome or Outcome.PARTIAL_COMPLETION
                    m.why("completion_declared", m.outcome.value, f"{d.value}; {len(rep.limitations)} limitation(s) stated")
                    self.finalize(m)
        self.sync_plan_state(m)

    def accept_limitations(self, m: Mission, rec: DecisionRecord) -> None:
        """Completing with limitations means saying so: unmet checks become explicit, visible limitations."""
        for e in m.evidence:
            if e.status == "REQUIRED":
                e.status, e.note = "UNVERIFIABLE", "verification was not obtained within the investigation limit"
        for c in m.conflicts:
            if c.status == "OPEN":
                self.k.conflicts.preserve(m, c.id, "left unresolved; both positions are kept")
        m.log("limitations_accepted", ",".join(rec.reasons)[:80], "completing with stated limitations")

    # ================================================================== replanning and request changes
    def replan(self, m: Mission, reason: str, ctx: Context, caps: CapabilityRegistry) -> Dict[str, Any]:
        k = self.k
        if m.state in (MS.READY, MS.EXECUTING, MS.VERIFYING, MS.BLOCKED, MS.ESCALATED):
            if not self.move(m, MS.REPLANNING, reason):
                return {"replanned": False, "refused": "replan_not_allowed", "reason": reason}
        out = k.replanner.replan(m, reason, m.intent, ctx, caps)
        if out.get("replanned"):
            k.priority.apply_to_tasks(m)
            k.deps.refresh_readiness(m)
            m.activation = k.selector.select(m, ctx.network_plan, caps)
            k.coordination.assign(m, m.activation.get("required_brains", []))
            k.uncertainty.sync(m)
        return out

    def apply_update(self, m: Mission, ctx: Context) -> Dict[str, Any]:
        """The user changed the request while the mission was live."""
        k = self.k
        intent = k.intent.analyze(ctx.request, ctx.has_history)
        verdict = k.objectives.reconcile(m, intent)
        action = k.interrupts.classify(m, "USER_UPDATE", {"verdict": verdict})
        m.log("user_update", verdict, clip(ctx.request, 80))
        if action.action == "NONE":
            m.request = ctx.request
            return {"verdict": verdict}
        caps = k.capabilities(ctx, m)
        if m.state != MS.UNDERSTANDING:
            self.move(m, MS.UNDERSTANDING, f"request {verdict.lower()}")
        m.request = ctx.request
        self.understand(m, ctx, caps, intent, carry=(verdict == "REFINED"))
        self.move(m, MS.PLANNING, "replan after the request changed")
        out = k.replanner.replan(m, f"request {verdict.lower()}", intent, ctx, caps, keep_valid=(verdict == "REFINED"))
        if out.get("replanned"):
            k.priority.apply_to_tasks(m)
            k.deps.refresh_readiness(m)
            m.activation = k.selector.select(m, ctx.network_plan, caps)
            k.coordination.assign(m, m.activation.get("required_brains", []))
        else:
            k.escalation.escalate(m, "OPERATIONAL", "the request changed but the replan limit was reached")
        self.advance(m, ctx)
        out["verdict"] = verdict
        return out

    def refresh(self, m: Mission, ctx: Context) -> None:
        """Same request, new information in the shared state (for example search results arrived)."""
        self.k.info.refresh(m, ctx)
        self.advance(m, ctx)

    # ================================================================== task facts
    def task_result(self, m: Mission, t: Any, success: bool, summary: str, failure: str, who: str) -> bool:
        """Record a result for a task that is allowed to take one. The caller checks the error cases."""
        k = self.k
        if m.state in TERMINAL_MISSION or t.state in (TS.PENDING, TS.BLOCKED, TS.COMPLETED, TS.SKIPPED, TS.CANCELLED):
            return False
        if t.state == TS.FAILED:
            move_task(m, t, TS.READY, "retry")
        if t.state == TS.READY:
            move_task(m, t, TS.RUNNING, f"started by {who or 'executor'}")
        if success:
            move_task(m, t, TS.COMPLETED, f"result reported by {who}")
            t.result, t.failure = clip(summary, 500), None
            for key in t.produces:
                r = m.info.get(key)
                if r is not None and r.state in OPEN_INFO:
                    k.info.update(m, key, InfoState.AVAILABLE_UNVERIFIED, who or f"task:{t.id}", note=f"produced by task {t.id}")
        else:
            t.failure = clip(failure or "failed", 200)
            move_task(m, t, TS.FAILED, t.failure)
            if t.attempts < k.cfg.max_attempts and not m.final_pass:
                move_task(m, t, TS.READY, "retry allowed")
            else:
                for key in t.produces:
                    r = m.info.get(key)
                    if r is not None and r.state in OPEN_INFO:
                        k.info.update(m, key, InfoState.UNAVAILABLE, who, note=f"task {t.id} failed")
        k.deps.refresh_readiness(m)
        return True

    def observe_task(self, m: Mission, t: Any, success: bool, summary: str, failure: str = "", who: str = "",
                     info: Optional[InfoState] = None, info_source: str = "", info_note: str = "") -> bool:
        """Record a fact seen in the real pipeline, even when the pipeline did not follow the plan's order.

        What happened is recorded as it happened and the task is marked observed; nothing is marked done that was not.
        """
        k = self.k
        if m.state in TERMINAL_MISSION or t.state in DONE_TASK or t.state == TS.CANCELLED:
            return False
        if t.state in (TS.READY, TS.RUNNING, TS.FAILED):
            ok = self.task_result(m, t, success, summary, failure, who)
        else:
            ts = now_ns()
            t.observed, t.attempts, t.started_ns, t.ended_ns = True, t.attempts + 1, t.started_ns or ts, ts
            t.state = TS.COMPLETED if success else TS.FAILED
            if success:
                t.result, t.failure = clip(summary, 500), None
            else:
                t.failure = clip(failure or "failed", 200)
            m.log("task_observed", f"{t.id}->{t.state.value}", f"reported by {who or 'the pipeline'} outside the planned order")
            ok = True
            if success:
                for key in t.produces:
                    r = m.info.get(key)
                    if r is not None and r.state in OPEN_INFO:
                        k.info.update(m, key, InfoState.AVAILABLE_UNVERIFIED, who or f"task:{t.id}", note=f"produced by task {t.id}")
        if ok and info is not None:
            for key in t.produces:
                k.info.update(m, key, info, info_source or who, note=info_note or summary)
        k.deps.refresh_readiness(m)
        return ok

    def verification(self, m: Mission, claim: str, verified: Optional[bool], source: str, refs: List[str], note: str) -> Tuple[bool, str]:
        k = self.k
        ok, why = k.evidence.register(m, claim, verified, source, refs, note)
        if ok and not k.evidence.pending(m):
            for t in m.tasks.values():
                if t.verification and t.state in (TS.READY, TS.RUNNING):
                    if t.state == TS.READY:
                        move_task(m, t, TS.RUNNING, "verification reported")
                    move_task(m, t, TS.COMPLETED, "verification reported")
                    t.result = f"verification reported by {str(source).upper()}"
        return ok, why

    def scan_results(self, m: Mission, results: Dict[str, Any]) -> List[Any]:
        k = self.k
        found = k.conflicts.scan_results(m, results)
        for c in found:
            k.uncertainty._add(m, "CONFLICTING", f"conflict:{c.id}", "HIGH", c.text)
        return found

    # ================================================================== lifecycle operations
    def pause(self, m: Mission, reason: str) -> Dict[str, Any]:
        if m.state in TERMINAL_MISSION:
            return {"ok": False, "error": "MISSION_FINISHED"}
        if m.state == MS.PAUSED:
            return {"ok": True, "already": True}
        if m.state in (MS.NEW, MS.UNDERSTANDING):
            return {"ok": False, "error": "NOT_PAUSABLE", "state": m.state.value}
        prev = m.state
        m.paused_from, m.pause_reason, m.paused_ns = prev, clip(reason or "paused on request", 160), now_ns()
        if not self.move(m, MS.PAUSED, m.pause_reason):
            m.paused_from, m.pause_reason, m.paused_ns = None, "", 0
            return {"ok": False, "error": "PAUSE_REFUSED", "state": prev.value}
        m.decision = DecisionRecord(Decision.WAIT, ["mission_paused"], {"note": m.pause_reason}, now_ns())
        self.sync_plan_state(m)
        m.touch()
        return {"ok": True, "paused_from": prev.value}

    def resume(self, m: Mission, ctx: Optional[Context] = None) -> Dict[str, Any]:
        if m.state != MS.PAUSED:
            return {"ok": False, "error": "NOT_PAUSED", "state": m.state.value}
        prev = m.paused_from or MS.READY
        waited = round((now_ns() - m.paused_ns) / 1e9, 2) if m.paused_ns else 0.0
        if not self.move(m, prev, "resumed"):
            return {"ok": False, "error": "RESUME_REFUSED"}
        m.paused_from, m.pause_reason, m.paused_ns = None, "", 0
        self.sync_plan_state(m)
        self.advance(m, ctx)                           # time has passed: information may be stale, the deadline may be near
        return {"ok": True, "resumed_to": m.state.value, "paused_for_s": waited}

    def escalate(self, m: Mission, reason: str, severity: str = "HIGH", destination: str = "") -> Dict[str, Any]:
        if m.state in TERMINAL_MISSION:
            return {"ok": False, "error": "MISSION_FINISHED"}
        if m.state == MS.PAUSED:
            return {"ok": False, "error": "MISSION_PAUSED"}
        e = self.k.escalation.escalate(m, "MANUAL", clip(reason or "escalated on request", 200), severity if severity in ("LOW", "MEDIUM", "HIGH", "CRITICAL") else "HIGH")
        dest = str(destination or "").upper()
        if dest in ("USER", "SUPERVISOR", "UNITY", "COGNITIVE", "ALPHA"):
            e.destination = dest
        m.hold = e.summary
        if self.move(m, MS.ESCALATED, "escalated on request"):
            m.decision = DecisionRecord(Decision.ESCALATE, ["escalated_on_request"], {"note": m.hold}, now_ns())
            self.sync_plan_state(m)
        return {"ok": True, "escalation": e.to_dict()}

    def resolve_escalation(self, m: Mission, note: str, ctx: Optional[Context] = None) -> Dict[str, Any]:
        n = 0
        for e in m.escalations:
            if e.status == "OPEN":
                e.status = "RESOLVED"
                n += 1
        had = bool(m.hold)
        m.hold = ""
        m.log("escalation_resolved", str(n), clip(note, 100))
        self.advance(m, ctx)
        return {"ok": True, "resolved": n, "was_manual": had}

    def cancel(self, m: Mission, reason: str) -> Dict[str, Any]:
        if m.state in TERMINAL_MISSION:
            return {"ok": False, "error": "MISSION_FINISHED"}
        for t in m.tasks.values():
            if t.state not in (TS.COMPLETED, TS.CANCELLED, TS.SKIPPED, TS.FAILED):
                move_task(m, t, TS.CANCELLED, "mission cancelled")
        if self.move(m, MS.CANCELLED, reason or "cancelled"):
            m.outcome = Outcome.CANCELLED
            m.decision = DecisionRecord(Decision.BLOCK, ["mission_cancelled"], {}, now_ns())
            m.closed_ns = m.closed_ns or now_ns()
            self.sync_plan_state(m)
            self.finalize(m)
        return {"ok": True}

    # ================================================================== closing the request
    def close_cycle(self, m: Mission, ctx: Optional[Context], reason: str, delivered: Optional[bool],
                    answered: Optional[bool] = None) -> Dict[str, Any]:
        """The request this mission served has ended. Record what really happened and settle the final state.

        delivered: True = an answer reached the user, False = none did, None = nobody could tell (the state was released).
        answered:  True = some source produced the answer, False = the reply was only "I do not know yet", None = unknown.
        """
        k = self.k
        if m.closed_ns:
            return {"ok": True, "already_closed": True, "state": m.state.value}
        now = now_ns()
        if m.state in TERMINAL_MISSION:
            m.closed_ns = now
            return {"ok": True, "state": m.state.value}
        if m.state == MS.PAUSED:
            return {"ok": False, "error": "MISSION_PAUSED"}
        if delivered is None:                          # nothing was observed: claim nothing
            m.closed_ns = now
            m.extra_limitations.append("The delivery of the answer was not observed, so HEROIC cannot say whether the mission succeeded")
            m.log("closed_unobserved", reason, "delivery not observed")
            self.k.memory.archive(m)
            return {"ok": True, "state": m.state.value, "observed": False}

        m.final_pass = True
        m.delivered_ns = now if delivered else 0
        m.answer_established = answered
        for t in list(m.tasks.values()):
            if t.state in DONE_TASK or t.state in (TS.CANCELLED, TS.FAILED):
                continue
            tgt = t.target or ""
            if t.verification:
                if t.mandatory:                        # nobody verified: say so, never pretend
                    for e in m.evidence:
                        if e.status == "REQUIRED":
                            e.status, e.note = "UNVERIFIABLE", "no verifier reported a result in this request"
                    t.state, t.note, t.ended_ns = TS.SKIPPED, "not performed: no verifier reported a result in this request", now
                    m.log("task_observed", f"{t.id}->SKIPPED", "verification was not performed")
                    continue
            if tgt in _RESPONSE_LAYER:
                if delivered:
                    what = ("no stored knowledge, brain result or search result produced an answer" if answered is False
                            else "performed inside the response layer; HEROIC saw the delivered answer, not the step itself")
                    self.observe_task(m, t, True, what, who="RESPONSE_LAYER")
                    continue
            if t.mandatory:
                if t.failure and t.state == TS.READY:   # tried, failed, waiting for a retry that will never come: keep its own reason
                    t.state, t.ended_ns = TS.FAILED, now
                    m.log("task_observed", f"{t.id}->FAILED", "no retry will run: the pass ended")
                elif tgt.startswith("TOOL:") and tgt not in _RESPONSE_LAYER:
                    self.observe_task(m, t, False, "", f"NOT_PERFORMED: the network did not run {tgt} in this request", "NETWORK")
                elif t.state in (TS.READY, TS.RUNNING):
                    self.observe_task(m, t, False, "", f"NOT_PERFORMED: no report from {tgt or 'the executor'} in this request", "NETWORK")
            elif t.state in (TS.READY, TS.PENDING, TS.BLOCKED, TS.RUNNING):
                t.state, t.note, t.ended_ns = TS.SKIPPED, "not performed in this request", now
                m.log("task_observed", f"{t.id}->SKIPPED", "optional work was not performed")
        if answered is False:
            m.extra_limitations.append("No stored knowledge, brain result or search result produced an answer to this request")
        if not delivered:
            m.extra_limitations.append("No answer reached the user for this request")
        for kind, sev, subject, detail in k.coordination.sweep(m, True):
            self._finding(m, kind, sev, subject, detail)
        k.deps.refresh_readiness(m)
        self.advance(m, ctx)
        if m.state not in TERMINAL_MISSION:
            m.outcome = {MS.BLOCKED: Outcome.BLOCKED, MS.ESCALATED: Outcome.ESCALATED}.get(m.state, Outcome.PARTIAL_COMPLETION)
        m.closed_ns = now
        self.finalize(m)
        m.log("cycle_closed", reason, m.outcome.value if m.outcome else m.state.value)
        return {"ok": True, "state": m.state.value, "outcome": m.outcome.value if m.outcome else None, "delivered": delivered,
                "answered": answered}
