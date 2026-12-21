"""
VALE UNITY — Shared State Coordinator (blueprint sections 3.3 and 8)

Shared Cognitive State is a consistent view of the current system and mission
context. It is NOT a place where any brain may overwrite any other brain's
state, and it is NOT every brain's private reasoning.

Principles implemented (blueprint section 8):

  Ownership       every key has one authoritative owner (declared, or claimed
                  by its first writer and recorded as such)
  Versioning      every successful write bumps the version; writers may pass
                  expected_version for compare-and-set
  Freshness       entries can expire; a reader can refuse stale data
  Provenance      every write records who wrote it, and from what
  Access control  private namespaces are readable/writable only by their brain;
                  non-owners may write only if explicitly allowed AND they
                  prove they saw the current version
  Conflicts       an incompatible update is NOT applied and NOT lost: both the
                  current value and the proposed one are preserved as an OPEN
                  conflict for the owner / verification process to resolve
  Private/shared  "private/<BRAIN>/..." keys are never shared
  Auditability    every operation is recorded (bounded)
  Secrets         credential-looking keys are refused outright

Nothing here interprets the values. It guards who may change them and whether
the change is based on current information.
"""

from __future__ import annotations

import json
import time
from collections import deque
from copy import deepcopy
from datetime import datetime, timezone
from threading import RLock
from typing import Any, Deque, Dict, Iterable, List, Optional, Set

from ..contracts.contract_manager import ContractManager

MAX_ENTRIES = 5000
MAX_VALUE_BYTES = 256_000
MAX_AUDIT = 500
MAX_CONFLICTS = 200

PRIVATE_PREFIX = "private/"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _name(value: Any) -> str:
    return str(value).strip().upper()


class _Entry:
    __slots__ = (
        "key", "value", "owner", "version", "writer", "provenance",
        "ttl_s", "updated_at", "updated_monotonic",
    )

    def __init__(self, key: str, value: Any, owner: str, writer: str,
                 provenance: List[Any], ttl_s: Optional[float]) -> None:
        self.key = key
        self.value = value
        self.owner = owner
        self.version = 1
        self.writer = writer
        self.provenance = provenance
        self.ttl_s = ttl_s
        self.updated_at = _now_iso()
        self.updated_monotonic = time.monotonic()

    def age_s(self) -> float:
        return time.monotonic() - self.updated_monotonic

    def is_stale(self, max_age_s: Optional[float] = None) -> bool:
        limit = max_age_s if max_age_s is not None else self.ttl_s
        return limit is not None and self.age_s() > limit

    def meta(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "owner": self.owner,
            "version": self.version,
            "writer": self.writer,
            "ttl_s": self.ttl_s,
            "updated_at": self.updated_at,
            "age_s": round(self.age_s(), 3),
            "stale": self.is_stale(),
        }


class _Ownership:
    __slots__ = ("pattern", "owner", "readers", "writers", "ttl_s", "source")

    def __init__(self, pattern: str, owner: str, readers: Optional[Set[str]],
                 writers: Set[str], ttl_s: Optional[float], source: str) -> None:
        self.pattern = pattern
        self.owner = owner
        self.readers = readers          # None = everyone may read
        self.writers = writers          # extra (non-owner) writers allowed
        self.ttl_s = ttl_s
        self.source = source            # declared | first_writer | private


class SharedStateCoordinator:
    """Ownership, versions, freshness, provenance, ACLs, conflicts, audit."""

    def __init__(self, contracts: Optional[ContractManager] = None) -> None:
        self.contracts = contracts or ContractManager()

        self._lock = RLock()
        self._entries: Dict[str, _Entry] = {}
        self._ownership: Dict[str, _Ownership] = {}

        self._audit: Deque[Dict[str, Any]] = deque(maxlen=MAX_AUDIT)
        self._conflicts: Deque[Dict[str, Any]] = deque(maxlen=MAX_CONFLICTS)
        self._seq = 0
        self._conflict_seq = 0

        self._counts: Dict[str, int] = {
            "written": 0, "conflicts": 0, "denied": 0, "rejected": 0,
            "reads": 0, "stale_refused": 0,
        }

    # ------------------------------------------------------------------
    # Ownership
    # ------------------------------------------------------------------

    def declare_owner(
        self,
        prefix: str,
        owner: str,
        readers: Optional[Iterable[str]] = None,
        writers: Optional[Iterable[str]] = None,
        ttl_s: Optional[float] = None,
    ) -> None:
        """
        Declare that `owner` is the authority for every key starting with
        `prefix`. `readers=None` means anyone may read; `writers` lists extra
        components that may write (with expected_version) besides the owner.
        """

        with self._lock:
            self._ownership[str(prefix)] = _Ownership(
                str(prefix),
                _name(owner),
                {_name(r) for r in readers} if readers is not None else None,
                {_name(w) for w in (writers or ())},
                ttl_s,
                "declared",
            )

            self._record("DECLARE_OWNER", prefix, _name(owner), "OK", None)

    def _ownership_for(self, key: str) -> Optional[_Ownership]:
        """Longest matching declared prefix, else None."""

        best: Optional[_Ownership] = None

        for pattern, ownership in self._ownership.items():
            if key.startswith(pattern) and (best is None or len(pattern) > len(best.pattern)):
                best = ownership

        return best

    @staticmethod
    def _private_owner(key: str) -> Optional[str]:
        """'private/HEROIC/notes' -> 'HEROIC'."""

        if not key.startswith(PRIVATE_PREFIX):
            return None

        parts = key.split("/")

        return _name(parts[1]) if len(parts) > 2 and parts[1] else ""

    @staticmethod
    def private_key(brain: str, name: str) -> str:
        return f"{PRIVATE_PREFIX}{_name(brain)}/{name}"

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def write(
        self,
        key: str,
        value: Any,
        writer: str,
        expected_version: Optional[int] = None,
        provenance: Optional[Iterable[Any]] = None,
        ttl_s: Optional[float] = None,
    ) -> Dict[str, Any]:
        writer = _name(writer)
        key = str(key)

        check = self.contracts.validate_state_update(
            {"key": key, "writer": writer, "expected_version": expected_version}
        )

        if not check["valid"]:
            return self._deny("REJECTED", "write", key, writer, "; ".join(check["errors"]))

        try:
            size = len(json.dumps(value, default=str))
        except Exception as exc:
            return self._deny("REJECTED", "write", key, writer, f"value is not serializable: {exc}")

        if size > MAX_VALUE_BYTES:
            return self._deny("REJECTED", "write", key, writer,
                              f"value is {size} bytes; the limit is {MAX_VALUE_BYTES}")

        with self._lock:
            private_owner = self._private_owner(key)

            if private_owner is not None:
                if private_owner != writer:
                    return self._deny("DENIED", "write", key, writer,
                                      "private state is writable only by its own brain")

            current = self._entries.get(key)

            if current is None and len(self._entries) >= MAX_ENTRIES:
                return self._deny("CAPACITY", "write", key, writer,
                                  f"shared state is full ({MAX_ENTRIES} keys)")

            ownership = self._ownership_for(key)

            # First writer claims an undeclared key, and that is recorded.
            if current is None and ownership is None and private_owner is None:
                ownership = _Ownership(key, writer, None, set(), None, "first_writer")
                self._ownership[key] = ownership
                self._record("CLAIM_OWNER", key, writer, "OK", None, "first writer claimed the key")

            owner = private_owner or (ownership.owner if ownership else writer)
            is_owner = writer == owner

            if not is_owner:
                allowed = ownership is not None and writer in ownership.writers

                if not allowed:
                    return self._deny("DENIED", "write", key, writer,
                                      f"'{key}' is owned by {owner}; {writer} is not permitted to write it")

                if expected_version is None:
                    return self._deny("DENIED", "write", key, writer,
                                      "a non-owner must pass expected_version to prove it saw the current value")

            # Compare-and-set: never silently replace newer valid state.
            current_version = current.version if current else 0

            if expected_version is not None and expected_version != current_version:
                return self._conflict(key, writer, owner, current, value, expected_version)

            effective_ttl = ttl_s if ttl_s is not None else (ownership.ttl_s if ownership else None)

            trail = list(provenance or [])
            trail.append({"writer": writer, "at": _now_iso()})

            if current is None:
                entry = _Entry(key, deepcopy(value), owner, writer, trail, effective_ttl)
                self._entries[key] = entry
            else:
                entry = current
                entry.value = deepcopy(value)
                entry.version += 1
                entry.writer = writer
                entry.provenance = (entry.provenance + trail)[-20:]
                entry.ttl_s = effective_ttl
                entry.updated_at = _now_iso()
                entry.updated_monotonic = time.monotonic()

            self._counts["written"] += 1
            self._record("WRITE", key, writer, "WRITTEN", entry.version)

            return {"ok": True, "status": "WRITTEN", "key": key,
                    "version": entry.version, "owner": owner}

    def _conflict(self, key: str, writer: str, owner: str,
                  current: Optional[_Entry], proposed: Any,
                  expected: Optional[int]) -> Dict[str, Any]:
        """Preserve BOTH versions; apply neither change."""

        self._conflict_seq += 1
        record = {
            "conflict_id": f"STATE-CONFLICT-{self._conflict_seq}",
            "key": key,
            "status": "OPEN",
            "owner": owner,
            "proposed_by": writer,
            "expected_version": expected,
            "current_version": current.version if current else 0,
            "current_value": deepcopy(current.value) if current else None,
            "current_writer": current.writer if current else None,
            "proposed_value": deepcopy(proposed),
            "detected_at": _now_iso(),
            "resolved_by": None,
            "resolution": None,
        }

        self._conflicts.append(record)
        self._counts["conflicts"] += 1
        self._record("WRITE", key, writer, "CONFLICT",
                     record["current_version"],
                     f"expected v{expected}, current v{record['current_version']}")

        return {"ok": False, "status": "CONFLICT", "key": key,
                "conflict_id": record["conflict_id"],
                "current_version": record["current_version"],
                "expected_version": expected,
                "detail": "the update was based on an out-of-date version; nothing was overwritten"}

    def _deny(self, status: str, op: str, key: str, actor: str, detail: str) -> Dict[str, Any]:
        with self._lock:
            self._counts["denied" if status in ("DENIED", "CAPACITY") else "rejected"] += 1
            self._record(op.upper(), key, actor, status, None, detail)

        return {"ok": False, "status": status, "key": key, "detail": detail}

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def read(
        self,
        key: str,
        reader: str,
        require_fresh: bool = False,
        max_age_s: Optional[float] = None,
    ) -> Dict[str, Any]:
        reader = _name(reader)
        key = str(key)

        with self._lock:
            self._counts["reads"] += 1

            private_owner = self._private_owner(key)

            if private_owner is not None and private_owner != reader:
                self._counts["denied"] += 1
                self._record("READ", key, reader, "DENIED", None, "private state")
                return {"ok": False, "status": "DENIED", "key": key,
                        "detail": "private state is readable only by its own brain"}

            ownership = self._ownership_for(key)

            if ownership and ownership.readers is not None \
                    and reader not in ownership.readers and reader != ownership.owner:
                self._counts["denied"] += 1
                self._record("READ", key, reader, "DENIED", None, "not an allowed reader")
                return {"ok": False, "status": "DENIED", "key": key,
                        "detail": f"{reader} is not an allowed reader of '{key}'"}

            entry = self._entries.get(key)

            if entry is None:
                return {"ok": True, "found": False, "status": "NOT_FOUND", "key": key}

            stale = entry.is_stale(max_age_s)

            if stale and require_fresh:
                self._counts["stale_refused"] += 1
                self._record("READ", key, reader, "STALE", entry.version, "stale value withheld")
                return {"ok": True, "found": True, "status": "STALE", "stale": True,
                        "key": key, "version": entry.version,
                        "age_s": round(entry.age_s(), 3), "owner": entry.owner,
                        "detail": "the value is older than the freshness limit and was withheld"}

            return {
                "ok": True,
                "found": True,
                "status": "STALE" if stale else "OK",
                "stale": stale,
                "key": key,
                "value": deepcopy(entry.value),
                "version": entry.version,
                "owner": entry.owner,
                "writer": entry.writer,
                "age_s": round(entry.age_s(), 3),
                "provenance": deepcopy(entry.provenance[-5:]),
            }

    def delete(self, key: str, writer: str) -> Dict[str, Any]:
        writer = _name(writer)
        key = str(key)

        with self._lock:
            entry = self._entries.get(key)

            if entry is None:
                return {"ok": True, "status": "NOT_FOUND", "key": key}

            private_owner = self._private_owner(key)
            owner = private_owner or entry.owner

            if writer != owner:
                return self._deny("DENIED", "delete", key, writer,
                                  f"only the owner ({owner}) may delete '{key}'")

            del self._entries[key]
            self._record("DELETE", key, writer, "DELETED", entry.version)

            return {"ok": True, "status": "DELETED", "key": key}

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    def keys(self, prefix: str = "", reader: Optional[str] = None) -> List[str]:
        with self._lock:
            names = [k for k in self._entries if k.startswith(prefix)]

        if reader is not None:
            reader = _name(reader)
            names = [
                k for k in names
                if self._private_owner(k) in (None, reader)
            ]

        return sorted(names)

    def meta(self, key: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            entry = self._entries.get(key)
            return entry.meta() if entry else None

    def stale_keys(self) -> List[str]:
        with self._lock:
            return sorted(k for k, e in self._entries.items() if e.is_stale())

    def conflicts(self, open_only: bool = True) -> List[Dict[str, Any]]:
        with self._lock:
            items = [c for c in self._conflicts if not open_only or c["status"] == "OPEN"]
            return deepcopy(items)

    def resolve_conflict(
        self,
        conflict_id: str,
        resolver: str,
        accept: str = "current",
    ) -> Dict[str, Any]:
        """
        Close a conflict. Only the key's owner may resolve it.

        accept="current"  keep the existing value
        accept="proposed" apply the proposed value (bumps the version)
        """

        resolver = _name(resolver)

        with self._lock:
            conflict = next((c for c in self._conflicts if c["conflict_id"] == conflict_id), None)

            if conflict is None:
                return {"ok": False, "status": "NOT_FOUND", "detail": "unknown conflict"}

            if conflict["status"] != "OPEN":
                return {"ok": False, "status": "ALREADY_RESOLVED", "detail": conflict["resolution"]}

            if resolver != conflict["owner"]:
                return self._deny("DENIED", "resolve", conflict["key"], resolver,
                                  f"only the owner ({conflict['owner']}) may resolve this conflict")

            if accept == "proposed":
                self.write(conflict["key"], conflict["proposed_value"], conflict["owner"],
                           provenance=[{"resolved_conflict": conflict_id}])

            conflict["status"] = "RESOLVED"
            conflict["resolved_by"] = resolver
            conflict["resolution"] = accept
            self._record("RESOLVE", conflict["key"], resolver, "RESOLVED", None, accept)

            return {"ok": True, "status": "RESOLVED", "conflict_id": conflict_id, "accepted": accept}

    # ------------------------------------------------------------------
    # Audit and diagnostics
    # ------------------------------------------------------------------

    def _record(self, op: str, key: Any, actor: str, result: str,
                version: Optional[int], detail: str = "") -> None:
        self._seq += 1
        self._audit.append({
            "seq": self._seq, "op": op, "key": str(key), "actor": actor,
            "result": result, "version": version, "detail": detail, "at": _now_iso(),
        })

    def audit(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._audit)[-max(0, int(limit)):]

    def diagnostics(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "entries": len(self._entries),
                "max_entries": MAX_ENTRIES,
                "owners_declared": sum(1 for o in self._ownership.values() if o.source == "declared"),
                "owners_claimed": sum(1 for o in self._ownership.values() if o.source == "first_writer"),
                "open_conflicts": sum(1 for c in self._conflicts if c["status"] == "OPEN"),
                "stale_keys": sum(1 for e in self._entries.values() if e.is_stale()),
                "counts": dict(self._counts),
                "audit_records": len(self._audit),
            }

    def validate(self) -> Dict[str, Any]:
        errors: List[str] = []
        warnings: List[str] = []

        with self._lock:
            for entry in self._entries.values():
                if entry.version < 1:
                    errors.append(f"{entry.key}: invalid version {entry.version}")

            open_conflicts = sum(1 for c in self._conflicts if c["status"] == "OPEN")

            if open_conflicts:
                warnings.append(f"{open_conflicts} unresolved shared-state conflict(s)")

            stale = sum(1 for e in self._entries.values() if e.is_stale())

            if stale:
                warnings.append(f"{stale} shared-state key(s) are past their freshness limit")

        return {"valid": not errors, "errors": errors, "warnings": warnings}
