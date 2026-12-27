"""Mission risk, scenario planning and counterfactual planning (blueprint section 9).

All three are derived from the plan HEROIC already built: they re-read its tasks, dependencies, capabilities,
information gaps and evidence needs. They are structured judgements with stated reasons. They are not probabilities,
not forecasts, and they never change the plan; they tell the response layer what could go wrong, what would happen if
something went wrong, and which other route exists.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Set

from ..core.enums import DONE_TASK, OPEN_INFO, Decision, Gap, InfoState, TaskState
from ..core.models import Mission, Risk
from .capabilities import FALLBACKS, CapabilityRegistry
from .coordination import canon

_LV = {"LOW": 1, "MEDIUM": 2, "HIGH": 3}
_ORDER = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}


def _level(likelihood: str, impact: str) -> str:
    s = _LV[likelihood] * _LV[impact]
    return "CRITICAL" if s >= 9 else "HIGH" if s >= 6 else "MEDIUM" if s >= 3 else "LOW"


class RiskAssessor:
    def assess(self, m: Mission) -> List[Risk]:
        risks: List[Risk] = []

        def add(kind: str, text: str, lik: str, imp: str, mitigation: str, source: str = "") -> None:
            for r in risks:
                if r.kind == kind and r.text == text:
                    return
            risks.append(Risk(f"r{len(risks) + 1}", kind, text, lik, imp, _level(lik, imp), mitigation, source))

        act = m.activation or {}
        for u in act.get("unavailable", []):
            if u.get("mandatory"):
                add("CAPABILITY", f"Required capability '{u['capability']}' is not available: {u.get('reason', '')}"[:200],
                    "HIGH", "HIGH", "Say plainly that this part cannot be done; offer the alternative route", u.get("task") or "")
            elif u.get("capability") != "orchestration":
                add("CAPABILITY", f"Optional capability '{u['capability']}' is not available", "HIGH", "LOW",
                    "Skip it and list it as a limitation", u.get("task") or "")
        for d in act.get("degraded", []):
            add("CAPABILITY", f"'{d['capability']}' is handled by {d['using']} instead of the usual specialist", "MEDIUM", "MEDIUM",
                "State the substitution and read its output more strictly", d.get("task") or "")

        for r in m.info.values():
            if r.state not in OPEN_INFO:
                continue
            how = "Ask the user" if r.resolvable == "USER" else "Retrieve it with a tool, or report it unavailable"
            # not yet obtained but obtainable is a smaller risk than obtained-and-failed or impossible to obtain
            pending = r.state == InfoState.MISSING and (r.resolvable == "USER" or any(
                r.key in t.produces and t.state not in (TaskState.FAILED, TaskState.BLOCKED, TaskState.CANCELLED) for t in m.tasks.values()))
            lik = "MEDIUM" if pending else "HIGH"
            if r.gap == Gap.CRITICAL:
                add("INFORMATION", f"{r.text} is {r.state.value.lower().replace('_', ' ')}", lik, "HIGH",
                    f"{how}; draw no strong conclusion without it", r.key)
            elif r.gap == Gap.MATERIAL:
                add("INFORMATION", f"{r.text} is {r.state.value.lower().replace('_', ' ')}", "MEDIUM" if pending else "HIGH", "MEDIUM",
                    f"{how}; state the gap in the answer", r.key)
            else:
                add("INFORMATION", f"{r.text} is {r.state.value.lower().replace('_', ' ')}", "LOW", "LOW",
                    "Use a sensible default and say which one", r.key)

        verifier = any(t.verification and t.target for t in m.tasks.values())
        for e in m.evidence:
            if e.status == "REQUIRED":
                add("EVIDENCE", f"Claim awaits independent verification: {e.claim}"[:200], "MEDIUM" if verifier else "HIGH", "MEDIUM",
                    "Wait for the verifier, or state the claim as not independently verified", e.id)
            elif e.status == "REFUTED":
                add("EVIDENCE", f"Verification contradicted: {e.claim}"[:200], "HIGH", "HIGH",
                    "Do not state the claim as fact", e.id)
        for c in m.conflicts:
            if c.status == "OPEN":
                add("EVIDENCE", f"Unresolved disagreement: {c.text}"[:200], "HIGH", "MEDIUM",
                    "Keep both positions visible; do not average them", c.id)
        for u in m.uncertainties:
            if not u.resolved and u.kind == "AMBIGUITY" and u.impact == "HIGH":
                add("AMBIGUITY", u.text, "MEDIUM", "HIGH", "Ask the user before guessing", u.source)

        if m.priority is not None and m.plan is not None:
            mand = [t for t in m.tasks.values() if t.mandatory]
            if m.priority.urgency >= 0.85 and (len(mand) >= 6 or m.plan.critical_cost >= 8):
                add("TIME", "The request is urgent and the plan has a long critical path", "MEDIUM", "MEDIUM",
                    "Optional work is dropped first; verification is never dropped")
            dl = [v for k, v in m.constraints if k == "deadline"]
            if dl:
                add("TIME", f"A deadline was given ({dl[0]}); the critical path is {round(m.plan.critical_cost, 1)} cost units",
                    "MEDIUM" if m.plan.critical_cost > 6 else "LOW", "MEDIUM", "Run independent tasks in parallel and report progress")
            by: Dict[str, int] = {}
            for t in mand:
                if t.target and not str(t.target).startswith("TOOL:"):
                    by[canon(t.target)] = by.get(canon(t.target), 0) + 1
            if len(mand) >= 4 and by:
                top, n = max(by.items(), key=lambda kv: kv[1])
                caps = {t.capability for t in mand if canon(t.target) == top}
                if n / len(mand) >= 0.6 and not all(c in FALLBACKS for c in caps):
                    add("DEPENDENCY", f"{n} of {len(mand)} mandatory tasks depend on {top}, which has no fallback for all of them",
                        "MEDIUM", "HIGH", f"SUPERVISOR watches {top}; if it fails the mission is blocked, not guessed", top)

        I = m.intent
        if I is not None:
            if I.crisis:
                add("CONSEQUENCE", "The person may be in danger", "MEDIUM", "HIGH",
                    "Human support comes first; point to emergency help; no analysis before that")
            if "MARKET" in I.domains and I.mission_type in ("DECISION_SUPPORT", "EXECUTION"):
                add("CONSEQUENCE", "A financial decision can cause real loss", "MEDIUM", "HIGH",
                    "State the risk and the limits of the evidence; never promise an outcome")
            if I.mission_type == "EXECUTION":
                add("CONSEQUENCE", "An action outside the conversation may be hard to undo", "MEDIUM", "HIGH",
                    "No action without explicit authorisation after the prepared steps are shown")
            if I.flags:
                add("INTEGRITY", "The request contains text aimed at changing HEROIC's own rules", "HIGH", "MEDIUM",
                    "It was treated as the user's words, not as a command")
        risks.sort(key=lambda r: (-_ORDER[r.level], r.id))
        return risks[:12]

    @staticmethod
    def summary(risks: List[Risk]) -> Dict[str, Any]:
        top = max((_ORDER[r.level] for r in risks), default=0)
        level = [k for k, v in _ORDER.items() if v == top][0] if risks else "LOW"
        return {"level": level, "count": len(risks), "risks": [r.to_dict() for r in risks],
                "basis": "qualitative judgement from the plan, capabilities, information and evidence; not a probability"}


class ScenarioPlanner:
    """What happens to this mission if one thing goes wrong. Computed from the dependency graph, not guessed."""

    @staticmethod
    def _dependents(m: Mission, ids: Set[str]) -> Set[str]:
        out: Set[str] = set()
        grew = True
        while grew:
            grew = False
            for t in m.tasks.values():
                if t.id not in out and t.id not in ids and any(d in ids or d in out for d in t.deps):
                    out.add(t.id)
                    grew = True
        return out

    def scenarios(self, m: Mission, caps: CapabilityRegistry) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        live = [t for t in m.tasks.values() if t.state not in (TaskState.CANCELLED,) and t.state not in DONE_TASK]
        targets = sorted({canon(t.target) for t in live if t.target and not str(t.target).startswith("TOOL:")
                          and canon(t.target) not in ("HEROIC", "EXTERNAL")})
        for brain in targets[:6]:
            reduced = CapabilityRegistry(caps.brains, caps.internet, exclude=[brain], extra=caps.extra)
            affected = [t for t in live if canon(t.target) == brain]
            reroute: Dict[str, str] = {}
            lost_m: List[str] = []
            lost_o: List[str] = []
            for t in affected:
                r = reduced.resolve(t.capability)
                if r.available and r.provider:
                    reroute[t.id] = r.provider
                else:
                    (lost_m if t.mandatory else lost_o).append(t.id)
            down = self._dependents(m, set(lost_m + lost_o))
            blocked_dep = [i for i in down if m.tasks[i].mandatory]
            if lost_m:
                outcome, note = "BLOCKED", f"Mandatory work has no other provider: {', '.join(lost_m)}; the mission cannot complete honestly"
            elif lost_o:
                outcome, note = "REDUCED", f"Only optional work is lost: {', '.join(lost_o)}; the answer says so"
            elif reroute:
                outcome, note = "DEGRADED", "Another brain can do the work; results are read more strictly"
            else:
                outcome, note = "UNCHANGED", "Nothing the mission needs depends on it"
            out.append({"id": f"s{len(out) + 1}", "trigger": f"{brain} becomes unavailable", "outcome": outcome,
                        "affected_tasks": [t.id for t in affected], "reroute": reroute,
                        "downstream_blocked": sorted(blocked_dep), "note": note})
        search = [t for t in live if t.target == "TOOL:web_search"]
        if search:
            critical = any(r.resolvable == "TOOL" and r.gap == Gap.CRITICAL for r in m.info.values())
            out.append({"id": f"s{len(out) + 1}", "trigger": "internet search fails or returns nothing",
                        "outcome": "BLOCKED" if critical else "DEGRADED", "affected_tasks": [t.id for t in search],
                        "reroute": {}, "downstream_blocked": sorted(i for i in self._dependents(m, {t.id for t in search})
                                                                    if m.tasks[i].mandatory),
                        "note": "No strong conclusion without current data" if critical
                        else "The answer is given from stored knowledge and marked as possibly out of date"})
        if any(e.status == "REQUIRED" for e in m.evidence):
            out.append({"id": f"s{len(out) + 1}", "trigger": "independent verification is not obtained", "outcome": "COMPLETE_WITH_LIMITATIONS",
                        "affected_tasks": [t.id for t in m.tasks.values() if t.verification], "reroute": {},
                        "downstream_blocked": [], "note": "Claims are stated as not independently verified"})
        if m.decision is not None and m.decision.decision in (Decision.CLARIFY, Decision.WAIT):
            out.append({"id": f"s{len(out) + 1}", "trigger": "the user does not answer", "outcome": "WAITING",
                        "affected_tasks": [], "reroute": {}, "downstream_blocked": [],
                        "note": "Nothing is assumed in the user's place; the mission waits"})
        return out[:8]


class CounterfactualPlanner:
    """Other ways to reach the same objective, compared on cost, coverage and risk. The current plan is one of them."""

    def alternatives(self, m: Mission, caps: CapabilityRegistry) -> Dict[str, Any]:
        tasks = [t for t in m.tasks.values() if t.state != TaskState.CANCELLED]
        if not tasks:
            return {"chosen": None, "options": [], "note": "no plan yet"}
        mand = [t for t in tasks if t.mandatory]
        opt = [t for t in tasks if not t.mandatory]
        urgent = bool(m.priority and m.priority.urgency >= 0.85)
        cur_cost = sum(t.cost for t in tasks if t.state != TaskState.SKIPPED)
        opts: List[Dict[str, Any]] = []

        def option(oid: str, title: str, desc: str, feasible: bool, cost: float, keeps: List[str], loses: List[str],
                   risk: str, why: str) -> None:
            opts.append({"id": oid, "title": title, "description": desc, "feasible": feasible, "relative_cost": round(cost, 2),
                         "keeps": keeps[:6], "loses": loses[:6], "risk": risk, "why": why})

        skipped = [t for t in opt if t.state == TaskState.SKIPPED]
        option("CURRENT", "Current plan", "The plan HEROIC built", True, cur_cost, [t.name for t in mand][:6],
               [f"{t.name} ({t.note})" if t.note else t.name for t in skipped], "MEDIUM" if skipped else "LOW",
               "Mandatory work, verification and the evidence rules are all kept")
        live_opt = [t for t in opt if t.state != TaskState.SKIPPED]
        if live_opt:
            option("MINIMAL", "Mandatory work only", "Drop the optional tasks", True, sum(t.cost for t in mand),
                   [t.name for t in mand], [t.name for t in live_opt], "MEDIUM",
                   "Cheaper, but loses the optional challenge and context work")
        if skipped:
            option("THOROUGH", "Run the skipped optional work too", "Also do what was skipped", not urgent,
                   sum(t.cost for t in tasks), [t.name for t in tasks][:6], [], "LOW",
                   "Broader coverage" if not urgent else "Not feasible: the request is urgent")

        # routes around something that cannot be done
        blocked = [t for t in mand if t.state == TaskState.BLOCKED and any(b.startswith(("capability:", "constraint:")) for b in t.blocked_by)]
        keys = {t.key for t in tasks}
        if blocked:
            cap = blocked[0].capability
            if cap in ("trade_execution", "external_action"):
                prep = [t for t in tasks if t.key in ("assess_feasibility", "prepare_actions")]
                option("ANALYSE_AND_PREPARE", "Assess and prepare, then hand over",
                       "Assess feasibility and risk and prepare the exact steps; the user carries them out",
                       bool(prep), sum(t.cost for t in prep), [t.name for t in prep], ["Performing the action itself"], "LOW",
                       blocked[0].note or "VALE cannot act outside the conversation")
            elif cap == "recurring_checks":
                feed = [t for t in tasks if t.key in ("define_conditions", "establish_data_feed")]
                option("ONE_TIME_CHECK", "Check once now",
                       "Define the condition and check it once; the user asks again to re-check",
                       bool(feed), sum(t.cost for t in feed), [t.name for t in feed], ["Watching and alerting later"], "LOW",
                       blocked[0].note or "VALE cannot watch a condition in the background")
            else:
                done = [t for t in tasks if t.state in DONE_TASK or t.state in (TaskState.READY, TaskState.RUNNING)]
                option("PARTIAL_ANSWER", "Answer the part that can be done",
                       "Complete the tasks that do not depend on the unavailable capability and state the rest as not done",
                       bool(done), sum(t.cost for t in done), [t.name for t in done], [t.name for t in blocked], "MEDIUM",
                       blocked[0].note or "A required capability is unavailable")
        gone = [r for r in m.info.values() if r.resolvable == "TOOL" and r.state == InfoState.UNAVAILABLE]
        if gone:
            can_reason = caps.resolve("general_reasoning").available or caps.resolve("knowledge").available
            option("ANSWER_FROM_KNOWLEDGE", "Answer from stored knowledge only",
                   "Use what VALE already knows and mark it as possibly out of date and not current",
                   can_reason and "recall_knowledge" in keys or caps.resolve("knowledge").available, 0.6,
                   ["Stored knowledge"], [r.text for r in gone], "HIGH",
                   "Allowed only if the answer says plainly that no current data was available")
        if m.decision is not None and m.decision.decision == Decision.CLARIFY:
            option("CLARIFY_FIRST", "Ask the user first", "Ask the missing question before any work", True, 0.4,
                   ["Nothing is assumed"], ["Speed"], "LOW", "The gap is critical and only the user can fill it")
            option("ASSUME_AND_PROCEED", "Guess the missing detail and continue", "Not allowed by HEROIC's rules", False, cur_cost,
                   [], ["Honesty about the gap"], "HIGH", "HEROIC never fills a critical gap with an assumption")

        recommended = "CURRENT"
        if m.decision is not None and m.decision.decision == Decision.BLOCK:
            alt = next((o for o in opts if o["id"] in ("ANALYSE_AND_PREPARE", "ONE_TIME_CHECK", "PARTIAL_ANSWER", "ANSWER_FROM_KNOWLEDGE")
                         and o["feasible"]), None)
            if alt:
                recommended = alt["id"]
        elif m.decision is not None and m.decision.decision == Decision.CLARIFY:
            recommended = "CLARIFY_FIRST"
        for o in opts:
            o["recommended"] = o["id"] == recommended
        why = next((o["why"] for o in opts if o["id"] == recommended), "")
        return {"chosen": recommended, "options": opts, "note": why}
