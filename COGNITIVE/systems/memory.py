"""
VALE COGNITIVE — Memory System (blueprint section 3.5)

Preserves useful information across interactions and time under explicit
governance, so VALE can use relevant prior context without treating every
old statement as permanently true.

    Classes       EPISODIC  interaction history
                  DURABLE   preferences and decisions
                  TASK      task / project memory
    Metadata      provenance, writer, time, confidence, scope, sensitivity,
                  expiry and review dates on every record
    Retrieval     by relevance and context, never "include everything";
                  results say they are REMEMBERED, NOT VERIFIED
    Corrections   a correction creates a new record and marks the old one
                  SUPERSEDED. History is preserved, not overwritten.
    Conflicts     a contradicting write is stored with a conflict flag and
                  BOTH records are kept until someone resolves it
    Deletion      forget() wipes the content at once and keeps an audit
                  tombstone; purge() enforces retention
    Controlled    writes need a known writer; credentials are refused;
                  sensitive records are gated by reader

Memory is not knowledge: a remembered statement may be outdated, mistaken or
context-specific. It is weak evidence to MCVL and is never promoted to
"established" here.

Storage is pluggable. The default is in memory (lost on restart). Passing a
`JsonFileStore` (or setting VALE_COGNITIVE_MEMORY_PATH in the brain) makes it
survive restarts. A database-backed store only has to provide load()/save().

Standard library only. Thread-safe.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Protocol, Sequence

from .contracts import (
    Failure,
    Provenance,
    age_seconds,
    clamp01,
    clip,
    iso,
    looks_like_secret,
    new_id,
    overlap,
    parse_time,
    stable_hash,
    tokenize,
    utc_now,
)
from .mcvl import compare_statements

EPISODIC, DURABLE, TASK = "EPISODIC", "DURABLE", "TASK"
CLASSES = (EPISODIC, DURABLE, TASK)

PUBLIC, INTERNAL, SENSITIVE = "PUBLIC", "INTERNAL", "SENSITIVE"
SENSITIVITY_ORDER = (PUBLIC, INTERNAL, SENSITIVE)

ACTIVE, SUPERSEDED, EXPIRED, FORGOTTEN, CONFLICTED = "ACTIVE", "SUPERSEDED", "EXPIRED", "FORGOTTEN", "CONFLICTED"

_HALF_LIFE_DAYS = {EPISODIC: 14.0, DURABLE: 365.0, TASK: 30.0}

DEFAULT_WRITERS = frozenset({
    "COGNITIVE", "UNITY", "HEROIC", "ALPHA", "LEGEND", "MARCO", "FEELINGS", "FEELING",
    "SUPERVISOR", "DRIVER", "USER", "SYSTEM", "OPERATOR",
})

MAX_CONTENT_CHARS = 8000


# ---------------------------------------------------------------------------
# Records and results
# ---------------------------------------------------------------------------

@dataclass
class MemoryRecord:
    content: str
    memory_class: str
    writer: str
    provenance: Provenance
    id: str = field(default_factory=lambda: new_id("mem"))
    subject: str = ""
    scope: str = "global"
    confidence: float = 0.5
    sensitivity: str = INTERNAL
    tags: List[str] = field(default_factory=list)
    created_at: str = field(default_factory=iso)
    updated_at: str = field(default_factory=iso)
    expires_at: Optional[str] = None
    review_at: Optional[str] = None
    status: str = ACTIVE
    supersedes: Optional[str] = None
    superseded_by: Optional[str] = None
    conflicts_with: List[str] = field(default_factory=list)
    reinforced: int = 0
    access_count: int = 0
    last_accessed: Optional[str] = None
    content_hash: str = ""
    history: List[Dict[str, Any]] = field(default_factory=list)
    pinned: bool = False

    def to_dict(self, include_content: bool = True) -> Dict[str, Any]:
        return {
            "id": self.id,
            "memory_class": self.memory_class,
            "content": self.content if include_content else "",
            "subject": self.subject,
            "scope": self.scope,
            "writer": self.writer,
            "provenance": self.provenance.to_dict(),
            "confidence": self.confidence,
            "sensitivity": self.sensitivity,
            "tags": list(self.tags),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "expires_at": self.expires_at,
            "review_at": self.review_at,
            "status": self.status,
            "supersedes": self.supersedes,
            "superseded_by": self.superseded_by,
            "conflicts_with": list(self.conflicts_with),
            "reinforced": self.reinforced,
            "access_count": self.access_count,
            "last_accessed": self.last_accessed,
            "content_hash": self.content_hash,
            "history": list(self.history),
            "pinned": self.pinned,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "MemoryRecord":
        return cls(
            content=str(data.get("content", "")),
            memory_class=str(data.get("memory_class", EPISODIC)),
            writer=str(data.get("writer", "SYSTEM")),
            provenance=Provenance.from_any(data.get("provenance")),
            id=str(data.get("id") or new_id("mem")),
            subject=str(data.get("subject", "")),
            scope=str(data.get("scope", "global")),
            confidence=clamp01(data.get("confidence", 0.5), 0.5),
            sensitivity=str(data.get("sensitivity", INTERNAL)),
            tags=[str(t) for t in list(data.get("tags") or [])],
            created_at=str(data.get("created_at") or iso()),
            updated_at=str(data.get("updated_at") or iso()),
            expires_at=data.get("expires_at"),
            review_at=data.get("review_at"),
            status=str(data.get("status", ACTIVE)),
            supersedes=data.get("supersedes"),
            superseded_by=data.get("superseded_by"),
            conflicts_with=[str(i) for i in list(data.get("conflicts_with") or [])],
            reinforced=int(data.get("reinforced", 0) or 0),
            access_count=int(data.get("access_count", 0) or 0),
            last_accessed=data.get("last_accessed"),
            content_hash=str(data.get("content_hash", "")),
            history=list(data.get("history") or []),
            pinned=bool(data.get("pinned", False)),
        )


@dataclass
class MemoryResult:
    ok: bool
    status: str                      # STORED | REINFORCED | STORED_WITH_CONFLICT | CORRECTED | FORGOTTEN | REJECTED | NOT_FOUND
    record_id: Optional[str] = None
    conflicts: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    reason: Optional[str] = None
    evicted: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status,
            "record_id": self.record_id,
            "conflicts": list(self.conflicts),
            "warnings": list(self.warnings),
            "reason": self.reason,
            "evicted": self.evicted,
        }


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

class MemoryStore(Protocol):
    def load(self) -> List[Dict[str, Any]]: ...
    def save(self, records: List[Dict[str, Any]]) -> None: ...


class JsonFileStore:
    """Atomic JSON persistence. Survives restarts if the path is on a persistent disk."""

    def __init__(self, path: str) -> None:
        self.path = path

    def load(self) -> List[Dict[str, Any]]:
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)

            return list(data.get("records", [])) if isinstance(data, dict) else []
        except FileNotFoundError:
            return []

    def save(self, records: List[Dict[str, Any]]) -> None:
        directory = os.path.dirname(os.path.abspath(self.path)) or "."
        os.makedirs(directory, exist_ok=True)
        handle, temp = tempfile.mkstemp(prefix=".mem_", suffix=".tmp", dir=directory)

        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump({"saved_at": iso(), "records": records}, out, ensure_ascii=False)

            os.replace(temp, self.path)
        except Exception:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise


# ---------------------------------------------------------------------------
# Memory system
# ---------------------------------------------------------------------------

class MemorySystem:
    def __init__(
        self,
        store: Optional[MemoryStore] = None,
        *,
        autosave: bool = False,
        max_records: int = 5000,
        retention_days: float = 30.0,
        durable_min_confidence: float = 0.5,
        bus: Any = None,
        writers: Optional[Iterable[str]] = None,
        sensitive_readers: Optional[Iterable[str]] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._records: Dict[str, MemoryRecord] = {}
        self._store = store
        self.autosave = autosave
        self.max_records = max(10, int(max_records))
        self.retention_days = float(retention_days)
        self.durable_min_confidence = float(durable_min_confidence)
        self._bus = bus
        self._writers = {str(w).upper() for w in (writers or DEFAULT_WRITERS)}
        self._sensitive_readers = {str(r).upper() for r in (sensitive_readers or {"COGNITIVE", "USER", "OPERATOR"})}
        self._stats = {"writes": 0, "rejected": 0, "reinforced": 0, "corrections": 0, "forgotten": 0,
                       "conflicts": 0, "recalls": 0, "evicted": 0, "purged": 0, "save_errors": 0}
        self.last_save_error: Optional[str] = None

        if store is not None:
            try:
                for row in store.load():
                    record = MemoryRecord.from_dict(row)
                    self._records[record.id] = record
            except Exception as exc:
                self.last_save_error = f"load failed: {type(exc).__name__}: {clip(exc, 120)}"

    # ------------------------------------------------------------------
    # Governance
    # ------------------------------------------------------------------

    def allow_writer(self, name: str) -> None:
        with self._lock:
            self._writers.add(str(name).upper())

    def _emit(self, event_type: str, payload: Dict[str, Any], record: Optional[MemoryRecord] = None) -> None:
        """Operational notification. Carries ids only, never memory content."""

        if self._bus is None:
            return

        try:
            self._bus.publish(event_type, payload, source="COGNITIVE.MEMORY")
        except Exception:
            pass

    def _persist(self) -> None:
        if self._store is None or not self.autosave:
            return

        self.save()

    def save(self) -> bool:
        if self._store is None:
            return False

        try:
            with self._lock:
                rows = [record.to_dict() for record in self._records.values()]

            self._store.save(rows)
            self.last_save_error = None
            return True
        except Exception as exc:
            self._stats["save_errors"] += 1
            self.last_save_error = f"{type(exc).__name__}: {clip(exc, 120)}"
            return False

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def remember(
        self,
        content: str,
        *,
        memory_class: str = EPISODIC,
        writer: str,
        provenance: Any = None,
        confidence: float = 0.5,
        scope: str = "global",
        subject: str = "",
        sensitivity: str = INTERNAL,
        tags: Sequence[str] = (),
        ttl_s: Optional[float] = None,
        review_after_s: Optional[float] = None,
        pinned: bool = False,
    ) -> MemoryResult:
        """Store one memory. Never raises; returns what happened."""

        try:
            return self._remember(
                content, memory_class, writer, provenance, confidence, scope, subject,
                sensitivity, tags, ttl_s, review_after_s, pinned,
            )
        except Exception as exc:
            self._stats["rejected"] += 1
            return MemoryResult(False, "REJECTED", reason=f"{Failure.INVALID}: {type(exc).__name__}: {clip(exc, 120)}")

    def _reject(self, reason: str) -> MemoryResult:
        with self._lock:
            self._stats["rejected"] += 1

        return MemoryResult(False, "REJECTED", reason=reason)

    def _remember(self, content, memory_class, writer, provenance, confidence, scope, subject,
                  sensitivity, tags, ttl_s, review_after_s, pinned) -> MemoryResult:
        memory_class = str(memory_class).upper()
        writer_name = str(writer or "").strip().upper()
        text = str(content if content is not None else "").strip()

        if memory_class not in CLASSES:
            return self._reject(f"unknown memory class '{memory_class}' (use {', '.join(CLASSES)})")

        if not writer_name:
            return self._reject("a writer identity is required")

        if writer_name not in self._writers:
            return self._reject(f"{Failure.UNAUTHORIZED}: '{writer}' is not an approved memory writer")

        if not text:
            return self._reject("memory content is empty")

        if len(text) > MAX_CONTENT_CHARS:
            return self._reject(f"content too large ({len(text)} chars; limit {MAX_CONTENT_CHARS})")

        secret = looks_like_secret(text) or looks_like_secret(subject)

        if secret:
            return self._reject(f"content looks like a credential ({secret}); credentials are never stored")

        sensitivity = str(sensitivity).upper()

        if sensitivity not in SENSITIVITY_ORDER:
            return self._reject(f"unknown sensitivity '{sensitivity}'")

        confidence = clamp01(confidence, 0.5)
        warnings: List[str] = []

        if memory_class == DURABLE and confidence < self.durable_min_confidence:
            return self._reject(
                f"confidence {round(confidence, 2)} is too low for DURABLE memory "
                f"(minimum {self.durable_min_confidence}); store it as EPISODIC instead"
            )

        prov = Provenance.from_any(Provenance.from_any(provenance, default_kind="brain").to_dict(), default_kind="brain")

        if prov.source in ("", "unknown"):
            prov.source = writer_name
            warnings.append("provenance was missing; the writer was recorded as the source")

        if not prov.retrieved_at:
            prov.retrieved_at = iso()

        now = utc_now()
        subject_key = str(subject or "").strip().lower()
        content_hash = stable_hash([memory_class, scope, text.lower()])

        with self._lock:
            # Same content already remembered in the same scope: reinforce it.
            for existing in self._records.values():
                if existing.status in (ACTIVE, CONFLICTED) and existing.content_hash == content_hash:
                    existing.reinforced += 1
                    existing.updated_at = iso(now)
                    existing.confidence = max(existing.confidence, confidence)
                    self._stats["reinforced"] += 1
                    self._persist()
                    return MemoryResult(True, "REINFORCED", existing.id, warnings=warnings)

            record = MemoryRecord(
                content=text, memory_class=memory_class, writer=writer_name, provenance=prov,
                subject=subject_key, scope=str(scope), confidence=confidence, sensitivity=sensitivity,
                tags=[str(t).lower()[:40] for t in list(tags)[:12]], content_hash=content_hash,
                expires_at=iso(now + timedelta(seconds=float(ttl_s))) if ttl_s else None,
                review_at=iso(now + timedelta(seconds=float(review_after_s))) if review_after_s else None,
                pinned=bool(pinned),
            )

            # Conflict: same subject and scope, different content, from the same class
            conflicts: List[str] = []

            if subject_key:
                for existing in self._records.values():
                    if (existing.status in (ACTIVE, CONFLICTED) and existing.subject == subject_key
                            and existing.scope == record.scope and existing.memory_class == memory_class
                            and existing.content_hash != content_hash):
                        conflicts.append(existing.id)

            evicted = self._make_room(1)

            if len(self._records) >= self.max_records:
                return self._reject(f"{Failure.BLOCKED}: MEMORY_FULL: no room, and nothing is safe to evict")

            self._records[record.id] = record
            self._stats["writes"] += 1

            if conflicts:
                record.status = CONFLICTED
                record.conflicts_with = list(conflicts)

                for other_id in conflicts:
                    other = self._records[other_id]
                    other.status = CONFLICTED

                    if record.id not in other.conflicts_with:
                        other.conflicts_with.append(record.id)

                self._stats["conflicts"] += 1

            self._persist()

        self._emit("memory.written", {"record_id": record.id, "memory_class": memory_class, "scope": record.scope,
                                      "conflicts": len(conflicts)})

        if conflicts:
            self._emit("memory.conflict", {"record_id": record.id, "conflicts_with": conflicts})
            warnings.append("this contradicts an existing memory about the same subject; both are kept until resolved")

            return MemoryResult(True, "STORED_WITH_CONFLICT", record.id, conflicts=conflicts, warnings=warnings, evicted=evicted)

        return MemoryResult(True, "STORED", record.id, warnings=warnings, evicted=evicted)

    def _make_room(self, needed: int) -> int:
        """Evict only low-value, unpinned EPISODIC records. DURABLE is never auto-evicted."""

        evicted = 0

        while len(self._records) + needed > self.max_records:
            candidates = [
                record for record in self._records.values()
                if record.memory_class == EPISODIC and not record.pinned
                and record.status in (EXPIRED, FORGOTTEN, SUPERSEDED, ACTIVE)
            ]

            if not candidates:
                break

            rank = {FORGOTTEN: 0, EXPIRED: 1, SUPERSEDED: 2, ACTIVE: 3}
            victim = min(candidates, key=lambda r: (rank[r.status], r.confidence, r.updated_at))
            del self._records[victim.id]
            evicted += 1
            self._stats["evicted"] += 1

        return evicted

    # ------------------------------------------------------------------
    # Correct, resolve, forget
    # ------------------------------------------------------------------

    def correct(
        self,
        record_id: str,
        new_content: str,
        *,
        by: str,
        reason: str,
        provenance: Any = None,
        confidence: Optional[float] = None,
    ) -> MemoryResult:
        """Replace a memory by superseding it. The old record is kept, marked SUPERSEDED."""

        with self._lock:
            old = self._records.get(record_id)

            if old is None or old.status in (FORGOTTEN,):
                return MemoryResult(False, "NOT_FOUND", reason="no such memory")

            if str(by or "").strip().upper() not in self._writers:
                return MemoryResult(False, "REJECTED", reason=f"{Failure.UNAUTHORIZED}: '{by}' may not correct memory")

            new = self.remember(
                new_content, memory_class=old.memory_class, writer=by, provenance=provenance or old.provenance,
                confidence=old.confidence if confidence is None else confidence, scope=old.scope,
                subject="", sensitivity=old.sensitivity, tags=old.tags, pinned=old.pinned,
            )

            if not new.ok or not new.record_id:
                return new

            fresh = self._records[new.record_id]
            fresh.subject = old.subject
            fresh.supersedes = old.id
            old.superseded_by = fresh.id
            old.status = SUPERSEDED
            old.updated_at = iso()
            old.history.append({"at": iso(), "by": str(by), "reason": clip(reason, 200), "event": "superseded"})
            fresh.history.append({"at": iso(), "by": str(by), "reason": clip(reason, 200), "event": "corrects", "from": old.id})

            for other_id in list(old.conflicts_with):
                other = self._records.get(other_id)

                if other is not None:
                    other.conflicts_with = [i for i in other.conflicts_with if i != old.id]

                    if not other.conflicts_with and other.status == CONFLICTED:
                        other.status = ACTIVE

            self._stats["corrections"] += 1
            self._persist()

        self._emit("memory.corrected", {"record_id": fresh.id, "supersedes": old.id})
        return MemoryResult(True, "CORRECTED", fresh.id, warnings=new.warnings)

    def resolve_conflict(self, keep_id: str, *, by: str, reason: str) -> MemoryResult:
        """Keep one record of a conflict; the others become SUPERSEDED (still on file)."""

        with self._lock:
            keep = self._records.get(keep_id)

            if keep is None or keep.status != CONFLICTED:
                return MemoryResult(False, "NOT_FOUND", reason="that memory is not in an open conflict")

            if str(by or "").strip().upper() not in self._writers:
                return MemoryResult(False, "REJECTED", reason=f"{Failure.UNAUTHORIZED}: '{by}' may not resolve conflicts")

            for other_id in list(keep.conflicts_with):
                other = self._records.get(other_id)

                if other is not None:
                    other.status = SUPERSEDED
                    other.superseded_by = keep.id
                    other.history.append({"at": iso(), "by": str(by), "reason": clip(reason, 200), "event": "conflict_resolved_against"})

            keep.conflicts_with = []
            keep.status = ACTIVE
            keep.history.append({"at": iso(), "by": str(by), "reason": clip(reason, 200), "event": "conflict_resolved_for"})
            self._persist()

        return MemoryResult(True, "STORED", keep.id)

    def forget(self, record_id: str, *, by: str, reason: str) -> MemoryResult:
        """Wipe the content now; keep a tombstone (who, when, why) for audit."""

        with self._lock:
            record = self._records.get(record_id)

            if record is None:
                return MemoryResult(False, "NOT_FOUND", reason="no such memory")

            if str(by or "").strip().upper() not in self._writers:
                return MemoryResult(False, "REJECTED", reason=f"{Failure.UNAUTHORIZED}: '{by}' may not delete memory")

            record.content = "[forgotten]"
            record.tags = []
            record.status = FORGOTTEN
            record.updated_at = iso()
            record.history.append({"at": iso(), "by": str(by), "reason": clip(reason, 200), "event": "forgotten"})
            self._stats["forgotten"] += 1
            self._persist()

        self._emit("memory.forgotten", {"record_id": record_id})
        return MemoryResult(True, "FORGOTTEN", record_id)

    def sweep(self, now: Optional[datetime] = None) -> Dict[str, int]:
        """Mark expired records, and purge tombstones past retention."""

        moment = now or utc_now()
        expired = purged = 0
        cutoff = moment - timedelta(days=self.retention_days)

        with self._lock:
            for record in list(self._records.values()):
                if record.status in (ACTIVE, CONFLICTED) and record.expires_at:
                    when = parse_time(record.expires_at)

                    if when and when <= moment:
                        record.status = EXPIRED
                        record.updated_at = iso(moment)
                        expired += 1

                if record.status in (EXPIRED, FORGOTTEN, SUPERSEDED) and not record.pinned:
                    changed = parse_time(record.updated_at)

                    if changed and changed <= cutoff and record.status != SUPERSEDED:
                        del self._records[record.id]
                        purged += 1

            self._stats["purged"] += purged

            if expired or purged:
                self._persist()

        return {"expired": expired, "purged": purged}

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def recall(
        self,
        query: Optional[str] = None,
        *,
        memory_class: Optional[str] = None,
        scope: Optional[str] = None,
        subject: Optional[str] = None,
        limit: int = 5,
        min_relevance: float = 0.12,
        include_inactive: bool = False,
        reader: Optional[str] = None,
        include_sensitive: bool = False,
        now: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """
        Retrieve by relevance and context. Returns at most `limit` records,
        each flagged as remembered-not-verified, with freshness and conflict
        information. Reading is recorded (access count, last accessed).
        """

        moment = now or utc_now()
        reader_name = str(reader or "").strip().upper()
        query_tokens = tokenize(query) if query else []
        subject_key = str(subject).strip().lower() if subject else ""
        wanted_class = str(memory_class).upper() if memory_class else None
        results: List[Dict[str, Any]] = []

        self.sweep(moment)

        with self._lock:
            self._stats["recalls"] += 1

            for record in self._records.values():
                if record.status == FORGOTTEN:
                    continue

                if record.status in (SUPERSEDED, EXPIRED) and not include_inactive:
                    continue

                if wanted_class and record.memory_class != wanted_class:
                    continue

                if scope and record.scope not in (scope, "global"):
                    continue

                if subject_key and record.subject != subject_key:
                    continue

                if record.sensitivity == SENSITIVE and not (include_sensitive and reader_name in self._sensitive_readers):
                    continue

                if query_tokens:
                    pool = tokenize(record.content) + tokenize(record.subject) + list(record.tags)
                    relevance = overlap(query_tokens, pool)

                    # containment helps short queries match long records
                    contained = len(set(query_tokens) & set(pool)) / max(1, len(set(query_tokens)))
                    relevance = max(relevance, 0.8 * contained)

                    if relevance < min_relevance:
                        continue
                else:
                    relevance = 1.0

                age_days = (age_seconds(record.updated_at, moment) or 0.0) / 86400.0
                recency = math.exp(-age_days * math.log(2) / _HALF_LIFE_DAYS.get(record.memory_class, 30.0))
                score = relevance * (0.6 + 0.2 * record.confidence + 0.2 * recency)

                review_due = bool(record.review_at and (parse_time(record.review_at) or moment) <= moment)

                item = record.to_dict()
                item.update({
                    "relevance": round(relevance, 3),
                    "score": round(score, 3),
                    "age_s": round(age_days * 86400.0),
                    "conflicted": record.status == CONFLICTED,
                    "review_due": review_due,
                    "epistemic_status": "REMEMBERED_NOT_VERIFIED",
                    "note": "a remembered statement may be outdated, mistaken or context-specific",
                })
                results.append(item)

            results.sort(key=lambda row: row["updated_at"], reverse=True)      # newest first on ties
            results.sort(key=lambda row: -row["score"])
            results = results[: max(1, int(limit))]

            for row in results:
                record = self._records[row["id"]]
                record.access_count += 1
                record.last_accessed = iso(moment)

        return results

    def get(self, record_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            record = self._records.get(record_id)
            return record.to_dict() if record else None

    def lineage(self, record_id: str) -> List[Dict[str, Any]]:
        """The correction chain for a record, oldest first."""

        with self._lock:
            chain: List[MemoryRecord] = []
            current = self._records.get(record_id)
            seen = set()

            while current is not None and current.id not in seen:
                seen.add(current.id)
                chain.append(current)
                current = self._records.get(current.supersedes or "")

            chain.reverse()
            nxt = self._records.get(chain[-1].superseded_by or "") if chain else None

            while nxt is not None and nxt.id not in seen:
                seen.add(nxt.id)
                chain.append(nxt)
                nxt = self._records.get(nxt.superseded_by or "")

            return [record.to_dict() for record in chain]

    def conflicts(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [record.to_dict() for record in self._records.values() if record.status == CONFLICTED]

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            by_class: Dict[str, int] = {}
            by_status: Dict[str, int] = {}

            for record in self._records.values():
                by_class[record.memory_class] = by_class.get(record.memory_class, 0) + 1
                by_status[record.status] = by_status.get(record.status, 0) + 1

            return {
                **self._stats,
                "records": len(self._records),
                "by_class": by_class,
                "by_status": by_status,
                "persistent": self._store is not None,
                "autosave": self.autosave,
                "capacity": self.max_records,
                "last_save_error": self.last_save_error,
            }


__all__ = [
    "MemorySystem", "MemoryRecord", "MemoryResult", "JsonFileStore", "MemoryStore",
    "EPISODIC", "DURABLE", "TASK", "CLASSES", "PUBLIC", "INTERNAL", "SENSITIVE",
    "ACTIVE", "SUPERSEDED", "EXPIRED", "FORGOTTEN", "CONFLICTED",
]
