"""
VALE COGNITIVE — Event Bus (blueprint section 3.3)

Distributes significant state changes and system events to interested
components without hard-wiring every producer to every consumer.

Delivery semantics are deliberate, not accidental:

  Schemas        optional required-field schema per event type; malformed or
                 version-incompatible events are REJECTED, never delivered
  Duplicates     the same event id / idempotency key is delivered once
  Retries        a failing consumer is retried a bounded number of times
  Dead letters   a consumer that still fails is recorded with the reason;
                 the publisher and the other consumers are unaffected
  Ordering       every event has a global sequence and a per-correlation
                 sequence; deferred events are delivered strictly FIFO
  Loop guard     event chains deeper than `max_depth` are rejected
  Fan-out cap    at most `max_fanout` consumers per event
  Suspension     a consumer that fails repeatedly is suspended explicitly

An event bus does not guarantee that a consumer processed an event
correctly: it records delivery outcomes. Consumers still need idempotency
and their own validation. The bus is notification, not authoritative state.

Handlers are synchronous callables `handler(event)`. Event-driven patterns
that must not run inline use `publish(..., deferred=True)` followed by
`flush()`. Coroutine functions are refused at subscribe time.

Standard library only; thread-safe. Handlers run outside the bus lock.
"""

from __future__ import annotations

import inspect
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from itertools import count
from typing import Any, Callable, Deque, Dict, List, Mapping, Optional, Tuple

from .contracts import (
    CONTRACT_VERSION,
    Failure,
    bounded,
    clip,
    iso,
    new_id,
    versions_compatible,
)

# Receipt statuses
DELIVERED = "DELIVERED"
PARTIAL = "PARTIAL"
FAILED = "FAILED"
NO_SUBSCRIBERS = "NO_SUBSCRIBERS"
DEFERRED = "DEFERRED"
DUPLICATE = "DUPLICATE"
REJECTED = "REJECTED"


@dataclass
class Event:
    type: str
    payload: Dict[str, Any] = field(default_factory=dict)
    source: str = "UNKNOWN"
    id: str = field(default_factory=lambda: new_id("evt"))
    correlation_id: Optional[str] = None
    task_id: Optional[str] = None
    causation_id: Optional[str] = None
    version: str = CONTRACT_VERSION
    created_at: str = field(default_factory=iso)
    idempotency_key: Optional[str] = None
    sequence: int = 0
    correlation_sequence: int = 0
    attempt: int = 1                      # delivery attempt for the current consumer

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "source": self.source,
            "task_id": self.task_id,
            "correlation_id": self.correlation_id,
            "causation_id": self.causation_id,
            "version": self.version,
            "created_at": self.created_at,
            "sequence": self.sequence,
            "correlation_sequence": self.correlation_sequence,
            "idempotency_key": self.idempotency_key,
            "payload": bounded(self.payload, depth=3, items=20, text=200),
        }


@dataclass
class PublishReceipt:
    event_id: str
    status: str
    delivered: int = 0
    failed: int = 0
    sequence: int = 0
    reason: Optional[str] = None
    warnings: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status in (DELIVERED, NO_SUBSCRIBERS, DEFERRED)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "status": self.status,
            "delivered": self.delivered,
            "failed": self.failed,
            "sequence": self.sequence,
            "reason": self.reason,
            "warnings": list(self.warnings),
        }


class _Subscription:
    __slots__ = (
        "id", "pattern", "handler", "name", "failures", "consecutive_failures",
        "successes", "suspended", "last_error", "slow_calls",
    )

    def __init__(self, sub_id: str, pattern: str, handler: Callable[[Event], Any], name: str) -> None:
        self.id = sub_id
        self.pattern = pattern
        self.handler = handler
        self.name = name
        self.failures = 0
        self.consecutive_failures = 0
        self.successes = 0
        self.suspended = False
        self.last_error: Optional[str] = None
        self.slow_calls = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "pattern": self.pattern,
            "successes": self.successes,
            "failures": self.failures,
            "consecutive_failures": self.consecutive_failures,
            "suspended": self.suspended,
            "last_error": self.last_error,
            "slow_calls": self.slow_calls,
        }


class EventBus:
    def __init__(
        self,
        *,
        max_history: int = 500,
        max_dead_letters: int = 200,
        max_retries: int = 2,
        retry_delay_s: float = 0.0,
        dedupe_window: int = 4096,
        max_depth: int = 6,
        max_fanout: int = 64,
        max_consecutive_failures: int = 10,
        max_deferred: int = 2000,
        slow_ms: float = 250.0,
    ) -> None:
        self.max_retries = max(0, int(max_retries))
        self.retry_delay_s = max(0.0, float(retry_delay_s))
        self.dedupe_window = max(16, int(dedupe_window))
        self.max_depth = max(1, int(max_depth))
        self.max_fanout = max(1, int(max_fanout))
        self.max_consecutive_failures = max(1, int(max_consecutive_failures))
        self.max_deferred = max(1, int(max_deferred))
        self.slow_ms = float(slow_ms)

        self._lock = threading.RLock()
        self._subs: "OrderedDict[str, _Subscription]" = OrderedDict()
        self._schemas: Dict[str, Tuple[Dict[str, Any], str]] = {}
        self._seen: "OrderedDict[str, str]" = OrderedDict()
        self._history: Deque[Dict[str, Any]] = deque(maxlen=max(10, int(max_history)))
        self._dead: Deque[Dict[str, Any]] = deque(maxlen=max(10, int(max_dead_letters)))
        self._queue: Deque[Event] = deque()
        self._sequence = count(1)
        self._corr_seq: "OrderedDict[str, int]" = OrderedDict()
        self._local = threading.local()
        self._stats = {
            "published": 0,
            "delivered_calls": 0,
            "handler_failures": 0,
            "dead_letters": 0,
            "duplicates": 0,
            "rejected": 0,
            "deferred": 0,
            "slow_calls": 0,
            "max_depth_seen": 0,
            "fanout_limited": 0,
        }

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------

    def register_schema(
        self,
        event_type: str,
        required: Optional[Mapping[str, Any]] = None,
        version: str = CONTRACT_VERSION,
    ) -> None:
        """
        Declare what a payload of `event_type` must contain.

        `required` maps field name -> expected type (or tuple of types, or
        `object` for "present, any type").
        """

        with self._lock:
            self._schemas[str(event_type)] = (dict(required or {}), str(version))

    def subscribe(self, pattern: str, handler: Callable[[Event], Any], name: Optional[str] = None) -> str:
        if not callable(handler):
            raise TypeError("handler must be callable")

        if inspect.iscoroutinefunction(handler):
            raise TypeError(
                "coroutine handlers are not supported; use a synchronous handler "
                "and publish(..., deferred=True) for event-driven delivery"
            )

        sub_id = new_id("sub")
        label = name or getattr(handler, "__name__", "handler")

        with self._lock:
            self._subs[sub_id] = _Subscription(sub_id, str(pattern), handler, str(label))

        return sub_id

    def unsubscribe(self, sub_id: str) -> bool:
        with self._lock:
            return self._subs.pop(sub_id, None) is not None

    def resume(self, sub_id: str) -> bool:
        with self._lock:
            sub = self._subs.get(sub_id)

            if sub is None:
                return False

            sub.suspended = False
            sub.consecutive_failures = 0
            return True

    # ------------------------------------------------------------------
    # Publishing
    # ------------------------------------------------------------------

    def publish(
        self,
        event_type: str,
        payload: Optional[Mapping[str, Any]] = None,
        *,
        source: str = "UNKNOWN",
        task_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        causation_id: Optional[str] = None,
        event_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        version: str = CONTRACT_VERSION,
        deferred: bool = False,
    ) -> PublishReceipt:
        """Publish one event. Never raises."""

        try:
            event = Event(
                type=str(event_type),
                payload=dict(payload) if isinstance(payload, Mapping) else {},
                source=str(source),
                id=event_id or new_id("evt"),
                correlation_id=correlation_id or task_id,
                task_id=task_id,
                causation_id=causation_id,
                version=str(version),
                idempotency_key=idempotency_key,
            )

            if not isinstance(payload, Mapping) and payload is not None:
                return self._reject(event, "payload must be a mapping")

            if not event.type.strip():
                return self._reject(event, "event type is required")

            problem = self._schema_problem(event)

            if problem:
                return self._reject(event, problem)

            depth = getattr(self._local, "depth", 0)

            if depth >= self.max_depth:
                return self._reject(
                    event,
                    f"LOOP_GUARD: event chain deeper than {self.max_depth}",
                )

            with self._lock:
                key = event.idempotency_key or event.id

                if key in self._seen:
                    self._stats["duplicates"] += 1
                    receipt = PublishReceipt(
                        event.id, DUPLICATE, reason=f"already published as {self._seen[key]}",
                    )
                    self._record(event, receipt)
                    return receipt

                self._seen[key] = event.id

                while len(self._seen) > self.dedupe_window:
                    self._seen.popitem(last=False)

                event.sequence = next(self._sequence)
                corr = event.correlation_id or event.id
                self._corr_seq[corr] = self._corr_seq.get(corr, 0) + 1
                self._corr_seq.move_to_end(corr)
                event.correlation_sequence = self._corr_seq[corr]

                while len(self._corr_seq) > 2000:
                    self._corr_seq.popitem(last=False)

                self._stats["published"] += 1

                if deferred:
                    if len(self._queue) >= self.max_deferred:
                        self._stats["rejected"] += 1
                        receipt = PublishReceipt(
                            event.id, REJECTED, sequence=event.sequence,
                            reason=f"{Failure.BLOCKED}: deferred queue is full ({self.max_deferred})",
                        )
                        self._record(event, receipt)
                        return receipt

                    self._queue.append(event)
                    self._stats["deferred"] += 1
                    receipt = PublishReceipt(event.id, DEFERRED, sequence=event.sequence)
                    self._record(event, receipt)
                    return receipt

            return self._dispatch(event)

        except Exception as exc:                            # the bus must never break its caller
            return PublishReceipt(
                event_id=str(event_id or "unknown"),
                status=REJECTED,
                reason=f"{Failure.INVALID}: {type(exc).__name__}: {clip(exc, 120)}",
            )

    def flush(self, max_events: Optional[int] = None) -> int:
        """Deliver deferred events in FIFO order. Returns how many were delivered."""

        delivered = 0

        while max_events is None or delivered < max_events:
            with self._lock:
                if not self._queue:
                    break

                event = self._queue.popleft()

            self._dispatch(event)
            delivered += 1

        return delivered

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _schema_problem(self, event: Event) -> Optional[str]:
        with self._lock:
            schema = self._schemas.get(event.type)

        if schema is None:
            return None

        required, version = schema

        if not versions_compatible(event.version, version):
            return f"incompatible event version {event.version} (schema {version})"

        for name, expected in required.items():
            if name not in event.payload:
                return f"payload is missing required field '{name}'"

            if expected is not object and not isinstance(event.payload[name], expected):
                return f"payload field '{name}' has the wrong type"

        return None

    def _reject(self, event: Event, reason: str) -> PublishReceipt:
        with self._lock:
            self._stats["rejected"] += 1
            receipt = PublishReceipt(event.id, REJECTED, reason=reason)
            self._record(event, receipt)
            self._dead.append({
                "at": iso(),
                "event": event.to_dict(),
                "subscriber": None,
                "reason": Failure.REJECTED,
                "detail": clip(reason, 200),
                "attempts": 0,
            })
            self._stats["dead_letters"] += 1

        return receipt

    def _record(self, event: Event, receipt: PublishReceipt) -> None:
        self._history.append({
            "at": iso(),
            "event": event.to_dict(),
            "receipt": receipt.to_dict(),
        })

    def _dispatch(self, event: Event) -> PublishReceipt:
        with self._lock:
            matched = [
                sub for sub in self._subs.values()
                if fnmatchcase(event.type, sub.pattern) or sub.pattern == "*"
            ]

        warnings: List[str] = []

        if len(matched) > self.max_fanout:
            matched = matched[: self.max_fanout]
            warnings.append(f"FANOUT_LIMITED: delivered to the first {self.max_fanout} consumers only")

            with self._lock:
                self._stats["fanout_limited"] += 1

        if not matched:
            receipt = PublishReceipt(event.id, NO_SUBSCRIBERS, sequence=event.sequence, warnings=warnings)

            with self._lock:
                self._record(event, receipt)

            return receipt

        depth = getattr(self._local, "depth", 0)
        self._local.depth = depth + 1

        delivered = failed = 0

        try:
            with self._lock:
                self._stats["max_depth_seen"] = max(self._stats["max_depth_seen"], depth + 1)

            for sub in matched:
                if sub.suspended:
                    failed += 1
                    warnings.append(f"SUSPENDED: {sub.name} was skipped")
                    continue

                if self._deliver(sub, event):
                    delivered += 1
                else:
                    failed += 1

        finally:
            self._local.depth = depth

        if failed == 0:
            status = DELIVERED
        elif delivered == 0:
            status = FAILED
        else:
            status = PARTIAL

        receipt = PublishReceipt(
            event.id, status, delivered=delivered, failed=failed,
            sequence=event.sequence, warnings=warnings,
        )

        with self._lock:
            self._record(event, receipt)

        return receipt

    def _deliver(self, sub: _Subscription, event: Event) -> bool:
        attempts = 1 + self.max_retries
        last_error = ""

        for attempt in range(1, attempts + 1):
            event.attempt = attempt
            started = time.monotonic()

            try:
                outcome = sub.handler(event)

                if inspect.isawaitable(outcome):
                    if inspect.iscoroutine(outcome):
                        outcome.close()
                    raise TypeError("handler returned an awaitable; async handlers are not supported")

                elapsed_ms = (time.monotonic() - started) * 1000.0

                with self._lock:
                    self._stats["delivered_calls"] += 1
                    sub.successes += 1
                    sub.consecutive_failures = 0

                    if elapsed_ms > self.slow_ms:
                        sub.slow_calls += 1
                        self._stats["slow_calls"] += 1

                return True

            except Exception as exc:
                last_error = f"{type(exc).__name__}: {clip(exc, 160)}"

                with self._lock:
                    self._stats["handler_failures"] += 1
                    sub.last_error = last_error

                if attempt < attempts and self.retry_delay_s > 0:
                    time.sleep(self.retry_delay_s)

        with self._lock:
            sub.failures += 1
            sub.consecutive_failures += 1

            if sub.consecutive_failures >= self.max_consecutive_failures:
                sub.suspended = True

            self._stats["dead_letters"] += 1
            self._dead.append({
                "at": iso(),
                "event": event.to_dict(),
                "subscriber": sub.id,
                "subscriber_name": sub.name,
                "reason": Failure.RETRY_EXHAUSTED,
                "detail": last_error,
                "attempts": attempts,
            })

        return False

    # ------------------------------------------------------------------
    # Inspection and recovery
    # ------------------------------------------------------------------

    def replay_dead_letter(self, index: int = -1) -> Optional[PublishReceipt]:
        """Re-deliver one dead-lettered event to the consumer that failed it."""

        with self._lock:
            if not self._dead:
                return None

            try:
                entry = list(self._dead)[index]
            except IndexError:
                return None

            sub = self._subs.get(entry.get("subscriber") or "")

        if sub is None:
            return PublishReceipt(
                entry["event"]["id"], REJECTED,
                reason=f"{Failure.UNAVAILABLE}: the consumer no longer exists",
            )

        info = entry["event"]
        event = Event(
            type=info["type"], payload=dict(info.get("payload") or {}), source=info["source"],
            id=info["id"], correlation_id=info.get("correlation_id"), task_id=info.get("task_id"),
            version=info.get("version", CONTRACT_VERSION),
        )

        ok = self._deliver(sub, event)

        return PublishReceipt(event.id, DELIVERED if ok else FAILED, delivered=int(ok), failed=int(not ok))

    def history(
        self,
        limit: int = 50,
        event_type: Optional[str] = None,
        correlation_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            rows = list(self._history)

        if event_type:
            rows = [row for row in rows if fnmatchcase(row["event"]["type"], event_type)]

        if correlation_id:
            rows = [row for row in rows if row["event"].get("correlation_id") == correlation_id]

        return rows[-max(1, int(limit)):]

    def dead_letters(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._dead)[-max(1, int(limit)):]

    def pending(self) -> int:
        with self._lock:
            return len(self._queue)

    def subscribers(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [sub.to_dict() for sub in self._subs.values()]

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            return {
                **self._stats,
                "subscribers": len(self._subs),
                "suspended": sum(1 for sub in self._subs.values() if sub.suspended),
                "pending_deferred": len(self._queue),
                "history": len(self._history),
                "dead_letters_held": len(self._dead),
            }


__all__ = [
    "Event", "EventBus", "PublishReceipt",
    "DELIVERED", "PARTIAL", "FAILED", "NO_SUBSCRIBERS", "DEFERRED", "DUPLICATE", "REJECTED",
]
