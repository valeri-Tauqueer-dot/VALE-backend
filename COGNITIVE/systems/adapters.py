"""
VALE COGNITIVE — Cross-brain adapters

MCVL can only verify what it is handed. This module reads what the other
brains actually leave in a task's shared state and turns it into the claims
and evidence MCVL understands. It READS state; it never changes another
brain's keys.

    internet_results           -> the evidence pool (web pages are undated in
                                  this system unless a source says otherwise,
                                  and that is reported, not hidden)
    legend_result              -> LEGEND's packaged claims (route == "MCVL"),
                                  produced by LEGEND, so never self-certifying
    marco_analysis             -> MARCO's FACT / INFERENCE / HYPOTHESIS /
                                  SCENARIO claims with the sources they came
                                  from, plus its verification requests
    <brain>_claims             -> any other brain that publishes a claims list
    contributions of kind      -> claim / finding / assertion
    challenge dicts            -> FEELING-style MCVLChallenge objects

Search is bounded (depth, node count, result count) so a very large state
cannot slow a request down.

Standard library only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from .contracts import (
    Claim,
    Consequence,
    Epistemic,
    Evidence,
    Provenance,
    Stance,
    bounded,
    clip,
    iso,
    parse_time,
    utc_now,
)
from .mcvl import _DAY, _FAST, _LIVE, _RECENT, as_claim, as_evidence, infer_consequence, infer_volatility, max_consequence

MAX_NODES = 6000
MAX_CLAIMS_PER_PRODUCER = 40
CLAIM_CONTRIBUTION_KINDS = ("claim", "claims", "finding", "findings", "assertion", "assertions")

_MARCO_KINDS = {
    "FACT": Epistemic.FACT, "INFERENCE": Epistemic.INFERENCE, "HYPOTHESIS": Epistemic.HYPOTHESIS,
    "SCENARIO": Epistemic.SCENARIO, "UNKNOWN": Epistemic.UNKNOWN,
}
_MARCO_SKIP = ("CONTRADICTION", "UNCERTAINTY", "EVIDENCE")
_QUOTED = re.compile(r"[\u201c\"]([^\u201d\"]{8,})[\u201d\"]")


@dataclass
class Material:
    claims: List[Claim] = field(default_factory=list)
    pool: List[Evidence] = field(default_factory=list)
    requests: List[Dict[str, Any]] = field(default_factory=list)
    challenges: List[Dict[str, Any]] = field(default_factory=list)
    context: Dict[str, Any] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)
    by_producer: Dict[str, int] = field(default_factory=dict)

    def summary(self) -> Dict[str, Any]:
        return {
            "claims": len(self.claims), "evidence_items": len(self.pool), "requests": len(self.requests),
            "challenges": len(self.challenges), "by_producer": dict(self.by_producer), "notes": list(self.notes),
        }


# ---------------------------------------------------------------------------
# Bounded traversal
# ---------------------------------------------------------------------------

def find_dicts(root: Any, predicate: Callable[[Mapping[str, Any]], bool], max_depth: int = 7,
               max_nodes: int = MAX_NODES, max_results: int = 40) -> List[Tuple[str, Mapping[str, Any]]]:
    """Breadth-first search for mappings matching `predicate`. Never raises."""

    found: List[Tuple[str, Mapping[str, Any]]] = []
    queue: List[Tuple[str, Any, int]] = [("", root, 0)]
    visited = 0

    while queue and visited < max_nodes and len(found) < max_results:
        path, node, depth = queue.pop(0)
        visited += 1

        try:
            if isinstance(node, Mapping):
                if predicate(node):
                    found.append((path, node))
                    continue

                if depth < max_depth:
                    queue.extend((f"{path}/{k}", v, depth + 1) for k, v in list(node.items())[:60]
                                 if isinstance(v, (Mapping, list, tuple)))
            elif isinstance(node, (list, tuple)) and depth < max_depth:
                queue.extend((f"{path}[{i}]", v, depth + 1) for i, v in enumerate(list(node)[:60])
                             if isinstance(v, (Mapping, list, tuple)))
        except Exception:
            continue

    return found


def _label(producer: str, ident: Any) -> str:
    return f"{producer}:{ident}" if ident not in (None, "") else ""


# ---------------------------------------------------------------------------
# Collectors
# ---------------------------------------------------------------------------

def _internet(shared: Mapping[str, Any], marco_sources: Mapping[str, Mapping[str, Any]], now_iso: str) -> List[Evidence]:
    pool: List[Evidence] = []
    results = shared.get("internet_results")

    if not isinstance(results, (list, tuple)):
        return pool

    for item in list(results)[:40]:
        if not isinstance(item, Mapping):
            continue

        data = dict(item)
        url = str(data.get("url") or "")
        extra = marco_sources.get(url)

        if extra:                                      # MARCO already parsed dates and reliability for this page
            data.setdefault("published", extra.get("published"))
            data.setdefault("reliability", extra.get("reliability_weight"))

        evidence = as_evidence(data, producer=str(data.get("source") or "web"))

        if evidence is None:
            continue

        if not evidence.provenance.retrieved_at:
            evidence.provenance.retrieved_at = now_iso
            evidence.provenance.transformations.append("adapter: retrieval time approximated by task time")

        pool.append(evidence)

    return pool


def _legend(shared: Mapping[str, Any]) -> Tuple[List[Claim], List[str]]:
    claims: List[Claim] = []
    notes: List[str] = []
    result = shared.get("legend_result")

    if not isinstance(result, Mapping):
        return claims, notes

    for path, package in find_dicts(result, lambda d: str(d.get("route", "")).upper() == "MCVL"
                                    and isinstance(d.get("claims"), list)):
        dataset = package.get("dataset") if isinstance(package.get("dataset"), Mapping) else {}
        issues: List[str] = []

        if not dataset:
            issues.append("the package carries no dataset reference, so the data behind it cannot be identified")
        elif not dataset.get("content_hash"):
            issues.append("the dataset has no content hash, so its integrity cannot be checked")

        for raw in list(package["claims"])[:MAX_CLAIMS_PER_PRODUCER]:
            claim = as_claim(raw, producer="LEGEND")

            if claim is None:
                continue

            claim.id = _label("LEGEND", (raw.get("id") if isinstance(raw, Mapping) else None) or len(claims) + 1)
            claim.metadata["dataset"] = bounded(dataset, depth=2, items=6, text=80)
            claim.metadata["integrity_issues"] = list(issues)
            claims.append(claim)

    if claims:
        notes.append(f"LEGEND packaged {len(claims)} claim(s) for verification")

    return claims, notes


def _strip_attribution(statement: str) -> str:
    """MARCO words a fact as: S2 (site, date) reports: “the statement”. Verify the statement."""

    quoted = _QUOTED.findall(statement or "")

    return max(quoted, key=len).strip() if quoted else (statement or "").strip()


def _marco(shared: Mapping[str, Any]) -> Tuple[List[Claim], List[Dict[str, Any]], Dict[str, Mapping[str, Any]], Dict[str, Any], List[str]]:
    claims: List[Claim] = []
    notes: List[str] = []
    analysis = shared.get("marco_analysis")
    requests = [dict(r) for r in (shared.get("marco_verification_requests") or []) if isinstance(r, Mapping) and r.get("status", "PENDING") == "PENDING"]
    sources_by_url: Dict[str, Mapping[str, Any]] = {}
    scope: Dict[str, Any] = {}

    if not isinstance(analysis, Mapping):
        return claims, requests, sources_by_url, scope, notes

    scope = dict(analysis.get("scope") or {}) if isinstance(analysis.get("scope"), Mapping) else {}
    sources = {str(s.get("id")): s for s in (analysis.get("sources") or []) if isinstance(s, Mapping) and s.get("id")}
    evidence_items = {str(e.get("id")): e for e in (analysis.get("evidence") or []) if isinstance(e, Mapping) and e.get("id")}

    for source in sources.values():
        if source.get("url"):
            sources_by_url[str(source["url"])] = source

    def origin_evidence(ref_ids: Iterable[Any]) -> List[Evidence]:
        out: List[Evidence] = []

        for ref in list(ref_ids)[:12]:
            item = evidence_items.get(str(ref))

            if not item:
                continue

            source = sources.get(str(item.get("source_id")), {})
            built = as_evidence({
                "content": item.get("text"), "url": source.get("url"), "source": source.get("domain") or source.get("publisher"),
                "published": source.get("published"), "reliability": source.get("reliability_weight"),
                "stance": "supports", "claim_origin": True, "id": f"MARCO:{item.get('id')}",
            }, producer="MARCO")

            if built is not None:
                out.append(built)

        return out

    by_claim_id: Dict[str, Mapping[str, Any]] = {}

    for raw in list(analysis.get("claims") or [])[:200]:
        if not isinstance(raw, Mapping):
            continue

        by_claim_id[str(raw.get("id"))] = raw
        label = str(raw.get("label") or "").upper()

        if label in _MARCO_SKIP or label not in _MARCO_KINDS or len(claims) >= MAX_CLAIMS_PER_PRODUCER:
            continue

        text = _strip_attribution(str(raw.get("statement") or ""))

        if not text:
            continue

        claim = Claim(text=text, id=_label("MARCO", raw.get("id")), kind=_MARCO_KINDS[label], producer="MARCO",
                      evidence=origin_evidence(raw.get("evidence_refs") or raw.get("refs") or []),
                      metadata={"marco_claim_id": raw.get("id"), "marco_label": label, "material": bool(raw.get("material"))})
        claims.append(claim)

    for request in requests:
        request["_claim"] = by_claim_id.get(str(request.get("claim_id")))
        request["_evidence_texts"] = [
            str(evidence_items[str(r)].get("text")) for r in (request.get("evidence_refs") or [])
            if str(r) in evidence_items
        ][:6]

    if claims:
        notes.append(f"MARCO supplied {len(claims)} claim(s) and {len(requests)} pending verification request(s)")

    return claims, requests, sources_by_url, scope, notes


def _generic(shared: Mapping[str, Any], contributions: Iterable[Any]) -> Tuple[List[Claim], List[str]]:
    claims: List[Claim] = []
    notes: List[str] = []
    handled = ("legend_result", "marco_analysis")

    for key, value in list(shared.items()):
        if key in handled or not key.endswith("_claims") or key.startswith(("marco_", "cognitive_")):
            continue

        if not isinstance(value, (list, tuple)):
            continue

        producer = key.split("_", 1)[0].upper()

        for index, raw in enumerate(list(value)[:MAX_CLAIMS_PER_PRODUCER], 1):
            claim = as_claim(raw, producer=producer)

            if claim is not None:
                claim.id = _label(producer, (raw.get("id") if isinstance(raw, Mapping) else None) or index)
                claims.append(claim)

    for contribution in contributions:
        try:
            if str(getattr(contribution, "kind", "")).lower() not in CLAIM_CONTRIBUTION_KINDS:
                continue

            producer = str(getattr(contribution, "brain", "UNKNOWN")).upper()
            content = getattr(contribution, "content", None)
            items = content if isinstance(content, (list, tuple)) else [content]

            for index, raw in enumerate(items[:MAX_CLAIMS_PER_PRODUCER], 1):
                claim = as_claim(raw, producer=producer)

                if claim is not None:
                    claim.id = _label(producer, f"contribution{index}") if claim.id.startswith("clm_") else claim.id
                    if getattr(contribution, "confidence", None) and claim.confidence is None:
                        claim.confidence = float(contribution.confidence)
                    claims.append(claim)
        except Exception:
            continue

    if claims:
        notes.append(f"{len(claims)} claim(s) were found in generic claim lists and contributions")

    return claims, notes


def _context(state: Any, shared: Mapping[str, Any], marco_scope: Mapping[str, Any]) -> Dict[str, Any]:
    message = str(getattr(state, "user_message", "") or "")
    plan = shared.get("task_plan") if isinstance(shared.get("task_plan"), Mapping) else {}
    task_type = str(plan.get("task_type") or "").upper()

    sensitivity = str(marco_scope.get("time_sensitivity") or "").upper()
    asked_now = bool(_LIVE.search(message) or _DAY.search(message))
    time_sensitive = bool(
        marco_scope.get("needs_live_data")
        or sensitivity in ("CURRENT", "LIVE", "REAL_TIME", "REALTIME")
        or asked_now
        or (task_type == "MARKET_INTELLIGENCE" and (_FAST.search(message) or _RECENT.search(message)))
    )

    # How fresh must the evidence be? Follow what the user asked, not a blanket rule.
    freshness_class = infer_volatility(message) if time_sensitive else None

    if time_sensitive and freshness_class in ("SLOW", "STATIC", None):
        freshness_class = "LIVE" if (marco_scope.get("needs_live_data") or sensitivity in ("LIVE", "REAL_TIME", "REALTIME")) else "DAY"

    consequence = max_consequence(
        infer_consequence(message),
        Consequence.MEDIUM if task_type == "MARKET_INTELLIGENCE" else Consequence.LOW,
    )

    return {
        "time_sensitive": time_sensitive, "freshness_class": freshness_class, "consequence": consequence,
        "task_type": task_type or None,
        "marco_time_sensitivity": sensitivity or None, "now": iso(),
        "request_excerpt": clip(message, 120),
    }


def collect(state: Any) -> Material:
    """Read the task's shared state into MCVL material. Never raises, never writes."""

    material = Material()

    try:
        shared = dict(getattr(state, "shared", {}) or {})
    except Exception:
        shared = {}

    now_iso = iso()

    try:
        marco_claims, requests, sources_by_url, scope, marco_notes = _marco(shared)
    except Exception as exc:
        marco_claims, requests, sources_by_url, scope, marco_notes = [], [], {}, {}, [f"MARCO output could not be read ({type(exc).__name__})"]

    try:
        legend_claims, legend_notes = _legend(shared)
    except Exception as exc:
        legend_claims, legend_notes = [], [f"LEGEND output could not be read ({type(exc).__name__})"]

    try:
        material.pool = _internet(shared, sources_by_url, now_iso)
    except Exception as exc:
        material.pool = []
        material.notes.append(f"web evidence could not be read ({type(exc).__name__})")

    try:
        contributions = list(state.all_contributions()) if hasattr(state, "all_contributions") else []
        generic_claims, generic_notes = _generic(shared, contributions)
    except Exception as exc:
        generic_claims, generic_notes = [], [f"generic claims could not be read ({type(exc).__name__})"]

    material.claims = (legend_claims + marco_claims + generic_claims)

    # De-duplicate ids so one claim is never verified twice
    seen: Dict[str, int] = {}

    for claim in material.claims:
        seen[claim.id] = seen.get(claim.id, 0) + 1

        if seen[claim.id] > 1:
            claim.id = f"{claim.id}#{seen[claim.id]}"

    material.requests = requests
    material.notes += marco_notes + legend_notes + generic_notes

    try:
        material.challenges = [
            dict(d) for _, d in find_dicts({k: v for k, v in shared.items() if not k.startswith("cognitive_")},
                                           lambda d: "challenge_id" in d and "claim" in d, max_results=10)
        ]
    except Exception:
        material.challenges = []

    for claim in material.claims:
        material.by_producer[claim.producer] = material.by_producer.get(claim.producer, 0) + 1

    material.context = _context(state, shared, scope)

    if not material.pool:
        material.notes.append("no web evidence was available in this task")

    return material


def compact_report(report: Mapping[str, Any], max_claims: int = 25) -> Dict[str, Any]:
    """A state-sized version of a verification report (per-claim evidence detail dropped)."""

    claims = []

    for claim in list(report.get("claims") or [])[:max_claims]:
        claims.append({
            "claim_id": claim.get("claim_id"), "claim": clip(claim.get("claim"), 200), "status": claim.get("status"),
            "action": claim.get("action"), "kind": claim.get("kind"), "volatility": claim.get("volatility"),
            "consequence": claim.get("consequence"), "producer": claim.get("producer"),
            "support": claim.get("support"), "against": claim.get("against"),
            "independent_sources": claim.get("independent_sources"), "required_sources": claim.get("required_sources"),
            "claimed_confidence": claim.get("claimed_confidence"), "revised_confidence": claim.get("revised_confidence"),
            "critical_missing": list(claim.get("critical_missing") or [])[:3], "missing": list(claim.get("missing") or [])[:3],
            "reasons": list(claim.get("reasons") or [])[:3],
            "needs_independent_verification": claim.get("needs_independent_verification"),
            "contradictions": [c.get("explanation") for c in (claim.get("contradictions") or [])[:2]],
        })

    return {**{k: v for k, v in report.items() if k not in ("claims", "contradictions")},
            "claims": claims, "contradictions": list(report.get("contradictions") or [])[:10],
            "claims_truncated": max(0, len(report.get("claims") or []) - max_claims)}


__all__ = ["Material", "collect", "compact_report", "find_dicts"]
