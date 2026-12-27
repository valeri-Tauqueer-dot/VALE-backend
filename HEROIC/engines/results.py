"""Result ingestion: what the other brains returned becomes what HEROIC knows.

HEROIC plans, other brains work, and HEROIC has to learn what happened or a mission can never finish. This module
reads the results the brain network collected and translates them, without inventing anything, into the reports
HEROIC already understands: task results, information facts, verification results and disagreements.

Formats understood
  LEGEND   result["task_reports"] = [{task, success, summary, failure}]
  MARCO    result["tasks"]        = [{task_id, status: DELIVERED | DELIVERED_PARTIAL | FRAMED_ONLY | BLOCKED}]
  any brain result["verification"] = {verified: bool, claim, refs}   (only accepted from a registered verifier)
  tools    the network's own search facts (searched? how many results?)

A report is accepted only if it comes from the participant the task was assigned to and does not claim work whose
prerequisites are unfinished. Otherwise it is recorded as a finding and ignored.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional

from ..core.enums import DONE_TASK, InfoState, TaskState
from ..core.models import Finding, Mission
from ..core.util import clip, now_ns
from .context import Context
from .coordination import CoordinationController, canon

_NO_DATA = re.compile(r"\b(no (?:market )?data|not supplied|needs? (?:more )?data|insufficient|no evidence|not enough|"
                      r"missing|cannot be established|no information|blocked)\b", re.I)
_RESPONSE_LAYER = ("TOOL:knowledge_base", "TOOL:response_layer")
# Brains whose think() is itself the work (they put the human-perspective result in their output) and that have no per-task
# report format. That they ran and returned a normal status is the only evidence there is, so it is accepted as exactly
# that and noted on the task. Brains that do report per task (LEGEND, MARCO) are never accepted this way.
_EXECUTION_EVIDENCE = ("FEELINGS",)
_NOT_OK = ("ERROR", "FAILED", "BLOCKED", "NEEDS_DATA", "NEEDS_INFORMATION", "PLANNING_ERROR")


@dataclass(slots=True)
class Report:
    task: str
    brain: str
    success: bool
    summary: str = ""
    failure: str = ""
    partial: bool = False
    no_data: bool = False


def extract_reports(brain: str, payload: Mapping[str, Any]) -> List[Report]:
    out: Dict[str, Report] = {}
    status = str(payload.get("status") or "").upper()
    starved = status in ("NEEDS_DATA", "NEEDS_INFORMATION", "BLOCKED")
    tr = payload.get("task_reports")
    if isinstance(tr, list):
        for x in tr[:40]:
            if not isinstance(x, dict) or not x.get("task"):
                continue
            ok = bool(x.get("success"))
            fail = str(x.get("failure") or "")
            out[str(x["task"])] = Report(str(x["task"]), brain, ok, str(x.get("summary") or ""), fail,
                                         no_data=(not ok) and (starved or bool(_NO_DATA.search(fail))))
    tk = payload.get("tasks")
    if isinstance(tk, list):
        for x in tk[:40]:
            if not isinstance(x, dict):
                continue
            tid, st = x.get("task_id") or x.get("task"), str(x.get("status") or "").upper()
            if not tid or not st or str(tid) in out:
                continue
            if st == "DELIVERED":
                out[str(tid)] = Report(str(tid), brain, True, f"{brain} delivered this task")
            elif st == "DELIVERED_PARTIAL":
                out[str(tid)] = Report(str(tid), brain, True, f"{brain} delivered this task only in part", partial=True)
            elif st in ("FRAMED_ONLY", "BLOCKED"):
                out[str(tid)] = Report(str(tid), brain, False, "",
                                       f"{brain} could not establish an answer ({st.lower().replace('_', ' ')})", no_data=True)
    return list(out.values())


def _find(m: Mission, kind: str, severity: str, subject: str, detail: str) -> None:
    for f in m.findings:
        if f.kind == kind and f.subject == subject:
            return
    m.findings.append(Finding(kind, severity, subject, clip(detail, 240)))


class ResultIngestor:
    def __init__(self, coordination: CoordinationController) -> None:
        self.coord = coordination

    # ------------------------------------------------------------------ sources
    @staticmethod
    def results_from_state(state: Any, names: List[str]) -> Dict[str, Any]:
        """Fallback when the caller did not pass the results: the brains publish <name>_result into the shared state."""
        getter = getattr(state, "get", None)
        out: Dict[str, Any] = {}
        if not callable(getter):
            return out
        for n in names:
            try:
                v = getter(f"{n.lower()}_result")
            except Exception:
                v = None
            if isinstance(v, dict):
                out[n] = {"success": True, "brain": n, "result": v}
        return out

    # ------------------------------------------------------------------ ingestion
    def ingest(self, m: Mission, ctx: Context, results: Mapping[str, Any], ctl: Any,
               active: Optional[List[str]] = None) -> Dict[str, Any]:
        now = now_ns()
        summary: Dict[str, Any] = {"tool_facts": [], "accepted": [], "rejected": [], "ignored": [], "conflicts": [],
                                   "verification": None, "brains_seen": []}
        brains: Dict[str, Dict[str, Any]] = {}
        for k, v in (results or {}).items():
            if k == "HEROIC":
                continue
            name = canon(k)
            payload = v.get("result") if isinstance(v, dict) and isinstance(v.get("result"), dict) else v
            if isinstance(payload, dict):
                brains[name] = payload
        seen = set(brains) | {canon(a) for a in (active or ())}
        summary["brains_seen"] = sorted(seen)
        self.coord.activated(m, seen, now)

        self._tool_facts(m, ctx, ctl, summary, now)
        self._acknowledge(m, brains, now, summary)

        reports: List[Report] = []
        for name, payload in brains.items():
            reports.extend(extract_reports(name, payload))
        order = {tid: i for i, tid in enumerate(m.plan.order)} if m.plan else {}
        reports.sort(key=lambda r: order.get(r.task, 10 ** 6))
        for rep in reports:
            self._apply(m, rep, ctl, summary, now)

        for name in _EXECUTION_EVIDENCE:
            payload = brains.get(name)
            if payload is None or str(payload.get("status") or "").upper() in _NOT_OK or extract_reports(name, payload):
                continue
            for t in list(m.tasks.values()):
                if canon(t.target) == name and t.state == TaskState.READY and not t.verification:
                    ctl.task_result(m, t, True, f"{name} ran and returned status {payload.get('status') or 'OK'}; it gives no per-task report", "", name)
                    t.note = clip(f"completed on execution evidence only: {name} ran; it does not report per task", 160)
                    self.coord.reported(m, name, t.id, now)
                    summary["accepted"].append({"task": t.id, "brain": name, "execution_evidence": True})

        for name, payload in brains.items():
            v = payload.get("verification")
            if isinstance(v, dict) and isinstance(v.get("verified"), bool) and self._is_verifier(m, name):
                ok, why = ctl.verification(m, str(v.get("claim") or "all"), v["verified"], name, list(v.get("refs") or []),
                                           str(v.get("note") or ""))
                summary["verification"] = {"source": name, "accepted": ok, "detail": why}

        if len(brains) >= 2:
            found = ctl.scan_results(m, {n: {"result": p} for n, p in brains.items()})
            summary["conflicts"] = [c.to_dict() for c in found]
        return summary

    # ------------------------------------------------------------------ parts
    @staticmethod
    def _is_verifier(m: Mission, name: str) -> bool:
        p = m.participants.get(name)
        return bool(p and p.role == "VERIFIER") or name == "COGNITIVE"

    def _tool_facts(self, m: Mission, ctx: Context, ctl: Any, summary: Dict[str, Any], now: int) -> None:
        for t in list(m.tasks.values()):
            if t.target != "TOOL:web_search" or t.state in DONE_TASK or t.state in (TaskState.FAILED, TaskState.CANCELLED):
                continue
            if not ctx.internet_performed:
                continue
            n = ctx.internet_results
            if n > 0:
                ctl.observe_task(m, t, True, f"{n} search result(s) were retrieved by the network", who="NETWORK",
                                 info=InfoState.AVAILABLE_UNVERIFIED, info_source="internet_search")
                summary["tool_facts"].append({"task": t.id, "fact": f"{n} results"})
            else:
                ctl.observe_task(m, t, True, "the search ran and returned no results", who="NETWORK",
                                 info=InfoState.UNAVAILABLE, info_note="a search was run and returned no results")
                summary["tool_facts"].append({"task": t.id, "fact": "no results"})
            self.coord.tool_used(m, "TOOL:web_search", now)
            self.coord.reported(m, "TOOL:web_search", t.id, now)

    def _acknowledge(self, m: Mission, brains: Dict[str, Dict[str, Any]], now: int, summary: Dict[str, Any]) -> None:
        for h in m.handoffs:
            if h.to in brains and not h.acknowledged:
                st = str(brains[h.to].get("status") or "")
                if st and "ERROR" not in st.upper():
                    self.coord.acknowledge(m, h.to, now, f"{h.to} answered with status {st}")

    def _apply(self, m: Mission, rep: Report, ctl: Any, summary: Dict[str, Any], now: int) -> None:
        t = m.find_task(rep.task)
        if t is None:
            summary["rejected"].append({"task": rep.task, "brain": rep.brain, "why": "UNKNOWN_TASK"})
            _find(m, "REPORT_FOR_UNKNOWN_TASK", "INFO", rep.brain, f"{rep.brain} reported on {rep.task}, which is not in this mission")
            return
        owner = canon(t.target) if t.target else ""
        if owner != rep.brain and not (t.degraded and rep.brain == owner):
            summary["rejected"].append({"task": t.id, "brain": rep.brain, "why": "WRONG_PARTICIPANT"})
            _find(m, "REPORT_FROM_WRONG_PARTICIPANT", "WARNING", f"{t.id}:{rep.brain}",
                  f"{rep.brain} reported on {t.id}, which was assigned to {t.target}; the report was not used")
            return
        if t.state in DONE_TASK or t.state == TaskState.CANCELLED:
            summary["ignored"].append({"task": t.id, "why": f"already {t.state.value}"})
            return
        self.coord.reported(m, rep.brain, t.id, now)
        failure = (("NO_DATA: " if rep.no_data else "") + rep.failure) if not rep.success else ""
        if t.state in (TaskState.PENDING, TaskState.BLOCKED):
            ups = [m.tasks[d] for d in t.deps if d in m.tasks and m.tasks[d].state not in DONE_TASK]
            only_response_layer = bool(ups) and all((u.target or "") in _RESPONSE_LAYER for u in ups)
            if rep.success and only_response_layer:
                # the real pipeline runs the brains before the response layer's own lookup; the work was observed, so say so
                ctl.observe_task(m, t, True, rep.summary or "reported done", who=rep.brain)
                _find(m, "OUT_OF_ORDER_REPORT", "INFO", t.id,
                      f"{rep.brain} finished {t.id} before {', '.join(u.id for u in ups)} (a response-layer step); accepted as observed")
                summary["accepted"].append({"task": t.id, "brain": rep.brain, "observed": True})
            elif not rep.success and rep.no_data:
                t.note = clip(f"{rep.brain} reported it could not do this: {rep.failure}", 200)
                summary["ignored"].append({"task": t.id, "why": "failure noted; task is waiting on prerequisites"})
            else:
                summary["rejected"].append({"task": t.id, "brain": rep.brain, "why": "PREREQUISITES_INCOMPLETE"})
                _find(m, "PREREQUISITES_INCOMPLETE", "WARNING", t.id,
                      f"{rep.brain} reported on {t.id} while {', '.join(u.id for u in ups) or 'its prerequisites'} were unfinished; not accepted")
            return
        out = ctl.task_result(m, t, rep.success, rep.summary + ("" if not rep.partial else " (partial)"), failure, rep.brain)
        summary["accepted"].append({"task": t.id, "brain": rep.brain, "success": rep.success, **({"partial": True} if rep.partial else {}),
                                    **({"no_data": True} if rep.no_data and not rep.success else {})})
        if rep.partial:
            t.note = clip(f"{rep.brain} delivered this only in part", 120)
        if not out:
            summary["ignored"].append({"task": t.id, "why": "task state did not allow a result"})
