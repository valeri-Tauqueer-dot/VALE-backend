"""
VALE UNITY — Cognitive Fabric (communication runtime)

Purpose
-------
The Cognitive Fabric is the transport through which VALE components talk to
each other. It is a SUPPORTING cognitive system, not a boss brain.

It does NOT:
- decide the user's objective (HEROIC)
- decide execution strategy (ALPHA)
- perform market / human-experience / verification intelligence
- perform final UNITY synthesis
- decide WHICH brain should receive a message (routing policy does that)

What the fabric guarantees (UNITY blueprint, sections 3.2, 3.4, 10, 12):

  * Honest delivery.  A message is "DELIVERED" only when a live handler
    actually received it.  A registered node with no handler reports
    "ACCEPTED_NO_HANDLER"; an unavailable node reports "FAILED"; a recipient
    that refuses the message reports "REJECTED"; an old message reports
    "EXPIRED".  An unavailable component is never shown as a responder.
  * Delivery is not success.  `processed` is True only when the recipient
    itself reported success.  A notification is never proof that work worked.
  * Traceability.  Every message carries message_id, correlation_id,
    task_id, schema_version and provenance.
  * Bounded memory.  History buffers are capped, so the fabric can run for
    months inside the request path without growing without limit.
  * Isolation.  A handler that raises is recorded as a failed delivery; it
    can never break the fabric or the caller.

Version
-------
0.2.0
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import RLock
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4


VERSION = "0.2.0"
ARCHITECTURE_STAGE = "COGNITIVE_FABRIC_COMMUNICATION_RUNTIME"

# Frozen message-envelope contract version (blueprint section 9).
SCHEMA_VERSION = "1.0"

# History is bounded so the fabric cannot leak memory on the request path.
MAX_MESSAGE_HISTORY = 1000
MAX_DELIVERY_HISTORY = 1000

# Delivery statuses.
DELIVERED = "DELIVERED"
ACCEPTED_NO_HANDLER = "ACCEPTED_NO_HANDLER"
REJECTED = "REJECTED"
FAILED = "FAILED"
EXPIRED = "EXPIRED"


# ---------------------------------------------------------------------------
# Utility
# ---------------------------------------------------------------------------

def _utc_now() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def _normalize_brain_name(name: Any) -> str:
    """Normalize a brain/system name for fabric operations."""
    return str(name).strip().upper()


def _trim(items: List[Any], limit: int) -> None:
    """Drop the oldest entries so `items` never exceeds `limit`."""
    excess = len(items) - limit
    if excess > 0:
        del items[:excess]


def _is_expired(expires_at: Optional[str]) -> bool:
    if not expires_at:
        return False
    try:
        return datetime.fromisoformat(str(expires_at)) <= datetime.now(timezone.utc)
    except Exception:
        # An unreadable expiry is treated as "not expired" but is surfaced by
        # validation elsewhere; it must never block communication silently.
        return False


def _summarize(value: Any, limit: int = 200) -> str:
    """A short, safe description of a handler response for history."""
    try:
        text = repr(value)
    except Exception:
        text = f"<unrepresentable {type(value).__name__}>"
    return text if len(text) <= limit else text[: limit - 3] + "..."


def classify_response(response: Any) -> Tuple[str, bool, Optional[str]]:
    """
    Decide what a recipient's response means.

    Returns (status, processed, error).

      * explicit ok/success False  -> REJECTED  (recipient refused or failed)
      * explicit ok/success True   -> DELIVERED + processed
      * anything else              -> DELIVERED, not known to be processed

    "received": True (the VALEBrainInterface default reply) only proves
    receipt, so it is deliberately NOT treated as processed.
    """
    if isinstance(response, dict):
        for flag in ("ok", "success"):
            if response.get(flag) is False:
                reason = (
                    response.get("error")
                    or response.get("reason")
                    or response.get("detail")
                    or "recipient reported failure"
                )
                return REJECTED, False, str(reason)[:300]
        for flag in ("ok", "success"):
            if response.get(flag) is True:
                return DELIVERED, True, None
    return DELIVERED, False, None


# ---------------------------------------------------------------------------
# Message Envelope
# ---------------------------------------------------------------------------

@dataclass
class FabricMessage:
    """
    Standard communication envelope moving through the Cognitive Fabric.

    The envelope separates communication metadata from the payload so VALE can
    reason about who produced information, where it is going, why it was sent,
    what task it belongs to and whether delivery succeeded.
    """

    source: str
    target: Optional[str]
    message_type: str
    payload: Dict[str, Any] = field(default_factory=dict)

    task_id: Optional[str] = None
    correlation_id: Optional[str] = None
    message_id: str = field(default_factory=lambda: str(uuid4()))

    priority: int = 5
    created_at: str = field(default_factory=_utc_now)

    status: str = "CREATED"

    metadata: Dict[str, Any] = field(default_factory=dict)

    # --- blueprint section 9 additions (all optional / backward compatible)
    schema_version: str = SCHEMA_VERSION
    expires_at: Optional[str] = None
    provenance: List[Any] = field(default_factory=list)
    error: Optional[Dict[str, Any]] = None

    def __post_init__(self) -> None:
        self.source = _normalize_brain_name(self.source)

        if self.target is not None:
            self.target = _normalize_brain_name(self.target)

        self.message_type = str(self.message_type).strip().upper()

        if self.correlation_id is None:
            self.correlation_id = self.message_id

        self.priority = max(0, min(int(self.priority), 10))

        if not isinstance(self.provenance, list):
            self.provenance = [self.provenance]

    def mark_sent(self) -> None:
        """Mark the message as dispatched."""
        self.status = "SENT"

    def mark_accepted(self) -> None:
        """Accepted by the fabric for a node that has no live handler."""
        self.status = "ACCEPTED"

    def mark_delivered(self) -> None:
        """Mark the message as delivered to its target's handler."""
        self.status = "DELIVERED"

    def mark_processed(self) -> None:
        """The recipient itself reported that it processed the message."""
        self.status = "PROCESSED"

    def mark_rejected(self, reason: Optional[str] = None) -> None:
        self.status = "REJECTED"
        self._set_error("REJECTED", reason)

    def mark_expired(self) -> None:
        self.status = "EXPIRED"
        self._set_error("EXPIRED", "message expired before delivery")

    def mark_failed(self, reason: Optional[str] = None) -> None:
        """Mark the message as failed."""
        self.status = "FAILED"

        if reason:
            self.metadata["failure_reason"] = str(reason)

        self._set_error("FAILED", reason)

    def _set_error(self, code: str, reason: Optional[str]) -> None:
        self.error = {"code": code, "message": str(reason or code)}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "message_id": self.message_id,
            "correlation_id": self.correlation_id,
            "task_id": self.task_id,
            "source": self.source,
            "target": self.target,
            "message_type": self.message_type,
            "payload": dict(self.payload),
            "priority": self.priority,
            "created_at": self.created_at,
            "status": self.status,
            "metadata": dict(self.metadata),
            "schema_version": self.schema_version,
            "expires_at": self.expires_at,
            "provenance": list(self.provenance),
            "error": dict(self.error) if self.error else None,
        }


# ---------------------------------------------------------------------------
# Delivery Record
# ---------------------------------------------------------------------------

@dataclass
class DeliveryRecord:
    """
    Records the outcome of one fabric message delivery.

    status:
        DELIVERED            a live handler received the message
        ACCEPTED_NO_HANDLER  the node is known but nothing is listening
        REJECTED             the recipient refused / reported failure
        FAILED               the node is unknown/unavailable or the handler raised
        EXPIRED              the message was too old to deliver

    processed:
        True only when the recipient itself reported success.
    """

    message_id: str
    source: str
    target: Optional[str]

    status: str
    timestamp: str = field(default_factory=_utc_now)

    error: Optional[str] = None

    processed: bool = False
    handler_attached: bool = False
    duration_ms: Optional[float] = None
    response_summary: Optional[str] = None

    # The raw response is handed back to the caller but is NOT kept in the
    # fabric's history (responses can be large) and is not serialized.
    response: Any = field(default=None, repr=False, compare=False)

    @property
    def delivered(self) -> bool:
        return self.status == DELIVERED

    def to_dict(self) -> Dict[str, Any]:
        return {
            "message_id": self.message_id,
            "source": self.source,
            "target": self.target,
            "status": self.status,
            "timestamp": self.timestamp,
            "error": self.error,
            "processed": self.processed,
            "handler_attached": self.handler_attached,
            "duration_ms": self.duration_ms,
            "response_summary": self.response_summary,
        }

    def _for_history(self) -> "DeliveryRecord":
        clone = DeliveryRecord(
            message_id=self.message_id,
            source=self.source,
            target=self.target,
            status=self.status,
            timestamp=self.timestamp,
            error=self.error,
            processed=self.processed,
            handler_attached=self.handler_attached,
            duration_ms=self.duration_ms,
            response_summary=self.response_summary,
        )
        return clone


# ---------------------------------------------------------------------------
# Cognitive Fabric
# ---------------------------------------------------------------------------

class CognitiveFabric:
    """
    Communication fabric for VALE.

    Provides registration, direct messaging, broadcast, handlers, delivery
    tracking, bounded history and diagnostics. It never chooses recipients.
    """

    FABRIC_NAME = "COGNITIVE_FABRIC"

    def __init__(self, state: Any = None) -> None:
        self.state = state

        self._lock = RLock()

        self._registered_nodes: Dict[str, Dict[str, Any]] = {}
        self._handlers: Dict[str, Any] = {}

        self._message_history: List[FabricMessage] = []
        self._delivery_history: List[DeliveryRecord] = []

        self._stats: Dict[str, int] = {
            "messages_created": 0,
            "messages_sent": 0,
            "messages_delivered": 0,
            "messages_processed": 0,
            "messages_unhandled": 0,
            "messages_rejected": 0,
            "messages_expired": 0,
            "messages_failed": 0,
            "broadcasts": 0,
        }

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------

    def register_node(
        self,
        name: str,
        node_type: str = "BRAIN",
        metadata: Optional[Dict[str, Any]] = None,
        handler: Any = None,
    ) -> Dict[str, Any]:
        """
        Register a brain or supporting system with the fabric.

        Registration does not activate the node for a task. It only makes the
        node known to the communication layer. A node without a handler can be
        addressed, but messages to it are reported as ACCEPTED_NO_HANDLER, not
        DELIVERED.
        """

        normalized = _normalize_brain_name(name)

        with self._lock:
            previous = self._registered_nodes.get(normalized)

            record = {
                "name": normalized,
                "node_type": str(node_type).strip().upper(),
                "registered_at": (
                    previous["registered_at"] if previous else _utc_now()
                ),
                "active": previous["active"] if previous else True,
                "metadata": dict(metadata or {}),
            }

            self._registered_nodes[normalized] = record

            if handler is not None:
                self._handlers[normalized] = handler

            return dict(record)

    def unregister_node(self, name: str) -> bool:
        """Remove a node from the active communication registry."""

        normalized = _normalize_brain_name(name)

        with self._lock:
            existed = normalized in self._registered_nodes

            self._registered_nodes.pop(normalized, None)
            self._handlers.pop(normalized, None)

        return existed

    def has_node(self, name: str) -> bool:
        """Return whether a node is registered."""
        normalized = _normalize_brain_name(name)

        with self._lock:
            return normalized in self._registered_nodes

    def registered_nodes(self) -> List[str]:
        """Return registered node names."""
        with self._lock:
            return sorted(self._registered_nodes.keys())

    def has_handler(self, name: str) -> bool:
        normalized = _normalize_brain_name(name)

        with self._lock:
            return normalized in self._handlers

    def unhandled_nodes(self) -> List[str]:
        """Registered nodes that nothing is listening on."""
        with self._lock:
            return sorted(
                name
                for name in self._registered_nodes
                if name not in self._handlers
            )

    def set_node_active(
        self,
        name: str,
        active: bool,
        reason: str = "",
    ) -> bool:
        """
        Mark a node available/unavailable for communication.

        Messages to an inactive node fail honestly instead of being reported
        as answered.
        """

        normalized = _normalize_brain_name(name)

        with self._lock:
            record = self._registered_nodes.get(normalized)

            if record is None:
                return False

            record["active"] = bool(active)
            record["metadata"]["availability_reason"] = str(reason)

        return True

    def inactive_nodes(self) -> List[str]:
        with self._lock:
            return sorted(
                name
                for name, record in self._registered_nodes.items()
                if not record.get("active", True)
            )

    # ------------------------------------------------------------------
    # Handler management
    # ------------------------------------------------------------------

    def attach_handler(self, name: str, handler: Any) -> bool:
        """
        Attach a callable/object handler to an already registered node.
        """

        normalized = _normalize_brain_name(name)

        with self._lock:
            if normalized not in self._registered_nodes:
                return False

            self._handlers[normalized] = handler

        return True

    def detach_handler(self, name: str) -> bool:
        """Detach a node's communication handler."""

        normalized = _normalize_brain_name(name)

        with self._lock:
            existed = normalized in self._handlers
            self._handlers.pop(normalized, None)

        return existed

    # ------------------------------------------------------------------
    # Message construction
    # ------------------------------------------------------------------

    def create_message(
        self,
        source: str,
        target: Optional[str],
        message_type: str,
        payload: Optional[Dict[str, Any]] = None,
        task_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        priority: int = 5,
        metadata: Optional[Dict[str, Any]] = None,
        schema_version: str = SCHEMA_VERSION,
        expires_at: Optional[str] = None,
        provenance: Optional[List[Any]] = None,
    ) -> FabricMessage:
        """
        Create a standardized fabric message.
        """

        message = FabricMessage(
            source=source,
            target=target,
            message_type=message_type,
            payload=dict(payload or {}),
            task_id=task_id,
            correlation_id=correlation_id,
            priority=priority,
            metadata=dict(metadata or {}),
            schema_version=str(schema_version or SCHEMA_VERSION),
            expires_at=expires_at,
            provenance=list(provenance or []),
        )

        with self._lock:
            self._message_history.append(message)
            _trim(self._message_history, MAX_MESSAGE_HISTORY)
            self._stats["messages_created"] += 1

        return message

    # ------------------------------------------------------------------
    # Direct messaging
    # ------------------------------------------------------------------

    def send(
        self,
        message: FabricMessage,
    ) -> DeliveryRecord:
        """
        Send one message to one registered target.

        This is transport behavior, not intelligent routing. The returned
        record says exactly what happened; it never reports more than that.
        """

        if message.target is None:
            return self._fail_delivery(
                message,
                "Direct message requires a target.",
            )

        target = _normalize_brain_name(message.target)

        if _is_expired(message.expires_at):
            return self._finish(
                message,
                DeliveryRecord(
                    message_id=message.message_id,
                    source=message.source,
                    target=target,
                    status=EXPIRED,
                    error="message expired before delivery",
                ),
            )

        with self._lock:
            node = self._registered_nodes.get(target)
            handler = self._handlers.get(target)

        if node is None:
            return self._fail_delivery(
                message,
                f"Target '{target}' is not registered.",
            )

        if not node.get("active", True):
            return self._fail_delivery(
                message,
                f"Target '{target}' is unavailable.",
            )

        message.mark_sent()

        with self._lock:
            self._stats["messages_sent"] += 1

        if handler is None:
            # Known node, nothing listening: accepted at the boundary, NOT
            # delivered. Nobody answered, so nobody is reported as answering.
            message.mark_accepted()

            return self._finish(
                message,
                DeliveryRecord(
                    message_id=message.message_id,
                    source=message.source,
                    target=target,
                    status=ACCEPTED_NO_HANDLER,
                    error=f"Target '{target}' has no live handler.",
                    handler_attached=False,
                ),
            )

        started = datetime.now(timezone.utc)

        try:
            response = self._deliver_to_handler(handler, message)

        except Exception as exc:
            return self._fail_delivery(
                message,
                f"{type(exc).__name__}: {exc}",
                handler_attached=True,
            )

        duration_ms = round(
            (datetime.now(timezone.utc) - started).total_seconds() * 1000.0,
            3,
        )

        status, processed, error = classify_response(response)

        if status == REJECTED:
            message.mark_rejected(error)
        elif processed:
            message.mark_processed()
        else:
            message.mark_delivered()

        return self._finish(
            message,
            DeliveryRecord(
                message_id=message.message_id,
                source=message.source,
                target=target,
                status=status,
                error=error,
                processed=processed,
                handler_attached=True,
                duration_ms=duration_ms,
                response_summary=_summarize(response),
                response=response,
            ),
        )

    def send_message(
        self,
        source: Any,
        target: Optional[str] = None,
        message_type: str = "COGNITIVE_MESSAGE",
        payload: Optional[Dict[str, Any]] = None,
        task_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        priority: int = 5,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> DeliveryRecord:
        """
        Create and send one message.

        Also accepts an already-created FabricMessage as the only argument.
        """

        if isinstance(source, FabricMessage):
            return self.send(source)

        message = self.create_message(
            source=source,
            target=target,
            message_type=message_type,
            payload=payload,
            task_id=task_id,
            correlation_id=correlation_id,
            priority=priority,
            metadata=metadata,
        )

        return self.send(message)

    # ------------------------------------------------------------------
    # Broadcast
    # ------------------------------------------------------------------

    def broadcast(
        self,
        source: str,
        message_type: str,
        payload: Optional[Dict[str, Any]] = None,
        targets: Optional[List[str]] = None,
        task_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        priority: int = 5,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> List[DeliveryRecord]:
        """
        Broadcast one logical message to multiple registered nodes.

        Broadcast is explicit. The fabric does not decide recipients; with no
        targets it addresses every registered node except the sender.
        """

        source_name = _normalize_brain_name(source)

        if targets is None:
            with self._lock:
                target_names = [
                    name
                    for name in self._registered_nodes
                    if name != source_name
                ]
        else:
            target_names = [
                _normalize_brain_name(name)
                for name in targets
                if _normalize_brain_name(name) != source_name
            ]

        with self._lock:
            self._stats["broadcasts"] += 1

        results: List[DeliveryRecord] = []

        for target in target_names:
            message = self.create_message(
                source=source_name,
                target=target,
                message_type=message_type,
                payload=payload,
                task_id=task_id,
                correlation_id=correlation_id,
                priority=priority,
                metadata={
                    **dict(metadata or {}),
                    "broadcast": True,
                },
            )

            results.append(self.send(message))

        return results

    # ------------------------------------------------------------------
    # Delivery internals
    # ------------------------------------------------------------------

    def _deliver_to_handler(
        self,
        handler: Any,
        message: FabricMessage,
    ) -> Any:
        """
        Deliver a message to the registered handler and return its response.

        Supported handler patterns:
            handler(message)
            handler.handle_message(message)
            handler.receive_message(message)
            handler.receive_message(message, state, source_brain, payload)

        The signature is inspected rather than guessed with try/except, so a
        TypeError raised INSIDE a recipient can never cause the same message
        to be delivered twice.
        """

        if callable(handler):
            return handler(message)

        handle_message = getattr(handler, "handle_message", None)

        if callable(handle_message):
            return handle_message(message)

        receive_message = getattr(handler, "receive_message", None)

        if callable(receive_message):
            if self._accepts_brain_signature(receive_message):
                return receive_message(
                    message=str(message.payload.get("message", message.message_type)),
                    state=self.state,
                    source_brain=message.source,
                    payload=message.payload,
                )

            return receive_message(message)

        raise TypeError(
            f"Handler for '{message.target}' does not expose a supported "
            "message interface."
        )

    @staticmethod
    def _accepts_brain_signature(function: Any) -> bool:
        """True for VALEBrainInterface-style receive_message(...)."""
        try:
            parameters = inspect.signature(function).parameters
        except (TypeError, ValueError):
            return False

        return "state" in parameters and "source_brain" in parameters

    def _finish(
        self,
        message: FabricMessage,
        record: DeliveryRecord,
    ) -> DeliveryRecord:
        """Store a delivery outcome and update statistics."""

        status = record.status

        with self._lock:
            if status == DELIVERED:
                self._stats["messages_delivered"] += 1

                if record.processed:
                    self._stats["messages_processed"] += 1

            elif status == ACCEPTED_NO_HANDLER:
                self._stats["messages_unhandled"] += 1

            elif status == REJECTED:
                self._stats["messages_rejected"] += 1

            elif status == EXPIRED:
                self._stats["messages_expired"] += 1

            else:
                self._stats["messages_failed"] += 1

            self._delivery_history.append(record._for_history())
            _trim(self._delivery_history, MAX_DELIVERY_HISTORY)

        if status == EXPIRED:
            message.mark_expired()

        return record

    def _fail_delivery(
        self,
        message: FabricMessage,
        reason: str,
        handler_attached: bool = False,
    ) -> DeliveryRecord:
        """Record a failed delivery."""

        message.mark_failed(reason)

        return self._finish(
            message,
            DeliveryRecord(
                message_id=message.message_id,
                source=message.source,
                target=message.target,
                status=FAILED,
                error=reason,
                handler_attached=handler_attached,
            ),
        )

    # ------------------------------------------------------------------
    # History
    # ------------------------------------------------------------------

    def message_history(
        self,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Return recent message history."""

        with self._lock:
            messages = list(self._message_history)

        if limit is not None:
            messages = messages[-max(0, int(limit)):]

        return [message.to_dict() for message in messages]

    def delivery_history(
        self,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Return recent delivery history."""

        with self._lock:
            records = list(self._delivery_history)

        if limit is not None:
            records = records[-max(0, int(limit)):]

        return [record.to_dict() for record in records]

    # ------------------------------------------------------------------
    # State integration
    # ------------------------------------------------------------------

    def publish_to_state(
        self,
        message: FabricMessage,
    ) -> None:
        """
        Publish communication metadata into shared VALE state when a
        compatible state object is available.

        This method intentionally remains lightweight.
        """

        if self.state is None:
            return

        setter = getattr(self.state, "set", None)

        if not callable(setter):
            return

        try:
            setter(
                f"cognitive_fabric.messages.{message.message_id}",
                message.to_dict(),
            )
        except Exception:
            # State publication must never destroy communication itself.
            pass

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------

    def diagnostics(self) -> Dict[str, Any]:
        """Return communication-fabric diagnostics."""

        with self._lock:
            return {
                "fabric": self.FABRIC_NAME,
                "version": VERSION,
                "architecture_stage": ARCHITECTURE_STAGE,
                "schema_version": SCHEMA_VERSION,
                "registered_nodes": sorted(
                    self._registered_nodes.keys()
                ),
                "handler_nodes": sorted(
                    self._handlers.keys()
                ),
                "unhandled_nodes": sorted(
                    name
                    for name in self._registered_nodes
                    if name not in self._handlers
                ),
                "inactive_nodes": sorted(
                    name
                    for name, record in self._registered_nodes.items()
                    if not record.get("active", True)
                ),
                "message_count": len(self._message_history),
                "delivery_count": len(self._delivery_history),
                "history_limits": {
                    "messages": MAX_MESSAGE_HISTORY,
                    "deliveries": MAX_DELIVERY_HISTORY,
                },
                "statistics": dict(self._stats),
            }

    def clear_history(self) -> None:
        """
        Clear communication history.

        This does not unregister nodes or modify active state.
        """

        with self._lock:
            self._message_history.clear()
            self._delivery_history.clear()

            for key in self._stats:
                self._stats[key] = 0

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def validate(self) -> Dict[str, Any]:
        """
        Validate basic fabric invariants.

        This is structural validation only. It is not MCVL verification.

        Errors: a handler exists for a node that is not registered.
        Warnings: a registered node has no handler, or is inactive. These are
        degraded states to expose, not failures to hide.
        """

        with self._lock:
            registered = list(self._registered_nodes.keys())
            handlers = list(self._handlers.keys())
            inactive = [
                name
                for name, record in self._registered_nodes.items()
                if not record.get("active", True)
            ]

        invalid_handlers = [
            name
            for name in handlers
            if name not in registered
        ]

        errors = [
            f"Handler exists for unregistered node '{name}'."
            for name in invalid_handlers
        ]

        warnings = [
            f"Node '{name}' is registered without a live handler."
            for name in sorted(set(registered) - set(handlers))
        ] + [
            f"Node '{name}' is marked unavailable."
            for name in sorted(inactive)
        ]

        return {
            "valid": len(errors) == 0,
            "errors": errors,
            "warnings": warnings,
            "registered_nodes": sorted(registered),
            "invalid_handlers": sorted(invalid_handlers),
            "version": VERSION,
            "architecture_stage": ARCHITECTURE_STAGE,
        }


__all__ = [
    "VERSION",
    "ARCHITECTURE_STAGE",
    "SCHEMA_VERSION",
    "DELIVERED",
    "ACCEPTED_NO_HANDLER",
    "REJECTED",
    "FAILED",
    "EXPIRED",
    "classify_response",
    "FabricMessage",
    "DeliveryRecord",
    "CognitiveFabric",
]
