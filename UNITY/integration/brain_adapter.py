"""
VALE UNITY — Brain Adapter

One uniform, SAFE face for any brain UNITY integrates.

UNITY never calls a brain directly. It calls the brain's adapter, so that:

  * a brain that raises, hangs-for-a-while or returns nonsense is contained and
    measured, and can never take UNITY (or the request) down with it;
  * every brain, present or future, is read and messaged the same way, using
    the interface the existing brains already share
    (identity() / health() / receive_message(message, state, source_brain, payload));
  * health is reported honestly: a signal that is missing is UNKNOWN, never
    healthy (the same rule SUPERVISOR applies).

The adapter does NOT run a brain's intelligence. think() belongs to the
BrainNetwork / ALPHA. The adapter only (a) delivers messages UNITY sends,
(b) reads identity and health.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import RLock
from typing import Any, Callable, Dict, Optional, Tuple

from ..contracts.manifest import ComponentManifest

# Health levels, from best to worst knowledge:
#   ONLINE     live and ready, as the component itself reports
#   REACHABLE  it answered identity() but offers no health(); health is unverified
#   DEGRADED   it reports itself degraded / not ready
#   DOWN       it reports itself not live
#   ERROR      asking for its health raised
#   UNKNOWN    nothing usable came back
HEALTH_LEVELS = ("ONLINE", "REACHABLE", "DEGRADED", "DOWN", "ERROR", "UNKNOWN")

_ONLINE_WORDS = {"ONLINE", "OK", "HEALTHY", "READY", "RUNNING", "ACTIVE", "UP"}
_DEGRADED_WORDS = {"DEGRADED", "PARTIAL", "WARNING", "UNHEALTHY", "IMPAIRED", "NOT_READY"}
_DOWN_WORDS = {"DOWN", "OFFLINE", "STOPPED", "CRITICAL", "FAILED", "DEAD"}

# After this many failed deliveries in a row, communication with the component
# is reported as degraded (a UNITY-level view; recovery belongs to SUPERVISOR).
COMMUNICATION_DEGRADED_AFTER = 3


def interpret_health(raw: Any) -> Tuple[str, Optional[bool], Optional[bool], str]:
    """
    Turn whatever a brain's health() returned into (level, live, ready, note).

    Understands the shape the existing brains use ({"live", "ready", "status"})
    without requiring it; anything it cannot read is UNKNOWN, not healthy.
    """

    if not isinstance(raw, dict):
        return "UNKNOWN", None, None, "health() did not return a mapping"

    live = raw.get("live")
    ready = raw.get("ready")
    live = live if isinstance(live, bool) else None
    ready = ready if isinstance(ready, bool) else None

    status = str(raw.get("status") or "").strip().upper()

    if live is False or status in _DOWN_WORDS:
        return "DOWN", live, ready, f"reports status {status or 'not live'}"

    if raw.get("degraded") is True or status in _DEGRADED_WORDS or ready is False:
        return "DEGRADED", live, ready, f"reports status {status or 'not ready'}"

    if status in _ONLINE_WORDS or (live is True and ready is True):
        return "ONLINE", live, ready, f"reports status {status or 'live and ready'}"

    if live is True:
        return "REACHABLE", live, ready, "live, but readiness is not reported"

    return "UNKNOWN", live, ready, f"unreadable status '{status}'"


@dataclass
class HealthReading:
    component: str
    level: str = "UNKNOWN"
    live: Optional[bool] = None
    ready: Optional[bool] = None
    source: str = "none"             # health() | identity() | none
    latency_ms: Optional[float] = None
    note: str = ""
    error: Optional[str] = None
    read_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    read_monotonic: float = field(default_factory=time.monotonic, repr=False)

    def age_s(self) -> float:
        return round(time.monotonic() - self.read_monotonic, 3)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "component": self.component,
            "level": self.level,
            "live": self.live,
            "ready": self.ready,
            "source": self.source,
            "latency_ms": self.latency_ms,
            "note": self.note,
            "error": self.error,
            "read_at": self.read_at,
            "age_s": self.age_s(),
        }


def _scratch_state(task_id: Optional[str], text: str) -> Any:
    """A throwaway state for deliveries that are not part of a live task."""

    try:
        from brain_state import VALEBrainState

        state = VALEBrainState(user_message=text)

        if task_id:
            state.task_id = str(task_id)

        return state

    except Exception:
        class _MinimalState:
            def __init__(self) -> None:
                self.task_id = task_id
                self.user_message = text
                self.shared: Dict[str, Any] = {}

            def set(self, key: str, value: Any) -> None:
                self.shared[key] = value

            def get(self, key: str, default: Any = None) -> Any:
                return self.shared.get(key, default)

            def event(self, *args: Any, **kwargs: Any) -> None:
                return None

            def contribute(self, *args: Any, **kwargs: Any) -> None:
                return None

        return _MinimalState()


class BrainAdapter:
    """Safe, measured access to one live component."""

    def __init__(
        self,
        name: str,
        instance: Any,
        manifest: ComponentManifest,
        state_provider: Optional[Callable[[Optional[str], str], Any]] = None,
    ) -> None:
        self.name = str(name).strip().upper()
        self.instance = instance
        self.manifest = manifest
        self._state_provider = state_provider

        self._lock = RLock()

        self.calls = 0
        self.successes = 0
        self.failures = 0
        self.rejections = 0
        self.consecutive_failures = 0
        self.last_error: Optional[str] = None
        self.last_latency_ms: Optional[float] = None
        self.avg_latency_ms: Optional[float] = None
        self.last_health: Optional[HealthReading] = None

    # ------------------------------------------------------------------
    # Capabilities of the live object
    # ------------------------------------------------------------------

    @property
    def can_receive(self) -> bool:
        return callable(getattr(self.instance, "receive_message", None))

    # ------------------------------------------------------------------
    # Reading (identity / health)
    # ------------------------------------------------------------------

    def read_identity(self) -> Optional[Dict[str, Any]]:
        function = getattr(self.instance, "identity", None)

        if not callable(function):
            return None

        try:
            result = function()
            return result if isinstance(result, dict) else None
        except Exception:
            return None

    def read_health(self) -> HealthReading:
        """Ask the component how it is. Never raises, never invents health."""

        started = time.monotonic()
        health = getattr(self.instance, "health", None)

        if callable(health):
            try:
                raw = health()
                level, live, ready, note = interpret_health(raw)
                reading = HealthReading(
                    component=self.name,
                    level=level,
                    live=live,
                    ready=ready,
                    source="health()",
                    note=note,
                )
            except Exception as exc:
                reading = HealthReading(
                    component=self.name,
                    level="ERROR",
                    source="health()",
                    note="health() raised",
                    error=f"{type(exc).__name__}: {exc}"[:300],
                )

        elif callable(getattr(self.instance, "identity", None)):
            answered = self.read_identity() is not None

            reading = HealthReading(
                component=self.name,
                level="REACHABLE" if answered else "UNKNOWN",
                source="identity()",
                note=(
                    "answered identity(); the component offers no health(), so "
                    "its health is unverified"
                    if answered
                    else "identity() did not answer"
                ),
            )

        else:
            reading = HealthReading(
                component=self.name,
                level="UNKNOWN",
                note="the component exposes neither health() nor identity()",
            )

        reading.latency_ms = round((time.monotonic() - started) * 1000.0, 3)

        with self._lock:
            self.last_health = reading

        return reading

    # ------------------------------------------------------------------
    # Fabric handler: deliver a message to the component
    # ------------------------------------------------------------------

    def __call__(self, message: Any) -> Any:
        """
        Deliver a fabric message to the component using the standard
        receive_message(message, state, source_brain, payload) interface.

        The component's own reply is returned unchanged so the fabric can read
        its ok / success flags. If the component raises, the error is counted
        and re-raised for the fabric to record as a failed delivery.
        """

        receive = getattr(self.instance, "receive_message", None)

        if not callable(receive):
            raise TypeError(f"{self.name} does not implement receive_message().")

        payload = dict(getattr(message, "payload", None) or {})
        text = str(payload.get("message", getattr(message, "message_type", "")))
        task_id = getattr(message, "task_id", None)
        source = getattr(message, "source", "UNITY")

        provider = self._state_provider or _scratch_state
        state = provider(task_id, text)

        started = time.monotonic()

        try:
            response = receive(
                message=text,
                state=state,
                source_brain=source,
                payload=payload,
            )

        except Exception as exc:
            self._note(started, ok=False, error=f"{type(exc).__name__}: {exc}")
            raise

        refused = isinstance(response, dict) and (
            response.get("ok") is False or response.get("success") is False
        )

        self._note(
            started,
            ok=not refused,
            error=str(response.get("error") or response.get("reason") or "refused")
            if refused
            else None,
            refused=refused,
        )

        return response

    def _note(
        self,
        started: float,
        ok: bool,
        error: Optional[str] = None,
        refused: bool = False,
    ) -> None:
        elapsed = round((time.monotonic() - started) * 1000.0, 3)

        with self._lock:
            self.calls += 1
            self.last_latency_ms = elapsed
            self.avg_latency_ms = (
                elapsed
                if self.avg_latency_ms is None
                else round(self.avg_latency_ms * 0.8 + elapsed * 0.2, 3)
            )

            if ok:
                self.successes += 1
                self.consecutive_failures = 0
            elif refused:
                # A refusal is an answer: the component is reachable.
                self.rejections += 1
                self.consecutive_failures = 0
                self.last_error = error
            else:
                self.failures += 1
                self.consecutive_failures += 1
                self.last_error = error

    # ------------------------------------------------------------------
    # Reporting
    # ------------------------------------------------------------------

    @property
    def communication_degraded(self) -> bool:
        return self.consecutive_failures >= COMMUNICATION_DEGRADED_AFTER

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "name": self.name,
                "instance_type": type(self.instance).__name__,
                "can_receive": self.can_receive,
                "calls": self.calls,
                "successes": self.successes,
                "failures": self.failures,
                "rejections": self.rejections,
                "consecutive_failures": self.consecutive_failures,
                "communication_degraded": self.communication_degraded,
                "last_error": self.last_error,
                "last_latency_ms": self.last_latency_ms,
                "avg_latency_ms": self.avg_latency_ms,
                "last_health": self.last_health.to_dict() if self.last_health else None,
            }
