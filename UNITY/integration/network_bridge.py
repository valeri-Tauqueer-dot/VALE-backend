"""
VALE UNITY — Network Bridge (plug-and-play integration)

This is what lets you add a brain later WITHOUT touching UNITY or any other
brain.

How it works
------------
UNITY is attached to the live BrainNetwork. On demand (and cheaply: a
fingerprint of the network's brains is compared first), the bridge:

  DISCOVERS   every brain registered on the network, including brains that
              did not exist when UNITY was written;
  DESCRIBES   each one through a manifest (declared > profile > inferred);
  VALIDATES   each one against the integration contract;
  CONNECTS    each one to the registry, the capability map and the Cognitive
              Fabric, behind a safe BrainAdapter;
  DETECTS     brains that were replaced or removed, and marks them honestly
              (unavailable), never as "still connected";
  REPORTS     everything it could not integrate, instead of hiding it.

Guarantees
----------
  * sync() never raises. One bad brain is recorded as a failed integration;
    every other brain is unaffected.
  * Integration is per component and atomic: a component is fully connected or
    visibly not; there is no half-registered brain.
  * Nothing here runs a brain's intelligence or changes a brain. UNITY only
    reads identity()/health() and delivers messages through the adapter.
"""

from __future__ import annotations

from threading import RLock, get_ident
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..contracts import (
    DEFAULT_ALIAS_HINTS,
    ComponentManifest,
    ContractManager,
    ManifestResolver,
    normalize_name,
)
from .brain_adapter import BrainAdapter


class NetworkBridge:
    """Discovers, validates and connects components. Never raises from sync()."""

    def __init__(
        self,
        unity_name: str,
        registry: Any,
        capabilities: Any,
        fabric: Any,
        activation: Any,
        lifecycle: Any,
        contracts: ContractManager,
        resolver: Optional[ManifestResolver] = None,
        emit: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        state_provider: Optional[Callable[[Optional[str], str], Any]] = None,
        on_change: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> None:
        self.unity_name = normalize_name(unity_name)

        self.registry = registry
        self.capabilities = capabilities
        self.fabric = fabric
        self.activation = activation
        self.lifecycle = lifecycle
        self.contracts = contracts
        self.resolver = resolver or ManifestResolver()

        self._emit = emit
        self._state_provider = state_provider
        self._on_change = on_change
        self._syncing_thread: Optional[int] = None

        self._lock = RLock()
        self.network: Any = None

        self._adapters: Dict[str, BrainAdapter] = {}
        self._internal: Dict[str, ComponentManifest] = {}
        self._manifests: Dict[str, ComponentManifest] = {}
        self._instance_ids: Dict[str, int] = {}
        self._incompatible: Dict[str, List[str]] = {}
        self._alias_map: Dict[str, str] = {}
        self._integration_errors: Dict[str, str] = {}

        self._fingerprint: Optional[Tuple[Tuple[str, int], ...]] = None
        self.last_report: Dict[str, Any] = self._empty_report()
        self.sync_count = 0

    # ------------------------------------------------------------------
    # Attach
    # ------------------------------------------------------------------

    def attach(self, network: Any) -> None:
        with self._lock:
            self.network = network
            self._fingerprint = None   # force the next sync to look

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------

    @staticmethod
    def _empty_report() -> Dict[str, Any]:
        return {
            "changed": False,
            "connected": [],
            "reconnected": [],
            "disconnected": [],
            "incompatible": [],
            "errors": [],
            "known": 0,
        }

    def _live_brains(self) -> Dict[str, Any]:
        """The brains currently registered on the network (empty if none)."""

        network = self.network

        if network is None:
            return {}

        # Fast path: a copy of the network's own brain table. list() of a dict's
        # items is atomic under the GIL, so no lock is needed and the whole
        # freshness check costs a few microseconds.
        table = getattr(network, "brains", None)

        if isinstance(table, dict):
            try:
                return {
                    normalize_name(name): instance
                    for name, instance in list(table.items())
                    if instance is not None
                }
            except RuntimeError:
                pass   # mutated while copying: fall through to the locked API

        found: Dict[str, Any] = {}

        try:
            names = network.brain_names()
        except Exception:
            names = list(getattr(network, "brains", {}) or {})

        for name in names:
            try:
                instance = network.get_brain(name)
            except Exception:
                instance = (getattr(network, "brains", {}) or {}).get(name)

            if instance is not None:
                found[normalize_name(name)] = instance

        return found

    def sync(self, force: bool = False) -> Dict[str, Any]:
        """
        Reconcile UNITY's view with the network. Cheap when nothing changed.

        Returns a report; the report is also kept as `last_report`.
        """

        if self._syncing_thread == get_ident():
            # Re-entered from inside a sync on this thread (for example a
            # component's identity() asking UNITY a question): never recurse.
            return {**self.last_report, "changed": False}

        with self._lock:
            self._syncing_thread = get_ident()

            try:
                return self._sync_locked(force)
            finally:
                self._syncing_thread = None

    def _refresh(self) -> None:
        """Bring the view up to date before answering a question about it."""

        if self.network is None or self._syncing_thread == get_ident():
            return

        try:
            self.sync()
        except Exception:
            # Reads must never fail because discovery had a problem; the
            # problem is already recorded in last_report / lifecycle.
            pass

    def _sync_locked(self, force: bool) -> Dict[str, Any]:
        try:
            live = self._live_brains()
        except Exception as exc:
            report = self._empty_report()
            report["errors"].append(f"network read failed: {type(exc).__name__}: {exc}")
            self.last_report = report
            return report

        fingerprint = tuple(sorted((name, id(obj)) for name, obj in live.items()))

        if not force and fingerprint == self._fingerprint:
            return {**self.last_report, "changed": False}

        report = self._empty_report()
        newly_incompatible: List[str] = []

        for name, instance in sorted(live.items()):
            if name == self.unity_name:
                continue

            try:
                previous = self._instance_ids.get(name)

                if previous is None or previous != id(instance):
                    self._connect(name, instance, "network", report)

                    if name in self._incompatible:
                        # integrated as a visible failure, not as a connection
                        newly_incompatible.append(name)
                    elif previous is None:
                        report["connected"].append(name)
                    else:
                        report["reconnected"].append(name)

            except Exception as exc:
                # Isolation: one brain's failure is one brain's failure.
                message = f"{type(exc).__name__}: {exc}"
                report["errors"].append(f"{name}: {message}")
                self._integration_errors[name] = message
                self.lifecycle.record(name, "CONNECT", ok=False, detail=message)

        # components UNITY knew about that the network no longer has
        for name in sorted(set(self._adapters) - set(live)):
            if self._is_network_member(name):
                self.disconnect(name, "no longer registered on the network")
                report["disconnected"].append(name)

        report["incompatible"] = sorted(self._incompatible)
        report["known"] = len(self._adapters)
        report["changed"] = bool(
            report["connected"]
            or report["reconnected"]
            or report["disconnected"]
            or newly_incompatible
        )

        if report["changed"]:
            try:
                self.activation.synchronize_registry()
            except Exception as exc:
                report["errors"].append(f"activation sync failed: {exc}")

        self._fingerprint = fingerprint
        self.sync_count += 1
        self.last_report = report

        if report["changed"] and self._on_change is not None:
            try:
                self._on_change(report)
            except Exception as exc:
                report["errors"].append(f"on_change failed: {type(exc).__name__}: {exc}")

        return report

    def _is_network_member(self, name: str) -> bool:
        adapter = self._adapters.get(name)
        return bool(adapter) and getattr(adapter, "via", "network") == "network"

    # ------------------------------------------------------------------
    # Connection
    # ------------------------------------------------------------------

    def connect(
        self,
        name: str,
        instance: Any,
        manifest: Optional[ComponentManifest] = None,
        via: str = "manual",
    ) -> Dict[str, Any]:
        """
        Integrate a component that is NOT on the network (for example a future
        memory service). Returns a report; never raises.
        """

        report = self._empty_report()

        with self._lock:
            try:
                self._connect(normalize_name(name), instance, via, report, manifest)

                if normalize_name(name) in self._incompatible:
                    report["incompatible"].append(normalize_name(name))
                else:
                    report["connected"].append(normalize_name(name))

                report["changed"] = True
                self.activation.synchronize_registry()
            except Exception as exc:
                report["errors"].append(f"{name}: {type(exc).__name__}: {exc}")

            report["known"] = len(self._adapters)

        return report

    def _connect(
        self,
        name: str,
        instance: Any,
        via: str,
        report: Dict[str, Any],
        manifest: Optional[ComponentManifest] = None,
    ) -> None:
        manifest = manifest or self.resolver.resolve(name, instance, self.network)

        self.lifecycle.record(name, "REGISTER", True, f"discovered via {via}")

        verdict = self.contracts.validate_component(instance, manifest)

        metadata = {
            "source": manifest.source,
            "contract_version": manifest.contract_version,
            "discovered_via": via,
            "instance_type": type(instance).__name__,
            "aliases": list(manifest.aliases),
            "internal": manifest.internal,
            "notes": list(manifest.notes),
        }

        # --- incompatible: visible, quarantined, no pathway ----------------
        if not verdict["valid"]:
            self._incompatible[name] = list(verdict["errors"])
            self._instance_ids[name] = id(instance)

            self.registry.bind(
                name=name,
                system_type=manifest.category,
                role=manifest.role,
                version=manifest.version,
                capabilities=manifest.capabilities,
                metadata={**metadata, "incompatible": verdict["errors"]},
            )
            self.registry.set_available(name, False)
            self.registry.set_status(name, "INCOMPATIBLE")

            self.fabric.register_node(name, node_type=manifest.category, metadata=metadata)
            self.fabric.set_node_active(name, False, "incompatible with the integration contract")

            self.lifecycle.record(
                name, "VALIDATE", ok=False, detail="; ".join(verdict["errors"])
            )
            self._notify("UNITY_COMPONENT_INCOMPATIBLE", {"component": name, "errors": verdict["errors"]})
            return

        self._incompatible.pop(name, None)
        self._integration_errors.pop(name, None)

        self.lifecycle.record(
            name, "VALIDATE", True,
            "; ".join(verdict["warnings"]) or "contract satisfied",
        )

        # --- build everything first, then mutate (atomic per component) ------
        adapter = BrainAdapter(name, instance, manifest, self._state_provider)
        adapter.via = via   # type: ignore[attr-defined]

        self.registry.bind(
            name=name,
            system_type=manifest.category,
            role=manifest.role,
            version=manifest.version,
            capabilities=manifest.capabilities,
            metadata=metadata,
        )

        capability_errors = self._connect_capabilities(name, manifest.capabilities)

        self.fabric.register_node(
            name,
            node_type=manifest.category,
            metadata=metadata,
            handler=adapter if adapter.can_receive else None,
        )
        self.fabric.set_node_active(name, True, "connected")

        if not adapter.can_receive:
            self.fabric.detach_handler(name)

        for alias in manifest.aliases:
            self._alias_map[alias] = name

        self._adapters[name] = adapter
        self._manifests[name] = manifest
        self._instance_ids[name] = id(instance)

        degraded_reasons = []

        if not adapter.can_receive:
            degraded_reasons.append("cannot be messaged (no receive_message())")

        degraded_reasons.extend(capability_errors)

        self.lifecycle.record(
            name,
            "CONNECT",
            True,
            "; ".join(degraded_reasons) or "connected to registry, capabilities and fabric",
            degraded=bool(degraded_reasons),
        )

        self._notify(
            "UNITY_COMPONENT_CONNECTED",
            {
                "component": name,
                "category": manifest.category,
                "source": manifest.source,
                "capabilities": list(manifest.capabilities),
                "via": via,
            },
        )

    def _connect_capabilities(self, name: str, capabilities: Tuple[str, ...]) -> List[str]:
        """
        Link a component to its capabilities, creating any capability the
        registry has not seen yet. (The old registry rejected unknown
        capabilities, so a new brain could never be connected.)
        """

        errors: List[str] = []

        for capability in capabilities:
            try:
                if not self.capabilities.has(capability):
                    self.capabilities.register(
                        capability=capability,
                        description=f"Declared by {name}",
                        metadata={"declared_by": name},
                    )

                self.capabilities.add_provider(capability=capability, system_name=name)

            except Exception as exc:
                errors.append(f"capability '{capability}': {exc}")

        return errors

    def connect_internal(
        self,
        name: str,
        manifest: ComponentManifest,
        version: str = "unknown",
    ) -> None:
        """
        Record a supporting system that lives INSIDE UNITY (fabric, shared
        state, event bus, routing). It is bound in the registry and linked to
        its capabilities, but it has no adapter: nothing sends it messages.
        """

        name = normalize_name(name)

        with self._lock:
            self.lifecycle.record(name, "REGISTER", True, "internal UNITY system")

            self.registry.bind(
                name=name,
                system_type=manifest.category,
                role=manifest.role,
                version=version,
                capabilities=manifest.capabilities,
                metadata={
                    "source": "profile",
                    "discovered_via": "internal",
                    "internal": True,
                    "contract_version": manifest.contract_version,
                },
            )

            errors = self._connect_capabilities(name, manifest.capabilities)

            self._internal[name] = manifest

            self.lifecycle.record(
                name, "CONNECT", True,
                "; ".join(errors) or "internal system connected",
                degraded=bool(errors),
            )

    # ------------------------------------------------------------------
    # Disconnection
    # ------------------------------------------------------------------

    def disconnect(self, name: str, reason: str = "") -> bool:
        name = normalize_name(name)

        with self._lock:
            adapter = self._adapters.pop(name, None)
            self._manifests.pop(name, None)
            self._instance_ids.pop(name, None)

            known = adapter is not None or name in self._incompatible
            self._incompatible.pop(name, None)

            for alias in [a for a, target in self._alias_map.items() if target == name]:
                self._alias_map.pop(alias, None)

            if not known:
                return False

            self.registry.unbind(name, reason)

            self.fabric.detach_handler(name)
            self.fabric.set_node_active(name, False, reason or "disconnected")

            try:
                self.activation.set_available(name, False, reason or "disconnected")
            except Exception:
                pass

            self.lifecycle.mark_disconnected(name, reason)
            self._notify("UNITY_COMPONENT_DISCONNECTED", {"component": name, "reason": reason})

            return True

    # ------------------------------------------------------------------
    # Lookup
    # ------------------------------------------------------------------

    def adapter(self, name: str) -> Optional[BrainAdapter]:
        self._refresh()
        return self._adapters.get(self.resolve_name(name))

    def adapters(self) -> Dict[str, BrainAdapter]:
        self._refresh()

        with self._lock:
            return dict(self._adapters)

    def manifest(self, name: str) -> Optional[ComponentManifest]:
        self._refresh()
        return self._manifests.get(self.resolve_name(name))

    def manifests(self) -> Dict[str, ComponentManifest]:
        self._refresh()

        with self._lock:
            return dict(self._manifests)

    def connected_names(self) -> List[str]:
        self._refresh()

        with self._lock:
            return sorted(self._adapters)

    def incompatible(self) -> Dict[str, List[str]]:
        self._refresh()

        with self._lock:
            return {name: list(errors) for name, errors in self._incompatible.items()}

    def resolve_name(self, name: str) -> str:
        """
        Canonical name for `name`.

        An exact live name always wins. Otherwise: a component's declared
        alias (FEELING -> FEELINGS), then the network's own alias table, then
        the architecture hints (MCVL -> COGNITIVE). A hint is only used when the
        hinted component is actually live, so UNITY never pretends a missing
        system exists.
        """

        candidate = normalize_name(name)

        self._refresh()

        with self._lock:
            if candidate in self._adapters:
                return candidate

            if self._alias_map.get(candidate) in self._adapters:
                return self._alias_map[candidate]

            network_aliases = getattr(self.network, "BRAIN_ALIASES", None)

            if isinstance(network_aliases, dict):
                target = normalize_name(network_aliases.get(candidate, ""))

                if target in self._adapters:
                    return target

            hint = DEFAULT_ALIAS_HINTS.get(candidate)

            if hint and hint in self._adapters:
                return hint

        return candidate

    def providers(self, capability: str) -> List[str]:
        """Live components that provide `capability` (declared-only ones are excluded)."""

        self._refresh()

        with self._lock:
            return sorted(
                name
                for name, manifest in self._manifests.items()
                if capability.strip().lower() in manifest.capabilities
                and name in self._adapters
            )

    # ------------------------------------------------------------------
    # Reporting
    # ------------------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "attached": self.network is not None,
                "sync_count": self.sync_count,
                "connected": sorted(self._adapters),
                "incompatible": {n: list(e) for n, e in self._incompatible.items()},
                "integration_errors": dict(self._integration_errors),
                "aliases": dict(self._alias_map),
                "last_report": dict(self.last_report),
            }

    def _notify(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self._emit is None:
            return

        try:
            self._emit(event_type, payload)
        except Exception:
            # Telemetry must never break integration.
            pass
