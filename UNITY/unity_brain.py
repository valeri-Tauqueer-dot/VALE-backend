"""
VALE UNITY — Integration Brain

UNITY is the highest-level integration system of VALE. Its job is to make the
VALE architecture operate as ONE coherent system:

    "One coherent VALE system. Distinct specialist responsibilities.
     Shared cognitive infrastructure. Traceable and controlled integration."

UNITY does NOT replace:

    HEROIC       mission understanding and objectives
    SUPERVISOR   operational guardianship: health, conflict, recovery
    ALPHA        execution orchestration and performance
    LEGEND       specialist trading intelligence
    MARCO        general and cross-domain intelligence
    FEELINGS     human-experience intelligence
    MCVL         evidence and verification

UNITY integrates them. It carries identifiers across hand-offs, keeps shared
state honest, makes disconnections and contract mismatches visible, and hands
operational incidents to SUPERVISOR instead of acting on its own authority.

Plug-and-play
-------------
UNITY has no hard-coded list of brains it is limited to. It is attached to the
live BrainNetwork and DISCOVERS what is registered there, describing each brain
through a manifest, validating it against the integration contract and
connecting it behind a safe adapter. A brain added later needs no change in
UNITY and no change in any other brain; if it is removed, UNITY marks it
unavailable instead of pretending it is still there. See
UNITY/README_UNITY.md for how to add a brain.

Architecture (blueprint section 6)
----------------------------------

    UnityBrain  (this file: the runtime boundary)
      |- contracts/        manifests, schemas, version compatibility, quarantine
      |- integration/      registry, capabilities, activation, BrainAdapter,
      |                    NetworkBridge (discovery + connection)
      |- cognitive_fabric  honest transport (delivered != accepted != processed)
      |- communication/    envelope protocol, message router, event bus
      |- routing/          structural routing engine
      |- coordination/     task and execution contexts
      |- state/            Shared State Coordinator (owner, version, freshness,
      |                    provenance, ACL, conflicts, audit)
      |- lifecycle/        integration lifecycle + UNITY's own system state
      |- monitor/          Integration Monitor (visibility, hand-over to SUPERVISOR)
      |- gateways/         Memory/Knowledge gateway, MCVL adapter
      |- evolution/        controlled, authorized, reversible change
      |- contradiction/, verification/, synthesis/, diagnostics/

Final user-facing synthesis and routing policy are deliberately postponed
until the other brains are more complete (blueprint decision); think() does not
call synthesize().
"""

from __future__ import annotations

from collections import OrderedDict, deque
from datetime import datetime, timezone
from threading import RLock
from typing import Any, Deque, Dict, Iterable, List, Optional
from uuid import uuid4

from vale_brain_interface import VALEBrainInterface

from .integration_state import UnityIntegrationState
from .cognitive_fabric import CognitiveFabric

from .routing.routing_engine import RoutingEngine
from .routing.routing_policy import RoutingPolicy

from .coordination.coordination_engine import CoordinationEngine

from .integration.brain_registry import BrainRegistry
from .integration.capability_registry import CapabilityRegistry
from .integration.brain_activation import BrainActivationManager
from .integration.brain_adapter import _scratch_state
from .integration.network_bridge import NetworkBridge

from .synthesis.synthesis_engine import SynthesisEngine

from .contradiction.contradiction_engine import ContradictionEngine

from .verification.verification_gateway import VerificationGateway

from .communication.message_router import MessageRouter
from .communication.event_dispatcher import EventDispatcher
from .communication.communication_protocol import CommunicationProtocol

from .diagnostics.integration_diagnostics import IntegrationDiagnostics
from .diagnostics.fabric_diagnostics import FabricDiagnostics
from .diagnostics.system_diagnostics import SystemDiagnostics

from .contracts import (
    CONTRACT_VERSION,
    ComponentManifest,
    ContractManager,
    ManifestResolver,
    normalize_name,
)
from .lifecycle import LifecycleCoordinator
from .state import SharedStateCoordinator
from .monitor import IntegrationMonitor
from .evolution import VersionRollbackManager
from .gateways import MCVLIntegrationAdapter, MemoryKnowledgeGateway


VERSION = "0.3.0"
ARCHITECTURE_STAGE = "UNITY_INTEGRATION_RUNTIME_PLUG_AND_PLAY"

# How many recent task states UNITY remembers so that a message sent during a
# request is delivered with that request's own state.
_REMEMBERED_STATES = 8

_BAD_LEVELS = {"DOWN", "ERROR", "DEGRADED"}
_UNVERIFIED_LEVELS = {"REACHABLE", "UNKNOWN"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class UnityBrain(VALEBrainInterface):
    """
    Central UNITY integration brain.

    Owns the runtime relationship between UNITY's integration subsystems and
    the rest of VALE. It deliberately contains none of the other brains'
    intelligence.
    """

    BRAIN_NAME = "UNITY"

    # The architecture the blueprint DECLARES. These sets describe what UNITY
    # expects; they are not a limit. Any other brain on the network is
    # discovered and integrated too (as an EXTENSION_BRAIN unless it says
    # otherwise).
    CORE_BRAINS = {
        "UNITY",
        "HEROIC",
        "SUPERVISOR",
        "ALPHA",
    }

    SPECIALIZED_BRAINS = {
        "LEGEND",
        "MARCO",
        "FEELINGS",
        "DRIVER",  # added - DRIVER was already connecting to UNITY for real
                   # (confirmed by testing: it shows up in brain_registry
                   # the moment sync_network() runs, same as every other
                   # brain), it just was never declared as part of VALE's
                   # official architecture, so nothing counted it as
                   # expected. This makes that official, matching reality.
    }

    SUPPORTING_SYSTEMS = {
        "COGNITIVE_FABRIC",
        "MEMORY",
        "KNOWLEDGE",
        "REASONING",
        "EVOLUTION",
        "MCVL",
        "UNITY_CELL_FABRIC",
    }

    # Supporting systems that live inside UNITY itself.
    INTERNAL_SYSTEMS = (
        "COGNITIVE_FABRIC",
        "SHARED_COGNITIVE_STATE",
        "EVENT_BUS",
        "ROUTING",
    )

    # ==================================================================
    # CONSTRUCTION
    # ==================================================================

    def __init__(
        self,
        connector: Optional[Any] = None,
        network: Optional[Any] = None,
        state: Optional[Any] = None,
        auto_initialize: bool = True,
    ) -> None:
        """
        Create the UNITY runtime.

        connector        optional VALE external connector
        network          optional existing BrainNetwork (UNITY can also be
                         attached later; BrainNetwork.register() does that)
        state            optional existing VALEBrainState
        auto_initialize  initialize immediately
        """

        # Runtime bookkeeping that attach_network() may touch must exist
        # before the base class runs.
        self.network_bridge: Optional[NetworkBridge] = None
        self._init_lock = RLock()
        self._initialized = False
        self._init_errors: List[str] = []
        self._internal_errors: Deque[Dict[str, Any]] = deque(maxlen=20)
        self._internal_error_count = 0
        self._supervisor_alerts: Deque[Dict[str, Any]] = deque(maxlen=50)
        self._recent_states: "OrderedDict[str, Any]" = OrderedDict()
        self._states_lock = RLock()
        self._last_task_id: Optional[str] = None
        self._last_integration: Optional[Dict[str, Any]] = None

        super().__init__(
            brain_name=self.BRAIN_NAME,
            connector=connector,
            network=network,
        )

        # --------------------------------------------------------------
        # Base state
        # --------------------------------------------------------------

        self.state = UnityIntegrationState(state=state)

        # --------------------------------------------------------------
        # Communication / Fabric
        # --------------------------------------------------------------

        self.cognitive_fabric = CognitiveFabric()

        self.message_router = MessageRouter(fabric=self.cognitive_fabric)

        self.event_dispatcher = EventDispatcher(state=self.state)

        self.communication_protocol = CommunicationProtocol(state=self.state)

        # --------------------------------------------------------------
        # Integration
        # --------------------------------------------------------------

        self.brain_registry = BrainRegistry()

        self.capability_registry = CapabilityRegistry()

        self.activation_manager = BrainActivationManager(
            registry=self.brain_registry,
            state=self.state,
        )

        # --------------------------------------------------------------
        # Coordination / routing
        # --------------------------------------------------------------

        self.coordination_engine = CoordinationEngine(state=self.state)

        self.routing_policy = RoutingPolicy()

        self.routing_engine = RoutingEngine(
            fabric=self.cognitive_fabric,
            policy=self.routing_policy,
            state=self.state,
        )

        # --------------------------------------------------------------
        # Contradictions / verification / synthesis
        # --------------------------------------------------------------

        self.contradiction_engine = ContradictionEngine(state=self.state)

        self.verification_gateway = VerificationGateway(state=self.state)

        self.synthesis_engine = SynthesisEngine(state=self.state)

        # --------------------------------------------------------------
        # Diagnostics
        # --------------------------------------------------------------

        self.integration_diagnostics = IntegrationDiagnostics(
            brain_registry=self.brain_registry,
            capability_registry=self.capability_registry,
            activation_manager=self.activation_manager,
            state=self.state,
        )

        self.fabric_diagnostics = FabricDiagnostics(
            cognitive_fabric=self.cognitive_fabric,
            message_router=self.message_router,
            event_dispatcher=self.event_dispatcher,
            communication_protocol=self.communication_protocol,
            state=self.state,
        )

        self.system_diagnostics = SystemDiagnostics(
            integration_diagnostics=self.integration_diagnostics,
            fabric_diagnostics=self.fabric_diagnostics,
            state=self.state,
        )

        # --------------------------------------------------------------
        # Contracts, shared state, lifecycle (blueprint Stages 2, 3, 5)
        # --------------------------------------------------------------

        self.contract_manager = ContractManager()
        self.manifest_resolver = ManifestResolver()
        self.lifecycle = LifecycleCoordinator()
        self.shared_state = SharedStateCoordinator(contracts=self.contract_manager)

        # --------------------------------------------------------------
        # Plug-and-play bridge, monitor, gateways, evolution
        # --------------------------------------------------------------

        self.network_bridge = NetworkBridge(
            unity_name=self.BRAIN_NAME,
            registry=self.brain_registry,
            capabilities=self.capability_registry,
            fabric=self.cognitive_fabric,
            activation=self.activation_manager,
            lifecycle=self.lifecycle,
            contracts=self.contract_manager,
            resolver=self.manifest_resolver,
            emit=self._emit_event,
            state_provider=self._state_for,
            on_change=self._after_sync,
        )

        self.integration_monitor = IntegrationMonitor(
            bridge=self.network_bridge,
            registry=self.brain_registry,
            fabric=self.cognitive_fabric,
            lifecycle=self.lifecycle,
            contracts=self.contract_manager,
            shared_state=self.shared_state,
        )

        self.version_manager = VersionRollbackManager(
            bridge=self.network_bridge,
            contracts=self.contract_manager,
        )

        self.memory_knowledge_gateway = MemoryKnowledgeGateway(
            self.network_bridge,
            self.cognitive_fabric,
        )

        self.mcvl_adapter = MCVLIntegrationAdapter(
            self.network_bridge,
            self.cognitive_fabric,
        )

        if getattr(self, "network", None) is not None:
            self.network_bridge.attach(self.network)

        if auto_initialize:
            self.initialize()

    def attach_network(self, network: Any) -> None:
        """
        Called by BrainNetwork.register(). Only remembers the network:
        discovery is lazy, because brains registered after UNITY must be
        found too.
        """

        super().attach_network(network)

        bridge = getattr(self, "network_bridge", None)

        if bridge is not None:
            try:
                bridge.attach(network)
            except Exception as exc:
                self._record_internal_error("attach_network", exc)

    # ==================================================================
    # INITIALIZATION
    # ==================================================================

    def initialize(self) -> Dict[str, Any]:
        """
        Initialize the UNITY runtime.

        Initialization is deterministic and never raises. A step that fails is
        recorded in init_errors and makes UNITY report DEGRADED; it is never
        silently skipped.
        """

        with self._init_lock:
            if self._initialized:
                return self.runtime_status()

            self.lifecycle.begin_initialization()
            self._init_errors = []

            def step(label: str, action: Any) -> None:
                try:
                    action()
                except Exception as exc:
                    message = f"{label}: {type(exc).__name__}: {exc}"
                    self._init_errors.append(message)
                    self.lifecycle.record("UNITY", "CONNECT", ok=False, detail=message)

            step("architecture declaration", self.brain_registry.register_vale_foundation)
            step("foundation capabilities", self.capability_registry.register_foundation_capabilities)
            step("self registration", self._connect_self)
            step("internal systems", self._connect_internal_systems)
            step("state ownership", self._declare_state_ownership)
            step("activation records", self.activation_manager.synchronize_registry)
            step(
                "UNITY activation",
                lambda: self.activation_manager.activate(
                    "UNITY", reason="UNITY runtime initialization"
                ),
            )

            self._initialized = True

            # Discover whatever is already on the network. sync never raises.
            step("network discovery", lambda: self.sync_network(force=True))

            self.state.set_status("INITIALIZED")
            self.state.set_registered_brains(self.brain_registry.names())
            self.state.set_active_brains(self.activation_manager.active_names())

            self._emit_event(
                "UNITY_INITIALIZED",
                {
                    "version": VERSION,
                    "architecture_stage": ARCHITECTURE_STAGE,
                    "init_errors": list(self._init_errors),
                },
            )

            self.lifecycle.complete_initialization()

            return self.runtime_status()

    def _connect_self(self) -> None:
        report = self.network_bridge.connect(self.BRAIN_NAME, self, via="self")

        if report["errors"]:
            raise RuntimeError("; ".join(report["errors"]))

    def _connect_internal_systems(self) -> None:
        for name in self.INTERNAL_SYSTEMS:
            manifest = self.manifest_resolver.from_profile(name)

            if manifest is None:
                raise RuntimeError(f"no architecture profile for internal system {name}")

            self.network_bridge.connect_internal(name, manifest, version=VERSION)

    def _declare_state_ownership(self) -> None:
        self.shared_state.declare_owner("unity.", self.BRAIN_NAME)

        for name in self.network_bridge.connected_names():
            if name != self.BRAIN_NAME:
                self.shared_state.declare_owner(f"{name.lower()}.", name)

    # ==================================================================
    # NETWORK DISCOVERY (plug-and-play)
    # ==================================================================

    def sync_network(self, force: bool = False) -> Dict[str, Any]:
        """
        Reconcile UNITY with the brains currently on the network.

        Cheap when nothing changed (it compares a fingerprint of the network).
        Never raises. Call it any time; think() already does.
        """

        try:
            # The bridge guards against re-entrancy and calls _after_sync
            # itself whenever something changed.
            report = self.network_bridge.sync(force=force)
        except Exception as exc:
            self._record_internal_error("sync_network", exc)
            return {
                "changed": False,
                "connected": [],
                "reconnected": [],
                "disconnected": [],
                "incompatible": [],
                "errors": [f"{type(exc).__name__}: {exc}"],
                "known": 0,
            }

        return report

    def _after_sync(self, report: Dict[str, Any]) -> None:
        def guarded(label: str, action: Any) -> None:
            try:
                action()
            except Exception as exc:
                self._record_internal_error(f"after_sync:{label}", exc)

        guarded("registry state", lambda: self.state.set_registered_brains(self.brain_registry.names()))
        guarded("active state", lambda: self.state.set_active_brains(self.activation_manager.active_names()))
        guarded("ownership", self._declare_state_ownership)
        guarded("verifier", self._wire_verifier)
        guarded(
            "event",
            lambda: self._emit_event(
                "UNITY_NETWORK_SYNCED",
                {
                    "connected": report.get("connected", []),
                    "reconnected": report.get("reconnected", []),
                    "disconnected": report.get("disconnected", []),
                    "incompatible": report.get("incompatible", []),
                },
            ),
        )

    def _wire_verifier(self) -> None:
        """Offer a connected verification provider to the verification gateway."""

        provider = self.mcvl_adapter.provider()
        registered = "MCVL" in self.verification_gateway.verifier_names()

        if provider and not registered:
            self.verification_gateway.register_verifier("MCVL", self.mcvl_adapter)
        elif not provider and registered:
            self.verification_gateway.unregister_verifier("MCVL")

    def connect_component(
        self,
        name: str,
        instance: Any,
        manifest: Optional[ComponentManifest] = None,
    ) -> Dict[str, Any]:
        """
        Integrate a component that is NOT registered on the network, for
        example a future memory service. Never raises; returns a report.
        """

        report = self.network_bridge.connect(name, instance, manifest, via="manual")

        if report.get("changed"):
            self._after_sync(report)

        return report

    def disconnect_component(self, name: str, reason: str = "") -> bool:
        removed = self.network_bridge.disconnect(name, reason)

        if removed:
            self._after_sync({"disconnected": [normalize_name(name)]})

        return removed

    def connected_components(self) -> List[str]:
        self.sync_network()
        return self.network_bridge.connected_names()

    def component(self, name: str) -> Optional[Dict[str, Any]]:
        """UNITY's complete record of one component (manifest, health, lifecycle)."""

        self.sync_network()

        resolved = self.network_bridge.resolve_name(name)
        manifest = self.network_bridge.manifest(resolved)
        adapter = self.network_bridge.adapter(resolved)

        if manifest is None and not self.brain_registry.has(resolved):
            return None

        registration = self.brain_registry.get(resolved)

        return {
            "name": resolved,
            "manifest": manifest.to_dict() if manifest else None,
            "registration": registration.to_dict() if registration else None,
            "lifecycle": self.lifecycle.component(resolved, with_history=True),
            "adapter": adapter.stats() if adapter else None,
        }

    # ==================================================================
    # EVENTS / INTERNAL ERRORS
    # ==================================================================

    def _emit_event(self, event_type: str, payload: Optional[Dict[str, Any]] = None) -> None:
        """Publish an integration event. Telemetry never breaks integration."""

        try:
            self.event_dispatcher.publish(
                event_type=event_type,
                source=self.BRAIN_NAME,
                payload=dict(payload or {}),
            )
        except Exception as exc:
            self._record_internal_error("emit_event", exc)

    def _record_internal_error(self, where: str, exc: BaseException) -> None:
        self._internal_error_count += 1
        self._internal_errors.append(
            {"where": where, "error": f"{type(exc).__name__}: {exc}"[:300], "at": _utc_now()}
        )

    # ==================================================================
    # STATE HANDED TO ADAPTERS
    # ==================================================================

    def _remember_state(self, task_id: Optional[str], state: Any) -> None:
        if not task_id or state is None:
            return

        with self._states_lock:
            self._recent_states[str(task_id)] = state
            self._recent_states.move_to_end(str(task_id))

            while len(self._recent_states) > _REMEMBERED_STATES:
                self._recent_states.popitem(last=False)

    def _state_for(self, task_id: Optional[str], text: str) -> Any:
        """The state a delivery should carry: the live task's, else a scratch one."""

        with self._states_lock:
            remembered = self._recent_states.get(str(task_id)) if task_id else None

        return remembered if remembered is not None else _scratch_state(task_id, text)

    # ==================================================================
    # IDENTITY / CONTRACT / MANIFEST
    # ==================================================================

    def identity(self) -> Dict[str, Any]:
        """UNITY identity and architectural role."""

        try:
            base = super().identity()
        except Exception:
            base = {"brain": self.BRAIN_NAME}

        bridge = getattr(self, "network_bridge", None)
        connected = bridge.connected_names() if bridge else []

        base.update(
            {
                "brain": self.BRAIN_NAME,
                "version": VERSION,
                "architecture_stage": ARCHITECTURE_STAGE,
                "role": "SYSTEM_INTEGRATION",
                "integration_brain": True,
                "initialized": self._initialized,
                "contract_version": CONTRACT_VERSION,
                "core_brains": sorted(self.CORE_BRAINS),
                "specialized_brains": sorted(self.SPECIALIZED_BRAINS),
                "supporting_systems": sorted(self.SUPPORTING_SYSTEMS),
                "connected_components": connected,
            }
        )

        return base

    def unity_manifest(self) -> Dict[str, Any]:
        """How UNITY describes itself (the same optional hook any brain may use)."""

        return {
            "category": "CORE_BRAIN",
            "role": "System-wide integration: one coherent VALE system",
            "version": VERSION,
            "capabilities": ["integration", "routing", "coordination", "communication"],
            "contract_version": CONTRACT_VERSION,
        }

    # Commands UNITY understands through receive_message(payload={"type": ...}).
    _COMMANDS = (
        "status",
        "health",
        "sync",
        "components",
        "contract",
        "supervisor_alert",
        "state_write",
        "state_read",
        "resolve_conflict",
    )

    def contract(self) -> Dict[str, Any]:
        """UNITY's contract: what it offers, what it expects, what it will not do."""

        return {
            "identity": {
                "brain": self.BRAIN_NAME,
                "version": VERSION,
                "role": "SYSTEM_INTEGRATION",
                "architecture_stage": ARCHITECTURE_STAGE,
            },
            "contract_version": CONTRACT_VERSION,
            "contracts": self.contract_manager.contracts() if hasattr(self, "contract_manager") else {},
            "commands": list(self._COMMANDS),
            "optional_component_hooks": {
                "unity_manifest()": "declare category, role, version and capabilities",
                "health()": "report {live, ready, status}; without it health is shown as unverified",
                "receive_message(message, state, source_brain, payload)": "be reachable through the fabric",
            },
            "authority": {
                "owns": [
                    "integration contracts and component registry",
                    "message transport and delivery honesty",
                    "shared-state ownership, versioning and conflict detection",
                    "integration visibility",
                ],
                "does_not_own": {
                    "HEROIC": "mission understanding",
                    "ALPHA": "execution orchestration and capability activation",
                    "SUPERVISOR": "operational incidents, health policy and recovery",
                    "LEGEND/MARCO/FEELINGS": "domain intelligence",
                    "MCVL": "verification logic",
                },
                "handover": "operational incidents are signalled to SUPERVISOR; UNITY never restarts or repairs a brain",
            },
        }

    # ==================================================================
    # TASK MANAGEMENT
    # ==================================================================

    def create_task(
        self,
        user_message: str,
        objective: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        task_id: Optional[str] = None,
    ) -> Any:
        """Create (or reuse) a UNITY task context. Pass task_id to keep the network's id."""

        if not self._initialized:
            self.initialize()

        task = None

        if task_id:
            task = self.coordination_engine.get_task(task_id)

        if task is None:
            task = self.coordination_engine.create_task(
                user_message=user_message,
                objective=objective,
                task_id=task_id,
                metadata=metadata,
            )

        self._last_task_id = getattr(task, "task_id", None)

        return task

    def create_execution(
        self,
        task_id: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """Create a live execution context for an existing task."""

        task = self.coordination_engine.get_task(task_id)

        if task is None:
            raise KeyError(f"Unknown task: {task_id}")

        return self.coordination_engine.create_execution(
            task=task,
            metadata=metadata,
        )

    # ==================================================================
    # BRAIN REGISTRATION / ACTIVATION
    # ==================================================================

    def register_brain(
        self,
        name: str,
        system_type: str = "BRAIN",
        role: str = "",
        version: str = "unknown",
        capabilities: Optional[Iterable[str]] = None,
        available: bool = True,
        active: bool = False,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """
        Record a brain or system structurally (no live object).

        To integrate a LIVE component use connect_component(), or simply
        register it on the BrainNetwork: UNITY discovers it.
        """

        capabilities = list(capabilities or [])

        record = self.brain_registry.register(
            name=name,
            system_type=system_type,
            role=role,
            version=version,
            capabilities=capabilities,
            available=available,
            active=active,
            metadata=metadata,
        )

        self.network_bridge._connect_capabilities(
            normalize_name(name), tuple(str(c).strip().lower() for c in capabilities)
        )

        self.activation_manager.synchronize_registry()
        self.state.set_registered_brains(self.brain_registry.names())

        return record

    def activate_brain(self, name: str, reason: str = "") -> Any:
        """Activate a registered brain structurally."""

        self.sync_network()

        result = self.activation_manager.activate(
            name=self.network_bridge.resolve_name(name),
            reason=reason,
        )

        self.state.set_active_brains(self.activation_manager.active_names())

        return result

    def deactivate_brain(self, name: str, reason: str = "") -> Any:
        """Deactivate a brain structurally."""

        if str(name).upper() == "UNITY":
            raise ValueError(
                "UNITY cannot be deactivated through the normal "
                "brain activation interface."
            )

        result = self.activation_manager.deactivate(
            name=self.network_bridge.resolve_name(name),
            reason=reason,
        )

        self.state.set_active_brains(self.activation_manager.active_names())

        return result

    # ==================================================================
    # CAPABILITIES
    # ==================================================================

    def require_capabilities(self, capabilities: Iterable[str]) -> None:
        """
        Record capabilities required for the current UNITY task.

        Capability selection belongs to HEROIC/ALPHA; UNITY stores and
        coordinates the requirement.
        """

        normalized = [
            str(capability).strip().lower()
            for capability in capabilities
            if str(capability).strip()
        ]

        self.state.set_required_capabilities(normalized)

    def providers(self, capability: str) -> List[str]:
        """Live components that provide a capability."""

        self.sync_network()

        return self.network_bridge.providers(capability)

    # ==================================================================
    # CONTRIBUTIONS
    # ==================================================================

    def collect_contribution(
        self,
        brain: str,
        kind: str,
        content: Any,
        confidence: float = 0.0,
        importance: float = 0.5,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Record a cognitive contribution (and which brain produced it)."""

        return self.state.record_contribution(
            brain=self.network_bridge.resolve_name(brain),
            kind=kind,
            content=content,
            confidence=confidence,
            importance=importance,
            metadata=metadata,
        )

    def collect_contributions(
        self,
        contributions: Optional[Iterable[Any]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Collect already-produced contributions. Content is not generated or
        modified.
        """

        if contributions is None:
            return self.state.contributions()

        collected: List[Dict[str, Any]] = []

        for contribution in contributions:
            def field(name: str, default: Any) -> Any:
                if isinstance(contribution, dict):
                    return contribution.get(name, default)
                return getattr(contribution, name, default)

            collected.append(
                self.collect_contribution(
                    brain=field("brain", "UNKNOWN"),
                    kind=field("kind", "UNKNOWN"),
                    content=field("content", None),
                    confidence=field("confidence", 0.0),
                    importance=field("importance", 0.5),
                    metadata=field("metadata", {}),
                )
            )

        return collected

    # ==================================================================
    # CONTRADICTIONS
    # ==================================================================

    def register_contradiction(
        self,
        conflict_type: str,
        sources: Optional[Iterable[str]] = None,
        claims: Optional[Iterable[Any]] = None,
        evidence: Optional[Iterable[Any]] = None,
        assumptions: Optional[Iterable[Any]] = None,
        severity: Any = 0.5,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """
        Record a contradiction between brain outputs. Both claims and their
        origins are preserved; UNITY does not force consensus.
        """

        levels = {"LOW": 0.25, "MEDIUM": 0.5, "HIGH": 0.75, "CRITICAL": 1.0}

        if isinstance(severity, str):
            severity = levels.get(severity.strip().upper(), 0.5)

        return self.contradiction_engine.create_conflict(
            conflict_type=conflict_type,
            sources=[self.network_bridge.resolve_name(s) for s in (sources or [])],
            claims=claims,
            evidence=evidence,
            assumptions=assumptions,
            severity=severity,
            metadata=metadata,
        )

    # ==================================================================
    # VERIFICATION
    # ==================================================================

    def request_verification(
        self,
        claim: Any,
        requested_by: str = "UNITY",
        task_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """Create a verification request. Verification itself belongs to MCVL."""

        return self.verification_gateway.create_request(
            claim=claim,
            requested_by=requested_by,
            task_id=task_id,
            metadata=metadata,
        )

    # ==================================================================
    # ROUTING
    # ==================================================================

    def create_route(
        self,
        source: str,
        destination: str,
        capability: str,
        task_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        priority: int = 5,
        reason: str = "",
        required_inputs: Optional[Iterable[str]] = None,
        expected_outputs: Optional[Iterable[str]] = None,
        dependencies: Optional[Iterable[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """
        Create a structural route. Choosing WHICH destination is ALPHA's /
        HEROIC's decision; UNITY validates and carries the route.
        """

        self.sync_network()

        return self.routing_engine.create_route(
            source=self.network_bridge.resolve_name(source),
            destination=self.network_bridge.resolve_name(destination),
            capability=capability,
            task_id=task_id,
            correlation_id=correlation_id,
            priority=priority,
            reason=reason,
            required_inputs=required_inputs,
            expected_outputs=expected_outputs,
            dependencies=dependencies,
            metadata=metadata,
        )

    # ==================================================================
    # COMMUNICATION
    # ==================================================================

    @staticmethod
    def _provenance_list(provenance: Any) -> List[Any]:
        if provenance is None:
            return []
        return provenance if isinstance(provenance, list) else [provenance]

    def send_message(
        self,
        source: str,
        destination: str,
        message_type: str,
        payload: Any = None,
        task_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        provenance: Optional[Any] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Send one structured message through the fabric.

        The result states exactly what happened:
            status     DELIVERED | ACCEPTED_NO_HANDLER | REJECTED | FAILED | EXPIRED
            delivered  a live handler received it
            processed  the RECIPIENT reported success (receipt is not success)
            response   the recipient's own reply, when there was one
        """

        if not self._initialized:
            self.initialize()

        # A brain added (or removed) a moment ago must be seen before sending.
        self.sync_network()

        resolve = self.network_bridge.resolve_name
        source_name, destination_name = resolve(source), resolve(destination)

        message_id = str(uuid4())

        envelope = self.communication_protocol.create(
            source=source_name,
            destination=destination_name,
            message_type=message_type,
            payload=payload if payload is not None else {},
            task_id=task_id,
            correlation_id=correlation_id or message_id,
            message_id=message_id,
            provenance=self._provenance_list(provenance),
            metadata=metadata,
        )

        check = self.contract_manager.validate_envelope(envelope)

        if not check["valid"]:
            envelope.mark_rejected("; ".join(check["errors"]))
            return {
                "message_id": message_id,
                "status": "REJECTED",
                "delivered": False,
                "processed": False,
                "errors": check["errors"],
                "envelope": envelope.to_dict(),
            }

        self.communication_protocol.send(envelope)

        record = self.message_router.send(
            source=source_name,
            destination=destination_name,
            message=payload if payload is not None else {},
            message_type=message_type,
            task_id=task_id,
            correlation_id=envelope.correlation_id,
            metadata=metadata,
        )

        delivery = record["delivery"]
        status = delivery["status"]

        if status == "DELIVERED":
            self.communication_protocol.delivered(envelope)

            if record["processed"]:
                envelope.mark_processed()
        elif status == "ACCEPTED_NO_HANDLER":
            envelope.mark_accepted()
        elif status == "REJECTED":
            envelope.mark_rejected(delivery.get("error"))
        elif status == "EXPIRED":
            envelope.mark_expired()
        else:
            self.communication_protocol.failed(envelope, delivery.get("error"))

        return {
            "message_id": message_id,
            "correlation_id": envelope.correlation_id,
            "source": source_name,
            "destination": destination_name,
            "status": status,
            "delivered": record["delivered"],
            "processed": record["processed"],
            "response": record.get("response"),
            "error": delivery.get("error"),
            "delivery": delivery,
            "envelope": envelope.to_dict(),
        }

    def broadcast_message(
        self,
        source: str,
        message_type: str,
        payload: Any = None,
        targets: Optional[Iterable[str]] = None,
        task_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        provenance: Optional[Any] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Broadcast to explicit targets (or every known node except the sender).

        Per-target outcomes are returned; one failing target never hides the
        others, and nothing is reported as delivered unless it was.
        """

        if not self._initialized:
            self.initialize()

        self.sync_network()

        resolve = self.network_bridge.resolve_name
        source_name = resolve(source)

        resolved_targets = (
            [resolve(target) for target in targets] if targets is not None else None
        )

        message_id = str(uuid4())

        envelope = self.communication_protocol.create(
            source=source_name,
            destination="*",
            message_type=message_type,
            payload=payload if payload is not None else {},
            task_id=task_id,
            correlation_id=correlation_id or message_id,
            message_id=message_id,
            provenance=self._provenance_list(provenance),
            metadata=metadata,
        )

        check = self.contract_manager.validate_envelope(envelope)

        if not check["valid"]:
            envelope.mark_rejected("; ".join(check["errors"]))
            return {"message_id": message_id, "status": "REJECTED", "errors": check["errors"]}

        self.communication_protocol.send(envelope)

        record = self.message_router.broadcast(
            source=source_name,
            message=payload if payload is not None else {},
            destinations=resolved_targets,
            message_type=message_type,
            task_id=task_id,
            correlation_id=envelope.correlation_id,
            metadata=metadata,
        )

        record["message_id"] = message_id
        record["correlation_id"] = envelope.correlation_id

        return record

    # ==================================================================
    # SYNTHESIS (structural only; final synthesis is postponed)
    # ==================================================================

    def synthesize(
        self,
        task_id: Optional[str] = None,
        user_message: Optional[str] = None,
        additional_state: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Structural synthesis from the contributions UNITY has collected.

        This arranges what the brains already produced, with its origins; it
        does not invent substance. Final user-facing synthesis is postponed
        until the brain implementations are more complete (blueprint
        decision), so think() never calls this.
        """

        result = self.synthesis_engine.synthesize(
            contributions=self.state.contributions(),
            active_brains=self.activation_manager.active_names(),
            required_capabilities=self.state.required_capabilities(),
            contradictions=self.contradictions(),
            verification=None,
            shared_state=additional_state,
            task_id=task_id,
            metadata={"user_message": user_message} if user_message else None,
        )

        self._last_integration = result

        self.state.set_synthesis(
            status=str(result.get("status", "SYNTHESIZED")) if isinstance(result, dict) else "SYNTHESIZED",
            ready=bool(result.get("ready", False)) if isinstance(result, dict) else False,
            result_available=bool(result),
        )

        return result

    # ==================================================================
    # INTEGRATION STATUS / DIAGNOSTICS
    # ==================================================================

    def integration_status(self, poll: bool = False) -> Dict[str, Any]:
        """
        The honest integration picture: who is connected, what is degraded,
        what cannot be verified, what is declared but not connected yet.
        """

        self.sync_network()

        if poll:
            self.integration_monitor.poll(force=True)

        return self.integration_monitor.view()

    def run_diagnostics(self) -> Dict[str, Any]:
        """
        Complete UNITY diagnostics.

        The top-level status is UNITY's structural diagnostics and is never
        reported better than the integration picture: if any component is
        degraded the status is at least WARNING. Health that cannot be
        verified is listed, not assumed.
        """

        self.sync_network()
        self.integration_monitor.poll(force=True)

        diagnostics = dict(self.system_diagnostics.run())
        view = self.integration_monitor.view()

        diagnostics["status_scope"] = (
            "UNITY structural diagnostics (registry, fabric, communication). "
            "This is not a claim about system-wide health: see integration_status."
        )
        diagnostics["integration_status"] = view["overall"]
        diagnostics["integration_reasons"] = view["reasons"]
        diagnostics["integration"] = self._compact_integration(view)

        if view["overall"] == "DEGRADED" and diagnostics.get("status") == "HEALTHY":
            diagnostics["status"] = "WARNING"

        return diagnostics

    def integration_health(self) -> Dict[str, Any]:
        return self.integration_diagnostics.run()

    def fabric_health(self) -> Dict[str, Any]:
        return self.fabric_diagnostics.run()

    @staticmethod
    def _compact_integration(view: Dict[str, Any]) -> Dict[str, Any]:
        components = view.get("components", {})
        coverage = view.get("coverage", {})

        return {
            "status": view.get("overall"),
            "reasons": list(view.get("reasons", []))[:4],
            "connected": sorted(components),
            "unhealthy": sorted(n for n, c in components.items() if c.get("level") in _BAD_LEVELS),
            "health_unverified": sorted(
                n for n, c in components.items() if c.get("level") in _UNVERIFIED_LEVELS
            ),
            "communication_degraded": sorted(
                n for n, c in components.items() if c.get("communication_degraded")
            ),
            "declared_not_connected": coverage.get("declared_not_connected", []),
            "incompatible": sorted(coverage.get("incompatible", {})),
            "disconnected": coverage.get("disconnected", []),
            "poll_age_s": view.get("poll_age_s"),
            "findings": [
                {k: f[k] for k in ("severity", "component", "kind")}
                for f in view.get("findings", [])[:6]
            ],
        }

    # ==================================================================
    # STATE / SNAPSHOT
    # ==================================================================

    def active_brains(self) -> List[str]:
        return self.activation_manager.active_names()

    def registered_brains(self) -> List[str]:
        self.sync_network()
        return self.brain_registry.names()

    def required_capabilities(self) -> List[str]:
        return self.state.required_capabilities()

    def contradictions(self) -> List[Dict[str, Any]]:
        return self.contradiction_engine.to_dict().get("conflicts", [])

    def runtime_status(self) -> Dict[str, Any]:
        return {
            "brain": self.BRAIN_NAME,
            "version": VERSION,
            "architecture_stage": ARCHITECTURE_STAGE,
            "initialized": self._initialized,
            "system_state": self.lifecycle.system_state(),
            "state_status": self.state.status(),
            "registered_brains": self.registered_brains(),
            "connected_components": self.connected_components(),
            "active_brains": self.active_brains(),
            "required_capabilities": self.required_capabilities(),
            "init_errors": list(self._init_errors),
            "last_task_id": self._last_task_id,
            "has_last_integration": self._last_integration is not None,
        }

    def status(self) -> Dict[str, Any]:
        return self.runtime_status()

    def snapshot(self) -> Dict[str, Any]:
        """A complete structural UNITY snapshot."""

        return {
            "identity": self.identity(),
            "runtime": self.runtime_status(),
            "state": self.state.snapshot(),
            "brain_registry": self.brain_registry.to_dict(),
            "capability_registry": self.capability_registry.to_dict(),
            "activation": self.activation_manager.to_dict(),
            "routing": self.routing_engine.to_dict(),
            "coordination": self.coordination_engine.to_dict(),
            "contradictions": self.contradiction_engine.to_dict(),
            "verification": self.verification_gateway.to_dict(),
            "communication": {
                "fabric": self.cognitive_fabric.diagnostics(),
                "router": self.message_router.diagnostics(),
                "events": self.event_dispatcher.diagnostics(),
                "protocol": self.communication_protocol.diagnostics(),
            },
            "synthesis": self.synthesis_engine.diagnostics(),
            "diagnostics": self.system_diagnostics.diagnostics(),
            "integration": self.integration_monitor.view(),
            "shared_state": self.shared_state.diagnostics(),
            "lifecycle": self.lifecycle.summary(),
            "contracts": self.contract_manager.report(),
            "evolution": self.version_manager.diagnostics(),
            "gateways": self.memory_knowledge_gateway.status(),
        }

    # ==================================================================
    # VALIDATION
    # ==================================================================

    def validate(self) -> Dict[str, Any]:
        """
        Validate the UNITY runtime.

        Errors   UNITY's own structure is broken.
        Warnings integration is degraded or the declared architecture is not
                 fully connected. UNITY is valid, but says so.
        """

        self.sync_network()

        errors: List[str] = list(self._init_errors)
        warnings: List[str] = []

        components = {
            "state": self.state,
            "brain_registry": self.brain_registry,
            "capability_registry": self.capability_registry,
            "activation_manager": self.activation_manager,
            "routing_engine": self.routing_engine,
            "coordination_engine": self.coordination_engine,
            "contradiction_engine": self.contradiction_engine,
            "verification_gateway": self.verification_gateway,
            "synthesis_engine": self.synthesis_engine,
            "cognitive_fabric": self.cognitive_fabric,
            "message_router": self.message_router,
            "event_dispatcher": self.event_dispatcher,
            "communication_protocol": self.communication_protocol,
            "system_diagnostics": self.system_diagnostics,
            "contract_manager": self.contract_manager,
            "shared_state": self.shared_state,
            "lifecycle": self.lifecycle,
            "integration_monitor": self.integration_monitor,
            "version_manager": self.version_manager,
            "memory_knowledge_gateway": self.memory_knowledge_gateway,
        }

        for name, component in components.items():
            if component is None:
                errors.append(f"UNITY component is missing: {name}")
                continue

            # A component whose validate() needs an argument offers
            # self_check() for the argument-free structural check.
            validator = getattr(component, "self_check", None) or getattr(component, "validate", None)

            if not callable(validator):
                warnings.append(f"{name} does not expose validate().")
                continue

            try:
                result = validator()

                if isinstance(result, dict):
                    errors.extend(f"{name}: {e}" for e in result.get("errors", []))
                    warnings.extend(f"{name}: {w}" for w in result.get("warnings", []))

            except Exception as exc:
                errors.append(f"{name} validation failed: {type(exc).__name__}: {exc}")

        # The declared architecture must be present in the registry.
        registered = set(self.brain_registry.names())

        declared = self.CORE_BRAINS | self.SPECIALIZED_BRAINS | self.SUPPORTING_SYSTEMS

        missing = sorted(declared - registered)

        if missing:
            errors.append(
                f"Declared VALE architecture nodes are missing from the registry: {missing}"
            )

        if self._initialized and "UNITY" not in set(self.activation_manager.active_names()):
            errors.append("UNITY runtime is initialized but UNITY is not active.")

        # Integration problems are warnings: UNITY is valid, integration is not.
        for name, reasons in self.network_bridge.incompatible().items():
            warnings.append(f"component {name} is incompatible: {'; '.join(reasons)}")

        pending = self.integration_monitor.declared_not_connected()

        if pending:
            warnings.append(f"declared architecture not connected yet: {pending}")

        return {
            "valid": not errors,
            "status": "INVALID" if errors else ("VALID_WITH_WARNINGS" if warnings else "VALID"),
            "errors": errors,
            "warnings": warnings,
            "timestamp": _utc_now(),
        }

    # ==================================================================
    # MAIN BRAIN INTERFACE
    # ==================================================================

    def think(
        self,
        state: Any = None,
        user_message: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """
        UNITY's cognitive entry point (runs on every request).

        UNITY does not do HEROIC's, ALPHA's, LEGEND's, MARCO's, FEELINGS' or
        MCVL's reasoning here. It:

            1. discovers any brain that joined or left the network,
            2. opens a task context that carries the NETWORK's task id,
            3. publishes the integration picture into the shared state under
               UNITY's own namespace (unity_*),
            4. returns that picture.

        It never raises: a failure inside UNITY is reported as a degraded
        result, so one integration problem cannot become a failed request.
        """

        try:
            return self._think(state, user_message, context, **kwargs)
        except Exception as exc:
            self._record_internal_error("think", exc)
            self.lifecycle.record("UNITY", "OBSERVE", ok=True, degraded=True,
                                  detail=f"think failed: {type(exc).__name__}: {exc}")

            return {
                "brain": "UNITY",
                "version": VERSION,
                "architecture_stage": ARCHITECTURE_STAGE,
                "task_id": getattr(state, "task_id", None),
                "status": "INTEGRATION_DEGRADED",
                "error": f"{type(exc).__name__}: {exc}",
                "active_brains": [],
                "required_capabilities": [],
            }

    def _think(
        self,
        state: Any,
        user_message: Optional[str],
        context: Optional[Dict[str, Any]],
        **kwargs: Any,
    ) -> Dict[str, Any]:
        if not self._initialized:
            self.initialize()

        # --- 1. discovery: brains may have joined or left since last time ----
        sync_report = self.sync_network()

        # --- 2. inputs ------------------------------------------------------
        if not user_message and state is not None:
            user_message = getattr(state, "user_message", None)

        if not user_message:
            user_message = kwargs.get("message", "")

        user_message = "" if user_message is None else str(user_message)

        network_task_id = getattr(state, "task_id", None) if state is not None else None

        # --- 3. task context carrying the network's own task id --------------
        task = self.create_task(
            user_message=user_message,
            objective=context.get("objective") if isinstance(context, dict) else None,
            metadata=context if isinstance(context, dict) else {},
            task_id=str(network_task_id) if network_task_id else None,
        )

        task_id = getattr(task, "task_id", None)

        try:
            self.coordination_engine.start_task(task)
        except Exception as exc:
            self._record_internal_error("start_task", exc)

        self._remember_state(task_id, state)

        self.state.set("unity.runtime.last_user_message", user_message)

        if context:
            self.state.set("unity.runtime.request_context", dict(context))

        # --- 4. integration picture (cached readings; refresh when stale) -----
        polled = False

        age = self.integration_monitor.poll_age_s()

        if age is None or age >= self.integration_monitor.min_poll_interval_s:
            polled = bool(self.integration_monitor.poll().get("polled"))

        view = self.integration_monitor.view()
        compact = self._compact_integration(view)

        if polled:
            try:
                self.integration_monitor.escalate()
            except Exception as exc:
                self._record_internal_error("escalate", exc)

        # --- 5. publish into the shared brain state (UNITY's own namespace) ---
        if state is not None:
            try:
                state.set("unity_status", compact["status"])
                state.set("unity_integration", compact)
                state.set("unity_connected_brains", compact["connected"])
                state.event(
                    "unity_integration_ready",
                    "UNITY",
                    payload={"status": compact["status"], "connected": len(compact["connected"])},
                )
            except Exception as exc:
                self._record_internal_error("publish_state", exc)

        degraded = compact["status"] == "DEGRADED"

        result = {
            "brain": "UNITY",
            "version": VERSION,
            "architecture_stage": ARCHITECTURE_STAGE,
            "task_id": task_id,
            "status": "INTEGRATION_DEGRADED" if degraded else "INTEGRATION_READY",
            "user_message": user_message,
            "active_brains": self.active_brains(),
            "required_capabilities": self.required_capabilities(),
            "integration_status": compact["status"],
            "connected_brains": compact["connected"],
            "declared_not_connected": compact["declared_not_connected"],
            "integration": compact,
            "network_sync": {
                "changed": sync_report.get("changed", False),
                "connected": sync_report.get("connected", []),
                "disconnected": sync_report.get("disconnected", []),
                "incompatible": sync_report.get("incompatible", []),
                "errors": sync_report.get("errors", []),
            },
            "diagnostics": {
                "status": compact["status"],
                "polled_this_call": polled,
                "poll_age_s": compact["poll_age_s"],
            },
        }

        self._last_integration = result

        return result

    # ==================================================================
    # MESSAGE RECEIVING
    # ==================================================================

    def receive_message(
        self,
        message: Any,
        state: Any = None,
        source_brain: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Receive a message into UNITY.

        With no command the message is recorded and acknowledged. With
        payload["type"] (or "command") UNITY runs one of its documented
        commands; see contract()["commands"]. The sender's identity is the one
        the transport supplies (source_brain), never one claimed in the payload.
        """

        if not self._initialized:
            self.initialize()

        payload = payload if isinstance(payload, dict) else {}
        source = str(source_brain).strip().upper() if source_brain else "UNKNOWN"
        command = str(payload.get("type") or payload.get("command") or "").strip().lower()

        self._emit_event(
            "UNITY_MESSAGE_RECEIVED",
            {"source": source, "command": command or None},
        )

        self.state.set(
            "unity.runtime.last_message",
            {"source": source, "message": str(message)[:500], "command": command or None},
        )

        base: Dict[str, Any] = {
            "brain": self.BRAIN_NAME,
            "received": True,
            "from": source,
            "message": message,
            "command": command or None,
            # kept from the original reply shape
            "status": "RECEIVED",
            "source": source,
            "destination": "UNITY",
            "payload": payload,
        }

        if not command:
            return {**base, "ok": True, "note": "message recorded; no command was given"}

        handler = getattr(self, f"_cmd_{command}", None) if command in self._COMMANDS else None

        if handler is None:
            return {
                **base,
                "ok": False,
                "error": "UNKNOWN_COMMAND",
                "allowed": list(self._COMMANDS),
            }

        try:
            outcome = handler(payload, source)
        except Exception as exc:
            self._record_internal_error(f"command:{command}", exc)
            outcome = {"ok": False, "error": type(exc).__name__, "detail": str(exc)[:200]}

        return {**base, **outcome}

    # --- commands --------------------------------------------------------

    def _cmd_status(self, payload: Dict[str, Any], source: str) -> Dict[str, Any]:
        view = self.integration_status(poll=bool(payload.get("poll", False)))
        return {"ok": True, "integration": self._compact_integration(view)}

    def _cmd_health(self, payload: Dict[str, Any], source: str) -> Dict[str, Any]:
        return {"ok": True, "health": self.health()}

    def _cmd_sync(self, payload: Dict[str, Any], source: str) -> Dict[str, Any]:
        return {"ok": True, "sync": self.sync_network(force=True)}

    def _cmd_components(self, payload: Dict[str, Any], source: str) -> Dict[str, Any]:
        return {
            "ok": True,
            "connected": self.connected_components(),
            "declared_not_connected": self.integration_monitor.declared_not_connected(),
        }

    def _cmd_contract(self, payload: Dict[str, Any], source: str) -> Dict[str, Any]:
        return {"ok": True, "contract": self.contract()}

    def _cmd_supervisor_alert(self, payload: Dict[str, Any], source: str) -> Dict[str, Any]:
        """
        SUPERVISOR escalates integration / state / communication problems to
        UNITY. UNITY records the alert and refreshes its own picture (re-sync
        and re-poll). It does not repair brains: that stays with SUPERVISOR.
        """

        alert = {
            "from": source,
            "incident": payload.get("incident"),
            "reason": payload.get("reason"),
            "received_at": _utc_now(),
        }

        self._supervisor_alerts.append(alert)

        self.shared_state.write(
            "unity.last_supervisor_alert",
            {k: (str(v)[:300] if v is not None else None) for k, v in alert.items()},
            self.BRAIN_NAME,
            provenance=[{"from": source}],
        )

        sync = self.sync_network(force=True)
        self.integration_monitor.poll(force=True)
        view = self.integration_monitor.view()

        return {
            "ok": True,
            "recorded": True,
            "refreshed": True,
            "sync_errors": sync.get("errors", []),
            "integration": self._compact_integration(view),
        }

    def _cmd_state_write(self, payload: Dict[str, Any], source: str) -> Dict[str, Any]:
        if source in ("", "UNKNOWN"):
            return {"ok": False, "error": "NOT_AUTHORISED", "detail": "anonymous writes are not allowed"}

        result = self.shared_state.write(
            key=str(payload.get("key", "")),
            value=payload.get("value"),
            writer=source,
            expected_version=payload.get("expected_version"),
            provenance=[{"via": "UNITY.receive_message", "from": source}],
            ttl_s=payload.get("ttl_s"),
        )

        return {**result, "ok": bool(result.get("ok"))}

    def _cmd_state_read(self, payload: Dict[str, Any], source: str) -> Dict[str, Any]:
        if source in ("", "UNKNOWN"):
            return {"ok": False, "error": "NOT_AUTHORISED", "detail": "anonymous reads are not allowed"}

        return self.shared_state.read(
            key=str(payload.get("key", "")),
            reader=source,
            require_fresh=bool(payload.get("require_fresh", False)),
            max_age_s=payload.get("max_age_s"),
        )

    def _cmd_resolve_conflict(self, payload: Dict[str, Any], source: str) -> Dict[str, Any]:
        return self.shared_state.resolve_conflict(
            str(payload.get("conflict_id", "")),
            resolver=source,
            accept=str(payload.get("accept", "current")),
        )

    # ==================================================================
    # HEALTH / LIFECYCLE
    # ==================================================================

    def health(self) -> Dict[str, Any]:
        """
        UNITY's OWN health, in the shape SUPERVISOR reads (live / ready /
        status). Another brain's trouble is integration status, not a reason
        to report UNITY itself as unhealthy.
        """

        ready = self._initialized and not self._init_errors
        recent_errors = len(self._internal_errors)

        degraded = (not ready) or recent_errors >= 10

        return {
            "brain": self.BRAIN_NAME,
            "version": VERSION,
            "live": True,
            "ready": bool(ready),
            "status": "DEGRADED" if degraded else "ONLINE",
            "system_state": self.lifecycle.system_state(),
            "init_errors": list(self._init_errors),
            "internal_errors": self._internal_error_count,
            "connected_components": len(self.connected_components()),
        }

    def reset(self) -> Dict[str, Any]:
        """
        Safe recovery hook: forget volatile history and re-read the network.
        Registrations, ownership and shared state are kept.
        """

        self.cognitive_fabric.clear_history()
        self.message_router.clear_history()
        self.event_dispatcher.clear_history()
        self.communication_protocol.clear_history()

        with self._states_lock:
            self._recent_states.clear()

        self._internal_errors.clear()
        self._internal_error_count = 0

        return {"ok": True, "sync": self.sync_network(force=True)}

    def shutdown(self) -> Dict[str, Any]:
        """Orderly shutdown: stop reporting RUNNING; keep the record."""

        self.lifecycle.begin_shutdown()
        self.state.set_status("STOPPED")
        self.lifecycle.complete_shutdown()

        return {"ok": True, "system_state": self.lifecycle.system_state()}

    # ==================================================================
    # FINAL DIAGNOSTIC SUMMARY
    # ==================================================================

    def diagnostics(self) -> Dict[str, Any]:
        """A compact but complete UNITY diagnostic representation."""

        return {
            "brain": self.BRAIN_NAME,
            "version": VERSION,
            "architecture_stage": ARCHITECTURE_STAGE,
            "initialized": self._initialized,
            "runtime": self.runtime_status(),
            "validation": self.validate(),
            "system_health": self.run_diagnostics(),
            "integration": self.integration_diagnostics.diagnostics(),
            "fabric": self.fabric_diagnostics.diagnostics(),
            "shared_state": self.shared_state.diagnostics(),
            "internal_errors": list(self._internal_errors),
        }


# ----------------------------------------------------------------------
# Compatibility alias
# ----------------------------------------------------------------------

UnityIntegrationBrain = UnityBrain


__all__ = [
    "UnityBrain",
    "UnityIntegrationBrain",
    "VERSION",
    "ARCHITECTURE_STAGE",
]
