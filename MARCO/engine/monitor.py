"""
VALE MARCO - External Intelligence Monitor (ON DEMAND ONLY)

File:
    MARCO/engine/monitor.py

Purpose (MARCO architecture, section 3.11):
    For an area of interest that someone has defined (a WATCH), notice what has
    changed in the evidence MARCO is handed, keep the new EVENT apart from any
    INTERPRETATION of it, and point out changes that may matter.

The honest limit (it is repeated in every output):
    There is NO background service. MARCO does not poll anything and does not
    watch anything between requests. A change is noticed only when evidence is
    supplied - in an analysis request or through ``ingest()`` - and compared
    with what the same watch saw before. ``continuous_monitoring`` is therefore
    always False, and ``status()`` says so. Watches and their memory live in the
    process only; a restart forgets them.

Separation of event and interpretation:
    An event records WHAT the evidence says, with its source, publication time
    (when the source gives one) and the time it was observed. Whether it
    matters is NOT assessed by MARCO: the interpretation block holds open
    questions, never a verdict. Routing is a SUGGESTION to UNITY; MARCO does
    not dispatch to, or command, any other brain.
"""

from __future__ import annotations

import hashlib
import threading
from collections import deque
from datetime import datetime, timezone
from typing import Any, Callable, Deque, Dict, Iterable, List, Optional

from .models import jsonable
from .question import content_terms
from .sources import SourceEvaluator, topic_terms
from .temporal import extract_dates  # noqa: F401  (kept for callers that want to date free text)

MAX_WATCHES = 20
MAX_FINGERPRINTS = 200
MAX_FIGURES = 100
MAX_EVENTS_PER_INGEST = 40
FIGURE_CHANGE_TOLERANCE = 0.05
MATERIAL_FIGURE_CHANGE = 0.10
BURST_ITEMS = 3

ROUTES_BY_DOMAIN = {
    "finance": ("LEGEND",), "economics": ("LEGEND",), "energy_environment": ("LEGEND",),
    "society": ("FEELING",), "health": ("FEELING",),
}
LIMITS = (
    "there is no background service: a change is noticed only when evidence is supplied to MARCO",
    "an event records what a source says; whether it matters is not assessed",
    "a changed figure may be a revision, a different period or definition, or a different entity",
    "routing is a suggestion to UNITY; MARCO does not dispatch to or command other brains",
    "watches and their memory are kept in the process only and are lost on restart",
)


class MonitorError(ValueError):
    """A monitor operation that cannot be accepted."""


def _fingerprint(text: str) -> str:
    terms = sorted(set(content_terms(text)))[:40]
    return hashlib.sha1(" ".join(terms).encode("utf-8")).hexdigest()[:16]


def _relative_difference(a: float, b: float) -> float:
    scale = max(abs(a), abs(b))
    return abs(a - b) / scale if scale else 0.0


class ExternalIntelligenceMonitor:
    VERSION = "1.0.0"

    def __init__(self, clock: Optional[Callable[[], datetime]] = None) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._watches: Dict[str, Dict[str, Any]] = {}
        self._evaluator = SourceEvaluator()
        self._counter = 0
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # watches
    # ------------------------------------------------------------------

    def watch(self, name: str, terms: Iterable[str], domains: Optional[Iterable[str]] = None) -> Dict[str, Any]:
        with self._lock:
            key = " ".join(str(name or "").split())[:60]
            if not key:
                raise MonitorError("a watch needs a name")
            topic: List[str] = []
            for t in terms or []:
                topic.extend(content_terms(str(t)))
            topic = topic_terms(dict.fromkeys(topic))[:12]
            if not topic:
                raise MonitorError("a watch needs at least one topic term")
            if key not in self._watches and len(self._watches) >= MAX_WATCHES:
                raise MonitorError(f"at most {MAX_WATCHES} watches are kept")
            existing = self._watches.get(key)
            self._watches[key] = {
                "name": key, "terms": topic, "domains": [d for d in (domains or []) if isinstance(d, str)][:4],
                "created": existing["created"] if existing else self._clock().isoformat(), "last_checked": existing["last_checked"] if existing else None,
                "fingerprints": existing["fingerprints"] if existing else deque(maxlen=MAX_FINGERPRINTS),
                "figures": existing["figures"] if existing else {},
            }
            return self._describe(self._watches[key])

    def unwatch(self, name: str) -> bool:
        with self._lock:
            return self._watches.pop(" ".join(str(name or "").split())[:60], None) is not None

    @staticmethod
    def _describe(w: Dict[str, Any]) -> Dict[str, Any]:
        return {"name": w["name"], "terms": list(w["terms"]), "domains": list(w["domains"]), "created": w["created"],
                "last_checked": w["last_checked"], "remembered_items": len(w["fingerprints"]), "remembered_figures": len(w["figures"])}

    def watches(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [self._describe(w) for w in self._watches.values()]

    def match(self, terms: Iterable[str]) -> List[str]:
        """Names of the watches whose topic overlaps the given terms (at least two terms, or all of a one-term watch)."""

        wanted = set()
        for t in terms or []:
            wanted.update(content_terms(str(t)))
        with self._lock:
            out = []
            for name, w in self._watches.items():
                need = min(2, len(w["terms"]))
                if len(wanted & set(w["terms"])) >= need:
                    out.append(name)
            return out

    # ------------------------------------------------------------------
    # status
    # ------------------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return jsonable({
                "mode": "on_demand", "continuous_monitoring": False, "service_running": False,
                "statement": "No background service exists. Changes are detected only when evidence is supplied in a request or to ingest().",
                "watch_count": len(self._watches), "watches": [self._describe(w) for w in self._watches.values()],
                "capacity": {"max_watches": MAX_WATCHES, "max_remembered_items_per_watch": MAX_FINGERPRINTS},
                "limits": list(LIMITS),
            })

    # ------------------------------------------------------------------
    # ingest
    # ------------------------------------------------------------------

    def ingest(self, items: Any, *, watch: Optional[str] = None, as_of: Optional[datetime] = None) -> Dict[str, Any]:
        with self._lock:
            now = as_of or self._clock()
            if now.tzinfo is None:
                now = now.replace(tzinfo=timezone.utc)      # a naive time is read as UTC (the rule used everywhere in MARCO)
            stamp = now.isoformat()
            if watch is not None:
                key = " ".join(str(watch).split())[:60]
                if key not in self._watches:
                    raise MonitorError(f"unknown watch {key!r}")
                selected = [key]
            else:
                selected = list(self._watches)

            events: List[Dict[str, Any]] = []
            summary = {"new_items": 0, "changed_figures": 0, "already_seen": 0, "off_topic": 0}
            checked: List[str] = []
            domains_seen: set = set()
            routes: List[str] = []

            for name in selected:
                w = self._watches[name]
                result = self._evaluator.evaluate(items, w["terms"], now, "CURRENT")
                if not result["sources"]:
                    continue
                checked.append(name)
                sources = {s["id"]: s for s in result["sources"]}
                new_here: List[Dict[str, Any]] = []
                for evidence in result["evidence"]:
                    source = sources[evidence["source_id"]]
                    if source["off_topic"]:
                        summary["off_topic"] += 1
                        continue
                    fp = _fingerprint(evidence["text"])
                    if fp in w["fingerprints"]:
                        summary["already_seen"] += 1
                        continue
                    w["fingerprints"].append(fp)
                    self._counter += 1
                    event = {
                        "id": f"EVT{self._counter}", "watch": name, "kind": "NEW_ITEM", "text": evidence["text"][:240],
                        "source": {"id": source["id"], "title": source["title"], "url": source["url"], "domain": source["domain"], "reliability": source["reliability"]},
                        "published": source["published"], "published_basis": source["published_basis"], "event_time": None,
                        "observed_at": stamp, "freshness": source["freshness"]["class"], "numbers": evidence["numbers"][:5],
                        "material": source["reliability"] == "OFFICIAL", "material_reason": "reported by an official source" if source["reliability"] == "OFFICIAL" else None,
                    }
                    new_here.append(event)
                    summary["new_items"] += 1
                    if source["domain"]:
                        domains_seen.add(source["domain"])

                    for number in evidence["numbers"]:
                        if number["unit"] == "number" or number.get("qualifier") == "inequality" or len(number.get("context_terms") or []) < 2:
                            continue
                        fkey = number["unit"] + "|" + ",".join(sorted(number["context_terms"][:3]))
                        old = w["figures"].get(fkey)
                        entry = {"value": number["value"], "raw": number["raw"], "source": source["domain"], "published": source["published"], "observed_at": stamp}
                        if old and _relative_difference(old["value"], number["value"]) > FIGURE_CHANGE_TOLERANCE:
                            diff = _relative_difference(old["value"], number["value"])
                            ordering = "unknown"
                            if old["published"] and source["published"]:
                                ordering = "new_is_later" if source["published"] >= old["published"] else "new_is_earlier"
                            self._counter += 1
                            events.append({
                                "id": f"EVT{self._counter}", "watch": name, "kind": "CHANGED_FIGURE", "unit": number["unit"], "context": number["context_terms"][:4],
                                "old": old, "new": entry, "relative_difference": round(diff, 3), "ordering": ordering, "observed_at": stamp,
                                "note": "may be a revision, a different period or definition, or a different entity",
                                "material": diff >= MATERIAL_FIGURE_CHANGE, "material_reason": "figure moved by 10% or more" if diff >= MATERIAL_FIGURE_CHANGE else None,
                            })
                            summary["changed_figures"] += 1
                            if ordering != "new_is_earlier":
                                w["figures"][fkey] = entry
                        elif old is None:
                            if len(w["figures"]) < MAX_FIGURES:
                                w["figures"][fkey] = entry
                        else:
                            w["figures"][fkey] = entry
                events.extend(new_here)
                if len(new_here) >= BURST_ITEMS and len({e["source"]["domain"] for e in new_here if e["source"]["domain"]}) >= 2:
                    for e in new_here:
                        if not e["material"]:
                            e["material"], e["material_reason"] = True, "several new items from different sites in one check"
                w["last_checked"] = stamp
                for d in w["domains"]:
                    for target in ROUTES_BY_DOMAIN.get(d, ()):
                        if target not in routes:
                            routes.append(target)

            events = events[:MAX_EVENTS_PER_INGEST]
            material = [e["id"] for e in events if e.get("material")]
            interpretation = [{
                "event_id": e["id"], "status": "NOT_ASSESSED",
                "open_questions": ["is this a revision of something already known, a different period, or a new development?",
                                   "which current VALE tasks depend on it?", "what would confirm or refute it?"],
            } for e in events if e.get("material")]
            return jsonable({
                "mode": "on_demand", "continuous_monitoring": False, "checked_at": stamp, "watches_checked": checked, "events": events,
                "interpretation": interpretation, "material": material,
                "route_to": (["UNITY"] + routes) if material else [],
                "routing_note": "a suggestion to UNITY only; MARCO does not dispatch to or command other brains" if material else None,
                "summary": summary, "limits": list(LIMITS),
            })


__all__ = ["ExternalIntelligenceMonitor", "LIMITS", "MonitorError", "ROUTES_BY_DOMAIN"]
