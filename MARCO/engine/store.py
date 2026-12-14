"""
VALE MARCO - Analysis Store

File:
    MARCO/engine/store.py

Purpose:
    Keep the most recent analyses (the contract MARCO produced and the ledger
    behind it) so that a later command - ``explain``, ``record_verification``,
    ``critique`` - can find them. It is a bounded LRU held in memory:

    * at most ``capacity`` analyses; the least recently used is dropped first;
    * each record is size-capped; an oversize record is trimmed (bulky,
      re-derivable sections first) and says what was trimmed - the ledger is
      kept as long as it fits, because verification needs it;
    * ``get`` returns a COPY, so a caller cannot change what is stored;
    * nothing is written to disk.

``reset()`` of the brain clears this store; it never touches the knowledge store.
"""

from __future__ import annotations

import copy
import json
import threading
from collections import OrderedDict
from typing import Any, Dict, List, Optional

from .models import jsonable

DEFAULT_CAPACITY = 50
MAX_RECORD_BYTES = 400_000
TRIM_ORDER = ("evidence", "world", "relationships", "timeline", "patterns", "alternatives", "sources")


def _size(obj: Any) -> int:
    try:
        return len(json.dumps(obj, ensure_ascii=False, default=str))
    except (TypeError, ValueError):
        return MAX_RECORD_BYTES + 1


class AnalysisStore:
    VERSION = "1.0.0"

    def __init__(self, capacity: int = DEFAULT_CAPACITY, max_record_bytes: int = MAX_RECORD_BYTES) -> None:
        self._capacity = max(1, int(capacity))
        self._max_bytes = max(10_000, int(max_record_bytes))
        self._records: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._lock = threading.RLock()
        self.evicted = 0
        self.trimmed = 0

    def put(self, analysis_id: str, record: Dict[str, Any]) -> Dict[str, Any]:
        key = str(analysis_id or "").strip()
        if not key:
            raise ValueError("an analysis needs an id")
        rec = copy.deepcopy(jsonable(record, max_items=2000, max_str=2000))
        notes: List[str] = []
        contract = rec.get("contract")
        if _size(rec) > self._max_bytes and isinstance(contract, dict):
            for part in TRIM_ORDER:
                if part in contract:
                    contract.pop(part, None)
                    notes.append(part)
                    if _size(rec) <= self._max_bytes:
                        break
        if _size(rec) > self._max_bytes:
            rec.pop("ledger", None)
            notes.append("ledger")
            rec["ledger_available"] = False
        if notes:
            rec["trimmed"] = notes
        with self._lock:
            if notes:
                self.trimmed += 1
            self._records.pop(key, None)
            self._records[key] = rec
            while len(self._records) > self._capacity:
                self._records.popitem(last=False)
                self.evicted += 1
        return {"analysis_id": key, "trimmed": notes, "bytes": _size(rec)}

    def get(self, analysis_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            rec = self._records.get(str(analysis_id or ""))
            if rec is None:
                return None
            self._records.move_to_end(str(analysis_id))
            return copy.deepcopy(rec)

    def latest(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            if not self._records:
                return None
            return copy.deepcopy(next(reversed(self._records.values())))

    def update(self, analysis_id: str, **fields: Any) -> bool:
        with self._lock:
            rec = self._records.get(str(analysis_id or ""))
            if rec is None:
                return False
            rec.update(copy.deepcopy(jsonable(fields, max_items=2000, max_str=2000)))
            self._records.move_to_end(str(analysis_id))
            return True

    def ids(self) -> List[str]:
        with self._lock:
            return list(self._records)

    def __len__(self) -> int:
        with self._lock:
            return len(self._records)

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            return {"stored": len(self._records), "capacity": self._capacity, "evicted": self.evicted, "trimmed": self.trimmed,
                    "max_record_bytes": self._max_bytes, "persistence": "off (memory only)"}

    def clear(self) -> int:
        with self._lock:
            n = len(self._records)
            self._records.clear()
            return n


__all__ = ["AnalysisStore", "DEFAULT_CAPACITY", "MAX_RECORD_BYTES"]
