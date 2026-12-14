"""
VALE MARCO - Source Evaluation

File:
    MARCO/engine/sources.py

Purpose (MARCO architecture, section 3.3):
    Assess the sources MARCO is GIVEN: where they come from, how recent they
    are, how relevant they are to the question, and how many of them are
    really independent of each other. MARCO never fetches anything here.

What each judgement means - and does not mean:
    reliability     A coarse class of the web DOMAIN (official / reference /
                    general / unknown). It is NOT a judgement that the content
                    is true. A general site can be right; an official one wrong.
    freshness       Age of the source against how time-sensitive the question
                    is. A missing date is reported UNDATED, never assumed new.
    relevance       Lexical overlap with the question (a small BM25 score,
                    0..1). It cannot tell that two pages mean different
                    things by the same word.
    independence    Two sources count once if they share a registrable domain
                    or carry near-identical text. Independence of ORIGIN cannot
                    be proven from text.

Evidence items are the search highlights, kept VERBATIM (whitespace-trimmed,
control characters replaced by spaces, cut at 400 characters with a flag).
"""

from __future__ import annotations

import ipaddress
import math
import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from .evidence import extract_numbers
from .models import RELIABILITY_WEIGHT, Reliability
from .question import content_terms
from .temporal import extract_dates, freshness, published_from_item

MAX_SOURCES = 60
MAX_HIGHLIGHTS_PER_SOURCE = 12
MAX_EVIDENCE = 300
MAX_EVIDENCE_CHARS = 400
OFF_TOPIC_BELOW = 0.15
NEAR_DUPLICATE_JACCARD = 0.8

_OFFICIAL_TLDS = frozenset({"gov", "mil", "edu", "int"})
_OFFICIAL_SLD = frozenset({"gov", "go", "gob", "gouv", "mil", "ac", "edu", "nic"})
_OFFICIAL_DOMAINS = frozenset({
    "imf.org", "worldbank.org", "bis.org", "oecd.org", "un.org", "wto.org", "europa.eu", "unesco.org", "ilo.org",
    "fao.org", "iea.org", "ecb.europa.eu",
})
_REFERENCE_DOMAINS = frozenset({
    "wikipedia.org", "britannica.com", "nature.com", "science.org", "arxiv.org", "jstor.org", "sciencedirect.com",
    "springer.com", "wiley.com", "nber.org", "ssrn.com", "plos.org", "cambridge.org", "oup.com", "tandfonline.com",
    "pnas.org", "ieee.org", "acm.org", "thelancet.com", "nejm.org", "bmj.com",
})
_GENERIC_SECOND_LEVEL = frozenset({"co", "com", "org", "net", "gov", "ac", "edu", "mil", "nic", "go", "or", "ne", "gob", "gouv",
                                   "europa"})      # ecb.europa.eu and ec.europa.eu are different institutions, not one site
_INSTRUCTION_TERMS = frozenset(
    "explain compare describe define tell show give list analyze analyse discuss summarize summarise please why how what "
    "whether which two three four five both each between versus vs contrast".split()
)
_PUB_LABEL = re.compile(r"\b(?:published|posted|updated|last\s+updated|dated|date)\b\s*(?:on|:|-|–|—)?\s*", re.I)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


# ---------------------------------------------------------------------------
# domain handling
# ---------------------------------------------------------------------------


def registrable_domain(host: str) -> str:
    """Last two labels, or three for the common 'co.uk' / 'gov.au' shapes. A small heuristic, not the full public-suffix list."""

    labels = [l for l in (host or "").lower().strip(".").split(".") if l]
    if len(labels) <= 2:
        return ".".join(labels)
    if len(labels[-1]) == 2 and labels[-2] in _GENERIC_SECOND_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def classify_url(url: Any) -> Dict[str, Any]:
    """Domain class of a URL. ``basis`` always states that this is a class of site, not a verdict on content."""

    note = "a class of web domain, NOT a judgement that the content is true"
    text = str(url or "").strip()
    if not text:
        return {"reliability": Reliability.UNKNOWN, "domain": None, "basis": "no URL was given; " + note, "flags": ["no_url"]}
    try:
        parts = urlsplit(text if "://" in text else "//" + text)
    except ValueError:
        return {"reliability": Reliability.UNKNOWN, "domain": None, "basis": "the URL could not be parsed; " + note, "flags": ["bad_url"]}
    if parts.scheme and parts.scheme.lower() not in ("http", "https"):
        return {"reliability": Reliability.UNKNOWN, "domain": None, "basis": f"scheme '{parts.scheme}' is not http(s); " + note, "flags": ["not_http"]}

    host = (parts.hostname or "").lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    if not host or "." not in host:
        return {"reliability": Reliability.UNKNOWN, "domain": None, "basis": "no usable host name; " + note, "flags": ["no_host"]}
    try:
        ipaddress.ip_address(host)
        return {"reliability": Reliability.UNKNOWN, "domain": host, "basis": "the host is a bare IP address; " + note, "flags": ["ip_host"]}
    except ValueError:
        pass

    domain = registrable_domain(host)
    labels = host.split(".")
    tld = labels[-1]
    second = labels[-2] if len(labels) >= 2 else ""

    if tld in _OFFICIAL_TLDS:
        return {"reliability": Reliability.OFFICIAL, "domain": domain, "basis": f".{tld} domain; " + note, "flags": []}
    if len(tld) == 2 and second in _OFFICIAL_SLD:
        return {"reliability": Reliability.OFFICIAL, "domain": domain, "basis": f".{second}.{tld} domain; " + note, "flags": []}
    if domain in _OFFICIAL_DOMAINS or host in _OFFICIAL_DOMAINS or any(domain.endswith("." + d) for d in _OFFICIAL_DOMAINS):
        return {"reliability": Reliability.OFFICIAL, "domain": domain, "basis": f"{domain} is on the intergovernmental allow-list; " + note, "flags": []}
    if domain in _REFERENCE_DOMAINS:
        return {"reliability": Reliability.REFERENCE, "domain": domain, "basis": f"{domain} is a recognised reference or scholarly publisher; " + note, "flags": []}
    return {"reliability": Reliability.GENERAL, "domain": domain, "basis": "an ordinary web domain; " + note, "flags": []}


# ---------------------------------------------------------------------------
# text helpers
# ---------------------------------------------------------------------------


def clean_text(value: Any, limit: int = 4000) -> str:
    text = _CONTROL.sub(" ", str(value) if not isinstance(value, str) else value).strip()
    return text[:limit]


def _highlights_of(item: Dict[str, Any]) -> List[str]:
    raw = item.get("highlights")
    if raw is None:
        for key in ("snippet", "content", "summary", "text", "description"):
            if isinstance(item.get(key), str) and item[key].strip():
                raw = [item[key]]
                break
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return []
    return [clean_text(h) for h in raw if isinstance(h, str) and h.strip()]


def published_from_text(title: str, highlights: Sequence[str]) -> Optional[Tuple[datetime, str, str]]:
    """
    A date that a text EXPLICITLY labels as published/posted/updated/dated.
    Any other date in a text is only 'mentioned' and is never used as the publication date.
    """

    from .temporal import parse_datetime  # local import keeps the module header small

    for text in [title, *highlights]:
        for label in _PUB_LABEL.finditer(text or ""):
            tail = text[label.end(): label.end() + 40]
            mentions = extract_dates(tail)
            if mentions and mentions[0].start <= 2:
                parsed = parse_datetime(tail[mentions[0].start: mentions[0].end])
                if parsed:
                    return parsed[0], parsed[1], f"labelled '{label.group(0).strip()}' in the text"
    return None


def _shingles(text: str, size: int = 5) -> frozenset:
    words = re.findall(r"[a-z0-9]+", text.lower())
    if len(words) < size:
        return frozenset({tuple(words)}) if words else frozenset()
    return frozenset(tuple(words[i: i + size]) for i in range(len(words) - size + 1))


def _jaccard(a: frozenset, b: frozenset) -> float:
    return len(a & b) / len(a | b) if (a or b) else 0.0


def topic_terms(question_terms: Iterable[str]) -> List[str]:
    """Question terms that can carry topic: instruction words ('explain', 'compare', 'two' ...) are dropped."""

    seen, out = set(), []
    for term in question_terms or []:
        term = str(term).lower()
        if term and term not in _INSTRUCTION_TERMS and term not in seen:
            seen.add(term)
            out.append(term)
    return out


def bm25_relevance(documents: Sequence[Sequence[str]], terms: Sequence[str], k1: float = 1.2, b: float = 0.75) -> List[float]:
    """
    A small BM25 over the documents at hand, normalised to 0..1 against a document of average length that
    contains every question term once. Returns one number per document; all zeros when there are no terms.
    """

    n = len(documents)
    if n == 0 or not terms:
        return [0.0] * n
    lengths = [max(1, len(d)) for d in documents]
    avg = sum(lengths) / n
    counts = [{t: 0 for t in terms} for _ in documents]
    for i, doc in enumerate(documents):
        for token in doc:
            if token in counts[i]:
                counts[i][token] += 1
    idf: Dict[str, float] = {}
    for t in terms:
        df = sum(1 for c in counts if c[t] > 0)
        idf[t] = max(0.5, math.log(1.0 + (n - df + 0.5) / (df + 0.5)))
    ideal = sum(idf.values())
    scores = []
    for i in range(n):
        total = 0.0
        for t in terms:
            tf = counts[i][t]
            if tf:
                total += idf[t] * (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * lengths[i] / avg))
        scores.append(round(min(1.0, total / ideal), 3))
    return scores


# ---------------------------------------------------------------------------
# the evaluator
# ---------------------------------------------------------------------------


class SourceEvaluator:
    VERSION = "1.0.0"

    LIMITS = (
        "reliability is a class of web domain, not a judgement that content is true",
        "relevance is lexical overlap with the question; it cannot detect that a page uses the same word to mean something else",
        "independence = different registrable domain and non-duplicated text; independence of origin cannot be proven from text",
        "a missing publication date is reported UNDATED and is never assumed recent",
    )

    def evaluate(self, results: Any, question_terms: Iterable[str], as_of: datetime, sensitivity: str) -> Dict[str, Any]:
        warnings: List[str] = []
        raw_items = list(results) if isinstance(results, (list, tuple)) else []
        if results is not None and not isinstance(results, (list, tuple)):
            warnings.append("results were not a list and were ignored")
        if len(raw_items) > MAX_SOURCES:
            warnings.append(f"{len(raw_items) - MAX_SOURCES} source(s) beyond the first {MAX_SOURCES} were not evaluated")
            raw_items = raw_items[:MAX_SOURCES]

        sources: List[Dict[str, Any]] = []
        evidence: List[Dict[str, Any]] = []
        texts: List[str] = []
        bodies: List[str] = []              # body text only: a syndicated copy often has a different headline
        skipped = 0

        for item in raw_items:
            if not isinstance(item, dict):
                skipped += 1
                continue
            highlights = _highlights_of(item)[:MAX_HIGHLIGHTS_PER_SOURCE]
            title = clean_text(item.get("title") or "", 300)
            if not highlights and not title:
                skipped += 1
                continue

            sid = f"S{len(sources) + 1}"
            cls = classify_url(item.get("url"))
            published, precision, basis = None, "day", "none"
            from_field = published_from_item(item)
            if from_field:
                published, precision = from_field
                basis = "field"
            else:
                from_text = published_from_text(title, highlights)
                if from_text:
                    published, precision, label = from_text
                    basis = "text"
            fresh = freshness(published, precision, as_of, sensitivity)

            sources.append({
                "id": sid, "title": title, "url": clean_text(item.get("url") or "", 500) or None,
                "publisher": clean_text(item.get("source") or "", 120) or None,
                "domain": cls["domain"], "reliability": cls["reliability"], "reliability_weight": RELIABILITY_WEIGHT[cls["reliability"]],
                "reliability_basis": cls["basis"], "flags": list(cls["flags"]),
                "published": published.isoformat() if published else None, "published_precision": precision if published else None,
                "published_basis": basis, "freshness": fresh,
                "highlight_count": len(highlights), "relevance": 0.0, "off_topic": False, "independence_group": None,
            })
            texts.append(" ".join([title, *highlights]))
            bodies.append(" ".join(highlights) if highlights else title)

            for highlight in highlights:
                if len(evidence) >= MAX_EVIDENCE:
                    break
                shown = highlight[:MAX_EVIDENCE_CHARS]
                evidence.append({
                    "id": f"E{len(evidence) + 1}", "source_id": sid, "text": shown, "truncated": len(highlight) > MAX_EVIDENCE_CHARS,
                    "verbatim": True, "dates": [d.to_dict() for d in extract_dates(shown)], "numbers": extract_numbers(shown),
                })
        if len(evidence) >= MAX_EVIDENCE:
            warnings.append(f"evidence was capped at {MAX_EVIDENCE} items")
        if skipped:
            warnings.append(f"{skipped} result(s) had no usable title or text and were skipped")

        # relevance
        terms = topic_terms(question_terms)
        documents = [content_terms(text) for text in texts]
        for source, score in zip(sources, bm25_relevance(documents, terms)):
            source["relevance"] = score
            source["off_topic"] = bool(terms) and score < OFF_TOPIC_BELOW
        if sources and not terms:
            warnings.append("the question has no topic terms, so relevance could not be scored")

        # independence groups (same registrable domain, or near-identical text)
        parent = list(range(len(sources)))

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        shingle_sets = [_shingles(t) for t in bodies]
        for i in range(len(sources)):
            for j in range(i + 1, len(sources)):
                same_domain = sources[i]["domain"] and sources[i]["domain"] == sources[j]["domain"]
                duplicate = _jaccard(shingle_sets[i], shingle_sets[j]) > NEAR_DUPLICATE_JACCARD
                if same_domain or duplicate:
                    parent[find(j)] = find(i)
        labels: Dict[int, str] = {}
        groups: Dict[str, str] = {}
        for index, source in enumerate(sources):
            root = find(index)
            labels.setdefault(root, f"G{len(labels) + 1}")
            source["independence_group"] = labels[root]
            groups[source["id"]] = labels[root]

        usable = [s for s in sources if s["highlight_count"] > 0]
        relevant = [s for s in usable if not s["off_topic"]]
        summary = {
            "source_count": len(sources), "evidence_count": len(evidence),
            "independent_source_count": len({s["independence_group"] for s in usable}),
            "independent_relevant_source_count": len({s["independence_group"] for s in relevant}),
            "off_topic_sources": [s["id"] for s in sources if s["off_topic"]],
            "undated_sources": [s["id"] for s in sources if s["freshness"]["class"] in ("UNDATED", "FUTURE_DATED")],
            "stale_sources": [s["id"] for s in sources if s["freshness"]["class"] == "STALE"],
            "fresh_sources": [s["id"] for s in sources if s["freshness"]["class"] in ("FRESH", "ACCEPTABLE", "NOT_TIME_SENSITIVE")],
            "by_reliability": {cls: sum(1 for s in sources if s["reliability"] == cls) for cls in RELIABILITY_WEIGHT},
        }
        return {"sources": sources, "evidence": evidence, "groups": groups, "summary": summary, "warnings": warnings, "limits": list(self.LIMITS)}


__all__ = ["SourceEvaluator", "bm25_relevance", "classify_url", "clean_text", "published_from_text", "registrable_domain", "topic_terms"]
