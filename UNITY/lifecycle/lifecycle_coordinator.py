"""
VALE UNITY — Lifecycle Coordinator (blueprint sections 3.6 and 7)

Integration lifecycle, per component:

    1 REGISTER   discovered / registered with a declared contract
    2 VALIDATE   interface, schema versions and dependencies checked
    3 CONNECT    communication, state and routing pathways established
    4 SHARE      authorized shared context and events exposed
    5 COORDINATE cross-brain hand-offs supported
    6 OBSERVE    integration state tracked
    7 RECONCILE  conflicts, version mismatches, broken routes detected
    8 RECOVER    approved recovery used, or Supervisor notified
    9 EVOLVE     tested, versioned, reversible change applied

Rules enforced here:
    * a failed stage is a DEGRADED / FAILED component, never a silent pass;
    * an unavailable component is DISCONNECTED, never "connected but quiet";
    * UNITY reports itself DEGRADED rather than RUNNING when any component is.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from threading import RLock
from typing import Any, Deque, Dict, List, Optional


STAGES = (
    "REGISTER",
    "VALIDATE",
    "CONNECT",
    "SHARE",
    "COORDINATE",
    "OBSERVE",
    "RECONCILE",
    "RECOVER_ESCALATE",
    "EVOLVE",
)

COMPONENT_STATUSES = ("PENDING", "OK", "DEGRADED", "FAILED", "DISCONNECTED")

SYSTEM_STATES = (
    "CREATED",
    "INITIALIZING",
    "RUNNING",
    "DEGRADED",
    "SHUTTING_DOWN",
    "STOPPED",
)

_HISTORY_PER_COMPONENT = 25


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class _ComponentLifecycle:
    __slots__ = ("name", "stage", "status", "last_error", "updated_at", "history")

    def __init__(self, name: str) -> None:
        self.name = name
        self.stage: Optional[str] = None
        self.status = "PENDING"
        self.last_error: Optional[str] = None
        self.updated_at = _now()
        self.history: Deque[Dict[str, Any]] = deque(maxlen=_HISTORY_PER_COMPONENT)

    def to_dict(self, with_history: bool = False) -> Dict[str, Any]:
        data = {
            "name": self.name,
            "stage": self.stage,
            "status": self.status,
            "last_error": self.last_error,
            "updated_at": self.updated_at,
        }

        if with_history:
            data["history"] = list(self.history)

        return data


class LifecycleCoordinator:
    """Per-component lifecycle plus UNITY's own system state."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._components: Dict[str, _ComponentLifecycle] = {}
        self._system_state = "CREATED"
        self._system_history: Deque[Dict[str, Any]] = deque(maxlen=50)

    # ------------------------------------------------------------------
    # System lifecycle
    # ------------------------------------------------------------------

    def system_state(self) -> str:
        with self._lock:
            return self._system_state

    def _set_system(self, state: str, detail: str = "") -> None:
        assert state in SYSTEM_STATES
        self._system_state = state
        self._system_history.append(
            {"state": state, "detail": detail, "at": _now()}
        )

    def begin_initialization(self) -> None:
        with self._lock:
            self._set_system("INITIALIZING")

    def complete_initialization(self) -> str:
        """RUNNING, or DEGRADED if any component is not healthy."""
        with self._lock:
            self._set_system("RUNNING")
            return self.refresh()

    def begin_shutdown(self) -> None:
        with self._lock:
            self._set_system("SHUTTING_DOWN")

    def complete_shutdown(self) -> None:
        with self._lock:
            self._set_system("STOPPED")

    def refresh(self) -> str:
        """Recompute RUNNING vs DEGRADED. Never leaves SHUTTING_DOWN/STOPPED."""
        with self._lock:
            if self._system_state in ("CREATED", "INITIALIZING", "SHUTTING_DOWN", "STOPPED"):
                return self._system_state

            bad = [
                c.name
                for c in self._components.values()
                if c.status in ("DEGRADED", "FAILED")
            ]

            wanted = "DEGRADED" if bad else "RUNNING"

            if wanted != self._system_state:
                self._set_system(
                    wanted,
                    f"components not ok: {sorted(bad)}" if bad else "all components ok",
                )

            return self._system_state

    # ------------------------------------------------------------------
    # Component lifecycle
    # ------------------------------------------------------------------

    def record(
        self,
        name: str,
        stage: str,
        ok: Optional[bool] = True,
        detail: str = "",
        degraded: bool = False,
    ) -> Dict[str, Any]:
        """
        Record the outcome of one lifecycle stage for one component.

        ok=True  -> the stage succeeded (status OK, or DEGRADED if degraded=True)
        ok=False -> the stage failed    (status FAILED)
        ok=None  -> the stage is pending
        """

        stage = str(stage).strip().upper()

        if stage not in STAGES:
            raise ValueError(f"Unknown lifecycle stage: {stage}")

        key = str(name).strip().upper()

        with self._lock:
            item = self._components.get(key)

            if item is None:
                item = self._components[key] = _ComponentLifecycle(key)

            item.stage = stage
            item.updated_at = _now()

            if ok is None:
                item.status = "PENDING"
            elif ok is False:
                item.status = "FAILED"
                item.last_error = detail or f"{stage} failed"
            elif degraded:
                item.status = "DEGRADED"
                item.last_error = detail or None
            else:
                item.status = "OK"
                item.last_error = None

            item.history.append(
                {
                    "stage": stage,
                    "ok": ok,
                    "degraded": bool(degraded),
                    "detail": detail,
                    "at": item.updated_at,
                }
            )

            result = item.to_dict()

        self.refresh()

        return result

    def mark_disconnected(self, name: str, detail: str = "") -> None:
        key = str(name).strip().upper()

        with self._lock:
            item = self._components.setdefault(key, _ComponentLifecycle(key))
            item.status = "DISCONNECTED"
            item.last_error = detail or "component is no longer available"
            item.updated_at = _now()
            item.history.append(
                {"stage": item.stage, "ok": False, "degraded": False,
                 "detail": item.last_error, "at": item.updated_at}
            )

        self.refresh()

    def forget(self, name: str) -> None:
        with self._lock:
            self._components.pop(str(name).strip().upper(), None)

    def component(self, name: str, with_history: bool = False) -> Optional[Dict[str, Any]]:
        with self._lock:
            item = self._components.get(str(name).strip().upper())
            return item.to_dict(with_history) if item else None

    def components(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return {name: item.to_dict() for name, item in self._components.items()}

    def names_with_status(self, *statuses: str) -> List[str]:
        with self._lock:
            return sorted(
                name for name, item in self._components.items()
                if item.status in statuses
            )

    def degraded(self) -> List[str]:
        return self.names_with_status("DEGRADED", "FAILED")

    def disconnected(self) -> List[str]:
        return self.names_with_status("DISCONNECTED")

    # ------------------------------------------------------------------
    # Reporting
    # ------------------------------------------------------------------

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            by_status: Dict[str, int] = {}

            for item in self._components.values():
                by_status[item.status] = by_status.get(item.status, 0) + 1

            return {
                "system_state": self._system_state,
                "component_count": len(self._components),
                "by_status": by_status,
                "not_ok": self.names_with_status("DEGRADED", "FAILED", "DISCONNECTED"),
                "system_history": list(self._system_history)[-10:],
            }

    def validate(self) -> Dict[str, Any]:
        errors: List[str] = []
        warnings: List[str] = []

        with self._lock:
            for item in self._components.values():
                if item.status == "FAILED":
                    warnings.append(
                        f"{item.name}: failed at {item.stage}: {item.last_error}"
                    )

        return {"valid": not errors, "errors": errors, "warnings": warnings}

    diagnostics = summary
