"""
VALE MARCO - the brain

File:
    MARCO/marco_brain.py

MARCO is VALE's General and Cross-Domain Intelligence Brain: it helps VALE
understand questions that no single specialist domain can answer - framing
them, assessing the evidence it is handed, setting out competing explanations,
and saying plainly what is and is not established.

What MARCO is not (architecture, sections 1 and 10):
    * not a manager - it never commands or schedules another brain;
    * not the mission owner (HEROIC), the execution planner (ALPHA), the
      trading specialist (LEGEND), the integrator (UNITY) or the guardian
      (SUPERVISOR);
    * not a verifier - it never says anything is "verified"; MCVL or the
      designated verifier does that, and only their verdict can promote a claim.

The connection (unchanged, this is what ai_core and the network rely on):
    module   MARCO.marco_brain        class  MarcoBrain(VALEBrainInterface)
    name     "MARCO"                  constructor  MarcoBrain(connector)
    called   think(state)  and  receive_message(message=, state=, source_brain=, payload=)

Behaviour by default:
    * think() is a READ-ONLY, deterministic pass over what the shared state
      already holds: the user's question, HEROIC's tasks for MARCO, and any
      search results the network already fetched. It never searches, never
      executes anything and never raises.
    * It publishes only ``marco_*`` shared-state keys and contributes once per
      state.
    * It is SILENT: its result carries no ``voice`` / ``message`` / ``response``
      key, so the user's final answer cannot change. Setting the environment
      variable VALE_MARCO_SPEAK=1 (or MarcoConfig(speak=True)) adds a
      ``voice`` only when MARCO cannot support an answer - a short, honest
      sentence about what is missing.

If the engine ever fails to import, MARCO degrades to an honest ERROR and VALE
keeps running.
"""

from __future__ import annotations

import hashlib
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from time import perf_counter
from typing import Any, Callable, Dict, List, Optional

from vale_brain_interface import VALEBrainInterface
from vale_connector import VALEConnector  # noqa: F401  (kept: part of the stub's public imports)

MARCO_VERSION = "1.0.0"
BRAIN_NAME = "MARCO"

# --------------------------------------------------------------------------
# import guard: a fault in the engine must never stop VALE
# --------------------------------------------------------------------------
_IMPORT_ERROR: Optional[str] = None


def _fallback_jsonable(value: Any, **_: Any) -> Any:
    """Minimal JSON safety used only if the engine cannot be imported."""

    if isinstance(value, (str, int, bool)) or value is None:
        return value
    if isinstance(value, float):
        return value if value == value and value not in (float("inf"), float("-inf")) else None
    if isinstance(value, dict):
        return {str(k): _fallback_jsonable(v) for k, v in list(value.items())[:200]}
    if isinstance(value, (list, tuple, set)):
        return [_fallback_jsonable(v) for v in list(value)[:200]]
    return str(value)[:300]


try:
    from MARCO.engine.knowledge import KnowledgeError, KnowledgeStore
    from MARCO.engine.ledger import EpistemicLedger, LedgerError, is_marco
    from MARCO.engine.models import ALL_LABELS, CONCLUSION_ORDER, jsonable
    from MARCO.engine.monitor import ExternalIntelligenceMonitor, MonitorError
    from MARCO.engine.critic import RULES as CRITIC_RULES
    from MARCO.engine import patterns as _patterns
    from MARCO.engine.causal import HypothesisEngine
    from MARCO.engine.scenarios import ComparisonFramework, ScenarioBuilder
    from MARCO.engine.store import AnalysisStore
    from MARCO.engine.synthesis import CONTRACT_VERSION, GLOBAL_LIMITS, MarcoEngine
    from MARCO.engine.telemetry import Telemetry
    from MARCO.engine.verification import VerificationAdapter, VerificationError
except Exception as _exc:  # noqa: BLE001 - the whole point of the guard is to catch anything
    _IMPORT_ERROR = f"{type(_exc).__name__}: {_exc}"[:300]
    jsonable = _fallback_jsonable  # type: ignore[assignment]
    KnowledgeError = LedgerError = MonitorError = VerificationError = ValueError  # type: ignore[assignment,misc]
    ALL_LABELS, CONCLUSION_ORDER, CRITIC_RULES, GLOBAL_LIMITS = (), (), (), ()  # type: ignore[assignment]
    CONTRACT_VERSION = "unavailable"

    def is_marco(name: Any) -> bool:  # type: ignore[misc]
        return "marco" in str(name or "").lower()


# --------------------------------------------------------------------------
# constants
# --------------------------------------------------------------------------
class MarcoStatus:
    ANALYZED = "ANALYZED"            # an analysis was produced (its conclusion may still be INSUFFICIENT_EVIDENCE etc.)
    BLOCKED = "BLOCKED"              # the analysis was produced but its conclusion is BLOCKED (a material gap or a failed check)
    NOT_APPLICABLE = "NOT_APPLICABLE"  # nothing to analyse: no question was present
    ERROR = "ERROR"                  # MARCO itself failed; VALE carries on


FORBIDDEN_RESULT_KEYS = ("response", "answer", "final_response", "synthesis", "message", "voice")
ACTION_AUTHORITIES = ("HEROIC", "UNITY", "SUPERVISOR", "OWNER", "USER")
VERIFY_AUTHORITIES = ACTION_AUTHORITIES + ("COGNITIVE", "MCVL")
RESET_AUTHORITIES = ("UNITY", "SUPERVISOR", "OWNER", "USER")
COMMANDS = ("analyze", "research", "patterns", "scenario", "compare", "critique", "knowledge", "record_verification", "watch", "unwatch", "ingest",
            "monitor_status", "status", "contract", "health", "explain", "telemetry", "reset")
AUTHORITY_BY_COMMAND = {"research": ACTION_AUTHORITIES, "record_verification": VERIFY_AUTHORITIES, "watch": ACTION_AUTHORITIES, "unwatch": ACTION_AUTHORITIES,
                        "ingest": ACTION_AUTHORITIES, "reset": RESET_AUTHORITIES}
KNOWLEDGE_READ = ("list", "search", "get", "stats")
KNOWLEDGE_WRITE = ("accept", "reject", "revise", "supersede", "rollback", "link_contradiction")
KNOWLEDGE_VERIFY = ("attach_verification",)
SHARED_KEYS = ("marco_status", "marco_result", "marco_analysis", "marco_verification_requests", "marco_knowledge_candidates")
EVENTS = ("marco_analysis_ready", "marco_analysis_blocked", "marco_observation_updated", "marco_error")
MAX_TEXT = 2000
TRUTHY = ("1", "true", "yes", "on")


@dataclass(frozen=True)
class MarcoConfig:
    """Switches. The defaults keep MARCO read-only inside the shared pass and silent toward the user."""

    speak: Optional[bool] = None             # None -> read VALE_MARCO_SPEAK at think time
    contribute: bool = True                  # one contribution per state
    propose_knowledge: bool = True           # add knowledge CANDIDATES (never accepted automatically)
    max_analyses: int = 50
    store_dir: Optional[str] = None          # None -> VALE_MARCO_STORE_DIR, else memory only
    knowledge_ttl_days: int = 7


class MarcoBrain(VALEBrainInterface):
    """MARCO: general and cross-domain intelligence. A contributor, never a commander."""

    IDEMPOTENT = True
    VERSION = MARCO_VERSION

    def __init__(self, connector: Any, config: Optional[MarcoConfig] = None, clock: Optional[Callable[[], datetime]] = None) -> None:
        super().__init__(brain_name=BRAIN_NAME, connector=connector)
        self.config = config or MarcoConfig()
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._degraded: Optional[str] = _IMPORT_ERROR
        self._last_result: Optional[Dict[str, Any]] = None
        self._counters = {"think_calls": 0, "errors": 0, "publish_errors": 0, "commands": 0, "commands_denied": 0}
        self._started = self._clock()
        self.engine = self.store = self.knowledge = self.monitor = self.telemetry = None
        if self._degraded is None:
            try:
                self.telemetry = Telemetry()
                self.engine = MarcoEngine(clock=self._clock)
                self.store = AnalysisStore(capacity=self.config.max_analyses)
                path = None
                directory = self.config.store_dir or os.environ.get("VALE_MARCO_STORE_DIR")
                if directory:
                    path = os.path.join(directory, "marco_knowledge.json")
                self.knowledge = KnowledgeStore(clock=self._clock, path=path, ttl_days=self.config.knowledge_ttl_days)
                self.monitor = ExternalIntelligenceMonitor(clock=self._clock)
            except Exception as exc:  # noqa: BLE001
                self._degraded = f"{type(exc).__name__}: {exc}"[:300]

    # ==================================================================
    # identity, contract, health
    # ==================================================================

    def speaks(self) -> bool:
        if self.config.speak is not None:
            return bool(self.config.speak)
        return os.environ.get("VALE_MARCO_SPEAK", "").strip().lower() in TRUTHY

    def identity(self) -> Dict[str, Any]:
        base: Any = {}
        try:
            base = super().identity() if hasattr(super(), "identity") else {}
        except Exception:  # noqa: BLE001
            base = {}
        return jsonable({**(base if isinstance(base, dict) else {}), "brain": BRAIN_NAME, "role": "general and cross-domain intelligence",
                         "version": MARCO_VERSION, "commander": False, "verifier": False})

    def contract(self) -> Dict[str, Any]:
        return jsonable({
            "brain": BRAIN_NAME, "version": MARCO_VERSION, "contract_version": CONTRACT_VERSION, "degraded": self._degraded,
            "role": "general and cross-domain intelligence: understands, frames, assesses evidence, sets out alternatives, states limits",
            "connection": {"module": "MARCO.marco_brain", "class": "MarcoBrain", "constructor": "MarcoBrain(connector, config=None)",
                           "network_calls": ["think(state)", "receive_message(message=, state=, source_brain=, payload=)"]},
            "reads_from_state": ["user_message", "heroic_result (tasks whose target is MARCO)", "internet_results", "external_information_required",
                                 "internet_research_performed"],
            "publishes": {"shared_state_keys": list(SHARED_KEYS), "events": list(EVENTS), "contribution": "one 'analysis' contribution per state"},
            "never_emits_result_keys": list(FORBIDDEN_RESULT_KEYS),
            "speaks": {"default": False, "enable_with": "VALE_MARCO_SPEAK=1 or MarcoConfig(speak=True)",
                       "what_it_adds": "a 'voice' sentence ONLY when no supported answer exists (gaps, missing evidence); never advice, never a claim of verification"},
            "conclusion_levels": list(CONCLUSION_ORDER),
            "claim_labels": list(ALL_LABELS),
            "commands": list(COMMANDS),
            "authorities": {"read-only commands": "any caller",
                            "research / watch / unwatch / ingest / knowledge accept-reject-revise-supersede-rollback-link": list(ACTION_AUTHORITIES),
                            "record_verification / knowledge attach_verification": list(VERIFY_AUTHORITIES), "reset": list(RESET_AUTHORITIES)},
            "verification": "MARCO sends verification REQUESTS; only a verifier that is not MARCO can return a verdict, and only through the ledger can a hypothesis become a fact",
            "critic_rules": list(CRITIC_RULES),
            "limitations": list(GLOBAL_LIMITS) + [
                "think() uses only the evidence already in the shared state; it never searches (the 'research' command does, on request)",
                "monitoring is on demand only: there is no background service",
                "the knowledge store and the analysis store are in memory unless VALE_MARCO_STORE_DIR is set"],
        }, max_items=200, max_str=500)

    def health(self) -> Dict[str, Any]:
        with self._lock:
            degraded = self._degraded
            errors = self._counters["errors"] + self._counters["publish_errors"]
            ready = degraded is None
            status = "DEGRADED" if degraded else ("HEALTHY" if errors == 0 else "HEALTHY_WITH_ERRORS")
            out: Dict[str, Any] = {
                "brain": BRAIN_NAME, "version": MARCO_VERSION, "status": status, "ready": ready, "live": True, "degraded": degraded,
                "errors": {"total": errors, "think": self._counters["errors"], "publish": self._counters["publish_errors"]},
                "think_calls": self._counters["think_calls"], "commands": self._counters["commands"], "commands_denied": self._counters["commands_denied"],
                "idempotent": self.IDEMPOTENT, "speaks": self.speaks() if ready else False,
                "started": self._started.isoformat(), "checked": self._clock().isoformat()}
            if ready:
                out["stores"] = {"analyses": self.store.stats(), "knowledge": self.knowledge.stats(),
                                 "monitor": {"watches": len(self.monitor.watches()), "continuous_monitoring": False},
                                 "verification": self.engine.verification.summary()}
            return jsonable(out)

    def status(self) -> Dict[str, Any]:
        with self._lock:
            latest = self._last_result
            return jsonable({"brain": BRAIN_NAME, "version": MARCO_VERSION, "degraded": self._degraded, "think_calls": self._counters["think_calls"],
                             "latest": None if latest is None else {"analysis_id": latest.get("analysis_id"), "status": latest.get("status"),
                                                                    "conclusion": (latest.get("conclusion") or {}).get("status"), "phase": latest.get("phase")}})

    def reset(self) -> Dict[str, Any]:
        """Clear working memory, caches and telemetry. The KNOWLEDGE store and the monitor's watches are configuration and memory by design: kept."""

        with self._lock:
            cleared = {"analyses": 0, "verification_requests": 0}
            if self._degraded is None:
                cleared["analyses"] = self.store.clear()
                cleared["verification_requests"] = self.engine.verification.summary()["registered"]
                self.engine.verification = VerificationAdapter(clock=self._clock)
                self.telemetry.reset()
            self._last_result = None
            self._counters = {"think_calls": 0, "errors": 0, "publish_errors": 0, "commands": 0, "commands_denied": 0}
            self._degraded = _IMPORT_ERROR
            return {"ok": True, "brain": BRAIN_NAME, "cleared": cleared,
                    "kept": ["knowledge store (accepted knowledge, candidates and history)", "monitor watches"]}

    # ==================================================================
    # reading the shared state
    # ==================================================================

    @staticmethod
    def _state_get(state: Any, key: str, default: Any = None) -> Any:
        try:
            return state.get(key, default)
        except Exception:  # noqa: BLE001
            return default

    def _read_state(self, state: Any) -> Dict[str, Any]:
        text = ""
        try:
            text = str(getattr(state, "user_message", "") or "")
        except Exception:  # noqa: BLE001
            text = ""
        heroic = self._state_get(state, "heroic_result", {}) or {}
        heroic = heroic if isinstance(heroic, dict) else {}
        plan = heroic.get("execution_plan")
        blueprint = (plan.get("alpha_blueprint") or {}) if isinstance(plan, dict) else {}
        tasks = [t for t in (blueprint.get("tasks") or []) if isinstance(t, dict) and str(t.get("target", "")).upper() == BRAIN_NAME]
        if not text.strip():
            text = str(heroic.get("objective") or "")
        evidence = self._state_get(state, "internet_results", None)
        evidence = evidence if isinstance(evidence, (list, tuple)) else []
        extra_gaps = []
        if self._state_get(state, "external_information_required", False) and not evidence:
            extra_gaps.append({"kind": "EXTERNAL_INFORMATION_NOT_SUPPLIED",
                               "description": "HEROIC marked external information as required, but no search results were available to MARCO",
                               "how_to_resolve": "run the research step (the 'research' command) or supply sources"})
        task_id = heroic.get("mission_id") or ""
        try:
            task_id = task_id or str(getattr(state, "task_id", "") or "")
        except Exception:  # noqa: BLE001
            task_id = task_id or ""
        return {"text": " ".join(text.split())[:MAX_TEXT], "evidence": list(evidence), "tasks": tasks, "task_id": task_id or None,
                "extra_gaps": extra_gaps, "heroic_present": bool(heroic)}

    # ==================================================================
    # the shared pass
    # ==================================================================

    def think(self, state: Any) -> Dict[str, Any]:
        return self._guarded(state, "pass")

    def observe(self, state: Any) -> Dict[str, Any]:
        """Re-analyse with whatever the shared state holds NOW (for example after a search has delivered results)."""

        return self._guarded(state, "post_pass_observation")

    def _guarded(self, state: Any, phase: str) -> Dict[str, Any]:
        started = perf_counter()
        try:
            with self._lock:
                self._counters["think_calls"] += 1
                if self._degraded is not None:
                    return self._degraded_result(phase)
                self.telemetry.incr("think_calls")
                return self._run(state, phase, started)
        except Exception as exc:  # noqa: BLE001 - think() must never raise
            result = self._error_result(exc, phase, (perf_counter() - started) * 1000.0)
            self._safe_publish_error(state, result)
            return result

    def _run(self, state: Any, phase: str, started: float) -> Dict[str, Any]:
        inputs = self._read_state(state)
        if not inputs["text"]:
            result = self._base_result(phase)
            result.update({"status": MarcoStatus.NOT_APPLICABLE, "reason": "no question was present in the shared state", "analysis_id": None})
            self.telemetry.incr("think_not_applicable")
            self._last_result = jsonable(result)
            return self._last_result

        key = hashlib.sha1(f"{inputs['task_id']}|{inputs['text']}".encode("utf-8")).hexdigest()[:10]
        out = self._analyze(inputs["text"], evidence=inputs["evidence"], tasks=inputs["tasks"], request_id=f"MARCO-{key}", task_id=inputs["task_id"],
                            options={"extra_gaps": inputs["extra_gaps"]}, source="shared_state")
        result = self._assemble(out, phase, inputs, (perf_counter() - started) * 1000.0)
        self._publish(state, out, result, phase)
        self._last_result = result
        return result

    # ------------------------------------------------------------------
    # one analysis (used by the pass and by the analyze / research commands)
    # ------------------------------------------------------------------

    def _analyze(self, text: str, *, evidence: Any, tasks: Any = None, request_id: Optional[str] = None, task_id: Optional[str] = None,
                 options: Optional[Dict[str, Any]] = None, source: str = "command") -> Dict[str, Any]:
        out = self.engine.analyze(text, evidence_results=evidence, heroic_tasks=tasks, request_id=request_id, task_id=task_id, options=options)
        contract = out["contract"]
        self.store.put(out["analysis_id"], {"analysis_id": out["analysis_id"], "created": self._clock().isoformat(), "question": contract["question"],
                                            "status": out["status"], "source": source, "contract": contract, "ledger": out["ledger"],
                                            "request_ids": [r["id"] for r in out["verification_requests"]]})
        tm = self.telemetry
        tm.incr("analyses")
        tm.incr(f"analyses.{out['status'].lower()}")
        tm.observe("analysis_ms", out["elapsed_ms"])
        for stage in out["stages"]:
            tm.observe("stage." + stage["stage"].replace("+", "_"), stage["ms"])
        for kind in out["gap_kinds"]:
            tm.incr("gaps." + kind.lower())
        for label, n in out["claim_counts"].items():
            tm.incr("claims." + label.lower(), n)
        for issue in contract["critique"]["issues"]:
            tm.incr("critic." + issue["rule"].lower())
        tm.incr("contradiction_candidates", out["contradiction_candidates"])
        tm.incr("verification_requests", len(out["verification_requests"]))
        if out["withheld"]:
            tm.incr("analyses.withheld")
        proposed = 0
        if self.config.propose_knowledge:
            for cand in out["knowledge_candidates"]:
                try:
                    self.knowledge.propose(cand, analysis_id=out["analysis_id"])
                    proposed += 1
                except KnowledgeError:
                    continue
            tm.incr("knowledge_proposed", proposed)
        out["knowledge_proposed"] = proposed
        return out

    # ------------------------------------------------------------------
    # results
    # ------------------------------------------------------------------

    def _base_result(self, phase: str) -> Dict[str, Any]:
        return {"brain": BRAIN_NAME, "version": MARCO_VERSION, "phase": phase, "speaks": False,
                "note": "MARCO contributes understanding and evidence assessment; it does not command, verify or decide"}

    def _assemble(self, out: Dict[str, Any], phase: str, inputs: Dict[str, Any], elapsed_ms: float) -> Dict[str, Any]:
        c = out["contract"]
        concl = c["conclusion"]
        voice = out["proposed_voice"]
        speak = self.speaks() and voice is not None
        result = self._base_result(phase)
        result.update({
            "status": MarcoStatus.BLOCKED if out["status"] == "BLOCKED" else MarcoStatus.ANALYZED,
            "analysis_id": out["analysis_id"], "task_id": c.get("task_id"),
            "conclusion": {"status": out["status"], "statement": concl["statement"], "limits": concl["limits"][:6],
                           "what_would_change_it": concl["what_would_change_it"][:6], "supported_by": len(concl["supported_by"]), "withheld": out["withheld"]},
            "scope": {"domains": c["scope"]["domains"], "intents": c["scope"]["intents"], "time_sensitivity": c["scope"]["time_sensitivity"],
                      "as_of": c["scope"]["as_of"], "needs_live_data": c["scope"]["needs_live_data"]},
            "counts": {"claims": c["epistemic_labels"], "sources": c["source_summary"]["source_count"], "independent_sources": c["source_summary"]["independent_source_count"],
                       "contradiction_candidates": out["contradiction_candidates"], "verification_requests": len(out["verification_requests"]),
                       "knowledge_candidates": len(out["knowledge_candidates"]), "knowledge_proposed": out.get("knowledge_proposed", 0)},
            "gaps": out["gap_kinds"],
            "tasks": [{"task_id": t["task_id"], "name": t["name"], "status": t["status"], "answer_established": t["answer_established"], "delivered": t["delivered"]}
                      for t in c["tasks"]],
            "critique": {"counts": c["critique"]["counts"], "downgraded_from": c["critique"].get("downgraded_from"), "fail_closed": c["critique"]["fail_closed"]},
            "evidence": {"supplied": len(inputs["evidence"]), "origin": "shared_state.internet_results" if inputs["evidence"] else "none supplied",
                         "used_only_what_was_supplied": True},
            "proposed_voice": voice, "speaks": speak,
            "timing_ms": {"analysis": out["elapsed_ms"], "total": round(elapsed_ms, 3)},
        })
        if speak:
            result["voice"] = voice
        return jsonable(result)

    def _error_result(self, exc: BaseException, phase: str, elapsed_ms: float) -> Dict[str, Any]:
        self._counters["errors"] += 1
        try:
            if self.telemetry is not None:
                self.telemetry.incr("errors.think")
        except Exception:  # noqa: BLE001
            pass
        result = self._base_result(phase)
        result.update({"status": MarcoStatus.ERROR, "error": f"{type(exc).__name__}: {exc}"[:300], "analysis_id": None,
                       "note": "MARCO failed on this pass; the rest of VALE is unaffected"})
        return jsonable(result)

    def _degraded_result(self, phase: str) -> Dict[str, Any]:
        result = self._base_result(phase)
        result.update({"status": MarcoStatus.ERROR, "error": f"MARCO engine unavailable: {self._degraded}", "analysis_id": None, "degraded": True})
        return jsonable(result)

    # ------------------------------------------------------------------
    # publishing (marco_* keys only)
    # ------------------------------------------------------------------

    @staticmethod
    def _publishable(contract: Dict[str, Any]) -> Dict[str, Any]:
        """The contract as it goes into the shared state: the bulky, re-derivable parts are shortened (the analysis store keeps everything)."""

        slim = dict(contract)
        trimmed = []
        for key, limit in (("evidence", 30), ("sources", 30)):
            if isinstance(slim.get(key), list) and len(slim[key]) > limit:
                slim[key] = slim[key][:limit]
                trimmed.append(key)
        rel = dict(slim.get("relationships") or {})
        world = dict(rel.get("world") or {})
        if len(world.get("entities", [])) > 15:
            world["entities"] = world["entities"][:15]
            rel["world"] = world
            slim["relationships"] = rel
            trimmed.append("relationships.world.entities")
        slim["trimmed_for_shared_state"] = trimmed
        return slim

    def _publish(self, state: Any, out: Dict[str, Any], result: Dict[str, Any], phase: str) -> None:
        if state is None:
            return
        try:
            stamp = self._clock().isoformat()
            compact = {"status": result["status"], "conclusion": result["conclusion"]["status"], "analysis_id": out["analysis_id"], "phase": phase,
                       "withheld": out["withheld"], "version": MARCO_VERSION, "updated_at": stamp}
            state.set("marco_status", compact)
            state.set("marco_result", result)
            state.set("marco_analysis", jsonable(self._publishable(out["contract"]), max_items=300, max_str=900))
            state.set("marco_verification_requests", out["verification_requests"])
            state.set("marco_knowledge_candidates", out["knowledge_candidates"])
            event = ("marco_observation_updated" if phase != "pass" else
                     ("marco_analysis_blocked" if result["status"] == MarcoStatus.BLOCKED else "marco_analysis_ready"))
            state.event(event, BRAIN_NAME, payload={"analysis_id": out["analysis_id"], "conclusion": result["conclusion"]["status"],
                                                    "gaps": result["gaps"][:8], "verification_requests": len(out["verification_requests"])})
            if phase == "pass" and self.config.contribute:
                already = False
                try:
                    already = any(getattr(c, "kind", None) == "analysis" for c in state.contributions_from(BRAIN_NAME))
                except Exception:  # noqa: BLE001
                    already = False
                if not already:
                    self.contribute(state, "analysis",
                                    {"analysis_id": out["analysis_id"], "conclusion": result["conclusion"]["status"], "gaps": result["gaps"][:8],
                                     "counts": result["counts"]["claims"]},
                                    confidence=0.0, importance=0.5,
                                    metadata={"confidence_meaning": "MARCO attaches no probability to its analysis; read conclusion.status and limits"})
        except Exception:  # noqa: BLE001 - publishing must never break the pass
            self._counters["publish_errors"] += 1

    def _safe_publish_error(self, state: Any, result: Dict[str, Any]) -> None:
        if state is None:
            return
        try:
            state.event("marco_error", BRAIN_NAME, payload={"error": result.get("error")})
        except Exception:  # noqa: BLE001
            pass

    # ==================================================================
    # public helpers
    # ==================================================================

    def analyze(self, text: str, evidence: Any = None, **options: Any) -> Dict[str, Any]:
        """Analyse a question directly. Returns the full contract wrapped in a result (nothing is published)."""

        with self._lock:
            if self._degraded is not None:
                return self._degraded_result("analyze")
            text = " ".join(str(text or "").split())[:MAX_TEXT]
            started = perf_counter()
            out = self._analyze(text, evidence=evidence, tasks=options.pop("tasks", None), request_id=options.pop("request_id", None),
                                task_id=options.pop("task_id", None), options=options, source="analyze")
            inputs = {"evidence": list(evidence) if isinstance(evidence, (list, tuple)) else []}
            result = self._assemble(out, "analyze", inputs, (perf_counter() - started) * 1000.0)
            result["contract"] = out["contract"]
            return jsonable(result, max_items=400, max_str=1200)

    def explain(self, analysis_id: Optional[str] = None) -> Dict[str, Any]:
        """Plain-language reasons for a stored analysis: why this conclusion, what is missing, what would change it."""

        with self._lock:
            if self._degraded is not None:
                return {"ok": False, "error": f"MARCO engine unavailable: {self._degraded}"}
            rec = self.store.get(analysis_id) if analysis_id else self.store.latest()
            if rec is None:
                return {"ok": False, "error": "no such analysis is stored" if analysis_id else "no analysis has been made yet"}
            c = rec["contract"]
            concl, status = c["conclusion"], c["conclusion"]["status"]
            why: List[str] = []
            if status == "BLOCKED":
                why.append("a material gap or a failed check means MARCO cannot give an analysis of this question as asked")
                why += [f"gap {g['kind']}: {g['description']}" for g in c["gaps"] if g.get("material")]
                if c["critique"].get("withheld"):
                    why.append("MARCO's own consistency check failed, so the conclusion was withheld")
            elif status == "INSUFFICIENT_EVIDENCE":
                why.append("no usable, on-topic and recent-enough evidence was available, so no factual conclusion is drawn")
            elif status == "PARTIALLY_SUPPORTED":
                why.append("some evidence exists, but not enough to call anything supported")
            else:
                why.append("two or more independent, relevant, acceptable and fresh-enough sources report consistent content and nothing material is contradicted")
            why += concl.get("limits", [])
            issues = [{"rule": i["rule"], "severity": i["severity"], "detail": i["detail"]} for i in c["critique"]["issues"]]
            return jsonable({"ok": True, "analysis_id": rec["analysis_id"], "status": status, "statement": concl["statement"], "why": why,
                             "needs": [g["how_to_resolve"] for g in c["gaps"] if g.get("how_to_resolve")][:6], "what_would_change_it": concl["what_would_change_it"],
                             "critic_issues": issues[:10],
                             "verification_requests": [{"id": r["id"], "claim": r["claim_id"], "priority": r["priority"], "reasons": r["reasons"]}
                                                       for r in c["verification_requests"]][:10],
                             "tasks": [{"name": t["name"], "status": t["status"], "answer_established": t["answer_established"]} for t in c["tasks"]],
                             "note": "reasons are generated from the stored analysis; nothing here is verified"})

    # ==================================================================
    # commands
    # ==================================================================

    def receive_message(self, message: str = "", state: Any = None, source_brain: str = "", payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        source = str(source_brain or "").strip().upper()
        data = payload if isinstance(payload, dict) else {}
        command = str(data.get("type") or data.get("command") or "").strip().lower()
        try:
            with self._lock:
                self._counters["commands"] += 1
                if not command:
                    return self._reply(False, "", error="no command: send payload={'type': <command>}", commands=list(COMMANDS))
                if command not in COMMANDS:
                    return self._reply(False, command, error=f"unknown command '{command}'", commands=list(COMMANDS))
                if self._degraded is not None and command not in ("health", "status", "contract"):
                    return self._reply(False, command, error=f"MARCO engine unavailable: {self._degraded}", code="DEGRADED")
                allowed = AUTHORITY_BY_COMMAND.get(command)
                if allowed is not None and source not in allowed:
                    return self._deny(command, source, allowed)
                if self._degraded is None:
                    self.telemetry.incr("commands." + command)
                return self._dispatch(command, state, source, data, message)
        except Exception as exc:  # noqa: BLE001 - a command must never raise into the network
            self._counters["errors"] += 1
            return self._reply(False, command, error=f"{type(exc).__name__}: {exc}"[:300])

    def _deny(self, command: str, source: str, allowed: Any) -> Dict[str, Any]:
        self._counters["commands_denied"] += 1
        if self._degraded is None:
            self.telemetry.incr("commands.denied")
        return self._reply(False, command, error=f"'{source or 'UNKNOWN'}' is not authorised for '{command}'", authorised=list(allowed), code="DENIED")

    @staticmethod
    def _reply(ok: bool, command: str, **fields: Any) -> Dict[str, Any]:
        return jsonable({"brain": BRAIN_NAME, "ok": ok, "command": command, **fields}, max_items=400, max_str=1200)

    def _dispatch(self, command: str, state: Any, source: str, data: Dict[str, Any], message: str) -> Dict[str, Any]:
        if command == "health":
            return self._reply(True, command, health=self.health())
        if command == "status":
            return self._reply(True, command, status=self.status())
        if command == "contract":
            return self._reply(True, command, contract=self.contract())
        if command == "telemetry":
            return self._reply(True, command, telemetry=self.telemetry.snapshot(), engine_note="measured in this process only")
        if command == "reset":
            return self._reply(True, command, **{k: v for k, v in self.reset().items() if k != "ok"})
        if command == "explain":
            ex = self.explain(data.get("analysis_id"))
            return self._reply(bool(ex.get("ok")), command, **{k: v for k, v in ex.items() if k != "ok"})

        if command in ("analyze", "research"):
            return self._cmd_analyze(command, state, data, message)
        if command == "patterns":
            return self._cmd_patterns(data)
        if command == "scenario":
            result = ScenarioBuilder().build(data.get("subject"), horizon=data.get("horizon"), drivers=data.get("drivers"), domains=data.get("domains"))
            return self._reply(True, command, scenarios=result)
        if command == "compare":
            result = ComparisonFramework().build(data.get("items"), data.get("domains"), data.get("evidence"), requested_count=data.get("requested_count"))
            return self._reply(True, command, comparison=result)
        if command == "critique":
            return self._cmd_critique(data)
        if command == "knowledge":
            return self._cmd_knowledge(source, data)
        if command == "record_verification":
            return self._cmd_record_verification(source, data)
        if command in ("watch", "unwatch", "ingest", "monitor_status"):
            return self._cmd_monitor(command, state, data)
        return self._reply(False, command, error="not implemented")

    # --- analyze / research ----------------------------------------------------------

    def _cmd_analyze(self, command: str, state: Any, data: Dict[str, Any], message: str) -> Dict[str, Any]:
        text = " ".join(str(data.get("text") or data.get("question") or message or "").split())[:MAX_TEXT]
        evidence = data.get("evidence")
        if evidence is None and state is not None:
            evidence = self._state_get(state, "internet_results", None)
        if not text and state is not None:
            text = self._read_state(state)["text"]
        if not text:
            return self._reply(False, command, error="no question was given (payload 'text')")
        research: Optional[Dict[str, Any]] = None
        if command == "research":
            n = max(1, min(int(data.get("num_results", 5) or 5), 10))
            query = " ".join(str(data.get("query") or text).split())[:300]
            results: Any = []
            error = None
            try:
                results = self.search_web(query, n) or []
            except Exception as exc:  # noqa: BLE001
                error = f"{type(exc).__name__}: {exc}"[:200]
            evidence = results if isinstance(results, (list, tuple)) else []
            research = {"performed": True, "query": query, "results_returned": len(evidence), "error": error,
                        "note": "this is the only place MARCO searches, and only because an authorised caller asked for it"}
        options = {k: data[k] for k in ("series", "drivers", "horizon", "mediator", "items", "cases", "high_impact") if k in data}
        out = self.analyze(text, evidence, **options)
        reply = self._reply(True, command, result=out)
        if research is not None:
            reply["research"] = jsonable(research)
        return reply

    # --- patterns ----------------------------------------------------------------------

    def _cmd_patterns(self, data: Dict[str, Any]) -> Dict[str, Any]:
        series = data.get("series")
        if not isinstance(series, dict):
            return self._reply(False, "patterns", error="payload 'series' must be a dict with 'values' and/or 'x' and 'y'")
        results = self.engine._run_patterns(series)  # noqa: SLF001 - the engine's own helper, kept in one place
        if not results:
            return self._reply(False, "patterns", error="'series' needs 'values', or both 'x' and 'y'")
        tiers = None
        relation = data.get("relation")
        if isinstance(relation, dict) and (relation.get("a") and relation.get("b")):
            built = self.engine.scaffold.build(relation["a"], relation["b"], relation_kind=relation.get("kind", "causal"))
            hyp = HypothesisEngine()
            hyp.register_all(built["hypotheses"])
            for r in results:
                hyp.apply_pattern(r)
            tiers = {h["kind"] + ("/" + str(h.get("confounder")) if h.get("confounder") else ""): hyp.tier(h["id"]) for h in built["hypotheses"]}
        return self._reply(True, "patterns", results=results, hypothesis_tiers=tiers,
                           note="patterns are sources of hypotheses, never proof; the series are not verified")

    # --- critique ----------------------------------------------------------------------

    def _cmd_critique(self, data: Dict[str, Any]) -> Dict[str, Any]:
        aid = data.get("analysis_id")
        rec = self.store.get(aid) if aid else self.store.latest()
        if rec is None:
            return self._reply(False, "critique", error="no such analysis is stored")
        if not rec.get("ledger"):
            return self._reply(False, "critique", error="the stored analysis no longer has its ledger", analysis_id=rec["analysis_id"])
        c = rec["contract"]
        ledger = EpistemicLedger.from_dict(rec["ledger"], clock=self._clock)
        hyp = {"hypotheses": c["alternatives"]["hypotheses"]["hypotheses"]} if c["alternatives"]["hypotheses"]["count"] else None
        authored = [{"where": "conclusion", "kind": "conclusion", "text": c["conclusion"]["statement"]}]
        if c.get("proposed_voice"):
            authored.append({"where": "proposed_voice", "kind": "voice", "text": c["proposed_voice"]})
        review = self.engine.critic.review(
            ledger=ledger, conclusion=c["conclusion"], summary=c["source_summary"], time={"sensitivity": c["scope"]["time_sensitivity"]},
            intents=c["scope"]["intents"], gaps=c["gaps"], hypotheses=hyp, patterns=c["frames"].get("patterns"),
            scenarios=(c["frames"].get("scenarios") or {}).get("scenarios", []), analogy=c["frames"].get("analogy"), authored=authored,
            as_of=c["scope"]["as_of"], source_freshness={s["id"]: s["freshness"]["class"] for s in c.get("sources", [])})
        return self._reply(True, "critique", analysis_id=rec["analysis_id"], review=review,
                           note="a fresh review of the stored analysis; self-critique is quality control, not independent proof")

    # --- knowledge ---------------------------------------------------------------------

    def _cmd_knowledge(self, source: str, data: Dict[str, Any]) -> Dict[str, Any]:
        action = str(data.get("action") or "list").strip().lower()
        k = self.knowledge
        if action in KNOWLEDGE_READ:
            if action == "list":
                return self._reply(True, "knowledge", entries=k.list_entries(status=data.get("status"), label=data.get("label"),
                                                                             include_expired=bool(data.get("include_expired", True)),
                                                                             limit=int(data.get("limit", 50) or 50)))
            if action == "search":
                return self._reply(True, "knowledge", entries=k.search(data.get("terms") or [], limit=int(data.get("limit", 10) or 10),
                                                                       include_expired=bool(data.get("include_expired", False))))
            if action == "get":
                entry = k.get(str(data.get("id") or ""))
                return self._reply(entry is not None, "knowledge", entry=entry, **({} if entry else {"error": "no such entry"}))
            return self._reply(True, "knowledge", stats=k.stats())
        if action not in KNOWLEDGE_WRITE + KNOWLEDGE_VERIFY:
            return self._reply(False, "knowledge", error=f"unknown action '{action}'", actions=list(KNOWLEDGE_READ + KNOWLEDGE_WRITE + KNOWLEDGE_VERIFY))
        needed = VERIFY_AUTHORITIES if action in KNOWLEDGE_VERIFY else ACTION_AUTHORITIES
        if source not in needed:
            return self._deny("knowledge." + action, source, needed)
        try:
            eid = str(data.get("id") or "")
            if action == "accept":
                entry = k.review(eid, "ACCEPT", source, str(data.get("note") or ""))
            elif action == "reject":
                entry = k.review(eid, "REJECT", source, str(data.get("note") or ""))
            elif action == "revise":
                entry = k.revise(eid, by=source, reason=str(data.get("reason") or ""), statement=data.get("statement"), context=data.get("context"))
            elif action == "supersede":
                entry = k.supersede(eid, str(data.get("new_id") or ""), source, str(data.get("note") or ""))
            elif action == "rollback":
                entry = k.rollback(eid, source, str(data.get("note") or ""), to_version=data.get("to_version"))
            elif action == "link_contradiction":
                k.link_contradiction(eid, str(data.get("other_id") or ""), str(data.get("note") or ""))
                entry = k.get(eid)
            else:
                entry = k.attach_verification(eid, str(data.get("verifier") or source), str(data.get("verdict") or ""), str(data.get("basis") or ""))
        except KnowledgeError as exc:
            return self._reply(False, "knowledge", action=action, error=str(exc))
        self.telemetry.incr("knowledge." + action)
        return self._reply(True, "knowledge", action=action, entry=entry)

    # --- verification ------------------------------------------------------------------

    def _cmd_record_verification(self, source: str, data: Dict[str, Any]) -> Dict[str, Any]:
        rid = str(data.get("request_id") or "")
        verifier = str(data.get("verifier") or source)
        adapter = self.engine.verification
        request = adapter.get(rid)
        if request is None:
            return self._reply(False, "record_verification", error=f"unknown verification request '{rid}'")
        rec = self.store.get(request.get("analysis_id", ""))
        ledger, ledger_note = None, None
        if rec and rec.get("ledger"):
            candidate = EpistemicLedger.from_dict(rec["ledger"], clock=self._clock)
            if candidate.validate():
                ledger_note = "the stored ledger failed its consistency check, so the verdict was recorded on the request only"
            else:
                ledger = candidate
        else:
            ledger_note = "the analysis is no longer stored, so the verdict was recorded on the request only"
        try:
            outcome = adapter.record_result(rid, verifier, data.get("verdict", ""), str(data.get("basis") or ""), ledger)
        except VerificationError as exc:
            return self._reply(False, "record_verification", error=str(exc))
        if ledger is not None and rec is not None:
            for r in rec["contract"].get("verification_requests", []):
                if r["id"] == rid:
                    r.update({"status": outcome["request"]["status"], "result": outcome["request"]["result"]})
            self.store.update(rec["analysis_id"], ledger=ledger.to_dict(), contract=rec["contract"])
        attached = []
        for entry in self.knowledge.list_entries(limit=500):
            full = self.knowledge.get(entry["id"]) or {}
            if full.get("claim_id") == request.get("claim_id") and request.get("analysis_id") in (full.get("analysis_ids") or []):
                try:
                    self.knowledge.attach_verification(entry["id"], verifier, outcome["request"]["result"]["verdict"], str(data.get("basis") or ""))
                    attached.append(entry["id"])
                except KnowledgeError:
                    continue
        self.telemetry.incr("verification_results")
        return self._reply(True, "record_verification", outcome=outcome, knowledge_entries_updated=attached, ledger_note=ledger_note,
                           note="a verdict from an independent verifier; MARCO did not and cannot verify anything itself")

    # --- monitor -----------------------------------------------------------------------

    def _cmd_monitor(self, command: str, state: Any, data: Dict[str, Any]) -> Dict[str, Any]:
        m = self.monitor
        try:
            if command == "monitor_status":
                return self._reply(True, command, monitor=m.status())
            if command == "watch":
                return self._reply(True, command, watch=m.watch(str(data.get("name") or ""), data.get("terms") or [], data.get("domains")),
                                   note="watches live in memory only and detect changes only when evidence is supplied")
            if command == "unwatch":
                return self._reply(True, command, removed=m.unwatch(str(data.get("name") or "")))
            items = data.get("items")
            if items is None and state is not None:
                items = self._state_get(state, "internet_results", None)
            return self._reply(True, command, **m.ingest(items, watch=data.get("watch")))
        except MonitorError as exc:
            return self._reply(False, command, error=str(exc))


__all__ = ["ACTION_AUTHORITIES", "BRAIN_NAME", "COMMANDS", "FORBIDDEN_RESULT_KEYS", "MARCO_VERSION", "MarcoBrain", "MarcoConfig", "MarcoStatus",
           "RESET_AUTHORITIES", "SHARED_KEYS", "VERIFY_AUTHORITIES"]
