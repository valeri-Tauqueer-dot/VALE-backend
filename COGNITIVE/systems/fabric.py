"""
VALE COGNITIVE — Cognitive Fabric (blueprint section 3.1)

The shared communication and coordination fabric through which brains and
cognitive services exchange structured messages. It exists so that no brain
has to invent a private protocol.

    Contracts      every component registers what it is, what it offers and
                   which message types and contract versions it accepts
    Envelope       every message carries identity, correlation, time, version
                   and optional idempotency key (see contracts.Envelope)
    Validation     malformed, expired or version-incompatible messages are
                   REJECTED with the reason, never silently dropped
    Authorisation  the sender must be a known identity and be allowed to call
                   the target
    Idempotency    a repeated request with the same key returns the first
                   reply; the handler does not run twice
    Resilience     a per-target circuit breaker turns repeated failure into an
                   explicit UNAVAILABLE / degraded state instead of retry storms
    Patterns       synchronous request/response, and publish/subscribe through
                   the Event Bus for asynchronous patterns

Boundary: the fabric is not a brain. It does not decide the mission, perform
specialist reasoning, or replace UNITY's integration responsibility. UNITY
keeps its own cross-brain fabric; this one serves the cognitive services and
uses the same contract version (1.0) that UNITY uses. UNITY reaches COGNITIVE
through receive_message(), not through this fabric.

Handlers cannot be pre-empted in-process, so `timeout_s` is a budget that is
CHECKED after the call: an overrun is reported as TIMEOUT and counts against
the breaker, but a hung handler is not interrupted.

Standard library only. Thread-safe.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, FrozenSet, Iterable, List, Mapping, Optional

from .contracts import CONTRACT_VERSION, Envelope, Failure, bounded, clip, iso, new_id, versions_compatible
from .events import EventBus

OK, REJECTED, UNAUTHORIZED, UNAVAILABLE, FAILED, TIMEOUT = "OK", "REJECTED", "UNAUTHORIZED", "UNAVAILABLE", "FAILED", "TIMEOUT"


@dataclass
class ComponentContract:
    name: str
    kind: str = "service"                         # service | brain
    version: str = CONTRACT_VERSION
    capabilities: FrozenSet[str] = frozenset()
    accepts: Dict[str, str] = field(default_factory=dict)   # message type -> contract version understood
    handler: Optional[Callable[[Envelope], Any]] = None
    callable_by: Optional[FrozenSet[str]] = None  # None = any known identity
    description: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "version": self.version, "capabilities": sorted(self.capabilities),
                "accepts": dict(self.accepts), "callable_by": None if self.callable_by is None else sorted(self.callable_by),
                "has_handler": self.handler is not None, "description": self.description}


@dataclass
class FabricReply:
    ok: bool
    status: str
    target: Optional[str] = None
    type: str = ""
    message_id: str = ""
    correlation_id: Optional[str] = None
    result: Any = None
    error: Optional[str] = None
    duration_ms: float = 0.0
    duplicate: bool = False
    degraded: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok, "status": self.status, "target": self.target, "type": self.type, "message_id": self.message_id,
            "correlation_id": self.correlation_id, "result": bounded(self.result, depth=3, items=20, text=300),
            "error": self.error, "duration_ms": round(self.duration_ms, 3), "duplicate": self.duplicate, "degraded": self.degraded,
        }


class CircuitBreaker:
    CLOSED, OPEN, HALF_OPEN = "CLOSED", "OPEN", "HALF_OPEN"

    def __init__(self, failure_threshold: int = 5, cooldown_s: float = 30.0) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown_s = cooldown_s
        self.failures = 0
        self.opened_at: Optional[float] = None
        self.trips = 0

    @property
    def state(self) -> str:
        if self.opened_at is None:
            return self.CLOSED

        return self.HALF_OPEN if time.monotonic() - self.opened_at >= self.cooldown_s else self.OPEN

    def allow(self) -> bool:
        return self.state != self.OPEN

    def success(self) -> None:
        self.failures, self.opened_at = 0, None

    def failure(self) -> None:
        self.failures += 1

        if self.failures >= self.failure_threshold or self.state == self.HALF_OPEN:
            if self.opened_at is None or self.state == self.HALF_OPEN:
                self.trips += 1

            self.opened_at = time.monotonic()


class CognitiveFabric:
    def __init__(self, bus: Optional[EventBus] = None, router: Any = None, *, known_identities: Optional[Iterable[str]] = None,
                 failure_threshold: int = 5, cooldown_s: float = 30.0, default_timeout_s: float = 5.0,
                 idempotency_window: int = 1000, history: int = 200) -> None:
        self.bus = bus or EventBus()
        self.router = router
        self._lock = threading.RLock()
        self._contracts: Dict[str, ComponentContract] = {}
        self._identities = {str(i).upper() for i in (known_identities or ())}
        self._deny: set = set()
        self._breakers: Dict[str, CircuitBreaker] = {}
        self._failure_threshold = failure_threshold
        self._cooldown_s = cooldown_s
        self.default_timeout_s = default_timeout_s
        self._idempotent: "OrderedDict[str, FabricReply]" = OrderedDict()
        self._idempotency_window = idempotency_window
        self._history: Deque[Dict[str, Any]] = deque(maxlen=history)
        self._stats = {"requests": 0, "ok": 0, "rejected": 0, "unauthorized": 0, "unavailable": 0, "failed": 0,
                       "timeouts": 0, "duplicates": 0}

    # ------------------------------------------------------------------
    # Registry
    # ------------------------------------------------------------------
    def register(self, contract: ComponentContract) -> None:
        name = contract.name.upper()

        with self._lock:
            self._contracts[name] = contract
            self._identities.add(name)
            self._breakers.setdefault(name, CircuitBreaker(self._failure_threshold, self._cooldown_s))

    def trust_identity(self, name: str) -> None:
        """Add a sender that is not a fabric component (for example a brain on the network)."""

        with self._lock:
            self._identities.add(str(name).upper())

    def deny(self, source: str, target: str) -> None:
        with self._lock:
            self._deny.add((str(source).upper(), str(target).upper()))

    def contracts(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [c.to_dict() for c in self._contracts.values()]

    def is_known(self, name: str) -> bool:
        with self._lock:
            return str(name).upper() in self._identities

    # ------------------------------------------------------------------
    # Request / response
    # ------------------------------------------------------------------
    def request(self, message: Any, *, timeout_s: Optional[float] = None, state: Any = None) -> FabricReply:
        """Synchronous request to a registered component. Never raises."""

        started = time.monotonic()

        with self._lock:
            self._stats["requests"] += 1

        try:
            envelope = Envelope.from_any(message)
        except Exception as exc:
            return self._finish(FabricReply(False, REJECTED, error=f"unreadable message: {type(exc).__name__}"), started, "rejected", None)

        problems = envelope.validate()

        if problems:
            return self._finish(
                FabricReply(False, REJECTED, type=envelope.type, message_id=envelope.id, correlation_id=envelope.correlation_id,
                            error="; ".join(problems)), started, "rejected", envelope)

        source = envelope.source.upper()
        target = (envelope.target or "").upper()

        if not target and self.router is not None and envelope.payload.get("capability"):
            decision = self.router.route(str(envelope.payload["capability"]), source=source)

            if decision.status == "ROUTED":
                target = decision.target or ""

        if not target:
            return self._finish(
                FabricReply(False, REJECTED, type=envelope.type, message_id=envelope.id, correlation_id=envelope.correlation_id,
                            error="no target and no capability that resolves to one"), started, "rejected", envelope)

        with self._lock:
            known = source in self._identities
            denied = (source, target) in self._deny
            contract = self._contracts.get(target)
            breaker = self._breakers.get(target)

        if not known:
            return self._finish(
                FabricReply(False, UNAUTHORIZED, target=target, type=envelope.type, message_id=envelope.id,
                            correlation_id=envelope.correlation_id, error=f"'{envelope.source}' is not a known identity"),
                started, "unauthorized", envelope)

        if contract is None:
            return self._finish(
                FabricReply(False, UNAVAILABLE, target=target, type=envelope.type, message_id=envelope.id,
                            correlation_id=envelope.correlation_id, error=f"'{target}' is not registered with the fabric", degraded=True),
                started, "unavailable", envelope)

        if denied or (contract.callable_by is not None and source not in contract.callable_by):
            return self._finish(
                FabricReply(False, UNAUTHORIZED, target=target, type=envelope.type, message_id=envelope.id,
                            correlation_id=envelope.correlation_id, error=f"{source} may not call {target}"),
                started, "unauthorized", envelope)

        accepted = contract.accepts.get(envelope.type)

        if contract.accepts and accepted is None:
            return self._finish(
                FabricReply(False, REJECTED, target=target, type=envelope.type, message_id=envelope.id,
                            correlation_id=envelope.correlation_id,
                            error=f"{target} does not accept message type '{envelope.type}'"), started, "rejected", envelope)

        if accepted is not None and not versions_compatible(envelope.version, accepted):
            return self._finish(
                FabricReply(False, REJECTED, target=target, type=envelope.type, message_id=envelope.id,
                            correlation_id=envelope.correlation_id,
                            error=f"incompatible version {envelope.version}; {target} understands {accepted}"),
                started, "rejected", envelope)

        key = f"{source}|{target}|{envelope.type}|{envelope.idempotency_key}" if envelope.idempotency_key else None

        if key:
            with self._lock:
                cached = self._idempotent.get(key)

            if cached is not None:
                with self._lock:
                    self._stats["duplicates"] += 1

                replay = FabricReply(**{**cached.__dict__, "duplicate": True})
                return self._finish(replay, started, None, envelope, count=False)

        if breaker is not None and not breaker.allow():
            return self._finish(
                FabricReply(False, UNAVAILABLE, target=target, type=envelope.type, message_id=envelope.id,
                            correlation_id=envelope.correlation_id, degraded=True,
                            error=f"circuit open for {target} after repeated failures; retry after cooldown"),
                started, "unavailable", envelope)

        if contract.handler is None:
            return self._finish(
                FabricReply(False, UNAVAILABLE, target=target, type=envelope.type, message_id=envelope.id,
                            correlation_id=envelope.correlation_id, error=f"{target} has no handler", degraded=True),
                started, "unavailable", envelope)

        budget = self.default_timeout_s if timeout_s is None else timeout_s
        call_start = time.monotonic()

        try:
            result = contract.handler(envelope)
            elapsed = time.monotonic() - call_start
            overran = budget is not None and elapsed > budget

            if overran:
                if breaker:
                    breaker.failure()

                reply = FabricReply(False, TIMEOUT, target=target, type=envelope.type, message_id=envelope.id,
                                    correlation_id=envelope.correlation_id, result=result,
                                    error=f"{target} took {elapsed:.2f}s against a {budget:.2f}s budget (the result is included, but unconfirmed)")
                return self._finish(reply, started, "timeouts", envelope)

            if breaker:
                breaker.success()

            reply = FabricReply(True, OK, target=target, type=envelope.type, message_id=envelope.id,
                                correlation_id=envelope.correlation_id, result=result)

            if key:
                with self._lock:
                    self._idempotent[key] = reply

                    while len(self._idempotent) > self._idempotency_window:
                        self._idempotent.popitem(last=False)

            return self._finish(reply, started, "ok", envelope)

        except Exception as exc:
            if breaker:
                breaker.failure()

            return self._finish(
                FabricReply(False, FAILED, target=target, type=envelope.type, message_id=envelope.id,
                            correlation_id=envelope.correlation_id, error=f"{type(exc).__name__}: {clip(exc, 160)}"),
                started, "failed", envelope)

    def _finish(self, reply: FabricReply, started: float, counter: Optional[str], envelope: Optional[Envelope], count: bool = True) -> FabricReply:
        reply.duration_ms = (time.monotonic() - started) * 1000.0

        with self._lock:
            if counter and count:
                self._stats[counter] += 1

            self._history.append({
                "at": iso(), "type": reply.type, "source": envelope.source if envelope else None, "target": reply.target,
                "status": reply.status, "correlation_id": reply.correlation_id, "duplicate": reply.duplicate,
                "duration_ms": round(reply.duration_ms, 3), "error": clip(reply.error, 120) if reply.error else None,
            })

        try:
            self.bus.publish(
                "fabric.request.completed" if reply.ok else "fabric.request.failed",
                {"type": reply.type, "target": reply.target, "status": reply.status, "message_id": reply.message_id},
                source="COGNITIVE.FABRIC", correlation_id=reply.correlation_id,
            )
        except Exception:
            pass

        return reply

    # ------------------------------------------------------------------
    def publish(self, event_type: str, payload: Optional[Mapping[str, Any]] = None, **kwargs: Any) -> Any:
        """Asynchronous / event-driven pattern: delegate to the Event Bus."""

        kwargs.setdefault("source", "COGNITIVE.FABRIC")
        return self.bus.publish(event_type, payload, **kwargs)

    def breaker(self, name: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            b = self._breakers.get(str(name).upper())

        return None if b is None else {"state": b.state, "failures": b.failures, "trips": b.trips}

    def history(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._history)[-max(1, int(limit)):]

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            return {
                **self._stats, "components": len(self._contracts),
                "open_circuits": [n for n, b in self._breakers.items() if b.state == CircuitBreaker.OPEN],
                "bus": self.bus.stats(),
            }


__all__ = ["CognitiveFabric", "ComponentContract", "FabricReply", "CircuitBreaker",
           "OK", "REJECTED", "UNAUTHORIZED", "UNAVAILABLE", "FAILED", "TIMEOUT"]
