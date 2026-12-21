"""
VALE UNITY — Integration Monitor

Answers one question honestly: "are the VALE components connected and behaving
according to their contracts?"

Honesty rules (blueprint section 12):

  * HEALTHY is claimed only when EVERY connected component reports ONLINE.
    A component whose health is unverified (REACHABLE / UNKNOWN) makes the
    overall status PARTIAL — never HEALTHY. "Do not report system-wide health
    from partial checks."
  * A health reading carries its age. An old reading is flagged stale.
  * Declared architecture that is not connected yet (MEMORY, KNOWLEDGE, ...) is
    reported as coverage, separately from integration health, so UNITY never
    suggests those systems exist.
  * Degradation is exposed, never masked.

Authority boundary: the monitor can hand an integration problem to SUPERVISOR
(through the documented `signal` command) with a cooldown so it cannot flood
it. It never restarts, repairs or resets a brain.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from threading import RLock
from typing import Any, Callable, Dict, List, Optional

_BAD_LEVELS = {"DOWN", "ERROR", "DEGRADED"}
_UNVERIFIED_LEVELS = {"REACHABLE", "UNKNOWN"}
_SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class IntegrationMonitor:
    def __init__(
        self,
        bridge: Any,
        registry: Any,
        fabric: Any,
        lifecycle: Any,
        contracts: Any,
        shared_state: Any,
        min_poll_interval_s: float = 15.0,
        escalation_cooldown_s: float = 60.0,
    ) -> None:
        self.bridge = bridge
        self.registry = registry
        self.fabric = fabric
        self.lifecycle = lifecycle
        self.contracts = contracts
        self.shared_state = shared_state

        self.min_poll_interval_s = float(min_poll_interval_s)
        self.escalation_cooldown_s = float(escalation_cooldown_s)

        self._lock = RLock()
        self._last_poll_monotonic: Optional[float] = None
        self._last_poll_at: Optional[str] = None
        self._poll_count = 0
        self._escalated_at: Dict[str, float] = {}
        self._skip_until: Dict[str, float] = {}
        self.slow_health_ms = 250.0
        self.slow_backoff_s = 300.0

    # ------------------------------------------------------------------
    # Polling
    # ------------------------------------------------------------------

    def poll(self, force: bool = False) -> Dict[str, Any]:
        """
        Ask every connected component how it is (rate-limited).

        Returns {"polled": bool, "components": n}. Never raises.
        """

        with self._lock:
            now = time.monotonic()

            if (
                not force
                and self._last_poll_monotonic is not None
                and now - self._last_poll_monotonic < self.min_poll_interval_s
            ):
                return {"polled": False, "reason": "recent poll is still fresh", "components": 0}

            polled = 0

            for name, adapter in self.bridge.adapters().items():
                # A component whose health() was very slow is left alone for a
                # while, so one sluggish brain cannot keep slowing the
                # request path every time UNITY refreshes its picture.
                if self._skip_until.get(name, 0.0) > now:
                    continue

                try:
                    reading = adapter.read_health()
                    polled += 1

                    if reading.latency_ms is not None and reading.latency_ms > self.slow_health_ms:
                        self._skip_until[name] = time.monotonic() + self.slow_backoff_s
                        reading.note += (
                            f" (health() took {reading.latency_ms} ms; not asked again "
                            f"for {int(self.slow_backoff_s)} s)"
                        )

                    if reading.level == "ONLINE":
                        self.lifecycle.record(name, "OBSERVE", True, "health ONLINE")
                    elif reading.level in ("REACHABLE", "UNKNOWN"):
                        self.lifecycle.record(
                            name, "OBSERVE", True,
                            f"health unverified ({reading.level})", degraded=False,
                        )
                    else:
                        self.lifecycle.record(
                            name, "OBSERVE", True,
                            f"health {reading.level}: {reading.note}", degraded=True,
                        )
                except Exception as exc:
                    self.lifecycle.record(name, "OBSERVE", False, f"{type(exc).__name__}: {exc}")

            self._last_poll_monotonic = time.monotonic()
            self._last_poll_at = _now()
            self._poll_count += 1

            return {"polled": True, "components": polled}

    def poll_age_s(self) -> Optional[float]:
        with self._lock:
            if self._last_poll_monotonic is None:
                return None
            return round(time.monotonic() - self._last_poll_monotonic, 3)

    # ------------------------------------------------------------------
    # Findings
    # ------------------------------------------------------------------

    def findings(self) -> List[Dict[str, Any]]:
        found: List[Dict[str, Any]] = []

        def add(severity: str, component: Optional[str], kind: str, detail: str,
                operational: bool = False) -> None:
            found.append({
                "severity": severity,
                "component": component,
                "kind": kind,
                "detail": detail,
                "operational": operational,
            })

        for name, adapter in sorted(self.bridge.adapters().items()):
            reading = adapter.last_health

            if reading is not None:
                if reading.level in ("DOWN", "ERROR"):
                    add("critical", name, "COMPONENT_DOWN",
                        f"{reading.level}: {reading.error or reading.note}", True)
                elif reading.level == "DEGRADED":
                    add("warning", name, "COMPONENT_DEGRADED", reading.note, True)
                elif reading.level in _UNVERIFIED_LEVELS:
                    add("info", name, "HEALTH_UNVERIFIED",
                        f"{reading.level}: {reading.note}")

            if adapter.communication_degraded:
                add("warning", name, "COMMUNICATION_DEGRADED",
                    f"{adapter.consecutive_failures} consecutive failed deliveries; "
                    f"last error: {adapter.last_error}", True)

        for name, errors in sorted(self.bridge.incompatible().items()):
            add("critical", name, "COMPONENT_INCOMPATIBLE", "; ".join(errors))

        for name in self.lifecycle.disconnected():
            add("warning", name, "COMPONENT_DISCONNECTED",
                "was connected earlier and is no longer available", True)

        for name in self.fabric.unhandled_nodes():
            # Incompatible components are deliberately not wired (their fabric
            # node is inactive), so only connected components are flagged here.
            if name in self.bridge.adapters():
                add("warning", name, "NODE_WITHOUT_HANDLER",
                    "known to the fabric but nothing is listening; messages are accepted, not delivered")

        open_conflicts = len(self.shared_state.conflicts(open_only=True))

        if open_conflicts:
            add("warning", None, "STATE_CONFLICT",
                f"{open_conflicts} unresolved shared-state conflict(s)")

        report = self.contracts.report()
        rejected = sum(v for k, v in report["counts"].items() if k.endswith("_rejected"))

        if rejected:
            add("info", None, "CONTRACT_REJECTIONS",
                f"{rejected} item(s) rejected by contract validation; see quarantine")

        pending = self.declared_not_connected()

        if pending:
            add("info", None, "DECLARED_NOT_CONNECTED",
                "declared by the architecture but not connected yet: "
                + ", ".join(pending))

        found.sort(key=lambda item: (_SEVERITY_ORDER[item["severity"]], item["component"] or ""))

        return found

    def declared_not_connected(self) -> List[str]:
        names: List[str] = []

        for record in self.registry.all():
            meta = record.metadata or {}

            if meta.get("declared") and not meta.get("bound"):
                names.append(record.name)

        return sorted(names)

    # ------------------------------------------------------------------
    # View
    # ------------------------------------------------------------------

    def view(self, poll_if_stale: bool = False) -> Dict[str, Any]:
        """
        The integration picture. By default this uses the readings already
        collected (cheap, safe on the request path); pass poll_if_stale=True
        to refresh them first (rate-limited).
        """

        try:
            if poll_if_stale:
                self.poll()

            components: Dict[str, Any] = {}
            levels: List[str] = []

            for name, adapter in sorted(self.bridge.adapters().items()):
                manifest = adapter.manifest
                reading = adapter.last_health
                level = reading.level if reading else "UNKNOWN"
                levels.append(level if reading else "UNKNOWN")

                components[name] = {
                    "category": manifest.category,
                    "role": manifest.role,
                    "manifest_source": manifest.source,
                    "health": reading.to_dict() if reading else None,
                    "level": level,
                    "communication_degraded": adapter.communication_degraded,
                    "lifecycle": (self.lifecycle.component(name) or {}).get("status"),
                    "deliveries": {
                        "calls": adapter.calls,
                        "failures": adapter.failures,
                        "rejections": adapter.rejections,
                    },
                }

            incompatible = self.bridge.incompatible()
            disconnected = self.lifecycle.disconnected()
            comm_degraded = [n for n, a in self.bridge.adapters().items() if a.communication_degraded]
            lifecycle_bad = [
                n for n in self.lifecycle.degraded() if n in self.bridge.adapters()
            ]

            reasons: List[str] = []

            # Structural problems are known without polling anyone's health,
            # so they are reported whether or not a poll has happened yet.
            structural = bool(incompatible or disconnected or comm_degraded or lifecycle_bad)

            if incompatible:
                reasons.append(f"incompatible: {sorted(incompatible)}")
            if disconnected:
                reasons.append(f"disconnected: {sorted(disconnected)}")
            if comm_degraded:
                reasons.append(f"communication failing: {sorted(comm_degraded)}")
            if lifecycle_bad:
                reasons.append(f"integration stage not ok: {sorted(lifecycle_bad)}")

            polled = self._last_poll_monotonic is not None or any(
                a.last_health for a in self.bridge.adapters().values()
            )
            bad = [n for n, c in components.items() if c["level"] in _BAD_LEVELS]

            if bad:
                reasons.insert(0, f"unhealthy: {sorted(bad)}")

            if structural or bad:
                overall = "DEGRADED"
            elif not components:
                overall = "UNKNOWN"
                reasons.append("no component is connected")
            elif not polled:
                overall = "UNKNOWN"
                reasons.append("health has not been polled yet")
            else:
                unverified = [n for n, c in components.items() if c["level"] in _UNVERIFIED_LEVELS]

                if unverified:
                    overall = "PARTIAL"
                    reasons.append(
                        f"health cannot be verified for: {sorted(unverified)} "
                        "(they expose no usable health())"
                    )
                else:
                    overall = "HEALTHY"
                    reasons.append("every connected component reports ONLINE")

            age = self.poll_age_s()

            return {
                "overall": overall,
                "reasons": reasons,
                "polled_at": self._last_poll_at,
                "poll_age_s": age,
                "poll_stale": age is not None and age > self.min_poll_interval_s * 5,
                "components": components,
                "coverage": {
                    "connected": sorted(components),
                    "declared_not_connected": self.declared_not_connected(),
                    "incompatible": incompatible,
                    "disconnected": disconnected,
                },
                "findings": self.findings(),
            }

        except Exception as exc:
            # The monitor itself must never take the request path down, and it
            # must not claim health it could not determine.
            return {
                "overall": "UNKNOWN",
                "reasons": [f"monitor error: {type(exc).__name__}: {exc}"],
                "components": {},
                "coverage": {},
                "findings": [],
            }

    # ------------------------------------------------------------------
    # Hand-over to SUPERVISOR
    # ------------------------------------------------------------------

    def escalate(self) -> Dict[str, Any]:
        """
        Hand operational integration problems to SUPERVISOR using its
        documented `signal` command. Rate-limited per (component, kind).
        """

        supervisor = self.bridge.resolve_name("SUPERVISOR")
        operational = [f for f in self.findings() if f["operational"] and f["component"]]

        if not operational:
            return {"escalated": [], "note": "nothing operational to hand over"}

        if supervisor not in self.bridge.adapters():
            return {
                "escalated": [],
                "note": "SUPERVISOR is not connected; the incident was NOT handed over",
                "pending": [f"{f['component']}:{f['kind']}" for f in operational],
            }

        sent: List[Dict[str, Any]] = []
        now = time.monotonic()

        for finding in operational:
            key = f"{finding['component']}:{finding['kind']}"

            with self._lock:
                last = self._escalated_at.get(key)

                if last is not None and now - last < self.escalation_cooldown_s:
                    continue

                self._escalated_at[key] = now

            delivery = self.fabric.send_message(
                "UNITY",
                supervisor,
                "SYSTEM_EVENT",
                payload={
                    "type": "signal",
                    "component": finding["component"],
                    "kind": "error",
                    "error": f"[UNITY integration] {finding['kind']}: {finding['detail']}"[:300],
                    "message": f"UNITY integration finding {finding['kind']}",
                },
            )

            sent.append({
                "finding": key,
                "delivery": delivery.status,
                "processed": delivery.processed,
            })

        return {"escalated": sent, "note": f"handed over to {supervisor}"}

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------

    def diagnostics(self) -> Dict[str, Any]:
        return {
            "poll_count": self._poll_count,
            "poll_age_s": self.poll_age_s(),
            "min_poll_interval_s": self.min_poll_interval_s,
            "escalation_cooldown_s": self.escalation_cooldown_s,
        }

    def validate(self) -> Dict[str, Any]:
        return {"valid": True, "errors": [], "warnings": []}
