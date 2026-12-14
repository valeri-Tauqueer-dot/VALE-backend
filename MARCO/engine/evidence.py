"""
VALE MARCO - Evidence Analysis

File:
    MARCO/engine/evidence.py

Purpose (MARCO architecture, sections 3.3, 3.4 and 4):
    Look INSIDE the evidence that is available: split it into sentences,
    pull out the numbers it states, find places where independent sources
    appear to disagree, and find places where they appear to agree.

Honest limits (they are repeated in every output that uses this module):
    * Everything here is lexical. MARCO has no language model, so it cannot
      tell that two sentences about "inflation" refer to different countries,
      periods or definitions. Every contradiction is therefore only a
      CANDIDATE: confidence LOW, needs_verification True.
    * A pair of sources "agrees" only in the sense that their wording or
      numbers are close. That is a lead, not proof of truth.
    * Sources from the same independence group (same site, or near-identical
      text) count once. Independence of *origin* cannot be proven from text.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .question import content_terms, tokenize
from .temporal import extract_dates

MAX_EVIDENCE_COMPARED = 300
MAX_NUMBERS_PER_ITEM = 12
MAX_SENTENCES_COMPARED = 400
MAX_CANDIDATES = 20
NUMERIC_RELATIVE_TOLERANCE = 0.05          # more than 5% apart => candidate
APPROXIMATE_TOLERANCE = 0.10               # "about 5%" is allowed to be 10% away
MIN_SHARED_CONTEXT = 2

_ABBREVIATIONS = (
    "e.g.", "i.e.", "etc.", "vs.", "u.s.", "u.k.", "no.", "mr.", "mrs.", "ms.", "dr.", "prof.", "inc.", "ltd.", "co.",
    "approx.", "fig.", "st.", "jan.", "feb.", "mar.", "apr.", "jun.", "jul.", "aug.", "sep.", "sept.", "oct.", "nov.", "dec.",
)
_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])")


def split_sentences(text: str) -> List[str]:
    """Split ``text`` into sentences, without breaking on common abbreviations or initials."""

    text = (text or "").strip()
    if not text:
        return []
    pieces = _SENT_SPLIT.split(text)
    merged: List[str] = []
    for piece in pieces:
        piece = piece.strip()
        if not piece:
            continue
        if merged:
            prev = merged[-1].lower()
            tail = prev.split()[-1] if prev.split() else ""
            if tail in _ABBREVIATIONS or re.fullmatch(r"[a-z]\.", tail):
                merged[-1] = merged[-1] + " " + piece
                continue
        merged.append(piece)
    return merged


# ---------------------------------------------------------------------------
# numbers
# ---------------------------------------------------------------------------

_CUR_SYMBOLS = "$€£¥₹"
_NUMBER = re.compile(
    rf"(?:(?P<cur>[{_CUR_SYMBOLS}])\s?)?(?P<num>\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?:\s?(?P<pp>percentage\s+points?\b|pp\b))?"
    r"(?:\s?(?P<pct>%|percent\b|per\s?cent\b))?"
    r"(?:\s?(?P<bps>bps\b|basis\s+points?\b|bp\b))?"
    r"(?:\s?(?P<scale>trillion\b|billion\b|million\b|thousand\b|tn\b|bn\b|mn\b|[kmbt](?![A-Za-z])))?"
    r"(?:\s?(?P<code>usd\b|eur\b|gbp\b|jpy\b|inr\b|cny\b|rmb\b|chf\b|cad\b|aud\b|dollars?\b|euros?\b|pounds?\b|yen\b|rupees?\b))?"
    r"(?![A-Za-z0-9])",
    re.I,
)
_SCALE = {"thousand": 1e3, "k": 1e3, "million": 1e6, "mn": 1e6, "m": 1e6, "billion": 1e9, "bn": 1e9, "b": 1e9,
          "trillion": 1e12, "tn": 1e12, "t": 1e12}
_CODE = {"usd": "USD", "eur": "EUR", "gbp": "GBP", "jpy": "JPY", "inr": "INR", "cny": "CNY", "rmb": "CNY", "chf": "CHF",
         "cad": "CAD", "aud": "AUD", "dollar": "$", "dollars": "$", "euro": "EUR", "euros": "EUR", "pound": "GBP",
         "pounds": "GBP", "yen": "JPY", "rupee": "INR", "rupees": "INR"}
_SYMBOL = {"$": "$", "€": "EUR", "£": "GBP", "¥": "JPY", "₹": "INR"}
_INEQUALITY = re.compile(r"(?:over|under|above|below|more\s+than|less\s+than|at\s+least|at\s+most|up\s+to|exceed(?:s|ed|ing)?|fewer\s+than)\s*$", re.I)
_APPROX = re.compile(r"(?:about|around|roughly|approximately|approx\.?|nearly|almost|circa|c\.|~)\s*$", re.I)


def extract_numbers(text: str) -> List[Dict[str, Any]]:
    """
    Numbers a text states, with a unit when it states one.

    Ignored on purpose: bare years, tiny unitless integers, numbers inside
    dates, and numbers glued to letters (COVID-19, 5G). A currency symbol is
    kept as written: "$" is NOT resolved to a particular country's dollar.
    """

    if not text:
        return []
    text = text[:4000]
    date_spans = [(d.start, d.end) for d in extract_dates(text)]
    found: List[Dict[str, Any]] = []

    for match in _NUMBER.finditer(text):
        start, end = match.span()
        if any(start < e and end > s for s, e in date_spans):
            continue
        before = text[:start]
        if before and (before[-1].isalnum() or before[-1] == "." and len(before) > 1 and before[-2].isdigit()):
            continue
        if len(before) >= 2 and before[-1] in "-−" and before[-2].isalnum():
            continue                       # "COVID-19", "4-5": part of an identifier or a range, not a signed number
        try:
            value = float(match.group("num").replace(",", ""))
        except ValueError:
            continue

        negative = bool(before) and before[-1] in "-−" and (len(before) == 1 or before[-2] in " ([")
        cur, pp, pct, bps = match.group("cur"), match.group("pp"), match.group("pct"), match.group("bps")
        scale, code = match.group("scale"), match.group("code")
        scale_key = scale.lower() if scale else None

        if scale_key and len(scale_key) == 1 and not cur:
            continue                       # "5m" / "3k" without a currency symbol is ambiguous (metres? minutes?)

        normalised_from: Optional[str] = None
        if scale_key:
            value *= _SCALE[scale_key]
        if bps:
            value, unit, normalised_from = value / 100.0, "percent", "bps"
        elif pct:
            unit = "percent"
        elif pp:
            unit = "percentage_points"
        elif cur or code:
            unit = "currency:" + (_SYMBOL.get(cur) if cur else _CODE[code.lower()])
        elif scale_key:
            unit = "count"
        else:
            unit = "number"

        is_plain = unit == "number"
        if is_plain and "." not in match.group("num") and "," not in match.group("num"):
            if 1500 <= value <= 2100 or value < 10:
                continue                   # a bare year, or a tiny count such as "three theories"
        if negative:
            value = -value

        window = before[-30:]
        qualifier = None
        if _INEQUALITY.search(window):
            qualifier = "inequality"
        elif _APPROX.search(window):
            qualifier = "approximate"

        found.append({"value": value, "unit": unit, "raw": text[start:end].strip(), "start": start, "end": end,
                      "qualifier": qualifier, "normalised_from": normalised_from})
        if len(found) >= MAX_NUMBERS_PER_ITEM:
            break

    if found:
        _attach_context(text, found)
    return found


def _attach_context(text: str, numbers: List[Dict[str, Any]], window: int = 8) -> None:
    tokens = [(m.group(0).lower(), m.start(), m.end()) for m in re.finditer(r"[A-Za-z][A-Za-z'\-]*", text)]
    stems = [(content_terms(tok)[0] if content_terms(tok) else None, s, e) for tok, s, e in tokens]
    for number in numbers:
        mid = number["start"]
        scored = []
        for stem_, s, e in stems:
            if stem_ is None:
                continue
            distance = min(abs(s - number["end"]), abs(e - number["start"])) if (e <= mid or s >= number["end"]) else 0
            scored.append((distance, stem_))
        scored.sort(key=lambda item: item[0])
        context, seen = [], set()
        for distance, stem_ in scored:
            if distance > window * 7:
                break
            if stem_ not in seen:
                seen.add(stem_)
                context.append(stem_)
            if len(context) >= 10:
                break
        number["context_terms"] = context


# ---------------------------------------------------------------------------
# contradictions
# ---------------------------------------------------------------------------

_NEGATION = frozenset(("not", "no", "never", "cannot", "without", "none", "neither", "nor", "denies", "denied",
                       "false", "untrue", "fails", "failed", "lacks", "lacked"))


def _negation_count(tokens: Sequence[str]) -> int:
    return sum(1 for t in tokens if t in _NEGATION or t.endswith("n't"))


def _jaccard(a: Iterable[str], b: Iterable[str]) -> float:
    a, b = set(a), set(b)
    return len(a & b) / len(a | b) if (a or b) else 0.0


def _relative_difference(a: float, b: float) -> float:
    scale = max(abs(a), abs(b))
    return abs(a - b) / scale if scale else 0.0


def _numbers_of(item: Dict[str, Any]) -> List[Dict[str, Any]]:
    if "numbers" not in item or item["numbers"] is None:
        item["numbers"] = extract_numbers(item.get("text") or "")
    return item["numbers"]


def find_contradictions(evidence: Sequence[Dict[str, Any]], groups: Dict[str, str]) -> Dict[str, Any]:
    """
    Candidate disagreements between evidence items from DIFFERENT independence groups.

    ``evidence`` items need ``id``, ``source_id`` and ``text``; ``groups`` maps
    ``source_id -> independence group``. Returns ``{"candidates": [...], "checked": {...}, "limits": [...]}``.
    """

    items = [e for e in list(evidence)[:MAX_EVIDENCE_COMPARED] if isinstance(e, dict) and e.get("text")]
    candidates: List[Dict[str, Any]] = []
    seen_pairs = set()

    def different_groups(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
        ga, gb = groups.get(a.get("source_id")), groups.get(b.get("source_id"))
        return ga is not None and gb is not None and ga != gb

    # --- numeric -----------------------------------------------------------
    by_unit: Dict[str, List[Tuple[Dict[str, Any], Dict[str, Any]]]] = {}
    for item in items:
        for number in _numbers_of(item):
            if number["unit"] != "number" and number.get("qualifier") != "inequality":
                by_unit.setdefault(number["unit"], []).append((item, number))

    for unit, entries in by_unit.items():
        entries = entries[:400]
        for i in range(len(entries)):
            item_a, num_a = entries[i]
            terms_a = set(num_a.get("context_terms") or [])
            for j in range(i + 1, len(entries)):
                item_b, num_b = entries[j]
                if item_a["id"] == item_b["id"] or not different_groups(item_a, item_b):
                    continue
                shared = terms_a & set(num_b.get("context_terms") or [])
                if len(shared) < MIN_SHARED_CONTEXT:
                    continue
                tolerance = APPROXIMATE_TOLERANCE if "approximate" in (num_a.get("qualifier"), num_b.get("qualifier")) else NUMERIC_RELATIVE_TOLERANCE
                diff = _relative_difference(num_a["value"], num_b["value"])
                if diff <= tolerance:
                    continue
                key = tuple(sorted((item_a["id"], item_b["id"])))
                existing = next((c for c in candidates if c["_key"] == key and c["kind"] == "NUMERIC"), None)
                candidate = {
                    "kind": "NUMERIC", "_key": key, "evidence": [item_a["id"], item_b["id"]],
                    "sources": [item_a.get("source_id"), item_b.get("source_id")],
                    "a": {"raw": num_a["raw"], "value": num_a["value"], "unit": unit},
                    "b": {"raw": num_b["raw"], "value": num_b["value"], "unit": unit},
                    "shared_context": sorted(shared)[:6], "relative_difference": round(diff, 3),
                    "confidence": "LOW", "needs_verification": True,
                    "note": "may be different periods, definitions, entities or revisions of the same statistic",
                }
                if existing is None:
                    candidates.append(candidate)
                elif diff > existing["relative_difference"]:
                    existing.update(candidate)
                if len(candidates) >= MAX_CANDIDATES * 3:
                    break

    # --- negation -----------------------------------------------------------
    sentences: List[Tuple[Dict[str, Any], str, List[str], int]] = []
    for item in items:
        for sentence in split_sentences(item["text"])[:6]:
            tokens = tokenize(sentence)
            content = [t for t in content_terms(sentence) if t not in _NEGATION]
            if len(content) >= 4:
                sentences.append((item, sentence, content, _negation_count(tokens)))
            if len(sentences) >= MAX_SENTENCES_COMPARED:
                break
        if len(sentences) >= MAX_SENTENCES_COMPARED:
            break

    for i in range(len(sentences)):
        item_a, text_a, terms_a, neg_a = sentences[i]
        for j in range(i + 1, len(sentences)):
            item_b, text_b, terms_b, neg_b = sentences[j]
            if item_a["id"] == item_b["id"] or not different_groups(item_a, item_b):
                continue
            if (neg_a == 0) == (neg_b == 0):
                continue                                   # need exactly one side to carry a negation
            if min(neg_a, neg_b) != 0 or max(neg_a, neg_b) > 1:
                continue
            if _jaccard(terms_a, terms_b) < 0.6:
                continue
            key = tuple(sorted((item_a["id"], item_b["id"])))
            candidates.append({
                "kind": "NEGATION", "_key": key, "evidence": [item_a["id"], item_b["id"]],
                "sources": [item_a.get("source_id"), item_b.get("source_id")],
                "a": {"text": text_a[:240]}, "b": {"text": text_b[:240]},
                "shared_context": sorted(set(terms_a) & set(terms_b))[:6],
                "relative_difference": None, "confidence": "LOW", "needs_verification": True,
                "note": "the wording is similar but one side is negated; it may be a different subject, period or condition",
            })

    candidates.sort(key=lambda c: (-(c["relative_difference"] or 1.0), c["kind"]))
    candidates = candidates[:MAX_CANDIDATES]
    for index, candidate in enumerate(candidates, 1):
        candidate.pop("_key", None)
        candidate["id"] = f"CAND{index}"

    return {
        "candidates": candidates,
        "checked": {"evidence_items": len(items), "sentences": len(sentences), "numeric_units": sorted(by_unit)},
        "limits": [
            "lexical comparison only: a candidate may be a different period, definition, entity or revision",
            "only evidence from different independence groups is compared",
            "opposite-direction wording (rose / fell) is not detected; only numbers and negations are",
            "unitless numbers and 'over/under' figures are never compared",
        ],
    }


# ---------------------------------------------------------------------------
# agreement
# ---------------------------------------------------------------------------


def agreement_clusters(evidence: Sequence[Dict[str, Any]], groups: Dict[str, str]) -> List[Dict[str, Any]]:
    """
    Sets of evidence whose numbers (within 2%) or wording (Jaccard >= 0.5) are close.

    ``independent_sources`` counts independence GROUPS, so five pages on one
    site, or five copies of one text, count once.
    """

    items = [e for e in list(evidence)[:MAX_EVIDENCE_COMPARED] if isinstance(e, dict) and e.get("text")]
    parent = list(range(len(items)))
    basis: Dict[int, str] = {}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int, why: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra
            basis.setdefault(ra, why)

    terms = [set(content_terms(e["text"])) for e in items]
    numbers = [_numbers_of(e) for e in items]

    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            if _jaccard(terms[i], terms[j]) >= 0.5 and len(terms[i]) >= 4 and len(terms[j]) >= 4:
                union(i, j, "similar wording")
                continue
            for na in numbers[i]:
                if na["unit"] == "number" or na.get("qualifier") == "inequality":
                    continue
                for nb in numbers[j]:
                    if nb["unit"] != na["unit"] or nb.get("qualifier") == "inequality":
                        continue
                    shared = set(na.get("context_terms") or []) & set(nb.get("context_terms") or [])
                    if len(shared) >= MIN_SHARED_CONTEXT and _relative_difference(na["value"], nb["value"]) <= 0.02:
                        union(i, j, "the same figure")
                        break
                else:
                    continue
                break

    clusters: Dict[int, List[int]] = {}
    for index in range(len(items)):
        clusters.setdefault(find(index), []).append(index)

    out: List[Dict[str, Any]] = []
    for root, members in clusters.items():
        if len(members) < 2:
            continue
        group_ids = {groups.get(items[m].get("source_id")) for m in members if groups.get(items[m].get("source_id")) is not None}
        out.append({
            "evidence": [items[m]["id"] for m in members],
            "sources": sorted({items[m].get("source_id") for m in members if items[m].get("source_id")}),
            "independent_sources": len(group_ids),
            "basis": basis.get(root, "similar wording"),
            "representative": items[members[0]]["text"][:240],
            "note": "agreement of wording or figures is a lead, not proof; independence of origin cannot be proven from text",
        })
    out.sort(key=lambda c: (-c["independent_sources"], -len(c["evidence"])))
    for index, cluster in enumerate(out[:15], 1):
        cluster["id"] = f"AGR{index}"
    return out[:15]


__all__ = ["MAX_CANDIDATES", "agreement_clusters", "extract_numbers", "find_contradictions", "split_sentences"]
