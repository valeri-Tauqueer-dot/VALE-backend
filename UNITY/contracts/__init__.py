"""
VALE UNITY — Contracts Package (blueprint Stage 2: freeze core contracts)

Contracts are how a component describes itself to UNITY and how UNITY checks
that messages, events and state updates are well formed.

    ComponentManifest   what a brain / system IS: identity, category, role,
                        version, capabilities, contract version
    ManifestResolver    builds a manifest for ANY brain, including brains
                        that did not exist when UNITY was written
    ContractManager     validates manifests, components, envelopes, events and
                        state updates; checks version compatibility; keeps a
                        bounded quarantine of what it rejected

Contracts do not decide what a message MEANS. They decide whether it is
well-formed and compatible, and they make every rejection visible.
"""

from .manifest import (
    ARCHITECTURE_PROFILES,
    CATEGORIES,
    CONTRACT_VERSION,
    CORE_BRAIN,
    DEFAULT_ALIAS_HINTS,
    EXTENSION_BRAIN,
    INTERFACE_METHODS,
    SPECIALIZED_BRAIN,
    SUPPORTING_BRAIN,
    SUPPORTING_SYSTEM,
    ComponentManifest,
    ManifestResolver,
    normalize_name,
)
from .contract_manager import ContractManager

__all__ = [
    "ARCHITECTURE_PROFILES",
    "CATEGORIES",
    "CONTRACT_VERSION",
    "CORE_BRAIN",
    "DEFAULT_ALIAS_HINTS",
    "EXTENSION_BRAIN",
    "INTERFACE_METHODS",
    "SPECIALIZED_BRAIN",
    "SUPPORTING_BRAIN",
    "SUPPORTING_SYSTEM",
    "ComponentManifest",
    "ManifestResolver",
    "ContractManager",
    "normalize_name",
]
