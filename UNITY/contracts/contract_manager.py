"""
VALE UNITY — Contract Manager (blueprint sections 3.1, 9, 10, 12)

Validates that components, messages, events and state updates are well formed
and version-compatible, and keeps a bounded record of everything it refused.

It does NOT decide what a message means, route it, or verify its content.

Compatibility policy
--------------------
    * The MAJOR part of a contract / schema version must match one the manager
      supports. "1.0" and "1.7" are compatible; "2.0" is not.
    * An incompatible version is REJECTED and quarantined with its version
      details visible. It is never silently coerced.
    * An unknown message TYPE is only a warning, so a future brain can introduce
      a new kind of message without UNITY having to be edited first.
"""

from __future__ import annotations

import re
from collections import Counter, deque
from datetime import datetime, timezone
from threading import RLock
from typing import Any, Deque, Dict, List, Mapping, Optional, Tuple

from .manifest import CATEGORIES, CONTRACT_VERSION, ComponentManifest


# Frozen core contracts (blueprint Stage 2). Data, so it can be inspected.
CORE_CONTRACTS: Dict[str, Dict[str, Any]] = {
    "component_manifest": {
        "version": CONTRACT_VERSION,
        "required": ["name", "category", "role", "version", "capabilities", "contract_version"],
    },
    "message_envelope": {
        "version": CONTRACT_VERSION,
        "required": ["sender", "recipient", "message_type", "schema_version", "payload"],
        "optional": ["message_id", "correlation_id", "task_id", "timestamp", "expires_at", "provenance", "status", "error"],
        "statuses": ["CREATED", "SENT", "ACCEPTED", "REJECTED", "DELIVERED", "PROCESSED", "FAILED", "EXPIRED"],
    },
    "event": {
        "version": CONTRACT_VERSION,
        "required": ["event_type", "source"],
        "optional": ["payload", "task_id", "correlation_id", "timestamp"],
    },
    "state_update": {
        "version": CONTRACT_VERSION,
        "required": ["key", "writer"],
        "optional": ["value", "expected_version", "provenance", "ttl_s"],
    },
}

KNOWN_MESSAGE_TYPES = frozenset({
    # blueprint section 9
    "REQUEST", "RESPONSE", "EVENT", "STATE_UPDATE", "ERROR",
    # the types the existing communication layer already defines
    "COGNITIVE_MESSAGE", "COGNITIVE_REQUEST", "COGNITIVE_RESPONSE",
    "COGNITIVE_BROADCAST", "CAPABILITY_REQUEST", "CAPABILITY_RESPONSE",
    "VERIFICATION_REQUEST", "VERIFICATION_RESULT", "CONTRADICTION_NOTICE",
    "SYNTHESIS_UPDATE", "SYSTEM_EVENT", "HEALTH_EVENT", "ERROR_EVENT",
})

# Credentials never belong in ordinary shared cognitive state (blueprint 12).
SECRET_KEY_PATTERN = re.compile(
    r"(secret|password|passwd|token|credential|api[_\-.]?key|private[_\-.]?key)",
    re.IGNORECASE,
)

_VALID_KEY = re.compile(r"^[A-Za-z0-9_.:/\-]+$")


def _result(
    errors: List[str],
    warnings: List[str],
    **details: Any,
) -> Dict[str, Any]:
    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "details": details,
    }


def _summarize(item: Any, limit: int = 240) -> str:
    try:
        text = repr(item)
    except Exception:
        text = f"<unrepresentable {type(item).__name__}>"
    return text if len(text) <= limit else text[: limit - 3] + "..."


class ContractManager:
    """Validation + compatibility + quarantine."""

    def __init__(
        self,
        supported_majors: Tuple[int, ...] = (1,),
        max_quarantine: int = 200,
    ) -> None:
        self.supported_majors = tuple(supported_majors)

        self._lock = RLock()
        self._quarantine: Deque[Dict[str, Any]] = deque(maxlen=max(10, int(max_quarantine)))
        self._counts: Counter = Counter()

    # ------------------------------------------------------------------
    # Versions
    # ------------------------------------------------------------------

    def check_version(self, version: Any) -> Tuple[bool, str]:
        """Return (compatible, detail). Detail always names the versions."""

        text = str(version if version is not None else "").strip()

        match = re.match(r"^(\d+)(?:\.(\d+))?", text)

        if not match:
            return False, (
                f"version '{text}' is not readable; supported major "
                f"version(s): {list(self.supported_majors)}"
            )

        major = int(match.group(1))

        if major in self.supported_majors:
            return True, f"version {text} is compatible"

        return False, (
            f"version {text} is incompatible; supported major version(s): "
            f"{list(self.supported_majors)}"
        )

    def contracts(self) -> Dict[str, Any]:
        return {name: dict(spec) for name, spec in CORE_CONTRACTS.items()}

    # ------------------------------------------------------------------
    # Components
    # ------------------------------------------------------------------

    def validate_manifest(self, manifest: ComponentManifest) -> Dict[str, Any]:
        errors: List[str] = []
        warnings: List[str] = []

        if not isinstance(manifest, ComponentManifest):
            return _result(["expected a ComponentManifest"], [])

        if not manifest.name:
            errors.append("manifest has no name")

        if manifest.category not in CATEGORIES:
            errors.append(f"unknown category '{manifest.category}'")

        compatible, detail = self.check_version(manifest.contract_version)

        if not compatible:
            errors.append(f"contract_version: {detail}")

        if not manifest.role:
            warnings.append("no role declared")

        if manifest.version in ("", "unknown"):
            warnings.append("component version is unknown")

        if not manifest.capabilities:
            warnings.append("no capabilities declared")

        warnings.extend(manifest.notes)

        return self._record("manifest", manifest.name, manifest, errors, warnings)

    def validate_component(
        self,
        instance: Any,
        manifest: ComponentManifest,
    ) -> Dict[str, Any]:
        """
        Can UNITY integrate this live component?

        A component must be reachable some way: it can be run (think) or
        messaged (receive_message). With neither, UNITY cannot integrate it
        and says so instead of pretending.
        """

        base = self.validate_manifest(manifest)

        errors = list(base["errors"])
        warnings = list(base["warnings"])

        can_think = callable(getattr(instance, "think", None))
        can_receive = callable(getattr(instance, "receive_message", None))

        if not can_think and not can_receive:
            errors.append(
                "implements neither think() nor receive_message(); UNITY has "
                "no way to reach it"
            )
        elif not can_receive:
            warnings.append(
                "does not implement receive_message(); it cannot be messaged "
                "through the fabric"
            )
        elif not can_think:
            warnings.append(
                "does not implement think(); the network cannot run it as a brain"
            )

        if not callable(getattr(instance, "health", None)):
            warnings.append(
                "no health(); its health will be reported as UNKNOWN, never as healthy"
            )

        # de-duplicate while keeping order
        warnings = list(dict.fromkeys(warnings))

        return _result(
            errors,
            warnings,
            can_think=can_think,
            can_receive=can_receive,
        )

    # ------------------------------------------------------------------
    # Messages
    # ------------------------------------------------------------------

    @staticmethod
    def _envelope_fields(envelope: Any) -> Dict[str, Any]:
        """Read the blueprint fields from a dict, CommunicationEnvelope or FabricMessage."""

        if isinstance(envelope, Mapping):
            data = dict(envelope)
        else:
            data = {}

            for attribute in (
                "source", "sender", "destination", "target", "recipient",
                "message_type", "schema_version", "payload", "message_id",
                "correlation_id", "task_id", "created_at", "timestamp",
                "expires_at", "status",
            ):
                if hasattr(envelope, attribute):
                    data[attribute] = getattr(envelope, attribute)

        return {
            "sender": data.get("sender") or data.get("source"),
            "recipient": data.get("recipient") or data.get("destination") or data.get("target"),
            "message_type": data.get("message_type"),
            "schema_version": data.get("schema_version"),
            "payload": data.get("payload", None),
            "message_id": data.get("message_id"),
            "timestamp": data.get("timestamp") or data.get("created_at"),
            "expires_at": data.get("expires_at"),
            "has_payload_key": "payload" in data or hasattr(envelope, "payload"),
        }

    def validate_envelope(self, envelope: Any) -> Dict[str, Any]:
        errors: List[str] = []
        warnings: List[str] = []

        fields = self._envelope_fields(envelope)

        if not str(fields["sender"] or "").strip():
            errors.append("sender is required")

        if not str(fields["recipient"] or "").strip():
            errors.append("recipient is required")

        message_type = str(fields["message_type"] or "").strip().upper()

        if not message_type:
            errors.append("message_type is required")
        elif message_type not in KNOWN_MESSAGE_TYPES:
            warnings.append(
                f"message_type '{message_type}' is not a known type "
                "(accepted; unknown types are allowed so new brains can add some)"
            )

        if not str(fields["schema_version"] or "").strip():
            errors.append("schema_version is required")
        else:
            compatible, detail = self.check_version(fields["schema_version"])

            if not compatible:
                errors.append(f"schema_version: {detail}")

        if not fields["has_payload_key"]:
            errors.append("payload is required (it may be empty)")

        for label in ("timestamp", "expires_at"):
            value = fields[label]

            if value in (None, ""):
                continue

            try:
                parsed = datetime.fromisoformat(str(value))
            except Exception:
                errors.append(f"{label} is not a readable ISO-8601 time")
                continue

            if label == "expires_at":
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)

                if parsed <= datetime.now(timezone.utc):
                    errors.append("message has expired")

        return self._record(
            "envelope",
            f"{fields['sender']}->{fields['recipient']}:{message_type}",
            envelope,
            errors,
            warnings,
            schema_version=fields["schema_version"],
        )

    # ------------------------------------------------------------------
    # Events and state updates
    # ------------------------------------------------------------------

    def validate_event(self, event: Any) -> Dict[str, Any]:
        errors: List[str] = []
        warnings: List[str] = []

        data = event if isinstance(event, Mapping) else {}

        if not isinstance(event, Mapping):
            errors.append("an event must be a mapping")
        else:
            if not str(data.get("event_type") or "").strip():
                errors.append("event_type is required")

            if not str(data.get("source") or "").strip():
                errors.append("source is required")

            if "payload" in data and data["payload"] is not None and not isinstance(data["payload"], Mapping):
                errors.append("payload must be a mapping when present")

        return self._record(
            "event",
            f"{data.get('source')}:{data.get('event_type')}",
            event,
            errors,
            warnings,
        )

    def validate_state_update(self, update: Any) -> Dict[str, Any]:
        errors: List[str] = []
        warnings: List[str] = []

        data = update if isinstance(update, Mapping) else {}

        if not isinstance(update, Mapping):
            errors.append("a state update must be a mapping")
        else:
            key = str(data.get("key") or "")

            if not key:
                errors.append("key is required")
            elif not _VALID_KEY.match(key):
                errors.append(
                    "key may only contain letters, digits and _ . : / -"
                )
            elif len(key) > 200:
                errors.append("key is longer than 200 characters")
            elif SECRET_KEY_PATTERN.search(key):
                errors.append(
                    "keys that look like credentials are refused; keep secrets "
                    "out of shared cognitive state"
                )

            if not str(data.get("writer") or "").strip():
                errors.append("writer is required")

            expected = data.get("expected_version")

            if expected is not None and (
                isinstance(expected, bool) or not isinstance(expected, int) or expected < 0
            ):
                errors.append("expected_version must be a non-negative integer")

        return self._record("state_update", str(data.get("key")), update, errors, warnings)

    # ------------------------------------------------------------------
    # Quarantine and reporting
    # ------------------------------------------------------------------

    def _record(
        self,
        kind: str,
        subject: Any,
        item: Any,
        errors: List[str],
        warnings: List[str],
        **details: Any,
    ) -> Dict[str, Any]:
        with self._lock:
            self._counts[f"{kind}_checked"] += 1

            if errors:
                self._counts[f"{kind}_rejected"] += 1
                self._quarantine.append({
                    "kind": kind,
                    "subject": str(subject),
                    "errors": list(errors),
                    "item": _summarize(item),
                    "details": dict(details),
                    "at": datetime.now(timezone.utc).isoformat(),
                })

        return _result(errors, warnings, **details)

    def quarantine(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._quarantine)

        return items[-limit:] if limit else items

    def report(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "contract_version": CONTRACT_VERSION,
                "supported_majors": list(self.supported_majors),
                "counts": dict(self._counts),
                "quarantined": len(self._quarantine),
            }

    def validate(self) -> Dict[str, Any]:
        """Structural self-check used by UnityBrain.validate()."""

        errors: List[str] = []

        for name, spec in CORE_CONTRACTS.items():
            compatible, detail = self.check_version(spec["version"])

            if not compatible:
                errors.append(f"core contract '{name}': {detail}")

        return {"valid": not errors, "errors": errors, "warnings": []}
