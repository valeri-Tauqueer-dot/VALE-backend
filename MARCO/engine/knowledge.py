"""
VALE MARCO - Knowledge Store (controlled memory)

File:
    MARCO/engine/knowledge.py

Purpose (MARCO architecture, section 3.12):
    MARCO may CONTRIBUTE knowledge candidates; it may not silently turn an
    unverified hypothesis into permanent fact. This store keeps every candidate
    with its provenance, status and history, and enforces the rules:

    * every entry starts as a CANDIDATE and is never auto-accepted;
    * ACCEPTED needs a reviewer who is not MARCO;
    * a HYPOTHESIS or SCENARIO can never be ACCEPTED without a verifier's
      CONFIRMED record (a scenario is conditional; only its assumptions can
      be confirmed, and then a person decides);
    * time-sensitive entries are TEMPORARY and expire (default 7 days);
    * every change is a new VERSION; history is kept; rollback never destroys it;
    * contradictions between entries are linked, not overwritten;
    * the store is bounded; ACCEPTED entries are never evicted automatically.

Status machine:
    CANDIDATE -> ACCEPTED | REJECTED
    ACCEPTED  -> SUPERSEDED | ROLLED_BACK | (revision -> CANDIDATE)
    ROLLED_BACK -> ACCEPTED (after a new review)

Persistence is OFF unless a path is configured; a write failure never raises.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional

from .ledger import VERDICTS, is_marco
from .models import Label, jsonable
from .question import content_terms

STATUSES = ("CANDIDATE", "ACCEPTED", "REJECTED", "SUPERSEDED", "ROLLED_BACK")
ELIGIBLE_LABELS = (Label.FACT, Label.INFERENCE, Label.HYPOTHESIS, Label.SCENARIO)
DEFAULT_TTL_DAYS = 7
MAX_ENTRIES = 500
MAX_HISTORY = 12
MAX_STATEMENT = 600
INACTIVE_PREFERRED_FOR_EVICTION = ("REJECTED", "SUPERSEDED", "ROLLED_BACK")


class KnowledgeError(ValueError):
    """A knowledge operation that breaks the rules above."""


def _norm(text: Any) -> str:
    return " ".join(str(text or "").lower().split())


def _clip(text: Any, limit: int) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 3] + "..."


class KnowledgeStore:
    VERSION = "1.0.0"

    def __init__(self, *, clock: Optional[Callable[[], datetime]] = None, max_entries: int = MAX_ENTRIES, path: Optional[str] = None,
                 ttl_days: int = DEFAULT_TTL_DAYS) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._max = max(1, int(max_entries))
        self._ttl = max(1, int(ttl_days))
        self._entries: Dict[str, Dict[str, Any]] = {}
        self._n = 0
        self._lock = threading.RLock()
        self.path = path
        self.last_io_error: Optional[str] = None
        if path:
            self.load()

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _now(self) -> datetime:
        return self._clock()

    def _stamp(self) -> str:
        return self._now().isoformat()

    def _entry(self, entry_id: str) -> Dict[str, Any]:
        entry = self._entries.get(entry_id)
        if entry is None:
            raise KnowledgeError(f"unknown knowledge entry {entry_id!r}")
        return entry

    @staticmethod
    def _reviewer(name: Any) -> str:
        who = str(name or "").strip()
        if not who:
            raise KnowledgeError("a reviewer or verifier must be named")
        if is_marco(who):
            raise KnowledgeError("MARCO cannot review or verify its own knowledge candidates")
        return who[:60]

    def is_expired(self, entry: Dict[str, Any]) -> bool:
        expires = entry.get("expires_at")
        if not expires:
            return False
        try:
            return datetime.fromisoformat(expires) < self._now()
        except ValueError:
            return False

    def is_active(self, entry: Dict[str, Any]) -> bool:
        return entry.get("status") == "ACCEPTED" and not self.is_expired(entry)

    def _make_room(self) -> None:
        if len(self._entries) < self._max:
            return
        rank = lambda e: (0 if e["status"] in INACTIVE_PREFERRED_FOR_EVICTION else (1 if self.is_expired(e) else 2), e["updated"])  # noqa: E731
        evictable = [e for e in self._entries.values() if e["status"] != "ACCEPTED"]
        if not evictable:
            raise KnowledgeError(f"the knowledge store is full of ACCEPTED entries ({self._max}); none is evicted automatically")
        victim = min(evictable, key=rank)
        del self._entries[victim["id"]]

    # ------------------------------------------------------------------
    # proposing
    # ------------------------------------------------------------------

    def propose(self, candidate: Dict[str, Any], *, analysis_id: str) -> Dict[str, Any]:
        with self._lock:
            if not isinstance(candidate, dict):
                raise KnowledgeError("a candidate must be a dict")
            label = candidate.get("label")
            if label not in ELIGIBLE_LABELS:
                raise KnowledgeError(f"only {', '.join(ELIGIBLE_LABELS)} claims can be proposed as knowledge (got {label!r})")
            statement = _clip(candidate.get("statement"), MAX_STATEMENT)
            if not statement:
                raise KnowledgeError("a candidate needs a statement")
            if not str(analysis_id or "").strip():
                raise KnowledgeError("a candidate needs the id of the analysis it came from (provenance)")
            sources = [s for s in (candidate.get("sources") or []) if isinstance(s, dict)]
            context = _clip(candidate.get("context"), 300)
            if label in (Label.FACT, Label.INFERENCE):
                if not sources:
                    raise KnowledgeError("a FACT or INFERENCE candidate needs at least one source (provenance)")
                if not context:
                    raise KnowledgeError("a FACT or INFERENCE candidate needs a stated context")

            key = (label, _norm(statement))
            for existing in self._entries.values():
                if (existing["label"], _norm(existing["statement"])) == key and existing["status"] in ("CANDIDATE", "ACCEPTED"):
                    existing["occurrences"] += 1
                    if analysis_id not in existing["analysis_ids"] and len(existing["analysis_ids"]) < 20:
                        existing["analysis_ids"].append(analysis_id)
                    existing["updated"] = self._stamp()
                    return jsonable(dict(existing))

            self._make_room()
            as_of = candidate.get("as_of") or self._stamp()
            time_sensitive = bool(candidate.get("time_sensitive"))
            expires = None
            if time_sensitive:
                try:
                    base = datetime.fromisoformat(as_of)
                except ValueError:
                    base = self._now()
                expires = (base + timedelta(days=self._ttl)).isoformat()
            verification = None
            if candidate.get("verification"):
                v = candidate["verification"]
                verification = {"verifier": self._reviewer(v.get("verifier")), "verdict": str(v.get("verdict", "")).upper(), "basis": _clip(v.get("basis"), 300),
                                "at": v.get("at") or self._stamp()}
                if verification["verdict"] not in VERDICTS:
                    raise KnowledgeError(f"verification verdict must be one of {VERDICTS}")

            self._n += 1
            entry = {
                "id": f"KN{self._n}", "version": 1, "status": "CANDIDATE", "label": label, "statement": statement, "context": context or None,
                "claim_id": candidate.get("claim_id"), "evidence_refs": list(candidate.get("evidence_refs") or [])[:12],
                "sources": [{k: s.get(k) for k in ("id", "domain", "url", "published", "reliability") if s.get(k) is not None} for s in sources[:5]],
                "domains": list(candidate.get("domains") or [])[:4], "question": _clip(candidate.get("question"), 200) or None,
                "quality": candidate.get("quality") if isinstance(candidate.get("quality"), dict) else None,
                "as_of": as_of, "durability": "TEMPORARY" if time_sensitive else "DURABLE_IF_ACCEPTED", "expires_at": expires,
                "verification": verification, "review": None, "analysis_ids": [analysis_id], "occurrences": 1,
                "links": {"contradicts": [], "supersedes": None, "superseded_by": None}, "history": [],
                "created": self._stamp(), "updated": self._stamp(),
                "note": "a candidate only: it becomes knowledge after review by someone who is not MARCO",
            }
            self._entries[entry["id"]] = entry
            self._save()
            return jsonable(dict(entry))

    # ------------------------------------------------------------------
    # verification, review, revision
    # ------------------------------------------------------------------

    def attach_verification(self, entry_id: str, verifier: str, verdict: str, basis: str = "") -> Dict[str, Any]:
        with self._lock:
            entry = self._entry(entry_id)
            who = self._reviewer(verifier)
            verdict = str(verdict or "").strip().upper().replace("CONFIRMED_BY_VERIFIER", "CONFIRMED")
            if verdict not in VERDICTS:
                raise KnowledgeError(f"verdict must be one of {VERDICTS}")
            entry["verification"] = {"verifier": who, "verdict": verdict, "basis": _clip(basis, 300), "at": self._stamp()}
            entry["updated"] = self._stamp()
            if verdict == "REFUTED" and entry["status"] in ("CANDIDATE", "ACCEPTED"):
                entry["status"] = "REJECTED"
                entry["review"] = {"by": who, "decision": "REJECT", "note": "refuted by the verifier", "at": self._stamp()}
            self._save()
            return jsonable(dict(entry))

    def review(self, entry_id: str, decision: str, by: str, note: str = "") -> Dict[str, Any]:
        with self._lock:
            entry = self._entry(entry_id)
            who = self._reviewer(by)
            decision = str(decision or "").strip().upper()
            if decision not in ("ACCEPT", "REJECT"):
                raise KnowledgeError("decision must be ACCEPT or REJECT")
            if entry["status"] not in ("CANDIDATE", "ROLLED_BACK"):
                raise KnowledgeError(f"only a CANDIDATE or ROLLED_BACK entry can be reviewed (this one is {entry['status']})")
            if decision == "ACCEPT":
                if self.is_expired(entry):
                    raise KnowledgeError("this entry has expired; it cannot be accepted")
                if entry["label"] in (Label.HYPOTHESIS, Label.SCENARIO):
                    v = entry.get("verification") or {}
                    if v.get("verdict") != "CONFIRMED" or is_marco(v.get("verifier")):
                        raise KnowledgeError(f"a {entry['label'].lower()} cannot be accepted without a verifier's CONFIRMED record")
                entry["status"] = "ACCEPTED"
            else:
                entry["status"] = "REJECTED"
            entry["review"] = {"by": who, "decision": decision, "note": _clip(note, 300), "at": self._stamp()}
            entry["updated"] = self._stamp()
            self._save()
            return jsonable(dict(entry))

    def _snapshot(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        return {"version": entry["version"], "statement": entry["statement"], "context": entry["context"], "status": entry["status"],
                "review": entry["review"], "verification": entry["verification"], "saved": self._stamp()}

    def revise(self, entry_id: str, *, by: str, reason: str, statement: Optional[str] = None, context: Optional[str] = None) -> Dict[str, Any]:
        """A revision is a NEW version and goes back to CANDIDATE: it needs review (and verification) again."""

        with self._lock:
            entry = self._entry(entry_id)
            if entry["status"] in ("SUPERSEDED", "REJECTED"):
                raise KnowledgeError(f"a {entry['status']} entry cannot be revised; propose a new candidate")
            if not str(by or "").strip():
                raise KnowledgeError("a revision needs a named author")
            if not str(reason or "").strip():
                raise KnowledgeError("a revision needs a stated reason")
            if statement is None and context is None:
                raise KnowledgeError("a revision must change the statement or the context")
            new_statement = None
            if statement is not None:
                new_statement = _clip(statement, MAX_STATEMENT)
                if not new_statement:
                    raise KnowledgeError("a revised statement cannot be empty")
            # every check has passed: only now does anything change (a refused operation leaves no trace)
            entry["history"].append(self._snapshot(entry))
            del entry["history"][:-MAX_HISTORY]
            if new_statement is not None:
                entry["statement"] = new_statement
            if context is not None:
                entry["context"] = _clip(context, 300) or None
            entry["version"] += 1
            entry["status"] = "CANDIDATE"
            entry["review"] = None
            entry["verification"] = None          # a verdict about the old wording does not carry over
            entry["revision_note"] = {"by": str(by)[:60], "reason": _clip(reason, 300), "at": self._stamp()}
            entry["updated"] = self._stamp()
            self._save()
            return jsonable(dict(entry))

    def supersede(self, old_id: str, new_id: str, by: str, note: str = "") -> Dict[str, Any]:
        with self._lock:
            who = self._reviewer(by)
            if old_id == new_id:
                raise KnowledgeError("an entry cannot supersede itself")
            old, new = self._entry(old_id), self._entry(new_id)
            if old["status"] == "SUPERSEDED":
                raise KnowledgeError(f"{old_id} is already superseded")
            old["status"] = "SUPERSEDED"
            old["links"]["superseded_by"] = new_id
            new["links"]["supersedes"] = old_id
            old["review"] = {"by": who, "decision": "SUPERSEDE", "note": _clip(note, 300), "at": self._stamp()}
            old["updated"] = new["updated"] = self._stamp()
            self._save()
            return jsonable(dict(old))

    def rollback(self, entry_id: str, by: str, note: str = "", to_version: Optional[int] = None) -> Dict[str, Any]:
        """Withdraw an entry, or restore an earlier version's content. Either way it needs review before it is ACCEPTED again."""

        with self._lock:
            entry = self._entry(entry_id)
            who = self._reviewer(by)
            if not str(note or "").strip():
                raise KnowledgeError("a rollback needs a stated reason")
            if to_version is not None:
                snap = next((h for h in entry["history"] if h["version"] == to_version), None)
                if snap is None:
                    raise KnowledgeError(f"version {to_version} is not in the history of {entry_id}")
                entry["history"].append(self._snapshot(entry))
                del entry["history"][:-MAX_HISTORY]
                entry["statement"], entry["context"] = snap["statement"], snap["context"]
                entry["version"] += 1
            entry["status"] = "ROLLED_BACK"
            entry["review"] = {"by": who, "decision": "ROLLBACK", "note": _clip(note, 300), "to_version": to_version, "at": self._stamp()}
            entry["updated"] = self._stamp()
            self._save()
            return jsonable(dict(entry))

    def link_contradiction(self, a_id: str, b_id: str, note: str = "") -> None:
        with self._lock:
            a, b = self._entry(a_id), self._entry(b_id)
            if a_id == b_id:
                raise KnowledgeError("an entry cannot contradict itself")
            for x, y in ((a, b_id), (b, a_id)):
                if y not in x["links"]["contradicts"] and len(x["links"]["contradicts"]) < 10:
                    x["links"]["contradicts"].append(y)
                x["updated"] = self._stamp()
            self._save()

    # ------------------------------------------------------------------
    # reading
    # ------------------------------------------------------------------

    def get(self, entry_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            entry = self._entries.get(entry_id)
            return jsonable(dict(entry, expired=self.is_expired(entry), active=self.is_active(entry))) if entry else None

    @staticmethod
    def _brief(entry: Dict[str, Any], expired: bool) -> Dict[str, Any]:
        v = entry.get("verification") or {}
        return {"id": entry["id"], "status": entry["status"], "label": entry["label"], "statement": entry["statement"], "version": entry["version"],
                "durability": entry["durability"], "expires_at": entry["expires_at"], "expired": expired, "verified": v.get("verdict") == "CONFIRMED",
                "contradicted": bool(entry["links"]["contradicts"])}

    def list_entries(self, *, status: Optional[str] = None, label: Optional[str] = None, include_expired: bool = True, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            out = []
            for entry in sorted(self._entries.values(), key=lambda e: e["updated"], reverse=True):
                expired = self.is_expired(entry)
                if (status and entry["status"] != status) or (label and entry["label"] != label) or (expired and not include_expired):
                    continue
                out.append(self._brief(entry, expired))
                if len(out) >= max(1, int(limit)):
                    break
            return out

    def search(self, terms: Iterable[str], *, limit: int = 10, include_expired: bool = False, include_inactive: bool = False) -> List[Dict[str, Any]]:
        wanted = set()
        for t in terms or []:
            wanted.update(content_terms(str(t)))
        if not wanted:
            return []
        with self._lock:
            scored = []
            for entry in self._entries.values():
                expired = self.is_expired(entry)
                if expired and not include_expired:
                    continue
                if entry["status"] in ("REJECTED", "SUPERSEDED") and not include_inactive:
                    continue
                overlap = len(wanted & set(content_terms(entry["statement"] + " " + (entry.get("context") or ""))))
                if overlap:
                    scored.append((overlap, entry["updated"], entry, expired))
            scored.sort(key=lambda x: x[1], reverse=True)       # newest first ...
            scored.sort(key=lambda x: -x[0])                    # ... then by overlap (stable: ties stay newest-first)
            return [self._brief(e, exp) for _, _, e, exp in scored[: max(1, int(limit))]]

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            by_status = {s: 0 for s in STATUSES}
            by_label: Dict[str, int] = {}
            expired = 0
            for e in self._entries.values():
                by_status[e["status"]] += 1
                by_label[e["label"]] = by_label.get(e["label"], 0) + 1
                expired += 1 if self.is_expired(e) else 0
            return {"entries": len(self._entries), "capacity": self._max, "by_status": by_status, "by_label": by_label, "expired": expired,
                    "persistence": "on" if self.path else "off (memory only)", "last_io_error": self.last_io_error}

    # ------------------------------------------------------------------
    # persistence (optional; never raises)
    # ------------------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        with self._lock:
            return jsonable({"version": self.VERSION, "counter": self._n, "entries": list(self._entries.values())}, max_items=2000, max_str=2000)

    def from_dict(self, data: Dict[str, Any]) -> int:
        with self._lock:
            loaded = 0
            for entry in (data or {}).get("entries", []):
                if isinstance(entry, dict) and entry.get("id") and entry.get("status") in STATUSES and entry.get("label") in ELIGIBLE_LABELS:
                    self._entries[entry["id"]] = entry
                    loaded += 1
            highest = max([int(k[2:]) for k in self._entries if k.startswith("KN") and k[2:].isdigit()] or [0])
            self._n = max(self._n, int((data or {}).get("counter") or 0), highest)
            return loaded

    def _save(self) -> None:
        if not self.path:
            return
        try:
            tmp = f"{self.path}.tmp"
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(self.to_dict(), handle, ensure_ascii=False)
            os.replace(tmp, self.path)
            self.last_io_error = None
        except (OSError, TypeError, ValueError) as exc:
            self.last_io_error = f"{type(exc).__name__}: {exc}"[:200]

    def load(self) -> int:
        if not self.path or not os.path.exists(self.path):
            return 0
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                return self.from_dict(json.load(handle))
        except (OSError, ValueError) as exc:
            self.last_io_error = f"{type(exc).__name__}: {exc}"[:200]
            return 0


__all__ = ["DEFAULT_TTL_DAYS", "ELIGIBLE_LABELS", "KnowledgeError", "KnowledgeStore", "MAX_ENTRIES", "STATUSES"]
