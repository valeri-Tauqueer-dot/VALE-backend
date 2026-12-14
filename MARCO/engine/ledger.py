"""
VALE MARCO - Epistemic Ledger

File:
    MARCO/engine/ledger.py

Purpose (MARCO architecture, section 4):
    Hold every statement MARCO makes under exactly one of the eight labels,
    and REFUSE to let a statement drift upward without evidence:

        EVIDENCE       a sourced item; ids are the evidence ids (E1, E2 ...)
        FACT           needs >= 1 EVIDENCE reference, a stated context, and no
                       open contradiction touching that evidence
        INFERENCE      needs premises and a stated rule; if any premise is (or
                       rests on) a HYPOTHESIS, it is conditional on it
        HYPOTHESIS     needs >= 1 testable prediction; carries NO confidence
        SCENARIO       needs explicit assumptions and a horizon; carries NO
                       probability
        UNCERTAINTY    a known limit; carries no confidence
        CONTRADICTION  conflicting items, open until someone else resolves it
        UNKNOWN        missing information; carries no confidence

    The only way a HYPOTHESIS becomes a FACT is ``apply_verification`` by a
    verifier that is not MARCO. A SCENARIO can never become a FACT.

The one number in the ledger is the EVIDENCE quality score (reliability weight
x relevance x freshness factor). It is a documented rubric, NOT a probability.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional

from .models import ALL_LABELS, RELIABILITY_WEIGHT, Label, Sensitivity, jsonable

MAX_CLAIMS = 1500
MAX_STATEMENT = 600

ID_PREFIX = {
    Label.EVIDENCE: "E", Label.FACT: "F", Label.INFERENCE: "I", Label.HYPOTHESIS: "H",
    Label.SCENARIO: "S", Label.UNCERTAINTY: "U", Label.CONTRADICTION: "C", Label.UNKNOWN: "K",
}
VERDICTS = ("CONFIRMED", "REFUTED", "INCONCLUSIVE")
FRESHNESS_FACTOR = {"FRESH": 1.0, "ACCEPTABLE": 0.85, "NOT_TIME_SENSITIVE": 1.0, "STALE": 0.4, "UNDATED": 0.4, "FUTURE_DATED": 0.3}
QUALITY_BASIS = "rubric: reliability weight x relevance x freshness factor; a heuristic score, NOT a probability"


class LedgerError(ValueError):
    """An invariant would be broken. The statement is refused, never silently adjusted."""


_MARCO_SUFFIXES = ("", "brain", "engine", "critic", "selfcritic", "ai", "internal", "core", "system", "vale", "valebrain")


def is_marco(name: Any) -> bool:
    """
    True for MARCO itself under any spelling (MARCO, marco_brain, verifier:MARCO, MARCO-Self-Critic, self):
    MARCO may never be its own verifier. A person who happens to be called "Marco Rossi" is not MARCO.
    """

    letters = re.sub(r"[^a-z]", "", str(name or "").lower().split(":")[-1])
    return letters in ("self", "selfcritic") or (letters.startswith("marco") and letters[5:] in _MARCO_SUFFIXES)


def evidence_quality(reliability: str, relevance: float, freshness_class: str, sensitivity: str = Sensitivity.CURRENT) -> Dict[str, Any]:
    weight = RELIABILITY_WEIGHT.get(reliability, RELIABILITY_WEIGHT["UNKNOWN"])
    factor = FRESHNESS_FACTOR.get(freshness_class, 0.4)
    if freshness_class == "UNDATED" and sensitivity in (Sensitivity.HISTORICAL, Sensitivity.TIMELESS):
        factor = 0.8                       # an undated source matters less when the question is not time-sensitive
    try:
        rel = max(0.0, min(1.0, float(relevance)))
    except (TypeError, ValueError):
        rel = 0.0
    return {"score": round(weight * rel * factor, 3), "basis": QUALITY_BASIS,
            "components": {"reliability_weight": weight, "relevance": round(rel, 3), "freshness_factor": factor, "freshness_class": freshness_class}}


def _bound(text: Any, limit: int = MAX_STATEMENT) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 3] + "..."


class Claim:
    """One labelled statement. Plain attributes so that ``validate()`` can catch tampering."""

    __slots__ = ("id", "label", "statement", "status", "evidence_refs", "premises", "rule", "conditional_on", "context",
                 "predictions", "assumptions", "horizon", "triggers", "indicators", "refs", "confidence", "confidence_basis",
                 "material", "source_id", "origin", "verification", "promoted_from", "meta")

    def __init__(self, id: str, label: str, statement: str, **fields: Any) -> None:
        self.id, self.label, self.statement = id, label, statement
        self.status = fields.get("status", "ASSERTED")
        self.evidence_refs: List[str] = list(fields.get("evidence_refs") or [])
        self.premises: List[str] = list(fields.get("premises") or [])
        self.rule: Optional[str] = fields.get("rule")
        self.conditional_on: List[str] = list(fields.get("conditional_on") or [])
        self.context: Optional[str] = fields.get("context")
        self.predictions: List[Dict[str, str]] = list(fields.get("predictions") or [])
        self.assumptions: List[str] = list(fields.get("assumptions") or [])
        self.horizon: Optional[str] = fields.get("horizon")
        self.triggers: List[str] = list(fields.get("triggers") or [])
        self.indicators: List[str] = list(fields.get("indicators") or [])
        self.refs: List[str] = list(fields.get("refs") or [])
        self.confidence: Optional[float] = fields.get("confidence")
        self.confidence_basis: Optional[str] = fields.get("confidence_basis")
        self.material: bool = bool(fields.get("material", False))
        self.source_id: Optional[str] = fields.get("source_id")
        self.origin: str = fields.get("origin", "MARCO")
        self.verification: Optional[Dict[str, Any]] = fields.get("verification")
        self.promoted_from: Optional[str] = fields.get("promoted_from")
        self.meta: Dict[str, Any] = dict(fields.get("meta") or {})

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Claim":
        """Rebuild a claim from its stored form (the invariants are NOT re-applied here; ``validate()`` checks them)."""

        fields = {k: data.get(k) for k in ("status", "evidence_refs", "premises", "rule", "conditional_on", "context", "predictions", "assumptions",
                                           "horizon", "triggers", "indicators", "refs", "confidence", "confidence_basis", "source_id", "verification",
                                           "promoted_from", "meta")}
        fields = {k: v for k, v in fields.items() if v is not None}
        fields["material"] = bool(data.get("material", False))
        fields["origin"] = data.get("origin", "MARCO")
        return cls(str(data.get("id", "")), str(data.get("label", "")), str(data.get("statement", "")), **fields)

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"id": self.id, "label": self.label, "statement": self.statement, "status": self.status, "origin": self.origin}
        for name in ("evidence_refs", "premises", "conditional_on", "predictions", "assumptions", "triggers", "indicators", "refs"):
            value = getattr(self, name)
            if value:
                out[name] = list(value)
        for name in ("rule", "context", "horizon", "confidence", "confidence_basis", "source_id", "verification", "promoted_from"):
            value = getattr(self, name)
            if value is not None:
                out[name] = value
        if self.material:
            out["material"] = True
        if self.meta:
            out["meta"] = self.meta
        return jsonable(out)


class EpistemicLedger:
    VERSION = "1.0.0"

    def __init__(self, clock: Optional[Callable[[], datetime]] = None) -> None:
        self._claims: Dict[str, Claim] = {}
        self._order: List[str] = []
        self._counters: Dict[str, int] = {}
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    @classmethod
    def from_dict(cls, data: Dict[str, Any], clock: Optional[Callable[[], datetime]] = None) -> "EpistemicLedger":
        """
        Restore a ledger from ``to_dict()`` output (used when a stored analysis later receives a verifier's verdict).
        Claims are loaded as stored; call ``validate()`` afterwards - a stored ledger that fails it must not be trusted.
        """

        ledger = cls(clock=clock)
        for item in (data or {}).get("claims", []):
            claim = Claim.from_dict(item)
            ledger._store(claim)
            match = re.match(r"^([A-Z]+?)(\d+)$", claim.id)
            if match:
                ledger._counters[match.group(1)] = max(ledger._counters.get(match.group(1), 0), int(match.group(2)))
        return ledger

    # ------------------------------------------------------------------
    # basic access
    # ------------------------------------------------------------------

    def get(self, claim_id: str) -> Optional[Claim]:
        return self._claims.get(claim_id)

    def claims(self, label: Optional[str] = None) -> List[Claim]:
        return [self._claims[i] for i in self._order if label is None or self._claims[i].label == label]

    def __len__(self) -> int:
        return len(self._order)

    def counts(self) -> Dict[str, int]:
        out = {label: 0 for label in ALL_LABELS}
        for claim in self._claims.values():
            out[claim.label] = out.get(claim.label, 0) + 1
        return out

    def _next_id(self, label: str) -> str:
        prefix = ID_PREFIX[label]
        while True:
            self._counters[prefix] = self._counters.get(prefix, 0) + 1
            candidate = f"{prefix}{self._counters[prefix]}"
            if candidate not in self._claims:
                return candidate

    def _store(self, claim: Claim) -> Claim:
        if len(self._order) >= MAX_CLAIMS:
            raise LedgerError(f"the ledger is full ({MAX_CLAIMS} claims)")
        if claim.id in self._claims:
            raise LedgerError(f"duplicate claim id {claim.id}")
        self._claims[claim.id] = claim
        self._order.append(claim.id)
        return claim

    def _require(self, claim_id: str, *labels: str) -> Claim:
        claim = self._claims.get(claim_id)
        if claim is None:
            raise LedgerError(f"unknown claim id {claim_id!r}")
        if labels and claim.label not in labels:
            raise LedgerError(f"{claim_id} is a {claim.label}, expected {' or '.join(labels)}")
        return claim

    def open_contradictions(self) -> List[Claim]:
        return [c for c in self.claims(Label.CONTRADICTION) if c.status == "OPEN"]

    def _contested_refs(self) -> set:
        refs = set()
        for contradiction in self.open_contradictions():
            refs.update(contradiction.refs)
        return refs

    def _hypotheses_under(self, ids: Iterable[str], _seen: Optional[set] = None) -> List[str]:
        """Every HYPOTHESIS that the given claims are, or rest on."""

        seen = _seen if _seen is not None else set()
        found: List[str] = []
        for claim_id in ids:
            if claim_id in seen:
                continue
            seen.add(claim_id)
            claim = self._claims.get(claim_id)
            if claim is None:
                continue
            if claim.label == Label.HYPOTHESIS:
                found.append(claim.id)
            elif claim.label == Label.INFERENCE:
                found.extend(self._hypotheses_under(list(claim.premises) + list(claim.conditional_on), seen))
        return list(dict.fromkeys(found))

    # ------------------------------------------------------------------
    # adding statements
    # ------------------------------------------------------------------

    def add_evidence(self, item: Dict[str, Any], quality: Optional[Dict[str, Any]] = None) -> Claim:
        """Register a sourced item. ``item`` needs ``id`` (E...), ``text``; ``source_id`` is kept."""

        evidence_id = str(item.get("id") or "")
        if not evidence_id.startswith("E"):
            raise LedgerError("evidence ids must start with 'E'")
        text = _bound(item.get("text"))
        if not text:
            raise LedgerError("evidence needs text")
        score = None if quality is None else quality.get("score")
        meta = {"truncated": bool(item.get("truncated")), "verbatim": bool(item.get("verbatim", True))}
        if quality:
            meta["quality_components"] = quality.get("components")
        return self._store(Claim(evidence_id, Label.EVIDENCE, text, source_id=item.get("source_id"), origin="evidence",
                                 confidence=score, confidence_basis=QUALITY_BASIS if score is not None else None, meta=meta))

    def add_fact(self, statement: str, evidence_refs: Iterable[str], context: str, *, material: bool = False) -> Claim:
        refs = list(dict.fromkeys(evidence_refs or []))
        if not refs:
            raise LedgerError("a FACT needs at least one EVIDENCE reference")
        for ref in refs:
            self._require(ref, Label.EVIDENCE)
        if not str(context or "").strip():
            raise LedgerError("a FACT needs a stated context")
        if not str(statement or "").strip():
            raise LedgerError("a FACT needs a statement")
        contested = set(refs) & self._contested_refs()
        if contested:
            raise LedgerError(f"a FACT may not rest on evidence in an open contradiction: {sorted(contested)}")
        return self._store(Claim(self._next_id(Label.FACT), Label.FACT, _bound(statement), evidence_refs=refs,
                                 context=_bound(context, 300), material=material))

    def add_inference(self, statement: str, premises: Iterable[str], rule: str, conditional_on: Optional[Iterable[str]] = None) -> Claim:
        prem = list(dict.fromkeys(premises or []))
        if not prem:
            raise LedgerError("an INFERENCE needs premises")
        for p in prem:
            claim = self._require(p)
            if claim.label in (Label.UNKNOWN, Label.UNCERTAINTY, Label.CONTRADICTION):
                raise LedgerError(f"{p} is a {claim.label}; it cannot be a premise")
        if not str(rule or "").strip():
            raise LedgerError("an INFERENCE needs a stated rule")
        if not str(statement or "").strip():
            raise LedgerError("an INFERENCE needs a statement")
        cond = list(dict.fromkeys(list(conditional_on or []) + self._hypotheses_under(prem)))
        for h in cond:
            self._require(h, Label.HYPOTHESIS)
        return self._store(Claim(self._next_id(Label.INFERENCE), Label.INFERENCE, _bound(statement), premises=prem,
                                 rule=_bound(rule, 300), conditional_on=cond,
                                 status="CONDITIONAL" if cond else "ASSERTED"))

    def add_hypothesis(self, statement: str, predictions: Iterable[Any], *, evidence_refs: Optional[Iterable[str]] = None,
                       confidence: Optional[float] = None, meta: Optional[Dict[str, Any]] = None) -> Claim:
        if confidence is not None:
            raise LedgerError("a HYPOTHESIS carries no confidence")
        preds: List[Dict[str, str]] = []
        for p in predictions or []:
            entry = {"observation": _bound(p, 300)} if isinstance(p, str) else {k: _bound(v, 300) for k, v in dict(p).items()}
            if entry.get("observation"):
                preds.append(entry)
        if not preds:
            raise LedgerError("a HYPOTHESIS needs at least one testable prediction")
        if not str(statement or "").strip():
            raise LedgerError("a HYPOTHESIS needs a statement")
        refs = list(dict.fromkeys(evidence_refs or []))
        for ref in refs:
            self._require(ref, Label.EVIDENCE)
        return self._store(Claim(self._next_id(Label.HYPOTHESIS), Label.HYPOTHESIS, _bound(statement), predictions=preds,
                                 evidence_refs=refs, status="UNTESTED", meta=meta))

    def add_scenario(self, statement: str, assumptions: Iterable[str], horizon: str, *, triggers: Optional[Iterable[str]] = None,
                     indicators: Optional[Iterable[str]] = None, probability: Optional[float] = None,
                     meta: Optional[Dict[str, Any]] = None) -> Claim:
        if probability is not None:
            raise LedgerError("a SCENARIO carries no probability without a defensible basis")
        assume = [_bound(a, 300) for a in (assumptions or []) if str(a or "").strip()]
        if not assume:
            raise LedgerError("a SCENARIO needs explicit assumptions")
        if not str(horizon or "").strip():
            raise LedgerError("a SCENARIO needs a time horizon")
        if not str(statement or "").strip():
            raise LedgerError("a SCENARIO needs a statement")
        return self._store(Claim(self._next_id(Label.SCENARIO), Label.SCENARIO, _bound(statement), assumptions=assume,
                                 horizon=_bound(horizon, 120), triggers=[_bound(t, 300) for t in (triggers or [])],
                                 indicators=[_bound(i, 300) for i in (indicators or [])], status="CONDITIONAL", meta=meta))

    def add_uncertainty(self, statement: str, *, about: Optional[Iterable[str]] = None, material: bool = False,
                        confidence: Optional[float] = None) -> Claim:
        if confidence is not None:
            raise LedgerError("an UNCERTAINTY carries no confidence")
        if not str(statement or "").strip():
            raise LedgerError("an UNCERTAINTY needs a statement")
        return self._store(Claim(self._next_id(Label.UNCERTAINTY), Label.UNCERTAINTY, _bound(statement), refs=list(about or []),
                                 material=material, status="OPEN"))

    def add_unknown(self, statement: str, *, how_to_resolve: Optional[str] = None, material: bool = False,
                    confidence: Optional[float] = None, meta: Optional[Dict[str, Any]] = None) -> Claim:
        if confidence is not None:
            raise LedgerError("an UNKNOWN carries no confidence")
        if not str(statement or "").strip():
            raise LedgerError("an UNKNOWN needs a statement")
        info = dict(meta or {})
        if how_to_resolve:
            info["how_to_resolve"] = _bound(how_to_resolve, 300)
        return self._store(Claim(self._next_id(Label.UNKNOWN), Label.UNKNOWN, _bound(statement), material=material,
                                 status="OPEN", meta=info))

    def add_contradiction(self, refs: Iterable[str], description: str, *, kind: str = "UNSPECIFIED", material: bool = True,
                          meta: Optional[Dict[str, Any]] = None) -> Claim:
        ids = list(dict.fromkeys(refs or []))
        if len(ids) < 2:
            raise LedgerError("a CONTRADICTION needs at least two conflicting items")
        for ref in ids:
            self._require(ref)
        info = dict(meta or {})
        info["kind"] = kind
        return self._store(Claim(self._next_id(Label.CONTRADICTION), Label.CONTRADICTION, _bound(description), refs=ids,
                                 material=material, status="OPEN", meta=info))

    # ------------------------------------------------------------------
    # moving a statement up: only through someone who is not MARCO
    # ------------------------------------------------------------------

    @staticmethod
    def _check_verifier(verifier: Any) -> str:
        name = str(verifier or "").strip()
        if not name:
            raise LedgerError("a verifier must be named")
        if is_marco(name):
            raise LedgerError("MARCO cannot verify its own claims; an independent verifier is required")
        return name[:60]

    def resolve_contradiction(self, contradiction_id: str, by: str, basis: str) -> Claim:
        claim = self._require(contradiction_id, Label.CONTRADICTION)
        who = self._check_verifier(by)
        if not str(basis or "").strip():
            raise LedgerError("resolving a contradiction needs a stated basis")
        claim.status = "RESOLVED"
        claim.verification = {"by": who, "basis": _bound(basis, 300), "at": self._clock().isoformat()}
        return claim

    def apply_verification(self, claim_id: str, verifier: str, verdict: str, basis: str = "") -> Dict[str, Any]:
        """Record an independent verifier's verdict. The only route by which a claim can be promoted."""

        who = self._check_verifier(verifier)
        verdict = str(verdict or "").strip().upper().replace("CONFIRMED_BY_VERIFIER", "CONFIRMED")
        if verdict not in VERDICTS:
            raise LedgerError(f"verdict must be one of {VERDICTS}")
        claim = self._require(claim_id)
        if claim.label == Label.SCENARIO:
            raise LedgerError("a SCENARIO is conditional and cannot be promoted to fact; verify its assumptions instead")
        if claim.label not in (Label.FACT, Label.INFERENCE, Label.HYPOTHESIS):
            raise LedgerError(f"a {claim.label} is not verified this way")

        record_id = f"EV{self._counters.get('EV', 0) + 1}"
        self._counters["EV"] = self._counters.get("EV", 0) + 1
        record = self._store(Claim(record_id, Label.EVIDENCE, _bound(basis or f"verifier {who} returned {verdict}"),
                                   origin=f"verifier:{who}", meta={"kind": "verification_record", "verdict": verdict, "verifier": who,
                                                                    "about": claim_id}))
        stamp = {"verifier": who, "verdict": verdict, "basis": _bound(basis, 300), "record": record.id, "at": self._clock().isoformat()}
        claim.verification = stamp
        result: Dict[str, Any] = {"claim": claim.id, "verdict": verdict, "verifier": who, "record": record.id, "promoted_to": None}

        if verdict == "REFUTED":
            claim.status = "REFUTED"
        elif verdict == "INCONCLUSIVE":
            claim.status = "INCONCLUSIVE"
        else:
            claim.status = "CONFIRMED_BY_VERIFIER"
            if claim.label == Label.HYPOTHESIS:
                try:
                    fact = self.add_fact(claim.statement, [record.id] + [r for r in claim.evidence_refs if r in self._claims],
                                         f"confirmed by independent verifier {who}", material=True)
                    fact.promoted_from = claim.id
                    fact.status = "CONFIRMED_BY_VERIFIER"
                    fact.verification = dict(stamp)
                    claim.status = "PROMOTED"
                    result["promoted_to"] = fact.id
                except LedgerError as exc:
                    claim.meta["promotion_blocked"] = str(exc)[:200]
                    result["promotion_blocked"] = str(exc)[:200]
        return result

    # ------------------------------------------------------------------
    # self-check and export
    # ------------------------------------------------------------------

    def validate(self) -> List[Dict[str, Any]]:
        """Re-check every invariant on the data as it stands now (this also catches tampering)."""

        violations: List[Dict[str, Any]] = []

        def bad(claim: Claim, rule: str, detail: str) -> None:
            violations.append({"claim": claim.id, "label": claim.label, "rule": rule, "detail": detail})

        contested = self._contested_refs()
        for claim in self._claims.values():
            if claim.label not in ALL_LABELS:
                bad(claim, "UNKNOWN_LABEL", f"{claim.label!r} is not one of the eight labels")
                continue
            if not claim.id.startswith(ID_PREFIX[claim.label]):
                bad(claim, "ID_PREFIX", f"id {claim.id} does not match label {claim.label}")
            if not str(claim.statement or "").strip():
                bad(claim, "EMPTY_STATEMENT", "a claim has no statement")
            if claim.label not in (Label.EVIDENCE, Label.FACT, Label.INFERENCE) and claim.confidence is not None:
                bad(claim, "NO_CONFIDENCE_ALLOWED", f"a {claim.label} must carry no confidence")
            if claim.confidence is not None and not str(claim.confidence_basis or "").strip():
                bad(claim, "BARE_NUMBER", "a number is attached without a stated basis")
            if claim.confidence is not None and not (0.0 <= claim.confidence <= 1.0):
                bad(claim, "CONFIDENCE_RANGE", "confidence outside 0..1")

            if claim.label == Label.FACT:
                if not claim.evidence_refs:
                    bad(claim, "FACT_NEEDS_EVIDENCE", "a FACT has no EVIDENCE reference")
                for ref in claim.evidence_refs:
                    target = self._claims.get(ref)
                    if target is None or target.label != Label.EVIDENCE:
                        bad(claim, "FACT_BAD_REFERENCE", f"{ref} is not an EVIDENCE item")
                if not str(claim.context or "").strip():
                    bad(claim, "FACT_NEEDS_CONTEXT", "a FACT has no stated context")
                if claim.status not in ("REFUTED",) and set(claim.evidence_refs) & contested:
                    bad(claim, "FACT_IN_OPEN_CONTRADICTION", "a FACT rests on evidence that is in an open contradiction")
                if claim.promoted_from is not None:
                    v = claim.verification or {}
                    if not v or is_marco(v.get("verifier")):
                        bad(claim, "PROMOTION_WITHOUT_VERIFIER", "a promoted FACT has no independent verifier")
            elif claim.label == Label.INFERENCE:
                if not claim.premises:
                    bad(claim, "INFERENCE_NEEDS_PREMISES", "an INFERENCE has no premises")
                if not str(claim.rule or "").strip():
                    bad(claim, "INFERENCE_NEEDS_RULE", "an INFERENCE has no stated rule")
                for premise in claim.premises:
                    if premise not in self._claims:
                        bad(claim, "INFERENCE_BAD_PREMISE", f"{premise} does not exist")
                missing = set(self._hypotheses_under(claim.premises)) - set(claim.conditional_on)
                if missing:
                    bad(claim, "INFERENCE_NOT_CONDITIONAL", f"rests on hypotheses {sorted(missing)} but is not conditional on them")
            elif claim.label == Label.HYPOTHESIS:
                if not claim.predictions:
                    bad(claim, "HYPOTHESIS_UNTESTABLE", "a HYPOTHESIS has no testable prediction")
                if claim.status in ("PROMOTED", "CONFIRMED_BY_VERIFIER") and (not claim.verification or is_marco(claim.verification.get("verifier"))):
                    bad(claim, "HYPOTHESIS_PROMOTED_WITHOUT_VERIFIER", "a HYPOTHESIS was promoted without an independent verifier")
                if claim.status == "PROVEN":
                    bad(claim, "HYPOTHESIS_PROVEN", "a hypothesis is never 'proven' by MARCO")
            elif claim.label == Label.SCENARIO:
                if not claim.assumptions:
                    bad(claim, "SCENARIO_NEEDS_ASSUMPTIONS", "a SCENARIO has no explicit assumptions")
                if not str(claim.horizon or "").strip():
                    bad(claim, "SCENARIO_NEEDS_HORIZON", "a SCENARIO has no time horizon")
                if claim.meta.get("probability") is not None:
                    bad(claim, "SCENARIO_WITH_PROBABILITY", "a SCENARIO carries a probability")
                if claim.status in ("PROMOTED", "CONFIRMED_BY_VERIFIER"):
                    bad(claim, "SCENARIO_PROMOTED", "a SCENARIO cannot become a fact")
            elif claim.label == Label.CONTRADICTION:
                if len(set(claim.refs)) < 2:
                    bad(claim, "CONTRADICTION_NEEDS_TWO", "a CONTRADICTION needs two items")
                if claim.status == "RESOLVED" and (not claim.verification or is_marco(claim.verification.get("by"))):
                    bad(claim, "CONTRADICTION_RESOLVED_BY_MARCO", "a contradiction was resolved without an independent party")
            elif claim.label == Label.EVIDENCE:
                if claim.origin.startswith("verifier:") and is_marco(claim.origin.split(":", 1)[1]):
                    bad(claim, "VERIFIER_IS_MARCO", "a verification record names MARCO as verifier")

            if claim.verification and claim.status in ("CONFIRMED_BY_VERIFIER", "PROMOTED") and claim.label != Label.CONTRADICTION:
                if is_marco(claim.verification.get("verifier")):
                    bad(claim, "VERIFIER_IS_MARCO", "the recorded verifier is MARCO")
            if claim.status in ("CONFIRMED_BY_VERIFIER",) and not claim.verification:
                bad(claim, "VERIFIED_WITHOUT_RECORD", "marked confirmed but no verification record exists")
        return violations

    def to_dict(self) -> Dict[str, Any]:
        return {"counts": self.counts(), "claims": [c.to_dict() for c in self.claims()],
                "open_contradictions": [c.id for c in self.open_contradictions()], "violations": self.validate()}


__all__ = ["Claim", "EpistemicLedger", "FRESHNESS_FACTOR", "LedgerError", "MAX_CLAIMS", "QUALITY_BASIS", "evidence_quality", "is_marco"]
