"""
VALE COGNITIVE — Supporting Cognitive Systems 2.0.0  (blueprint reference 1.0)

This is the Cognitive Brain: the shared cognitive infrastructure that lets
VALE's specialist brains work as one coherent, evidence-disciplined system.
It is not a boss brain and it is not an additional main brain. It supports
them.

    Cognitive Fabric          systems/fabric.py       typed, versioned, authorised messages
    Shared Cognitive State    systems/state.py        ownership, versions, conflicts
    Event Bus                 systems/events.py       delivery, retries, dedupe, dead letters
    Routing System            systems/routing.py      capability to brain/service, explained
    Memory System             systems/memory.py       governed, with provenance and expiry
    Knowledge System          systems/knowledge.py    ESTABLISHED only after verification
    Reasoning System          systems/reasoning.py    auditable reasoning primitives
    MCVL                      systems/mcvl.py         claim verification, block or downgrade
    Evolution System          systems/evolution.py    measured, gated, reversible improvement
    Unity Cell Fabric         PROPOSAL: not implemented; waiting for approval (blueprint 3.10)

It drops into the existing VALE backend as `CognitiveBrain(connector)`, the
same constructor and registration the network already uses, and speaks the
interfaces that already exist:

    network           think(state), receive_message(...), attach_network()
    SUPERVISOR        health(), contract(), reset(), "supervisor_alert"
    UNITY             unity_manifest(), "verify", "retrieve", "store"
    MARCO             answers its verification requests (record_verification)
    LEGEND            verifies the claims it packages for MCVL, never self-certifying
    FEELING           "challenge" -> MCVLChallengeResult shape

Nothing here changes another brain's state keys, and nothing here puts text
into the user-facing answer. Results travel in structured fields only.

Failure containment: think() and receive_message() never raise. A problem is
reported as a degraded, explicit result, never as a false success.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, List, Mapping, Optional

try:                                        # same imports the other brains use
    from vale_brain_interface import VALEBrainInterface
except Exception:                           # pragma: no cover - lets the package import in isolation
    VALEBrainInterface = object             # type: ignore

from .systems import adapters
from .systems.contracts import (
    BLUEPRINT_REFERENCE,
    CONTRACT_VERSION,
    SYSTEM_NAME,
    SYSTEM_VERSION,
    Action,
    Claim,
    Evidence,
    Provenance,
    Stance,
    Verdict,
    bounded,
    clip,
    iso,
    new_id,
)
from .systems.events import EventBus
from .systems.evolution import EvolutionSystem
from .systems.fabric import CognitiveFabric, ComponentContract
from .systems.knowledge import KnowledgeSystem
from .systems.mcvl import MCVL, compare_statements
from .systems.memory import DEFAULT_WRITERS, EPISODIC, JsonFileStore, MemorySystem
from .systems.reasoning import ReasoningSystem
from .systems.routing import CapabilityRouter, RoutingPolicy
from .systems.state import CognitiveSharedState, StatePolicy

BRAIN_NAME = "COGNITIVE"
ROLE = "SUPPORTING_COGNITIVE_SYSTEM"

CAPABILITIES = ("cognitive_support", "verification", "mcvl", "memory", "knowledge", "reasoning", "evolution")

KNOWN_IDENTITIES = (
    "HEROIC", "ALPHA", "LEGEND", "MARCO", "FEELINGS", "FEELING", "SUPERVISOR", "UNITY", "DRIVER",
    "COGNITIVE", "MCVL", "MEMORY", "KNOWLEDGE", "REASONING", "EVOLUTION", "OPERATOR", "OWNER", "USER", "SYSTEM",
)

ADMIN = frozenset({"UNITY", "SUPERVISOR", "OPERATOR", "OWNER", "USER", "COGNITIVE"})
WRITERS = frozenset(DEFAULT_WRITERS)

# Words in a SUPERVISOR incident that point at a data/evidence source rather than a brain
_EVIDENCE_SOURCES = ("exa", "wikipedia", "search", "connector", "internet", "web", "feed", "market_data", "data_source")

COMMANDS = (
    "status", "health", "contract", "manifest", "components",
    "verify", "verify_claims", "challenge", "mcvl_challenge",
    "retrieve", "store", "remember", "recall", "forget", "correct", "resolve_memory_conflict",
    "assert_claim", "query_knowledge", "link_verification", "refute_claim",
    "reason", "route", "telemetry",
    "evolution_propose", "evolution_evaluate", "evolution_approve", "evolution_status",
    "supervisor_alert", "reset", "connect_unity",
)


@dataclass(frozen=True)
class CognitiveConfig:
    memory_path: Optional[str] = None
    knowledge_path: Optional[str] = None
    auto_deliver_verdicts: bool = False     # send verdicts for MARCO's requests back to MARCO during think()
    connect_unity: bool = False             # present MCVL/MEMORY/KNOWLEDGE/REASONING/EVOLUTION to UNITY as named components
    max_incidents: int = 200

    @classmethod
    def from_env(cls) -> "CognitiveConfig":
        truthy = ("1", "true", "yes", "on")

        return cls(
            memory_path=os.environ.get("VALE_COGNITIVE_MEMORY_PATH") or None,
            knowledge_path=os.environ.get("VALE_COGNITIVE_KNOWLEDGE_PATH") or None,
            auto_deliver_verdicts=os.environ.get("VALE_COGNITIVE_AUTO_VERDICTS", "").strip().lower() in truthy,
            connect_unity=os.environ.get("VALE_COGNITIVE_CONNECT_UNITY", "").strip().lower() in truthy,
        )


class CognitiveBrain(VALEBrainInterface):                     # type: ignore[misc]
    """Supporting Cognitive Systems, as one brain on the VALE network."""

    VERSION = SYSTEM_VERSION

    def __init__(self, connector: Any = None, config: Optional[CognitiveConfig] = None) -> None:
        try:
            super().__init__(brain_name=BRAIN_NAME, connector=connector)
        except TypeError:                                     # isolated import without the interface
            self.brain_name = BRAIN_NAME
            self.network = None

        self.config = config or CognitiveConfig.from_env()
        self._lock = threading.RLock()
        self._started = time.time()
        self._counters = {"think_calls": 0, "think_errors": 0, "messages": 0, "commands_denied": 0,
                          "verdicts_delivered": 0, "verdict_delivery_failures": 0, "alerts": 0, "resets": 0}
        self._last_think_ms = 0.0
        self._incidents: Deque[Dict[str, Any]] = deque(maxlen=self.config.max_incidents)
        self._degraded_reasons: List[str] = []
        self._unity_link: Dict[str, Any] = {"state": "NOT_REQUESTED"}
        self._unity_link_lock = threading.Lock()
        self._service_components: Dict[str, "ServiceComponent"] = {}

        # ---- shared infrastructure ------------------------------------------------
        self.bus = EventBus()
        self.router = CapabilityRouter(None, RoutingPolicy.default())
        self.fabric = CognitiveFabric(self.bus, self.router, known_identities=KNOWN_IDENTITIES)
        self.state_policy = self._build_state_policy()

        # ---- cognitive services -----------------------------------------------------
        memory_store = JsonFileStore(self.config.memory_path) if self.config.memory_path else None
        knowledge_store = JsonFileStore(self.config.knowledge_path) if self.config.knowledge_path else None

        self.memory = MemorySystem(memory_store, autosave=memory_store is not None, bus=self.bus)
        self.knowledge = KnowledgeSystem(knowledge_store, autosave=knowledge_store is not None, bus=self.bus)
        self.mcvl = MCVL()
        self.reasoning = ReasoningSystem()
        self.evolution = EvolutionSystem(bus=self.bus)

        self.mcvl.register_reference("knowledge", self.knowledge.evidence_for)
        self.mcvl.register_reference("memory", self._memory_evidence)

        self._register_components()
        self._subscribe_telemetry()

        for name, version in (("mcvl", SYSTEM_VERSION), ("memory", SYSTEM_VERSION), ("knowledge", SYSTEM_VERSION),
                              ("reasoning", SYSTEM_VERSION), ("evolution", SYSTEM_VERSION), ("fabric", SYSTEM_VERSION)):
            self.evolution.register_version(f"COGNITIVE.{name}", version)

    # ==================================================================
    # Wiring
    # ==================================================================

    @staticmethod
    def _build_state_policy() -> StatePolicy:
        """Ownership as frozen by the blueprint: each brain owns its own namespace."""

        policy = StatePolicy()
        policy.declare("cognitive_*", "COGNITIVE", description="outputs of the supporting cognitive systems")

        for pattern, owner, extra in (
            ("heroic_*", "HEROIC", ()), ("alpha_*", "ALPHA", ()), ("legend_*", "LEGEND", ()),
            ("marco_*", "MARCO", ()), ("feelings_*", "FEELINGS", ("FEELING",)),
            ("supervisor_*", "SUPERVISOR", ()), ("unity_*", "UNITY", ()), ("driver_*", "DRIVER", ()),
        ):
            policy.declare(pattern, owner, writers=extra)

        return policy

    def attach_network(self, network: Any) -> None:
        try:
            super().attach_network(network)
        except Exception:
            self.network = network

        self.router.attach_network(network)

        for name in getattr(network, "brain_names", lambda: [])():
            self.fabric.trust_identity(name)

    def _register_components(self) -> None:
        """Make each service a first-class, routable, contract-bearing component."""

        services = (
            ("MCVL", ("verification", "mcvl"), self._svc_verify, {"verify": "1.0", "verify_claims": "1.0", "challenge": "1.0"}),
            ("MEMORY", ("memory",), self._svc_memory, {"retrieve": "1.0", "store": "1.0", "recall": "1.0", "remember": "1.0"}),
            ("KNOWLEDGE", ("knowledge",), self._svc_knowledge, {"retrieve": "1.0", "store": "1.0", "query": "1.0"}),
            ("REASONING", ("reasoning",), self._svc_reason, {"reason": "1.0"}),
            ("EVOLUTION", ("evolution",), self._svc_evolution, {"status": "1.0", "propose": "1.0"}),
        )

        for name, capabilities, handler, accepts in services:
            self.fabric.register(ComponentContract(
                name=name, kind="service", capabilities=frozenset(capabilities), accepts=accepts,
                handler=lambda envelope, _h=handler: _h(envelope.type, envelope.payload, envelope.source),
                description=f"{name} (part of COGNITIVE)",
            ))
            self.router.register_service(
                name, capabilities, owner=BRAIN_NAME, health=lambda _n=name: self._service_health(_n),
                handler=lambda message="", state=None, source_brain="COGNITIVE", payload=None, _h=handler: _h(
                    str((payload or {}).get("type") or "status"), dict(payload or {}), source_brain),
            )

    def _subscribe_telemetry(self) -> None:
        def count(event: Any) -> None:
            self.evolution.telemetry.count(f"event.{event.type}")

        for pattern in ("state.conflict", "memory.conflict", "knowledge.refuted", "fabric.request.failed",
                        "evolution.regression", "evolution.rolled_back"):
            self.bus.subscribe(pattern, count, f"telemetry:{pattern}")

    def _memory_evidence(self, claim: Claim) -> List[Evidence]:
        """Memory is weak evidence: relevant, remembered, never verified."""

        out: List[Evidence] = []

        for row in self.memory.recall(claim.text, limit=3, min_relevance=0.3, reader="COGNITIVE"):
            out.append(Evidence(
                content=row["content"],
                provenance=Provenance(source=row["writer"].lower(), kind="memory", locator=row["id"],
                                      observed_at=row["updated_at"], retrieved_at=iso()),
                stance=Stance.UNSPECIFIED, reliability=row["confidence"],
            ))

        return out

    # ==================================================================
    # Identity, health, contract
    # ==================================================================

    def identity(self) -> Dict[str, Any]:
        try:
            base = dict(super().identity())
        except Exception:
            base = {"brain": BRAIN_NAME}

        base.update({
            "system": SYSTEM_NAME, "version": SYSTEM_VERSION, "role": ROLE,
            "contract_version": CONTRACT_VERSION, "blueprint_reference": BLUEPRINT_REFERENCE,
        })
        return base

    def unity_manifest(self) -> Dict[str, Any]:
        """Read by UNITY at discovery. Declares what this component truly provides."""

        return {
            "category": "SUPPORTING_BRAIN",
            "role": "Supporting Cognitive Systems: verification (MCVL), memory, knowledge, reasoning, evolution",
            "version": SYSTEM_VERSION,
            "capabilities": list(CAPABILITIES),
            "contract_version": CONTRACT_VERSION,
        }

    def _components(self) -> Dict[str, Dict[str, Any]]:
        """What is actually implemented, and what is only declared. No overclaiming."""

        def entry(state: str, **info: Any) -> Dict[str, Any]:
            return {"state": state, **info}

        return {
            "cognitive_fabric": entry("ACTIVE", contracts=len(self.fabric.contracts())),
            "shared_cognitive_state": entry("ACTIVE", governed_prefixes=len(self.state_policy.owners())),
            "event_bus": entry("ACTIVE", subscribers=len(self.bus.subscribers())),
            "routing_system": entry("ACTIVE", services=self.router.stats()["services"]),
            "memory_system": entry("ACTIVE", persistent=self.memory.stats()["persistent"], records=self.memory.stats()["records"]),
            "knowledge_system": entry("ACTIVE", persistent=self.knowledge.stats()["persistent"], claims=self.knowledge.stats()["claims"]),
            "reasoning_system": entry("ACTIVE", methods=list(ReasoningSystem.METHODS)),
            "mcvl": entry("ACTIVE", reports=self.mcvl.stats()["reports"]),
            "evolution_system": entry("ACTIVE", candidates=self.evolution.stats()["candidates"]),
            "unity_cell_fabric": entry(
                "PROPOSED_NOT_IMPLEMENTED",
                note="a proposal in the blueprint (3.10); detailed cell types and scheduling await approval",
            ),
        }

    def _service_health(self, name: str) -> Dict[str, Any]:
        return {"live": True, "ready": not self._degraded_reasons, "status": "ONLINE" if not self._degraded_reasons else "DEGRADED"}

    def health(self) -> Dict[str, Any]:
        """Live / ready / status as SUPERVISOR and UNITY read it."""

        reasons: List[str] = []

        try:
            bus = self.bus.stats()

            if bus["suspended"]:
                reasons.append(f"{bus['suspended']} event consumer(s) suspended after repeated failure")

            if self.memory.last_save_error:
                reasons.append(f"memory persistence problem: {self.memory.last_save_error}")

            if self.knowledge.last_save_error:
                reasons.append(f"knowledge persistence problem: {self.knowledge.last_save_error}")

            if self.fabric.stats()["open_circuits"]:
                reasons.append("a component circuit is open: " + ", ".join(self.fabric.stats()["open_circuits"]))

            with self._lock:
                recent_errors = self._counters["think_errors"]
                calls = self._counters["think_calls"]

            if calls >= 10 and recent_errors / max(1, calls) > 0.25:
                reasons.append(f"{recent_errors} of {calls} think() calls failed")
        except Exception as exc:
            reasons.append(f"health check failed: {type(exc).__name__}")

        self._degraded_reasons = reasons

        return {
            "live": True, "ready": not reasons, "status": "ONLINE" if not reasons else "DEGRADED",
            "degraded_reasons": reasons, "version": SYSTEM_VERSION, "uptime_s": round(time.time() - self._started, 1),
            "checked_at": iso(),
        }

    def status(self) -> Dict[str, Any]:
        with self._lock:
            counters = dict(self._counters)

        return {
            "brain": BRAIN_NAME, "version": SYSTEM_VERSION, "health": self.health(), "counters": counters,
            "last_think_ms": round(self._last_think_ms, 3), "components": self._components(),
            "unity_link": dict(self._unity_link),
            "stats": {
                "mcvl": self.mcvl.stats(), "memory": self.memory.stats(), "knowledge": self.knowledge.stats(),
                "routing": self.router.stats(), "fabric": self.fabric.stats(), "evolution": self.evolution.stats(),
            },
        }

    def contract(self) -> Dict[str, Any]:
        """The monitored-component contract (SUPERVISOR) and the cognitive interface (everyone else)."""

        return {
            "component": BRAIN_NAME, "version": SYSTEM_VERSION, "role": ROLE, "contract_version": CONTRACT_VERSION,
            "blueprint_reference": BLUEPRINT_REFERENCE,
            "capabilities": list(CAPABILITIES),
            "commands": list(COMMANDS),
            "authorities": {"administrative": sorted(ADMIN), "memory_and_knowledge_writers": sorted(WRITERS)},
            "state_keys_written": ["cognitive_verification", "cognitive_status", "cognitive_verdicts",
                                   "cognitive_system_active", "cognitive_system_version", "cognitive_system_status"],
            "state_keys_read": ["internet_results", "legend_result", "marco_analysis", "marco_verification_requests",
                                "task_plan", "*_claims", "contributions of kind claim/finding/assertion"],
            "never": ["writes another brain's keys", "adds text to the user-facing answer", "certifies a producer's own output",
                      "marks a hypothesis, scenario or forecast as verified", "stores credentials"],
            "components": self._components(),
            "limits": ("verifies the support of claims against evidence actually available; does not predict markets or "
                       "manufacture evidence. Memory and knowledge are in-process unless a storage path is configured."),
        }

    def reset(self) -> Dict[str, Any]:
        """
        Recovery hook (SUPERVISOR). Resets OPERATIONAL state only: suspended
        consumers, open circuits, delivery caches, histories. Memory and
        knowledge are data and are preserved.
        """

        cleared: List[str] = []

        try:
            for sub in self.bus.subscribers():
                if sub["suspended"]:
                    self.bus.resume(sub["id"])
                    cleared.append(f"resumed consumer {sub['name']}")

            self.fabric = self._rebuild_fabric()
            cleared.append("fabric circuits and idempotency cache")
            self._degraded_reasons = []

            with self._lock:
                self._counters["think_errors"] = 0
                self._counters["think_calls"] = 0
                self._counters["resets"] += 1

            return {"ok": True, "reset": cleared, "preserved": ["memory", "knowledge", "evolution candidates", "mcvl statistics"],
                    "at": iso()}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {clip(exc, 160)}", "reset": cleared}

    def _rebuild_fabric(self) -> CognitiveFabric:
        fabric = CognitiveFabric(self.bus, self.router, known_identities=KNOWN_IDENTITIES)

        for contract in self.fabric._contracts.values():
            fabric.register(contract)

        network = getattr(self, "network", None)

        if network is not None:
            for name in network.brain_names():
                fabric.trust_identity(name)

        return fabric

    # ==================================================================
    # think(): what the network calls on every task
    # ==================================================================

    def think(self, state: Any) -> Dict[str, Any]:
        """
        Verify what the other brains produced. Reads the task's shared state,
        runs MCVL, and publishes the outcome in structured fields. Never raises.
        """

        started = time.perf_counter()
        task_id = getattr(state, "task_id", None)

        with self._lock:
            self._counters["think_calls"] += 1

        if self.config.connect_unity and self._unity_link["state"] == "NOT_REQUESTED":
            self.connect_services_to_unity()

        verification: Dict[str, Any]
        answers: List[Dict[str, Any]] = []
        delivery: Dict[str, Any] = {"enabled": self.config.auto_deliver_verdicts, "delivered": 0, "failed": 0}
        material_summary: Dict[str, Any] = {}
        challenge_results: List[Dict[str, Any]] = []
        warnings: List[str] = []
        status = "READY"

        try:
            material = adapters.collect(state)
            material_summary = material.summary()
            report = self.mcvl.verify_claims(material.claims, material.pool, material.context)

            answers = self._answer_requests(material, report)
            challenge_results = [self.mcvl.challenge(c) for c in material.challenges[:10]]

            if answers and self.config.auto_deliver_verdicts:
                delivery = self._deliver_verdicts(state, answers)

            verification = adapters.compact_report(report)

            if not report["performed"]:
                verification["reason"] = (
                    "no brain produced material claims in this task, so there was nothing for MCVL to verify"
                    if not material.claims else "verification did not run")

            self._record_report_telemetry(report)
        except Exception as exc:
            status = "DEGRADED"
            with self._lock:
                self._counters["think_errors"] += 1

            self.evolution.telemetry.error("think", f"{type(exc).__name__}: {exc}", task_id)
            warnings.append(f"verification could not complete: {type(exc).__name__}: {clip(exc, 160)}")
            verification = {
                "performed": False, "error": f"{type(exc).__name__}: {clip(exc, 200)}",
                "overall": {"status": Verdict.FAILED, "action": Action.DOWNGRADE,
                            "note": "verification failed, so nothing may be presented as verified"},
                "verifier": "COGNITIVE/MCVL", "version": SYSTEM_VERSION,
            }

        self._publish(state, verification, answers, challenge_results, material_summary, status, warnings)

        elapsed = (time.perf_counter() - started) * 1000.0
        self._last_think_ms = elapsed
        self.evolution.telemetry.record("think.ms", elapsed)

        overall = (verification.get("overall") or {}) if isinstance(verification, Mapping) else {}

        return {
            "brain": BRAIN_NAME,
            "status": status,
            "system": SYSTEM_NAME,
            "version": SYSTEM_VERSION,
            "role": ROLE,
            "task_id": task_id,
            "verification": {
                "performed": bool(verification.get("performed")),
                "overall_status": overall.get("status"),
                "overall_action": overall.get("action"),
                "strongest_allowed_confidence": overall.get("strongest_allowed_confidence"),
                "summary": verification.get("summary"),
                "blocking": verification.get("blocking"),
                "missing_critical": verification.get("missing_critical"),
                "task_gate": verification.get("task_gate"),
                "reason": verification.get("reason"),
                "limits": verification.get("limits"),
            },
            "material": material_summary,
            "requests_answered": len(answers),
            "verdict_delivery": delivery,
            "challenges_answered": len(challenge_results),
            "components": {name: info["state"] for name, info in self._components().items()},
            "warnings": warnings,
            "elapsed_ms": round(elapsed, 3),
        }

    def _record_report_telemetry(self, report: Mapping[str, Any]) -> None:
        total = report["summary"]["claims"]
        telemetry = self.evolution.telemetry
        telemetry.record("mcvl.report_ms", report.get("elapsed_ms", 0.0))

        if total:
            telemetry.record("mcvl.uncertain_rate", report["summary"]["uncertain"] / total)
            telemetry.record("mcvl.blocked_rate", report["summary"]["blocked"] / total)

        telemetry.count("mcvl.claims_checked", total)

    def _publish(self, state: Any, verification: Mapping[str, Any], answers: List[Dict[str, Any]],
                 challenges: List[Dict[str, Any]], material: Mapping[str, Any], status: str, warnings: List[str]) -> None:
        """Write results through the governed state API, as COGNITIVE, under cognitive_*."""

        try:
            shared = CognitiveSharedState(state, self.state_policy, self.bus)
            provenance = {"source": BRAIN_NAME, "kind": "system", "retrieved_at": iso()}

            shared.audit()                                                     # was anything we own changed behind our back?
            shared.write("cognitive_verification", dict(verification), writer=BRAIN_NAME, provenance=provenance)
            shared.write("cognitive_status", {"status": status, "version": SYSTEM_VERSION, "material": dict(material),
                                              "warnings": warnings, "at": iso()}, writer=BRAIN_NAME, provenance=provenance)

            if answers:
                shared.write("cognitive_verdicts", answers, writer=BRAIN_NAME, provenance=provenance)

            if challenges:
                shared.write("cognitive_challenge_results", bounded(challenges, depth=4, items=20, text=300),
                             writer=BRAIN_NAME, provenance=provenance)

            # Keys the earlier foundation published; kept so nothing that reads them breaks.
            shared.write("cognitive_system_active", True, writer=BRAIN_NAME, provenance=provenance)
            shared.write("cognitive_system_version", SYSTEM_VERSION, writer=BRAIN_NAME, provenance=provenance)
            shared.write("cognitive_system_status", status, writer=BRAIN_NAME, provenance=provenance)

            overall = verification.get("overall") or {}

            if not any(c.kind == "verification_report" for c in state.contributions_from(BRAIN_NAME)):
                state.contribute(
                    BRAIN_NAME, "verification_report",
                    {"overall": overall.get("status"), "action": overall.get("action"), "summary": verification.get("summary")},
                    confidence=float(overall.get("strongest_allowed_confidence") or 0.0), importance=0.6,
                    metadata={"claims_are_in_state_key": "cognitive_verification"},
                )

            state.event("cognitive_verification_completed", BRAIN_NAME, None,
                        {"performed": bool(verification.get("performed")), "overall": overall.get("status"),
                         "action": overall.get("action"), "requests_answered": len(answers)})
        except Exception as exc:
            self.evolution.telemetry.error("publish", f"{type(exc).__name__}: {exc}", getattr(state, "task_id", None))

    # ------------------------------------------------------------------
    # MARCO's verification requests
    # ------------------------------------------------------------------

    def _answer_requests(self, material: "adapters.Material", report: Mapping[str, Any]) -> List[Dict[str, Any]]:
        by_id = {c["claim_id"]: c for c in report.get("claims", [])}
        answers: List[Dict[str, Any]] = []

        for request in material.requests[:25]:
            try:
                request_id = str(request.get("id") or "")
                claim_id = str(request.get("claim_id") or "")
                label = str(request.get("label") or "").upper()

                if not request_id:
                    continue

                if label == "CONTRADICTION":
                    texts = request.get("_evidence_texts") or []
                    findings = [f for i in range(len(texts)) for j in range(i + 1, len(texts))
                                for f in compare_statements(texts[i], texts[j])]
                    detail = "; ".join(f.explanation for f in findings[:2]) or "the sources disagree"
                    verdict = "INCONCLUSIVE"
                    basis = (f"sources conflict ({detail}). The evidence supplied does not show which source is right; "
                             "a primary or official source is needed.")
                    mcvl_status = Verdict.UNCERTAIN
                else:
                    claim = by_id.get(f"MARCO:{claim_id}")

                    if claim is None:
                        verdict, mcvl_status = "INCONCLUSIVE", Verdict.UNCERTAIN
                        basis = "the claim was not available to MCVL, so it could not be checked"
                    else:
                        mcvl_status = claim["status"]
                        verdict = {Verdict.VERIFIED: "CONFIRMED", Verdict.REJECTED: "REFUTED"}.get(mcvl_status, "INCONCLUSIVE")
                        why = (claim["critical_missing"] or claim["reasons"] or ["no reason recorded"])[0]
                        basis = (f"MCVL {mcvl_status}: {why}. support {claim['support']}, against {claim['against']}, "
                                 f"{claim['independent_sources']}/{claim['required_sources']} independent origin(s)")

                answers.append({"request_id": request_id, "claim_id": claim_id, "verifier": BRAIN_NAME, "verdict": verdict,
                                "basis": clip(basis, 290), "mcvl_status": mcvl_status})
            except Exception:
                continue

        return answers

    def _deliver_verdicts(self, state: Any, answers: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Opt-in: hand verdicts back to MARCO through the network, as MARCO's protocol expects."""

        delivered = failed = skipped = 0
        errors: List[str] = []

        try:
            already = set(state.get("cognitive_delivered_requests") or [])
        except Exception:
            already = set()

        for answer in answers:
            if answer["request_id"] in already:
                skipped += 1                              # answered earlier in this task; never send twice
                continue

            try:
                reply = self.ask_brain("MARCO", "verification verdict", state, {
                    "type": "record_verification", "request_id": answer["request_id"], "verifier": BRAIN_NAME,
                    "verdict": answer["verdict"], "basis": answer["basis"],
                })
                inner = reply.get("result") if isinstance(reply, Mapping) and isinstance(reply.get("result"), Mapping) else reply

                if isinstance(inner, Mapping) and (inner.get("ok") is True or inner.get("success") is True):
                    delivered += 1
                    already.add(answer["request_id"])
                else:
                    failed += 1
                    errors.append(clip((inner or {}).get("error") if isinstance(inner, Mapping) else "no reply", 100))
            except Exception as exc:
                failed += 1
                errors.append(f"{type(exc).__name__}")

        with self._lock:
            self._counters["verdicts_delivered"] += delivered
            self._counters["verdict_delivery_failures"] += failed

        if delivered:
            CognitiveSharedState(state, self.state_policy, self.bus).write(
                "cognitive_delivered_requests", sorted(already), writer=BRAIN_NAME,
                provenance={"source": BRAIN_NAME, "kind": "system"})

        return {"enabled": True, "delivered": delivered, "failed": failed, "already_delivered": skipped, "errors": errors[:3]}

    # ==================================================================
    # receive_message(): everything else talks to us here
    # ==================================================================

    def receive_message(self, message: str = "", state: Any = None, source_brain: str = "",
                        payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        with self._lock:
            self._counters["messages"] += 1

        source = str(source_brain or "").strip().upper()
        data = dict(payload) if isinstance(payload, Mapping) else {}
        command = str(data.get("type") or data.get("command") or "").strip().lower()

        try:
            if not command:
                return {                              # same acknowledgement the earlier foundation gave
                    "success": True, "ok": True, "brain": BRAIN_NAME, "received": True, "from": source,
                    "message_id": new_id("msg"), "task_id": getattr(state, "task_id", None),
                    "note": "no command in the payload; acknowledged. Send payload={'type': <command>}.",
                    "commands": list(COMMANDS),
                }

            handler = getattr(self, f"_cmd_{command}", None)

            if command not in COMMANDS or handler is None:
                return self._reply(False, command, error=f"unknown command '{command}'", commands=list(COMMANDS))

            return handler(data, source, state, message)
        except Exception as exc:
            self.evolution.telemetry.error("receive_message", f"{command}: {type(exc).__name__}: {exc}")
            return self._reply(False, command, error=f"{type(exc).__name__}: {clip(exc, 200)}")

    @staticmethod
    def _reply(ok: bool, command: str, /, **fields: Any) -> Dict[str, Any]:
        # A result dict may carry its own "ok"/"status"; the envelope keys always win.
        for reserved in ("ok", "success", "brain", "command"):
            fields.pop(reserved, None)

        return {"success": bool(ok), "ok": bool(ok), "brain": BRAIN_NAME, "command": command,
                **bounded(fields, depth=6, items=60, text=1500)}

    def _deny(self, command: str, source: str, allowed: frozenset) -> Dict[str, Any]:
        with self._lock:
            self._counters["commands_denied"] += 1

        return self._reply(False, command, error=f"'{source or 'UNKNOWN'}' is not authorised for '{command}'",
                           code="DENIED", authorised=sorted(allowed))

    # ----- introspection -------------------------------------------------
    def _cmd_status(self, data, source, state, message):
        return self._reply(True, "status", status=self.status())

    def _cmd_health(self, data, source, state, message):
        return self._reply(True, "health", health=self.health())

    def _cmd_contract(self, data, source, state, message):
        return self._reply(True, "contract", contract=self.contract())

    def _cmd_manifest(self, data, source, state, message):
        return self._reply(True, "manifest", manifest=self.unity_manifest())

    def _cmd_components(self, data, source, state, message):
        return self._reply(True, "components", components=self._components())

    def _cmd_telemetry(self, data, source, state, message):
        return self._reply(True, "telemetry", telemetry=self.evolution.telemetry.summary(),
                           note="measured in this process since it started")

    # ----- verification --------------------------------------------------
    def _cmd_verify(self, data, source, state, message):
        """UNITY VerificationGateway: payload {'type': 'verify', 'request': {...}}."""

        request = data.get("request") if isinstance(data.get("request"), Mapping) else data
        result = self.mcvl.verify_request(request)
        self.evolution.telemetry.count(f"verify.{result['status'].lower()}")
        return {**result, "brain": BRAIN_NAME, "command": "verify"}

    def _cmd_verify_claims(self, data, source, state, message):
        report = self.mcvl.verify_claims(data.get("claims") or [], data.get("evidence") or data.get("evidence_pool") or [],
                                         data.get("context") if isinstance(data.get("context"), Mapping) else {}, source or "unknown")
        return self._reply(True, "verify_claims", report=adapters.compact_report(report))

    def _cmd_challenge(self, data, source, state, message):
        """FEELING MCVLChallenge in, MCVLChallengeResult out."""

        challenge = data.get("challenge") if isinstance(data.get("challenge"), Mapping) else data
        result = self.mcvl.challenge(challenge)
        return {**result, "success": True, "ok": True, "brain": BRAIN_NAME, "command": "challenge"}

    _cmd_mcvl_challenge = _cmd_challenge

    # ----- memory and knowledge (UNITY's gateway speaks retrieve / store) ---
    def _cmd_retrieve(self, data, source, state, message):
        kind = str(data.get("kind") or "memory").lower()
        query = str(data.get("query") or "").strip()

        if not query:
            return self._reply(False, "retrieve", kind=kind, error="a query is required; recall is by relevance, never 'everything'")

        if kind == "memory":
            records = self.memory.recall(query, limit=int(data.get("limit", 5) or 5), reader=source,
                                         scope=data.get("scope"), subject=data.get("subject"))
            return self._reply(True, "retrieve", kind="memory", records=records, count=len(records),
                               note="remembered, not verified: a remembered statement may be outdated or mistaken")

        if kind == "knowledge":
            rows = self.knowledge.query(query, limit=int(data.get("limit", 10) or 10),
                                        include_expired=bool(data.get("include_expired", False)))
            return self._reply(True, "retrieve", kind="knowledge", records=rows, count=len(rows),
                               note="knowledge is not a live feed; check freshness for anything time-sensitive")

        return self._reply(False, "retrieve", kind=kind, error="kind must be 'memory' or 'knowledge'")

    def _cmd_store(self, data, source, state, message):
        kind = str(data.get("kind") or "memory").lower()
        record = data.get("record") if isinstance(data.get("record"), Mapping) else data
        content = record.get("content") or record.get("statement") or record.get("text")
        writer = str(record.get("writer") or source or "").upper()

        if kind == "memory":
            result = self.memory.remember(
                content, memory_class=str(record.get("memory_class") or EPISODIC), writer=writer,
                provenance=record.get("provenance"), confidence=record.get("confidence", 0.5),
                scope=str(record.get("scope") or "global"), subject=str(record.get("subject") or ""),
                sensitivity=str(record.get("sensitivity") or "INTERNAL"), tags=record.get("tags") or [],
                ttl_s=record.get("ttl_s"), review_after_s=record.get("review_after_s"),
            )
            return self._reply(result.ok, "store", kind="memory", **result.to_dict())

        if kind == "knowledge":
            result = self.knowledge.assert_claim(
                content, writer=writer, provenance=record.get("provenance"), confidence=record.get("confidence", 0.5),
                status=str(record.get("status") or "HYPOTHESIS"), subject=str(record.get("subject") or ""),
                predicate=str(record.get("predicate") or ""), object=str(record.get("object") or ""),
                volatility=record.get("volatility"), verification=record.get("verification"),
                caveats=str(record.get("caveats") or ""), tags=record.get("tags") or [],
            )
            return self._reply(result.ok, "store", kind="knowledge", **result.to_dict())

        return self._reply(False, "store", kind=kind, error="kind must be 'memory' or 'knowledge'")

    def _cmd_remember(self, data, source, state, message):
        return self._cmd_store({**data, "kind": "memory"}, source, state, message)

    def _cmd_recall(self, data, source, state, message):
        return self._cmd_retrieve({**data, "kind": "memory"}, source, state, message)

    def _cmd_forget(self, data, source, state, message):
        if source not in ADMIN:
            return self._deny("forget", source, ADMIN)

        result = self.memory.forget(str(data.get("record_id") or ""), by=source, reason=str(data.get("reason") or "requested"))
        return self._reply(result.ok, "forget", **result.to_dict())

    def _cmd_correct(self, data, source, state, message):
        result = self.memory.correct(str(data.get("record_id") or ""), str(data.get("content") or ""), by=source,
                                     reason=str(data.get("reason") or "correction"), provenance=data.get("provenance"),
                                     confidence=data.get("confidence"))
        return self._reply(result.ok, "correct", **result.to_dict())

    def _cmd_resolve_memory_conflict(self, data, source, state, message):
        if source not in ADMIN:
            return self._deny("resolve_memory_conflict", source, ADMIN)

        result = self.memory.resolve_conflict(str(data.get("keep_id") or ""), by=source, reason=str(data.get("reason") or "resolved"))
        return self._reply(result.ok, "resolve_memory_conflict", **result.to_dict())

    def _cmd_assert_claim(self, data, source, state, message):
        return self._cmd_store({**data, "kind": "knowledge"}, source, state, message)

    def _cmd_query_knowledge(self, data, source, state, message):
        return self._cmd_retrieve({**data, "kind": "knowledge"}, source, state, message)

    def _cmd_link_verification(self, data, source, state, message):
        if source not in ADMIN:
            return self._deny("link_verification", source, ADMIN)

        result = self.knowledge.link_verification(str(data.get("claim_id") or ""), data.get("verification") or {})
        return self._reply(result.ok, "link_verification", **result.to_dict())

    def _cmd_refute_claim(self, data, source, state, message):
        if source not in ADMIN:
            return self._deny("refute_claim", source, ADMIN)

        result = self.knowledge.refute(str(data.get("claim_id") or ""), by=source, reason=str(data.get("reason") or "refuted"))
        return self._reply(result.ok, "refute_claim", **result.to_dict())

    # ----- reasoning / routing ----------------------------------------------
    def _cmd_reason(self, data, source, state, message):
        outcome = self.reasoning.invoke(str(data.get("method") or ""), data.get("params") or {},
                                        task_id=getattr(state, "task_id", None))
        return self._reply(bool(outcome.get("ok")), "reason", **outcome)

    def _cmd_route(self, data, source, state, message):
        decision = self.router.route(str(data.get("capability") or ""), source=source or None,
                                     allow_fallback=bool(data.get("allow_fallback")),
                                     allow_escalation=bool(data.get("allow_escalation")),
                                     context=data.get("context") if isinstance(data.get("context"), Mapping) else {})
        return self._reply(decision.status == "ROUTED", "route", decision=decision.to_dict(), explanation=decision.explain())

    # ----- evolution (data only; applying a change needs callables, which a message cannot carry) ---
    def _cmd_evolution_propose(self, data, source, state, message):
        outcome = self.evolution.propose(
            target_class=str(data.get("target_class") or ""), target=str(data.get("target") or ""),
            description=str(data.get("description") or ""), change=data.get("change") or {},
            proposed_by=str(data.get("proposed_by") or source), metric=str(data.get("metric") or "quality"),
            higher_is_better=bool(data.get("higher_is_better", True)),
        )
        return self._reply(bool(outcome.get("ok")), "evolution_propose", **outcome)

    def _cmd_evolution_evaluate(self, data, source, state, message):
        outcome = self.evolution.record_evaluation(
            str(data.get("candidate_id") or ""), evaluator=str(data.get("evaluator") or source),
            dataset_id=str(data.get("dataset_id") or ""), baseline=data.get("baseline") or [],
            candidate=data.get("candidate") or [], guarded=data.get("guarded"))
        return self._reply(bool(outcome.get("ok")), "evolution_evaluate", **outcome)

    def _cmd_evolution_approve(self, data, source, state, message):
        if source not in ADMIN - {"COGNITIVE"}:
            return self._deny("evolution_approve", source, ADMIN - {"COGNITIVE"})

        outcome = self.evolution.approve(str(data.get("candidate_id") or ""), by=source,
                                         human=source in ("OWNER", "USER", "OPERATOR") and bool(data.get("human", True)),
                                         note=str(data.get("note") or ""))
        return self._reply(bool(outcome.get("ok")), "evolution_approve", **outcome)

    def _cmd_evolution_status(self, data, source, state, message):
        candidate_id = str(data.get("candidate_id") or "")
        return self._reply(True, "evolution_status", candidate=self.evolution.get(candidate_id) if candidate_id else None,
                           candidates=[] if candidate_id else self.evolution.candidates(), stats=self.evolution.stats())

    # ----- SUPERVISOR -----------------------------------------------------------
    def _cmd_supervisor_alert(self, data, source, state, message):
        """
        SUPERVISOR escalates operational incidents to the evidence and data
        integrity role. Record it; if it concerns an evidence source, lower
        trust in that source for a while so stale or malformed data cannot
        verify anything.
        """

        incident = data.get("incident") if isinstance(data.get("incident"), Mapping) else {}
        text = " ".join(str(incident.get(k, "")) for k in ("component", "type", "summary", "source")).lower()
        entry = {"at": iso(), "from": source, "id": incident.get("id"), "severity": incident.get("severity"),
                 "component": incident.get("component"), "summary": clip(incident.get("summary") or data.get("reason"), 200)}
        adjustment = None

        for name in _EVIDENCE_SOURCES:
            if name in text:
                self.mcvl.penalize_source(name, 0.5, f"SUPERVISOR reported: {clip(entry['summary'], 80)}", ttl_s=3600.0)
                adjustment = {"source": name, "factor": 0.5, "for_s": 3600}
                break

        with self._lock:
            self._counters["alerts"] += 1
            self._incidents.append({**entry, "trust_adjustment": adjustment})

        self.evolution.telemetry.error("supervisor_alert", entry["summary"] or "incident")
        return self._reply(True, "supervisor_alert", acknowledged=True, recorded_id=entry["id"], trust_adjustment=adjustment)

    def _cmd_connect_unity(self, data, source, state, message):
        if source not in ADMIN:
            return self._deny("connect_unity", source, ADMIN)

        report = self.connect_services_to_unity()
        return self._reply(report.get("state") == "CONNECTED", "connect_unity", **report)

    def connect_services_to_unity(self, unity: Any = None) -> Dict[str, Any]:
        """
        Present MCVL, MEMORY, KNOWLEDGE, REASONING and EVOLUTION to UNITY as
        named components, so UNITY's coverage view says they are connected
        (they already work through COGNITIVE; this only makes the picture
        truthful). The Unity Cell Fabric is a proposal and is NOT connected.

        Off by default: it changes what UNITY reports. Enable with
        VALE_COGNITIVE_CONNECT_UNITY=1 or by calling this. Idempotent, never raises.
        """

        with self._unity_link_lock:
            try:
                target = unity
                network = getattr(self, "network", None)

                if target is None and network is not None:
                    target = network.get_brain("UNITY")

                if target is None:
                    self._unity_link = {"state": "NOT_REQUESTED", "note": "UNITY is not on the network yet; will retry on the next think()"}
                    return dict(self._unity_link)

                connect = getattr(target, "connect_component", None)

                if not callable(connect):
                    self._unity_link = {"state": "UNSUPPORTED", "note": "this UNITY has no connect_component(); nothing was changed"}
                    return dict(self._unity_link)

                reports: Dict[str, Any] = {}

                for name, spec in SERVICE_SPECS.items():
                    component = self._service_components.get(name) or ServiceComponent(self, name, spec)
                    self._service_components[name] = component
                    reports[name] = connect(name, component)

                # Do not trust a report: ask UNITY what is actually connected now.
                connected_now = {str(n).upper() for n in target.connected_components()}
                connected = [n for n in SERVICE_SPECS if n in connected_now]
                errors = [{n: bounded((reports.get(n) or {}).get("errors") or (reports.get(n) or {}).get("incompatible") or "not connected", depth=2)}
                          for n in SERVICE_SPECS if n not in connected_now]

                self._unity_link = {"state": "CONNECTED" if not errors else ("PARTIAL" if connected else "FAILED"),
                                    "connected": connected, "errors": errors,
                                    "not_connected": ["UNITY_CELL_FABRIC (proposal, awaiting approval)"], "at": iso()}
            except Exception as exc:
                self._unity_link = {"state": "FAILED", "error": f"{type(exc).__name__}: {clip(exc, 160)}"}

            return dict(self._unity_link)

    def _cmd_reset(self, data, source, state, message):
        if source not in ADMIN:
            return self._deny("reset", source, ADMIN)

        outcome = self.reset()
        return self._reply(bool(outcome.get("ok")), "reset", **{k: v for k, v in outcome.items() if k != "ok"})

    # ==================================================================
    # Fabric service handlers (the same functions, reached through typed envelopes)
    # ==================================================================

    def _svc_verify(self, kind: str, payload: Mapping[str, Any], source: str) -> Dict[str, Any]:
        handler = {"verify": self._cmd_verify, "verify_claims": self._cmd_verify_claims, "challenge": self._cmd_challenge}.get(kind)
        return handler(dict(payload), source, None, "") if handler else {"success": False, "error": f"unsupported '{kind}'"}

    def _svc_memory(self, kind: str, payload: Mapping[str, Any], source: str) -> Dict[str, Any]:
        return (self._cmd_store if kind in ("store", "remember") else self._cmd_retrieve)({**dict(payload), "kind": "memory"}, source, None, "")

    def _svc_knowledge(self, kind: str, payload: Mapping[str, Any], source: str) -> Dict[str, Any]:
        return (self._cmd_store if kind == "store" else self._cmd_retrieve)({**dict(payload), "kind": "knowledge"}, source, None, "")

    def _svc_reason(self, kind: str, payload: Mapping[str, Any], source: str) -> Dict[str, Any]:
        return self._cmd_reason(dict(payload), source, None, "")

    def _svc_evolution(self, kind: str, payload: Mapping[str, Any], source: str) -> Dict[str, Any]:
        return (self._cmd_evolution_propose if kind == "propose" else self._cmd_evolution_status)(dict(payload), source, None, "")


SERVICE_SPECS: Dict[str, Dict[str, Any]] = {
    "MCVL": {"role": "Evidence, provenance, uncertainty and contradiction validation", "capabilities": ("verification",),
             "commands": ("verify", "verify_claims", "challenge", "mcvl_challenge")},
    "MEMORY": {"role": "Retained context and prior experience", "capabilities": ("memory",), "kind": "memory",
               "commands": ("retrieve", "store", "remember", "recall", "forget", "correct", "resolve_memory_conflict")},
    "KNOWLEDGE": {"role": "Structured facts, concepts and relationships", "capabilities": ("knowledge",), "kind": "knowledge",
                  "commands": ("retrieve", "store", "assert_claim", "query_knowledge", "link_verification", "refute_claim")},
    "REASONING": {"role": "Reusable reasoning capabilities", "capabilities": ("reasoning",), "commands": ("reason",)},
    "EVOLUTION": {"role": "Learning, adaptation and controlled improvement", "capabilities": ("evolution",),
                  "commands": ("evolution_propose", "evolution_evaluate", "evolution_approve", "evolution_status")},
}


class ServiceComponent:
    """
    One cognitive service presented to UNITY as its own named component.

    A thin adapter: every call goes to the SAME handlers COGNITIVE uses, with the
    same authority and validation rules, so there is one implementation, not two.
    It only answers the commands that belong to this service.
    """

    def __init__(self, brain: "CognitiveBrain", name: str, spec: Mapping[str, Any]) -> None:
        self.brain_name = name
        self.name = name
        self._brain = brain
        self._spec = dict(spec)

    def identity(self) -> Dict[str, Any]:
        return {"brain": self.name, "system": SYSTEM_NAME, "role": self._spec["role"], "version": SYSTEM_VERSION,
                "part_of": BRAIN_NAME}

    def unity_manifest(self) -> Dict[str, Any]:
        return {"category": "SUPPORTING_SYSTEM", "role": self._spec["role"], "version": SYSTEM_VERSION,
                "capabilities": list(self._spec["capabilities"]), "contract_version": CONTRACT_VERSION}

    def health(self) -> Dict[str, Any]:
        overall = self._brain.health()
        return {"live": overall["live"], "ready": overall["ready"], "status": overall["status"], "part_of": BRAIN_NAME}

    def think(self, state: Any) -> Dict[str, Any]:
        return {"brain": self.name, "part_of": BRAIN_NAME}

    def receive_message(self, message: Any = "", state: Any = None, source_brain: str = "", payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        data = dict(payload) if isinstance(payload, Mapping) else {}
        command = str(data.get("type") or data.get("command") or "").strip().lower()

        if command not in self._spec["commands"]:
            return {"success": False, "ok": False, "brain": self.name, "command": command,
                    "error": f"{self.name} does not handle '{command or 'an empty command'}'", "commands": list(self._spec["commands"])}

        kind = self._spec.get("kind")

        if kind and command in ("retrieve", "store"):
            asked = str(data.get("kind") or kind).lower()

            if asked != kind:
                return {"success": False, "ok": False, "brain": self.name, "command": command,
                        "error": f"{self.name} serves only '{kind}' records, not '{asked}'"}

            data["kind"] = kind

        return self._brain.receive_message(message, state, source_brain, data)


# The name the earlier files and ai_core use is CognitiveBrain; this alias reads better in new code.
CognitiveSystemBrain = CognitiveBrain

__all__ = ["CognitiveBrain", "CognitiveSystemBrain", "CognitiveConfig", "ServiceComponent", "SERVICE_SPECS", "BRAIN_NAME", "COMMANDS", "CAPABILITIES"]
