"""
VALE MARCO - Verification Adapter

File:
    MARCO/engine/verification.py

Purpose (MARCO architecture, sections 4 and 7):
    MARCO generates and reasons about claims; MCVL or the designated verifier
    checks them. This adapter does the hand-off in both directions:

    OUT   build verification REQUESTS for the claims that most need checking
          (reason codes, priority, the specific checks to run);
    IN    record a verifier's VERDICT and route it into the ledger - the only
          way a hypothesis can become a fact.

MARCO never verifies anything itself here. A verdict is accepted only from a
named party that is not MARCO. A request is a message for the verifier; this
module does not dispatch it (UNITY / the network routes it) and does not wait
for an answer.

Reason codes:
    CONTRADICTION    sources conflict and nobody has resolved it     -> HIGH
    HIGH_IMPACT      the question is a decision in finance/health/law -> HIGH
                     when combined with any other reason
    SINGLE_SOURCE    the claim rests on one independence group
    TIME_SENSITIVE   the claim describes a changing state
    LOW_RELIABILITY  every supporting source is of unknown standing
    CAUSAL_CLAIM     a hypothesis with some support that asserts a cause
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional

from .ledger import VERDICTS, EpistemicLedger, LedgerError, is_marco
from .models import RELIABILITY_WEIGHT, Label, jsonable

MAX_REQUESTS_PER_ANALYSIS = 25
MAX_REGISTRY = 300
HIGH_IMPACT_DOMAINS = ("finance", "health", "law")
SUGGESTED_VERIFIERS = ("COGNITIVE", "MCVL")
CAUSAL_KINDS = ("DIRECT", "REVERSE", "MEDIATED", "COMMON_CAUSE")
STATUS_BY_VERDICT = {"CONFIRMED": "CONFIRMED_BY_VERIFIER", "REFUTED": "REFUTED", "INCONCLUSIVE": "INCONCLUSIVE"}

CHECKS = {
    "CONTRADICTION": "decide which of the conflicting items is right, or whether they describe different things (period, definition, entity)",
    "HIGH_IMPACT": "review the claim before any decision relies on it",
    "SINGLE_SOURCE": "find at least one independent source that states the same thing",
    "TIME_SENSITIVE": "confirm that the statement or figure is current as of {as_of}",
    "LOW_RELIABILITY": "check the claim against a primary or official source",
    "CAUSAL_CLAIM": "test the hypothesis against its discriminating tests (timing, controls, replication)",
}


class VerificationError(ValueError):
    """A verification operation that cannot be accepted."""


class VerificationAdapter:
    VERSION = "1.0.0"

    def __init__(self, clock: Optional[Callable[[], datetime]] = None) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._requests: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._counter = 0

    # ------------------------------------------------------------------
    # OUT: build requests
    # ------------------------------------------------------------------

    def build_requests(self, ledger: EpistemicLedger, *, analysis_id: str, sensitivity: str = "TIMELESS",
                       domains: Optional[Iterable[str]] = None, intents: Optional[Iterable[str]] = None,
                       groups: Optional[Dict[str, str]] = None, source_info: Optional[Dict[str, Dict[str, Any]]] = None,
                       hypothesis_tiers: Optional[Dict[str, str]] = None, high_impact: Optional[bool] = None,
                       as_of: Optional[str] = None) -> List[Dict[str, Any]]:
        groups = groups or {}
        source_info = source_info or {}
        hypothesis_tiers = hypothesis_tiers or {}
        domains = list(domains or [])
        intents = list(intents or [])
        if high_impact is None:
            high_impact = bool(set(domains) & set(HIGH_IMPACT_DOMAINS)) and "EVALUATE" in intents
        time_sensitive = sensitivity in ("CURRENT", "FUTURE")
        stamp = as_of or self._clock().isoformat()

        def support(claim_id: str, depth: int = 0, seen: Optional[set] = None) -> List[str]:
            """Evidence ids a claim ultimately rests on."""

            seen = seen if seen is not None else set()
            claim = ledger.get(claim_id)
            if claim is None or claim_id in seen or depth > 6:
                return []
            seen.add(claim_id)
            if claim.label == Label.EVIDENCE:
                return [claim.id]
            found = list(claim.evidence_refs)
            for premise in claim.premises:
                found.extend(support(premise, depth + 1, seen))
            return list(dict.fromkeys(found))

        out: List[Dict[str, Any]] = []

        def make(claim, reasons: List[str], evidence_refs: List[str]) -> None:
            if not reasons:
                return
            sids = [ledger.get(e).source_id for e in evidence_refs if ledger.get(e) is not None and ledger.get(e).source_id]
            high = "CONTRADICTION" in reasons or ("HIGH_IMPACT" in reasons and len(reasons) > 1)
            out.append({
                "claim_id": claim.id, "label": claim.label, "statement": claim.statement[:300], "reasons": reasons,
                "priority": "HIGH" if high else "MEDIUM", "evidence_refs": evidence_refs[:12], "sources": list(dict.fromkeys(sids))[:12],
                "requested_checks": [CHECKS[r].format(as_of=stamp) for r in reasons],
                "verifier_capability": "verification", "suggested_verifiers": list(SUGGESTED_VERIFIERS),
            })

        for claim in ledger.claims():
            if claim.status in ("REFUTED", "RESOLVED", "CONFIRMED_BY_VERIFIER", "PROMOTED"):
                continue
            if claim.label == Label.CONTRADICTION:
                if claim.status == "OPEN" and claim.material:
                    reasons = ["CONTRADICTION"] + (["HIGH_IMPACT"] if high_impact else [])
                    make(claim, reasons, [r for r in claim.refs if ledger.get(r) is not None and ledger.get(r).label == Label.EVIDENCE])
            elif claim.label in (Label.FACT, Label.INFERENCE):
                refs = support(claim.id)
                sids = [ledger.get(e).source_id for e in refs if ledger.get(e) is not None and ledger.get(e).source_id]
                if not sids:
                    continue                      # it rests on no source (e.g. only on hypotheses): there is nothing to corroborate
                reasons = []
                if len({groups.get(s, s) for s in sids}) < 2:
                    reasons.append("SINGLE_SOURCE")
                if time_sensitive:
                    reasons.append("TIME_SENSITIVE")
                weights = [RELIABILITY_WEIGHT.get((source_info.get(s) or {}).get("reliability", "UNKNOWN"), RELIABILITY_WEIGHT["UNKNOWN"]) for s in sids]
                if weights and max(weights) < 0.5:
                    reasons.append("LOW_RELIABILITY")
                if reasons and high_impact:
                    reasons.append("HIGH_IMPACT")
                make(claim, reasons, refs)
            elif claim.label == Label.HYPOTHESIS:
                tier = hypothesis_tiers.get(claim.id) or claim.status
                if tier in ("SUPPORTED_WEAK", "CONTESTED") and (claim.meta or {}).get("kind") in CAUSAL_KINDS:
                    reasons = ["CAUSAL_CLAIM"] + (["HIGH_IMPACT"] if high_impact else [])
                    make(claim, reasons, list(claim.evidence_refs))

        out.sort(key=lambda r: 0 if r["priority"] == "HIGH" else 1)
        requests = []
        for item in out[:MAX_REQUESTS_PER_ANALYSIS]:
            self._counter += 1
            requests.append({"id": f"VR{self._counter}", "analysis_id": analysis_id, **item, "status": "PENDING", "created": stamp, "result": None})
        return jsonable(requests)

    # ------------------------------------------------------------------
    # registry
    # ------------------------------------------------------------------

    def register(self, requests: Iterable[Dict[str, Any]]) -> int:
        added = 0
        for request in requests or []:
            if not isinstance(request, dict) or not request.get("id"):
                continue
            self._requests[request["id"]] = dict(request)
            added += 1
        while len(self._requests) > MAX_REGISTRY:
            victim = next((k for k, v in self._requests.items() if v.get("status") != "PENDING"), next(iter(self._requests)))
            del self._requests[victim]
        return added

    def get(self, request_id: str) -> Optional[Dict[str, Any]]:
        request = self._requests.get(request_id)
        return dict(request) if request else None

    def pending(self, analysis_id: Optional[str] = None) -> List[Dict[str, Any]]:
        return [dict(r) for r in self._requests.values() if r.get("status") == "PENDING" and (analysis_id is None or r.get("analysis_id") == analysis_id)]

    def summary(self) -> Dict[str, Any]:
        by_status: Dict[str, int] = {}
        by_priority: Dict[str, int] = {}
        for r in self._requests.values():
            by_status[r["status"]] = by_status.get(r["status"], 0) + 1
            if r["status"] == "PENDING":
                by_priority[r["priority"]] = by_priority.get(r["priority"], 0) + 1
        return {"registered": len(self._requests), "by_status": by_status, "pending_by_priority": by_priority}

    # ------------------------------------------------------------------
    # IN: record a verifier's verdict
    # ------------------------------------------------------------------

    def record_result(self, request_id: str, verifier: str, verdict: str, basis: str = "",
                      ledger: Optional[EpistemicLedger] = None) -> Dict[str, Any]:
        request = self._requests.get(request_id)
        if request is None:
            raise VerificationError(f"unknown verification request {request_id!r}")
        if request.get("status") != "PENDING":
            raise VerificationError(f"request {request_id} already has a result ({request.get('status')})")
        who = str(verifier or "").strip()
        if not who:
            raise VerificationError("a verifier must be named")
        if is_marco(who):
            raise VerificationError("MARCO cannot verify its own claims; an independent verifier is required")
        verdict = str(verdict or "").strip().upper().replace("CONFIRMED_BY_VERIFIER", "CONFIRMED")
        if verdict not in VERDICTS:
            raise VerificationError(f"verdict must be one of {VERDICTS}")

        effect: Optional[Dict[str, Any]] = None
        if ledger is not None:
            claim = ledger.get(request["claim_id"])
            if claim is None:
                raise VerificationError(f"claim {request['claim_id']} is not in the ledger")
            try:
                if claim.label == Label.CONTRADICTION:
                    if verdict == "INCONCLUSIVE":
                        effect = {"claim": claim.id, "status": "OPEN", "note": "the verifier could not decide; the contradiction stays open"}
                    else:
                        resolved = ledger.resolve_contradiction(claim.id, who, f"verdict {verdict}: {basis or 'no basis given'}")
                        effect = {"claim": claim.id, "status": resolved.status}
                else:
                    effect = ledger.apply_verification(claim.id, who, verdict, basis)
            except LedgerError as exc:
                raise VerificationError(str(exc)) from exc

        decided = not (verdict == "INCONCLUSIVE")
        is_contradiction = request.get("label") == Label.CONTRADICTION
        request["status"] = ("RESOLVED" if decided else "INCONCLUSIVE") if is_contradiction else STATUS_BY_VERDICT[verdict]
        request["result"] = {"verifier": who[:60], "verdict": verdict, "basis": " ".join(str(basis or "").split())[:300],
                             "at": self._clock().isoformat(), "ledger_effect": effect}
        return jsonable({"request": dict(request), "ledger_effect": effect})


__all__ = ["CAUSAL_KINDS", "CHECKS", "HIGH_IMPACT_DOMAINS", "MAX_REQUESTS_PER_ANALYSIS", "VerificationAdapter", "VerificationError"]
