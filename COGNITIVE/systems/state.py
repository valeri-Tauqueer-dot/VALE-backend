"""
VALE COGNITIVE — Shared Cognitive State (blueprint section 3.2)

An authoritative, coherent view of the current task context, so brains do not
reason from incompatible snapshots. It governs a task's VALEBrainState; it
does not replace it, so every existing brain keeps working unchanged.

    Ownership     a StatePolicy (system-wide, like a schema) says which
                  component owns which keys and who may write or read them
    Versions      every governed key has a version, timestamp, writer and
                  provenance
    Concurrency   compare-and-set: a write that names a stale version is NOT
                  applied. It is preserved as a conflict for reconciliation.
    Detection     keys this system owns that were changed behind its back are
                  reported as EXTERNAL_MODIFICATION conflicts
    Freshness     reads report age and flag stale values
    Snapshots     restore puts back exactly the governed keys that existed
                  (keys that did not exist are removed, not set to None)
    Views         derived values are stored apart from current state and know
                  which source versions they were built from

Boundary: this is not an unrestricted global variable. Writes go through
schemas, ownership, validation and consistency rules. It can only police
writes made THROUGH it; it detects, but cannot prevent, a brain calling
state.set() directly on a key this system owns.

Standard library only. Thread-safe.
"""

from __future__ import annotations

import copy
import json
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from .contracts import (
    Failure,
    Provenance,
    age_seconds,
    bounded,
    clip,
    iso,
    looks_like_secret,
    new_id,
    secret_key_name,
    stable_hash,
)

META_KEY = "cognitive_state_governance"
MAX_VALUE_BYTES = 256_000
MAX_SNAPSHOTS = 5
MAX_SNAPSHOT_BYTES = 400_000

_GLOBAL_LOCK = threading.RLock()


@dataclass
class KeyPolicy:
    pattern: str                          # exact key, or a prefix ending in "*"
    owner: str
    writers: frozenset = frozenset()
    readers: Optional[frozenset] = None   # None = anyone
    ttl_s: Optional[float] = None
    validator: Optional[Callable[[Any], Optional[str]]] = None
    description: str = ""

    def matches(self, key: str) -> bool:
        if self.pattern.endswith("*"):
            return key.startswith(self.pattern[:-1])

        return key == self.pattern

    def specificity(self) -> int:
        return len(self.pattern.rstrip("*"))


class StatePolicy:
    """System-wide ownership map. The longest matching pattern wins."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._policies: List[KeyPolicy] = []

    def declare(self, pattern: str, owner: str, *, writers: Sequence[str] = (), readers: Optional[Sequence[str]] = None,
                ttl_s: Optional[float] = None, validator: Optional[Callable[[Any], Optional[str]]] = None,
                description: str = "") -> None:
        owner = str(owner).upper()
        allowed = frozenset([owner, *[str(w).upper() for w in writers]])

        with self._lock:
            self._policies = [p for p in self._policies if p.pattern != pattern]
            self._policies.append(KeyPolicy(
                pattern, owner, allowed, None if readers is None else frozenset(str(r).upper() for r in readers),
                ttl_s, validator, description,
            ))

    def lookup(self, key: str) -> Optional[KeyPolicy]:
        with self._lock:
            matches = [p for p in self._policies if p.matches(key)]

        return max(matches, key=lambda p: p.specificity()) if matches else None

    def owners(self) -> Dict[str, str]:
        with self._lock:
            return {p.pattern: p.owner for p in self._policies}


@dataclass
class StateResult:
    ok: bool
    status: str                       # WRITTEN | UNCHANGED | CONFLICT | REJECTED | NOT_FOUND | STALE | DENIED
    key: str
    version: int = 0
    conflict_id: Optional[str] = None
    reason: Optional[str] = None
    value: Any = None
    age_s: Optional[float] = None
    stale: bool = False
    owner: Optional[str] = None
    provenance: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok, "status": self.status, "key": self.key, "version": self.version,
            "conflict_id": self.conflict_id, "reason": self.reason, "age_s": self.age_s, "stale": self.stale,
            "owner": self.owner, "provenance": self.provenance,
        }


class CognitiveSharedState:
    def __init__(self, state: Any, policy: Optional[StatePolicy] = None, bus: Any = None, max_history: int = 200) -> None:
        self._state = state
        self._policy = policy or StatePolicy()
        self._bus = bus
        self.max_history = max_history

        with _GLOBAL_LOCK:
            meta = state.shared.get(META_KEY)

            if not isinstance(meta, dict):
                meta = {"keys": {}, "conflicts": [], "snapshots": {}, "history": [], "views": {}}
                state.set(META_KEY, meta)
                meta = state.shared[META_KEY]

            for section, default in (("keys", {}), ("conflicts", []), ("snapshots", {}), ("history", []), ("views", {})):
                meta.setdefault(section, default)

        self._meta = meta

    # ------------------------------------------------------------------
    def _emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self._bus is None:
            return

        try:
            self._bus.publish(event_type, payload, source="COGNITIVE.STATE", task_id=getattr(self._state, "task_id", None))
        except Exception:
            pass

    def _history(self, key: str, action: str, actor: str, version: int, detail: str = "") -> None:
        history: List[Dict[str, Any]] = self._meta["history"]
        history.append({"at": iso(), "key": key, "action": action, "actor": actor, "version": version, "detail": clip(detail, 120)})

        if len(history) > self.max_history:
            del history[: len(history) - self.max_history]

    def _conflict(self, key: str, kind: str, actor: str, detail: str, attempted: Any = None) -> str:
        conflict_id = new_id("cfl")
        conflicts: List[Dict[str, Any]] = self._meta["conflicts"]
        conflicts.append({
            "id": conflict_id, "key": key, "kind": kind, "actor": actor, "detail": clip(detail, 200), "at": iso(),
            "attempted": bounded(attempted, depth=2, items=10, text=120), "resolved": False,
        })

        if len(conflicts) > 100:
            del conflicts[: len(conflicts) - 100]

        self._emit("state.conflict", {"key": key, "conflict_id": conflict_id, "kind": kind})
        return conflict_id

    # ------------------------------------------------------------------
    def write(self, key: str, value: Any, *, writer: str, expected_version: Optional[int] = None,
              provenance: Any = None, ttl_s: Optional[float] = None) -> StateResult:
        """Governed write. Never raises."""

        try:
            return self._write(key, value, writer, expected_version, provenance, ttl_s)
        except Exception as exc:
            return StateResult(False, "REJECTED", str(key), reason=f"{Failure.INVALID}: {type(exc).__name__}: {clip(exc, 120)}")

    def _write(self, key, value, writer, expected_version, provenance, ttl_s) -> StateResult:
        key = str(key)
        actor = str(writer or "").strip().upper()

        if not actor:
            return StateResult(False, "REJECTED", key, reason="a writer identity is required")

        if secret_key_name(key):
            return StateResult(False, "REJECTED", key, reason="credential-like key names are not stored in shared state")

        if looks_like_secret(value):
            return StateResult(False, "REJECTED", key, reason="value looks like a credential; it is not stored in shared state")

        try:
            size = len(json.dumps(value, default=str))
        except Exception:
            return StateResult(False, "REJECTED", key, reason="value is not serialisable")

        if size > MAX_VALUE_BYTES:
            return StateResult(False, "REJECTED", key, reason=f"value too large ({size} bytes; limit {MAX_VALUE_BYTES})")

        policy = self._policy.lookup(key)

        with _GLOBAL_LOCK:
            if key == META_KEY:
                return StateResult(False, "DENIED", key, reason="the governance record cannot be written directly")

            if policy is not None:
                if actor not in policy.writers:
                    conflict_id = self._conflict(key, "OWNERSHIP_VIOLATION", actor, f"{actor} may not write {key}; owner is {policy.owner}", value)
                    return StateResult(False, "DENIED", key, conflict_id=conflict_id, owner=policy.owner,
                                       reason=f"{Failure.UNAUTHORIZED}: '{key}' is owned by {policy.owner}")

                if policy.validator is not None:
                    problem = policy.validator(value)

                    if problem:
                        return StateResult(False, "REJECTED", key, owner=policy.owner, reason=f"validation failed: {problem}")

            entry = self._meta["keys"].get(key)
            current_version = entry["version"] if entry else 0

            # Out-of-band changes to a key we govern
            if entry is not None:
                live_hash = stable_hash(self._state.get(key))

                if live_hash != entry["hash"]:
                    self._conflict(key, "EXTERNAL_MODIFICATION", "UNKNOWN",
                                   "the value changed without going through the governed write path")
                    entry["hash"] = live_hash

            if expected_version is not None and expected_version != current_version:
                conflict_id = self._conflict(key, "STALE_WRITE", actor,
                                             f"expected version {expected_version} but current is {current_version}", value)
                return StateResult(False, "CONFLICT", key, version=current_version, conflict_id=conflict_id,
                                   owner=policy.owner if policy else None,
                                   reason="the value changed since it was read; the write was NOT applied and is preserved as a conflict")

            new_hash = stable_hash(value)

            if entry is not None and entry["hash"] == new_hash:
                return StateResult(True, "UNCHANGED", key, version=current_version, owner=policy.owner if policy else None)

            self._state.set(key, value)
            version = current_version + 1
            prov = Provenance.from_any(provenance, default_kind="brain")

            if prov.source in ("", "unknown"):
                prov.source = actor

            effective_ttl = ttl_s if ttl_s is not None else (policy.ttl_s if policy else None)

            self._meta["keys"][key] = {
                "version": version, "hash": new_hash, "writer": actor, "at": iso(), "ttl_s": effective_ttl,
                "owner": policy.owner if policy else actor, "provenance": prov.to_dict(),
            }
            self._history(key, "write", actor, version)

        self._emit("state.updated", {"key": key, "version": version, "writer": actor})
        return StateResult(True, "WRITTEN", key, version=version, owner=policy.owner if policy else actor, provenance=prov.to_dict())

    def read(self, key: str, *, reader: str = "", max_age_s: Optional[float] = None, default: Any = None) -> StateResult:
        key = str(key)
        who = str(reader or "").strip().upper()
        policy = self._policy.lookup(key)

        if policy is not None and policy.readers is not None and who not in policy.readers and who != policy.owner:
            return StateResult(False, "DENIED", key, owner=policy.owner, reason=f"{Failure.UNAUTHORIZED}: '{reader}' may not read '{key}'")

        with _GLOBAL_LOCK:
            entry = self._meta["keys"].get(key)

        value = self._state.get(key, default)

        if entry is None:
            return StateResult(value is not default or key in self._state.shared, "UNGOVERNED" if key in self._state.shared else "NOT_FOUND",
                               key, value=value, reason="not governed: no version, owner or provenance is recorded for this key")

        age = age_seconds(entry["at"])
        limit = max_age_s if max_age_s is not None else entry.get("ttl_s")
        stale = bool(limit is not None and age is not None and age > limit)
        modified = stable_hash(value) != entry["hash"]

        return StateResult(True, "STALE" if stale else ("MODIFIED" if modified else "OK"), key, version=entry["version"], value=value,
                           age_s=round(age, 3) if age is not None else None, stale=stale, owner=entry.get("owner"),
                           provenance=entry.get("provenance"),
                           reason="changed outside the governed write path" if modified else ("older than its freshness limit" if stale else None))

    # ------------------------------------------------------------------
    def audit(self, owned_prefixes: Sequence[str] = ("cognitive_",)) -> List[Dict[str, Any]]:
        """Report governed keys whose live value no longer matches what was written."""

        found: List[Dict[str, Any]] = []

        with _GLOBAL_LOCK:
            for key, entry in list(self._meta["keys"].items()):
                live = self._state.get(key)

                if stable_hash(live) != entry["hash"]:
                    if any(key.startswith(prefix) for prefix in owned_prefixes):
                        conflict_id = self._conflict(key, "EXTERNAL_MODIFICATION", "UNKNOWN",
                                                     "a key this system owns was changed behind its back")
                    else:
                        conflict_id = None

                    found.append({"key": key, "expected_version": entry["version"], "conflict_id": conflict_id})
                    entry["hash"] = stable_hash(live)

        return found

    def conflicts(self, unresolved_only: bool = True) -> List[Dict[str, Any]]:
        with _GLOBAL_LOCK:
            return [dict(c) for c in self._meta["conflicts"] if not (unresolved_only and c["resolved"])]

    def resolve(self, conflict_id: str, *, by: str, resolution: str) -> bool:
        with _GLOBAL_LOCK:
            for conflict in self._meta["conflicts"]:
                if conflict["id"] == conflict_id and not conflict["resolved"]:
                    conflict.update({"resolved": True, "resolved_by": str(by), "resolution": clip(resolution, 200), "resolved_at": iso()})
                    return True

        return False

    def history(self, key: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        with _GLOBAL_LOCK:
            rows = [dict(r) for r in self._meta["history"] if key is None or r["key"] == key]

        return rows[-max(1, int(limit)):]

    def governed_keys(self) -> Dict[str, Dict[str, Any]]:
        with _GLOBAL_LOCK:
            return {k: {kk: vv for kk, vv in v.items() if kk != "hash"} for k, v in self._meta["keys"].items()}

    # ------------------------------------------------------------------
    def snapshot(self, label: str = "") -> Optional[str]:
        """Capture the governed keys. Returns None if too large to hold safely."""

        with _GLOBAL_LOCK:
            values = {key: copy.deepcopy(self._state.get(key)) for key in self._meta["keys"]}

            try:
                if len(json.dumps(values, default=str)) > MAX_SNAPSHOT_BYTES:
                    return None
            except Exception:
                return None

            snapshot_id = new_id("snp")
            self._meta["snapshots"][snapshot_id] = {
                "label": clip(label, 80), "at": iso(), "values": values,
                "versions": {k: v["version"] for k, v in self._meta["keys"].items()},
            }

            while len(self._meta["snapshots"]) > MAX_SNAPSHOTS:
                oldest = next(iter(self._meta["snapshots"]))
                del self._meta["snapshots"][oldest]

            return snapshot_id

    def restore(self, snapshot_id: str, *, by: str) -> StateResult:
        """Put back exactly what existed. Keys created since are REMOVED, not set to None."""

        with _GLOBAL_LOCK:
            snap = self._meta["snapshots"].get(snapshot_id)

            if snap is None:
                return StateResult(False, "NOT_FOUND", snapshot_id, reason="no such snapshot")

            removed = restored = 0

            for key in list(self._meta["keys"]):
                if key not in snap["values"]:
                    self._state.delete(key)
                    del self._meta["keys"][key]
                    self._history(key, "removed_by_restore", str(by).upper(), 0)
                    removed += 1

            for key, value in snap["values"].items():
                self._state.set(key, copy.deepcopy(value))
                entry = self._meta["keys"].get(key) or {"owner": (self._policy.lookup(key).owner if self._policy.lookup(key) else str(by).upper())}
                version = (entry.get("version", 0) or 0) + 1
                entry.update({"version": version, "hash": stable_hash(value), "writer": str(by).upper(), "at": iso(),
                              "ttl_s": entry.get("ttl_s"), "provenance": {"source": "restore", "kind": "system"}})
                self._meta["keys"][key] = entry
                self._history(key, "restored", str(by).upper(), version, snap["label"])
                restored += 1

        self._emit("state.restored", {"snapshot_id": snapshot_id, "restored": restored, "removed": removed})
        return StateResult(True, "WRITTEN", snapshot_id, reason=f"restored {restored} key(s), removed {removed}")

    # ------------------------------------------------------------------
    def derive(self, name: str, sources: Sequence[str], builder: Callable[[Dict[str, Any]], Any]) -> Any:
        """
        Compute a derived view from current state. It is recorded under the
        views section, never as current state, together with the source
        versions it was built from.
        """

        values = {key: self._state.get(key) for key in sources}
        result = builder(values)

        with _GLOBAL_LOCK:
            self._meta["views"][name] = {
                "at": iso(), "sources": list(sources), "hash": stable_hash(result),
                "source_versions": {k: (self._meta["keys"].get(k) or {}).get("version") for k in sources},
            }

        return result

    def view_is_stale(self, name: str) -> bool:
        with _GLOBAL_LOCK:
            view = self._meta["views"].get(name)

            if view is None:
                return True

            return any((self._meta["keys"].get(k) or {}).get("version") != v for k, v in view["source_versions"].items())


__all__ = ["CognitiveSharedState", "StatePolicy", "KeyPolicy", "StateResult", "META_KEY"]
