"""
VALE MARCO - World Model (light context store)

File:
    MARCO/engine/world.py

Purpose (MARCO architecture, section 3.1):
    Keep a small, honest picture of what the question and the evidence are
    ABOUT: which entities appear, which of them are mentioned together, what
    the question assumes about how they relate, and which evidence describes a
    changing STATE versus stable BACKGROUND.

What this is NOT:
    It is not a model of how the world works. MARCO has no world knowledge.
    * Two entities mentioned in one sentence are CO_OCCURRENCE - never
      "causes", "influences" or any other relationship.
    * The relation a question assumes ("does X affect Y?") is recorded as
      ASKED and NOT_ESTABLISHED until evidence and verification say otherwise.
    * The model is always PARTIAL and says so.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .evidence import split_sentences
from .models import jsonable
from .question import content_terms

MAX_ENTITIES = 30
MAX_RELATIONS = 25
MAX_EVIDENCE = 300
MAX_NAME = 60

_CAPITALISED_RUN = re.compile(r"\b(?:[A-Z][a-zA-Z]+(?:\s+(?:of|the|and|for)\s+)?)(?:\s*[A-Z][a-zA-Z]+)*\b")
_SENTENCE_START_WORDS = frozenset(("the", "a", "an", "in", "on", "at", "it", "this", "that", "these", "those", "as", "for", "by", "with",
                                   "and", "but", "or", "if", "when", "while", "after", "before", "according", "however"))


def _norm(text: str) -> str:
    return " ".join(str(text or "").lower().split())


def _mentions(name: str, text: str) -> bool:
    """Whole-phrase match first; otherwise every content term of the name must appear in the same text."""

    lowered = _norm(text)
    base = _norm(name)
    if not base:
        return False
    if re.search(rf"\b{re.escape(base)}(?:s|es)?\b", lowered):
        return True
    terms = content_terms(name)
    if len(terms) < 2:
        return False
    have = set(content_terms(text))
    return all(t in have for t in terms)


class WorldModel:
    VERSION = "1.0.0"
    LIMITS = (
        "built only from the question and the evidence supplied; nothing comes from built-in world knowledge",
        "entity detection is lexical (capitalised names, domain terms, the question's own phrases)",
        "CO_OCCURRENCE means 'mentioned in the same sentence'; it is not a causal or any other relationship",
        "the model is partial by construction and must not be read as a description of reality",
    )

    def build(self, analysis: Dict[str, Any], evidence: Optional[Sequence[Dict[str, Any]]] = None,
              sources: Optional[Sequence[Dict[str, Any]]] = None, timeline: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        analysis = analysis or {}
        items = [e for e in list(evidence or [])[:MAX_EVIDENCE] if isinstance(e, dict) and e.get("text")]
        source_by_id = {s.get("id"): s for s in (sources or []) if isinstance(s, dict)}

        # --- entities: from the question first ------------------------------
        entities: List[Dict[str, Any]] = []
        seen = set()

        def add(name: str, kind: str, origin: str, domains: Optional[List[str]] = None) -> None:
            name = " ".join(str(name or "").split())
            key = _norm(name)
            if not key or key in seen or len(name) > MAX_NAME or len(entities) >= MAX_ENTITIES:
                return
            seen.add(key)
            entities.append({"id": f"N{len(entities) + 1}", "name": name, "kind": kind, "origin": origin, "domains": domains or []})

        domain_of_term: Dict[str, List[str]] = {}
        for d in analysis.get("domains") or []:
            for term in d.get("terms") or []:
                domain_of_term.setdefault(_norm(term), []).append(d.get("domain"))
        for e in analysis.get("entities") or []:
            text, origin = e.get("text"), e.get("source")
            kind = "NAMED" if origin == "capitalised" else "CONCEPT"
            add(text, kind, f"question ({origin})", domain_of_term.get(_norm(text)))

        # --- entities discovered in the evidence (named, in >= 2 evidence items) --
        counts: Dict[str, set] = {}
        for item in items:
            for match in _CAPITALISED_RUN.finditer(item["text"]):
                words = [w for w in match.group(0).split() if w]
                while words and words[0].lower() in _SENTENCE_START_WORDS:
                    words = words[1:]
                phrase = " ".join(words)
                if len(phrase) >= 3 and len(phrase) <= MAX_NAME:
                    counts.setdefault(phrase, set()).add(item["id"])
        for phrase, ids in sorted(counts.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            if len(ids) >= 2:
                add(phrase, "NAMED", "evidence (named in 2+ evidence items)")

        # --- mentions ---------------------------------------------------------
        for entity in entities:
            ids = [item["id"] for item in items if _mentions(entity["name"], item["text"])]
            entity["evidence"] = ids[:20]
            entity["mentions"] = len(ids)
            entity["supported"] = bool(ids)

        # --- co-occurrence (same sentence) -------------------------------------
        pair_count: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for item in items:
            for sentence in split_sentences(item["text"])[:8]:
                present = [e["id"] for e in entities if e["mentions"] and _mentions(e["name"], sentence)]
                for i in range(len(present)):
                    for j in range(i + 1, len(present)):
                        slot = pair_count.setdefault((present[i], present[j]), {"count": 0, "evidence": []})
                        slot["count"] += 1
                        if item["id"] not in slot["evidence"]:
                            slot["evidence"].append(item["id"])
        names = {e["id"]: e["name"] for e in entities}
        relations: List[Dict[str, Any]] = [
            {"a": a, "b": b, "a_name": names[a], "b_name": names[b], "kind": "CO_OCCURRENCE", "count": v["count"], "evidence": v["evidence"][:10],
             "note": "mentioned in the same sentence; not a causal or any other relationship"}
            for (a, b), v in sorted(pair_count.items(), key=lambda kv: (-kv[1]["count"], kv[0]))[:MAX_RELATIONS]
        ]

        asked = analysis.get("relation")
        if asked and (asked.get("a") or asked.get("b")):
            relations.append({"a": None, "b": None, "a_name": asked.get("a"), "b_name": asked.get("b"), "kind": "ASKED",
                              "relation_kind": asked.get("kind"), "direction": asked.get("direction"), "status": "NOT_ESTABLISHED",
                              "note": "this is what the question assumes or asks; the evidence has not established it"})

        # --- state versus background --------------------------------------------
        sensitivity = (analysis.get("time") or {}).get("sensitivity", "TIMELESS")
        time_sensitive = sensitivity in ("CURRENT", "FUTURE")
        state, stale, background = [], [], []
        for item in items:
            has_figure = any(n.get("unit") not in (None, "number") for n in (item.get("numbers") or []))
            fresh_class = ((source_by_id.get(item.get("source_id")) or {}).get("freshness") or {}).get("class")
            if time_sensitive and has_figure:
                (state if fresh_class in ("FRESH", "ACCEPTABLE") else stale).append(item["id"])
            else:
                background.append(item["id"])

        known = [e["name"] for e in entities if e["supported"]]
        missing = [e["name"] for e in entities if not e["supported"] and e["origin"].startswith("question")]
        notes: List[str] = []
        if not items:
            notes.append("no evidence was supplied, so every entity from the question is unsupported")
        return jsonable({
            "entities": entities, "relations": relations,
            "state_vs_background": {"time_sensitivity": sensitivity, "changing_state": state, "possibly_out_of_date": stale, "background": background[:100]},
            "known": known, "missing": missing, "timeline_events": len((timeline or {}).get("events", [])),
            "completeness": "PARTIAL", "notes": notes, "limits": list(self.LIMITS),
        })


__all__ = ["WorldModel"]
