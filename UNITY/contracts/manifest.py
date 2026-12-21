"""
VALE UNITY — Component manifests

A manifest is UNITY's description of one brain or supporting system.

How UNITY learns about a component (highest priority first):

    1. DECLARED   the component implements an optional  unity_manifest()  hook
                  and describes itself. A future brain only has to do this.
    2. PROFILE    the component is part of the architecture the blueprint
                  already established (HEROIC, ALPHA, ...).
    3. INFERRED   nothing else is known; UNITY builds a minimal, honest
                  manifest from identity() / contract() / the network's own
                  capability map, and marks it as inferred.

A brand-new brain therefore needs ZERO changes in UNITY: it registers with the
BrainNetwork as usual and UNITY picks it up as an EXTENSION_BRAIN.

Nothing here executes a brain's intelligence. identity() / contract() are read
once at discovery time, are wrapped so they can never raise, and are
side-effect free by the brains' own contracts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple


# Frozen core contract version. Compatibility rule: the MAJOR number must match.
CONTRACT_VERSION = "1.0"

# Categories. The blueprint keeps main brains and supporting systems apart;
# the existing UNITY registry already used CORE / SPECIALIZED / SUPPORTING
# types, so those names are preserved.
CORE_BRAIN = "CORE_BRAIN"
SPECIALIZED_BRAIN = "SPECIALIZED_BRAIN"
SUPPORTING_BRAIN = "SUPPORTING_BRAIN"       # live, brain-shaped helpers (COGNITIVE, DRIVER)
SUPPORTING_SYSTEM = "SUPPORTING_SYSTEM"     # infrastructure (memory, knowledge, MCVL ...)
EXTENSION_BRAIN = "EXTENSION_BRAIN"         # any brain added after UNITY was written

CATEGORIES = (
    CORE_BRAIN,
    SPECIALIZED_BRAIN,
    SUPPORTING_BRAIN,
    SUPPORTING_SYSTEM,
    EXTENSION_BRAIN,
)

# The optional methods a component may expose, in the shape the existing
# brains already use (VALEBrainInterface + the monitored-component contract).
INTERFACE_METHODS = (
    "think",
    "receive_message",
    "health",
    "identity",
    "status",
    "contract",
    "reset",
)


def normalize_name(value: Any) -> str:
    return str(value).strip().upper()


def _norm_caps(values: Iterable[Any]) -> Tuple[str, ...]:
    seen: List[str] = []

    for value in values or ():
        text = str(value).strip().lower()

        if text and text not in seen:
            seen.append(text)

    return tuple(seen)


# ---------------------------------------------------------------------------
# Architecture established by the blueprint (data, not behaviour)
# ---------------------------------------------------------------------------
#
# Names follow the LIVE network ("FEELINGS", not "FEELING"). The blueprint's
# spelling is kept as an alias. Capability names agree with
# BrainNetwork.CAPABILITY_TO_BRAINS so UNITY and the network never disagree.

ARCHITECTURE_PROFILES: Dict[str, Dict[str, Any]] = {
    # --- main brains --------------------------------------------------------
    "UNITY": {
        "category": CORE_BRAIN,
        "role": "System-wide integration: one coherent VALE system",
        "capabilities": ("integration", "routing", "coordination", "communication"),
        "aliases": (),
    },
    "HEROIC": {
        "category": CORE_BRAIN,
        "role": "Mission understanding, objectives and what must be accomplished",
        "capabilities": ("objective_intelligence",),
        "aliases": (),
    },
    "SUPERVISOR": {
        "category": CORE_BRAIN,
        "role": "Operational guardianship: health, conflict and recovery",
        "capabilities": ("system_supervision", "system_monitoring"),
        "aliases": (),
    },
    "ALPHA": {
        "category": CORE_BRAIN,
        "role": "Execution orchestration and performance",
        "capabilities": ("orchestration", "performance"),
        "aliases": (),
    },
    "LEGEND": {
        "category": SPECIALIZED_BRAIN,
        "role": "Specialist market and trading intelligence",
        "capabilities": (
            "market_intelligence",
            "trading_intelligence",
            "market_data",
            "strategy_intelligence",
        ),
        "aliases": (),
    },
    "MARCO": {
        "category": SPECIALIZED_BRAIN,
        "role": "General, cross-domain and evolution intelligence",
        "capabilities": (
            "general_intelligence",
            "general_reasoning",
            "cross_domain_reasoning",
        ),
        "aliases": (),
    },
    "FEELINGS": {
        "category": SPECIALIZED_BRAIN,
        "role": "Human experience and psychological intelligence",
        "capabilities": (
            "human_experience",
            "human_understanding",
            "emotional_context",
            "human_perspective",
        ),
        "aliases": ("FEELING", "FEEL"),
    },
    # --- supporting brains (live, brain-shaped) -----------------------------
    "COGNITIVE": {
        "category": SUPPORTING_BRAIN,
        "role": "Supporting cognition: evidence and verification foundation",
        "capabilities": ("cognitive_support", "verification"),
        "aliases": (),
    },
    "DRIVER": {
        "category": SUPPORTING_BRAIN,
        "role": "Evidence supply: connects storage and live search to the brains",
        "capabilities": ("evidence_supply", "storage_search"),
        "aliases": (),
    },
    # --- supporting systems that live inside UNITY --------------------------
    "COGNITIVE_FABRIC": {
        "category": SUPPORTING_SYSTEM,
        "role": "Shared cognitive communication and connectivity",
        "capabilities": ("communication",),
        "aliases": (),
        "internal": True,
    },
    "SHARED_COGNITIVE_STATE": {
        "category": SUPPORTING_SYSTEM,
        "role": "Versioned, permission-aware shared context",
        "capabilities": ("shared_state",),
        "aliases": (),
        "internal": True,
    },
    "EVENT_BUS": {
        "category": SUPPORTING_SYSTEM,
        "role": "Event publication and subscription",
        "capabilities": ("events",),
        "aliases": (),
        "internal": True,
    },
    "ROUTING": {
        "category": SUPPORTING_SYSTEM,
        "role": "Message and capability destination selection",
        "capabilities": ("routing",),
        "aliases": (),
        "internal": True,
    },
    # --- supporting systems declared by the blueprint but not built yet -----
    "MEMORY": {
        "category": SUPPORTING_SYSTEM,
        "role": "Retained context and prior experience",
        "capabilities": ("memory",),
        "aliases": (),
    },
    "KNOWLEDGE": {
        "category": SUPPORTING_SYSTEM,
        "role": "Structured facts, concepts and relationships",
        "capabilities": ("knowledge",),
        "aliases": (),
    },
    "REASONING": {
        "category": SUPPORTING_SYSTEM,
        "role": "Reusable reasoning capabilities",
        "capabilities": ("reasoning",),
        "aliases": (),
    },
    "EVOLUTION": {
        "category": SUPPORTING_SYSTEM,
        "role": "Learning, adaptation and controlled improvement",
        "capabilities": ("evolution",),
        "aliases": (),
    },
    "MCVL": {
        "category": SUPPORTING_SYSTEM,
        "role": "Evidence, provenance, uncertainty and contradiction validation",
        "capabilities": ("verification",),
        "aliases": (),
    },
    "UNITY_CELL_FABRIC": {
        "category": SUPPORTING_SYSTEM,
        "role": "Proposed cellular integration structure (design not yet approved)",
        "capabilities": ("cell_fabric",),
        "aliases": (),
    },
}

# Names other parts of VALE use for the same thing. These are HINTS used only
# when the exact name is not a live component: SUPERVISOR already treats the
# MCVL role as COGNITIVE, and older code says FEELING / FEEL.
DEFAULT_ALIAS_HINTS: Dict[str, str] = {
    "FEELING": "FEELINGS",
    "FEEL": "FEELINGS",
    "MCVL": "COGNITIVE",
}


@dataclass(frozen=True)
class ComponentManifest:
    """UNITY's description of one component."""

    name: str
    category: str
    role: str = ""
    version: str = "unknown"
    capabilities: Tuple[str, ...] = ()
    contract_version: str = CONTRACT_VERSION
    aliases: Tuple[str, ...] = ()
    internal: bool = False
    source: str = "inferred"          # declared | profile | inferred
    methods: Tuple[Tuple[str, bool], ...] = ()
    notes: Tuple[str, ...] = ()

    def has_method(self, name: str) -> bool:
        return dict(self.methods).get(name, False)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "category": self.category,
            "role": self.role,
            "version": self.version,
            "capabilities": list(self.capabilities),
            "contract_version": self.contract_version,
            "aliases": list(self.aliases),
            "internal": self.internal,
            "source": self.source,
            "methods": dict(self.methods),
            "notes": list(self.notes),
        }


def _safe_call(instance: Any, method: str) -> Optional[Any]:
    """Call a zero-argument method; never raise, return None on any problem."""

    function = getattr(instance, method, None)

    if not callable(function):
        return None

    try:
        return function()
    except Exception:
        return None


class ManifestResolver:
    """Builds a ComponentManifest for any component. Never raises."""

    def resolve(
        self,
        name: str,
        instance: Any = None,
        network: Any = None,
    ) -> ComponentManifest:
        canonical = normalize_name(name)

        notes: List[str] = []

        # 1. Declared by the component itself.
        declared = _safe_call(instance, "unity_manifest")
        declared = declared if isinstance(declared, Mapping) else {}

        # 2. Self-description the existing brains already provide.
        identity = _safe_call(instance, "identity")
        identity = identity if isinstance(identity, Mapping) else {}

        contract = _safe_call(instance, "contract")
        contract = contract if isinstance(contract, Mapping) else {}
        contract_identity = contract.get("identity")
        contract_identity = (
            contract_identity if isinstance(contract_identity, Mapping) else {}
        )

        # 3. Architecture profile.
        profile = ARCHITECTURE_PROFILES.get(canonical, {})

        if declared:
            source = "declared"
        elif profile:
            source = "profile"
        else:
            source = "inferred"

        category = str(
            declared.get("category")
            or profile.get("category")
            or EXTENSION_BRAIN
        ).strip().upper()

        if category not in CATEGORIES:
            notes.append(
                f"unknown category '{category}' declared; treated as "
                f"{EXTENSION_BRAIN}"
            )
            category = EXTENSION_BRAIN

        role = str(
            declared.get("role")
            or profile.get("role")
            or identity.get("role")
            or contract_identity.get("role")
            or ""
        ).strip()

        if not role:
            notes.append("no role declared")

        version = str(
            declared.get("version")
            or identity.get("version")
            or contract_identity.get("version")
            or "unknown"
        ).strip()

        # Capabilities: declared + profile + whatever the network's own
        # capability map already says about this brain.
        capabilities: List[Any] = []
        capabilities.extend(declared.get("capabilities") or ())
        capabilities.extend(profile.get("capabilities") or ())
        capabilities.extend(self._network_capabilities(canonical, network))

        aliases = tuple(
            normalize_name(item)
            for item in (
                list(declared.get("aliases") or ())
                + list(profile.get("aliases") or ())
            )
        )

        methods = tuple(
            (method, callable(getattr(instance, method, None)))
            for method in INTERFACE_METHODS
        ) if instance is not None else ()

        if source == "inferred" and not capabilities:
            notes.append(
                "capabilities are unknown; implement unity_manifest() to "
                "declare them"
            )

        return ComponentManifest(
            name=canonical,
            category=category,
            role=role,
            version=version,
            capabilities=_norm_caps(capabilities),
            contract_version=str(
                declared.get("contract_version") or CONTRACT_VERSION
            ),
            aliases=aliases,
            internal=bool(declared.get("internal", profile.get("internal", False))),
            source=source,
            methods=methods,
            notes=tuple(notes),
        )

    def from_profile(self, name: str) -> Optional[ComponentManifest]:
        """Manifest for a DECLARED (not yet connected) architecture node."""

        canonical = normalize_name(name)
        profile = ARCHITECTURE_PROFILES.get(canonical)

        if not profile:
            return None

        return ComponentManifest(
            name=canonical,
            category=profile["category"],
            role=profile["role"],
            version="declared",
            capabilities=_norm_caps(profile["capabilities"]),
            aliases=tuple(profile.get("aliases") or ()),
            internal=bool(profile.get("internal", False)),
            source="profile",
        )

    @staticmethod
    def _network_capabilities(name: str, network: Any) -> List[str]:
        mapping = getattr(network, "CAPABILITY_TO_BRAINS", None)

        if not isinstance(mapping, Mapping):
            return []

        found: List[str] = []

        for capability, brains in mapping.items():
            try:
                if name in {normalize_name(item) for item in brains}:
                    found.append(str(capability))
            except TypeError:
                continue

        return found
