"""
VALE ALPHA - Cache Manager

File:
    ALPHA/runtime/cache.py

Purpose:
    Let ALPHA reuse prior work ONLY when that reuse is provably valid for
    the current situation (ALPHA spec, section 3.9).

Rules enforced:
    * every entry carries a freshness class, a creation time, a source
      version, the context it was computed in, and provenance;
    * TIME_SENSITIVE entries are NEVER reused - unless the caller explicitly
      states a ``max_age_seconds`` the data still satisfies. Stale market
      data can therefore never be passed off as current;
    * an entry computed in a different context, or against a different
      source version, is a MISS - never a silent hit;
    * expired entries are removed, not returned;
    * when validity is uncertain the answer is "miss" (recompute / refetch);
    * every outcome is counted (hits, misses, stale rejections, expirations,
      invalidations, evictions) so effectiveness is measured, not assumed.

What it caches in ALPHA today:
    the structural ANALYSIS of a plan (layers, critical path, verification
    plan), keyed by the plan's content signature and the capability
    registry signature. That analysis is a pure function of those inputs,
    so reusing it is safe; it is never used for time-sensitive task output.
"""

from __future__ import annotations

import copy
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from time import monotonic
from typing import Any, Callable, Dict, Iterable, Optional, Tuple


class Freshness:
    STABLE = "STABLE"                # slow-changing facts / pure derivations
    SESSION = "SESSION"              # valid within one session / context
    TIME_SENSITIVE = "TIME_SENSITIVE"  # goes stale: market data, "current" facts
    VOLATILE = "VOLATILE"            # valid only for moments


DEFAULT_TTL_SECONDS: Dict[str, float] = {
    Freshness.STABLE: 3600.0,
    Freshness.SESSION: 300.0,
    Freshness.TIME_SENSITIVE: 0.0,   # no TTL: reusable only with an explicit max_age
    Freshness.VOLATILE: 5.0,
}


@dataclass
class CacheEntry:
    key: str
    value: Any
    freshness: str
    created_mono: float
    created_at: str
    ttl_seconds: float
    context_sig: str = ""
    source_version: str = ""
    provenance: Dict[str, Any] = field(default_factory=dict)
    tags: Tuple[str, ...] = ()
    hits: int = 0


@dataclass(frozen=True)
class CacheLookup:
    hit: bool
    reason: str
    value: Any = None
    age_seconds: Optional[float] = None
    freshness: Optional[str] = None
    provenance: Optional[Dict[str, Any]] = None


class CacheManager:
    """Thread-safe, bounded (LRU) cache with explicit validity rules."""

    VERSION = "1.0.0"

    def __init__(self, *, max_entries: int = 256, clock: Callable[[], float] = monotonic) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1.")
        self.max_entries = max_entries
        self._clock = clock
        self._entries: "OrderedDict[str, CacheEntry]" = OrderedDict()
        self._lock = threading.RLock()
        self._stats: Dict[str, int] = {
            "puts": 0, "hits": 0, "misses": 0, "stale_rejections": 0,
            "expirations": 0, "invalidations": 0, "evictions": 0,
        }

    # ------------------------------------------------------------------
    # WRITE
    # ------------------------------------------------------------------

    def put(
        self,
        key: str,
        value: Any,
        *,
        freshness: str = Freshness.SESSION,
        ttl_seconds: Optional[float] = None,
        context_sig: str = "",
        source_version: str = "",
        provenance: Optional[Dict[str, Any]] = None,
        tags: Iterable[str] = (),
    ) -> CacheEntry:
        if freshness not in DEFAULT_TTL_SECONDS:
            raise ValueError(f"Unknown freshness class: {freshness!r}")

        ttl = DEFAULT_TTL_SECONDS[freshness] if ttl_seconds is None else float(ttl_seconds)
        if ttl < 0:
            raise ValueError("ttl_seconds cannot be negative.")
        if freshness == Freshness.TIME_SENSITIVE:
            ttl = 0.0  # a time-sensitive entry never gets a TTL that would let it be reused blindly

        entry = CacheEntry(
            key=key,
            value=copy.deepcopy(value),
            freshness=freshness,
            created_mono=self._clock(),
            created_at=datetime.now(timezone.utc).isoformat(),
            ttl_seconds=ttl,
            context_sig=context_sig,
            source_version=source_version,
            provenance=dict(provenance or {}),
            tags=tuple(tags),
        )

        with self._lock:
            self._entries.pop(key, None)
            self._entries[key] = entry
            self._stats["puts"] += 1
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)
                self._stats["evictions"] += 1
        return entry

    # ------------------------------------------------------------------
    # READ
    # ------------------------------------------------------------------

    def get(
        self,
        key: str,
        *,
        context_sig: str = "",
        source_version: str = "",
        max_age_seconds: Optional[float] = None,
    ) -> CacheLookup:
        """
        Look up ``key``. A hit is returned ONLY if every validity rule holds.
        """

        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                self._stats["misses"] += 1
                return CacheLookup(hit=False, reason="not_cached")

            age = self._clock() - entry.created_mono

            if entry.freshness == Freshness.TIME_SENSITIVE:
                if max_age_seconds is None or age > max_age_seconds:
                    self._stats["misses"] += 1
                    self._stats["stale_rejections"] += 1
                    return CacheLookup(
                        hit=False, reason="time_sensitive_not_reused", age_seconds=age,
                        freshness=entry.freshness,
                    )
            elif entry.ttl_seconds > 0 and age > entry.ttl_seconds:
                del self._entries[key]
                self._stats["misses"] += 1
                self._stats["expirations"] += 1
                return CacheLookup(hit=False, reason="expired", age_seconds=age, freshness=entry.freshness)

            if max_age_seconds is not None and age > max_age_seconds:
                self._stats["misses"] += 1
                self._stats["stale_rejections"] += 1
                return CacheLookup(
                    hit=False, reason="older_than_requested_max_age", age_seconds=age,
                    freshness=entry.freshness,
                )

            if entry.context_sig != context_sig:
                self._stats["misses"] += 1
                self._stats["stale_rejections"] += 1
                return CacheLookup(hit=False, reason="context_mismatch", age_seconds=age, freshness=entry.freshness)

            if entry.source_version != source_version:
                del self._entries[key]
                self._stats["misses"] += 1
                self._stats["invalidations"] += 1
                return CacheLookup(hit=False, reason="source_version_changed", age_seconds=age, freshness=entry.freshness)

            entry.hits += 1
            self._entries.move_to_end(key)
            self._stats["hits"] += 1
            return CacheLookup(
                hit=True, reason="valid", value=copy.deepcopy(entry.value), age_seconds=age,
                freshness=entry.freshness,
                provenance={**entry.provenance, "created_at": entry.created_at, "source_version": entry.source_version},
            )

    # ------------------------------------------------------------------
    # INVALIDATION / MAINTENANCE
    # ------------------------------------------------------------------

    def invalidate(self, key: Optional[str] = None, *, tag: Optional[str] = None) -> int:
        """Invalidate one key, every entry with ``tag``, or (no args) everything."""

        with self._lock:
            if key is not None:
                removed = 1 if self._entries.pop(key, None) is not None else 0
            elif tag is not None:
                doomed = [k for k, e in self._entries.items() if tag in e.tags]
                for k in doomed:
                    del self._entries[k]
                removed = len(doomed)
            else:
                removed = len(self._entries)
                self._entries.clear()
            self._stats["invalidations"] += removed
            return removed

    def purge_expired(self) -> int:
        with self._lock:
            now = self._clock()
            doomed = [
                k for k, e in self._entries.items()
                if e.freshness != Freshness.TIME_SENSITIVE and e.ttl_seconds > 0 and now - e.created_mono > e.ttl_seconds
            ]
            for k in doomed:
                del self._entries[k]
            self._stats["expirations"] += len(doomed)
            return len(doomed)

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            lookups = self._stats["hits"] + self._stats["misses"]
            return {
                **self._stats,
                "entries": len(self._entries),
                "max_entries": self.max_entries,
                "lookups": lookups,
                "hit_rate": (round(self._stats["hits"] / lookups, 4) if lookups else None),
            }


__all__ = [
    "CacheEntry",
    "CacheLookup",
    "CacheManager",
    "DEFAULT_TTL_SECONDS",
    "Freshness",
]
