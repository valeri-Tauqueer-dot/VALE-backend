"""
VALE COGNITIVE — MCVL, Multi-layered Cognitive Verification Layer (blueprint 3.8)

MCVL challenges and verifies material claims BEFORE VALE relies on them.

What it does
    * checks whether a claim is supported by the evidence actually available
    * tracks provenance, timestamps and freshness of that evidence
    * identifies missing, stale, ambiguous or conflicting critical information
    * separates facts, observations, inferences, hypotheses, scenarios, unknowns
    * applies verification depth proportionate to consequence
    * can BLOCK or DOWNGRADE a conclusion

What it does NOT do (blueprint boundary)
    * it is not a trading predictor and does not replace specialist reasoning
    * it does not manufacture missing evidence
    * it does not mark a component's own output as independently verified

Rules that make the verdicts honest (each one is covered by the self-test)
    1. VERIFIED needs real supporting evidence. No evidence -> never VERIFIED.
    2. Evidence produced by the claim's own producer is not independent
       support. A brain cannot certify itself.
    3. Hypotheses, scenarios and forecasts are never VERIFIED. They can only
       be consistent or inconsistent with the evidence.
    4. Evidence that is stale for the claim's volatility does not count.
       A live claim needs timestamped, fresh evidence; a page that merely
       was fetched recently does not prove its content is current.
    5. An unresolved contradiction blocks VERIFIED.
    6. Independence is counted per origin, not per item: three snippets from
       one site are one voice.
    7. Remembered statements are weak evidence; memory is not knowledge.
    8. Higher consequence demands more: more independent sources, a higher
       support score, and a stricter action when the claim is uncertain.

Contradiction detection is heuristic (negation, opposite direction, numeric
disagreement) and is reported as "candidates" with a strength, never as proof.

Standard library only. Thread-safe.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Callable, Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from .contracts import (
    CONTRACT_VERSION,
    SYSTEM_VERSION,
    Action,
    Claim,
    Consequence,
    Epistemic,
    Evidence,
    Failure,
    Provenance,
    Stance,
    Verdict,
    Volatility,
    age_seconds,
    bounded,
    clamp01,
    clip,
    independence_group,
    iso,
    new_id,
    overlap,
    parse_time,
    tokenize,
)

VERIFIER_NAME = "COGNITIVE/MCVL"

LIMITS_STATEMENT = (
    "MCVL verifies the integrity and support of claims against the evidence actually "
    "available. It does not predict markets, does not manufacture missing evidence, "
    "and does not certify a producer's own output."
)


# ---------------------------------------------------------------------------
# Policy
# ---------------------------------------------------------------------------

@dataclass
class VerificationPolicy:
    # Independent origins required before a claim can be VERIFIED
    min_independent_sources: Dict[str, int] = field(
        default_factory=lambda: {Consequence.LOW: 1, Consequence.MEDIUM: 1, Consequence.HIGH: 2}
    )
    # Combined support needed (0..1)
    min_support: Dict[str, float] = field(
        default_factory=lambda: {Consequence.LOW: 0.45, Consequence.MEDIUM: 0.55, Consequence.HIGH: 0.65}
    )
    # Contradicting weight must exceed support by this margin to REJECT
    reject_margin: float = 0.25
    reject_floor: float = 0.45
    # Reliability assumed when evidence does not state one
    default_reliability: Dict[str, float] = field(
        default_factory=lambda: {
            "brain": 0.55, "web": 0.50, "user": 0.50, "memory": 0.40,
            "knowledge": 0.60, "derived": 0.45, "system": 0.60, "unknown": 0.30,
        }
    )
    # Stance guessed from text (not declared) counts for less
    inferred_stance_factor: float = 0.6
    # Evidence from memory is "remembered, not verified"
    memory_factor: float = 0.5
    # Evidence with no timestamp counts for less
    untimed_factor: float = 0.5
    # Evidence whose content date is unknown (only the fetch time is known)
    content_date_unknown_factor: float = 0.6
    # A statement shares enough subject with a claim to be relevant
    relevance_threshold: float = 0.12
    # Share of the claim's content words the evidence must contain before
    # text-matching may count as support
    min_coverage: float = 0.60
    # Confidence ceilings applied to claims that are not verified
    uncertain_cap: Dict[str, float] = field(
        default_factory=lambda: {Consequence.LOW: 0.60, Consequence.MEDIUM: 0.45, Consequence.HIGH: 0.35}
    )
    verified_cap: float = 0.95
    single_origin_factor: float = 0.90      # one origin never gives near-certainty
    inference_cap: float = 0.75             # an inference compounds uncertainty
    unknown_kind_cap: float = 0.85
    rejected_cap: float = 0.10
    max_claims: int = 60
    max_evidence_per_claim: int = 40
    scan_budget_s: float = 0.15           # time allowed for the cross-claim contradiction scan
    strong_contradiction: float = 0.70


# ---------------------------------------------------------------------------
# Classification helpers
# ---------------------------------------------------------------------------

_LIVE = re.compile(
    r"\b(right now|currently|live|real[- ]?time|at the moment|spot price|current price|last price|bid|ask|"
    r"quote[ds]?|trading at|stands at|sits at)\b", re.I)
_DAY = re.compile(
    r"\b(today|tonight|this (?:morning|afternoon|evening|session|hour)|so far today|intraday)\b", re.I)
_FAST = re.compile(
    r"\b(yesterday|last night|overnight|latest|breaking|news|announced|just|earnings)\b", re.I)
_RECENT = re.compile(
    r"\b(this week|last week|past week|recent(?:ly)?|so far this|"
    r"(?:on |last )?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday))\b", re.I)
_SLOW = re.compile(r"\b(this (?:year|quarter|month)|annual|quarterly|monthly|trend|since 20\d\d|in 20\d\d|202\d)\b", re.I)
_MARKET = re.compile(
    r"\b(price|prices|stock|stocks|share|shares|index|futures|forex|fx|crypto|bitcoin|gold|silver|oil|yield|"
    r"rate|rates|market|markets|trade|trading|etf|nasdaq|nifty|sensex|dow|s&p|usd|eur|inr)\b", re.I)
_HIGH = re.compile(
    r"\b(buy|sell|invest(?:ing|ment)?|position|leverage[d]?|stop[- ]?loss|liquidat\w*|short(?:ing)?|"
    r"portfolio|retirement|loan|mortgage|medication|dose|dosage|diagnos\w*|surgery|lawsuit|legal advice|"
    r"safety[- ]critical|overdose|allocate|all[- ]in)\b", re.I)
_FUTURE = re.compile(
    r"\b(will|going to|is expected to|are expected to|expected to|forecast(?:s|ed)?|predict(?:s|ed|ion)?|"
    r"projected|likely to|should (?:rise|fall|increase|decrease|reach)|could (?:rise|fall|reach))\b", re.I)

_KIND_LABELS = {
    "fact": Epistemic.FACT, "established": Epistemic.FACT, "verified": Epistemic.FACT,
    "observation": Epistemic.OBSERVATION, "observed": Epistemic.OBSERVATION, "measurement": Epistemic.OBSERVATION,
    "inference": Epistemic.INFERENCE, "inferred": Epistemic.INFERENCE, "derived": Epistemic.INFERENCE,
    "hypothesis": Epistemic.HYPOTHESIS, "assumption": Epistemic.HYPOTHESIS, "conjecture": Epistemic.HYPOTHESIS,
    "scenario": Epistemic.SCENARIO, "forecast": Epistemic.SCENARIO, "prediction": Epistemic.SCENARIO,
    "unknown": Epistemic.UNKNOWN, "unresolved": Epistemic.UNKNOWN,
}

# Kinds that can never be VERIFIED: they can be consistent or inconsistent only.
_UNVERIFIABLE_KINDS = (Epistemic.HYPOTHESIS, Epistemic.SCENARIO)


_HEDGED = re.compile(
    r"\b(might|may|perhaps|possibly|probably|seems?|appears?|likely|could be|suggests?|"
    r"it is possible|presumably|apparently)\b", re.I)


def infer_kind(text: str, declared: Optional[str] = None) -> str:
    if declared:
        label = str(declared).strip().lower()
        mapped = _KIND_LABELS.get(label)

        if mapped:
            return mapped

        if label.upper() in Epistemic.ALL:
            return label.upper()

        # free-text claim types, e.g. FEELING's "psychological_interpretation"
        if any(part in label for part in ("hypoth", "assum", "possib", "speculat")):
            return Epistemic.HYPOTHESIS

        if any(part in label for part in ("interpret", "infer", "judg", "opinion")):
            return Epistemic.INFERENCE

        if any(part in label for part in ("forecast", "predict", "scenario", "projection")):
            return Epistemic.SCENARIO

        if any(part in label for part in ("observ", "measure", "stated", "explicit")):
            return Epistemic.OBSERVATION

    if _FUTURE.search(text or ""):
        return Epistemic.SCENARIO

    if _HEDGED.search(text or ""):
        return Epistemic.HYPOTHESIS

    return Epistemic.UNKNOWN


def infer_volatility(text: str, kind: str = Epistemic.UNKNOWN) -> str:
    """
    How fresh must evidence be for this statement? A time anchor in the wording
    decides it: "right now" is live, "today" is a day, "this week" is about a
    week, "on Monday" is history. Only a bare market quote with no anchor at
    all is treated as live.
    """

    value = text or ""

    if _LIVE.search(value):
        return Volatility.LIVE

    if _DAY.search(value):
        return Volatility.DAY

    if _FAST.search(value):
        return Volatility.FAST

    if _RECENT.search(value):
        return Volatility.RECENT

    if _MARKET.search(value) and kind in (Epistemic.OBSERVATION, Epistemic.FACT) and re.search(r"\d", value) \
            and not _SLOW.search(value):
        return Volatility.LIVE

    return Volatility.SLOW


def infer_consequence(text: str) -> str:
    value = text or ""

    if _HIGH.search(value):
        return Consequence.HIGH

    if _MARKET.search(value):
        return Consequence.MEDIUM

    return Consequence.LOW


def max_consequence(*levels: Optional[str]) -> str:
    best = Consequence.LOW

    for level in levels:
        if level in Consequence.ORDER and Consequence.ORDER.index(level) > Consequence.ORDER.index(best):
            best = level

    return best


# ---------------------------------------------------------------------------
# Contradiction candidates (heuristic, explainable)
# ---------------------------------------------------------------------------

_NEGATIONS = frozenset(
    "not no never none cannot can't cant won't wont isn't isnt aren't arent wasn't wasnt weren't werent "
    "doesn't doesnt didn't didnt don't dont without neither nor fails failed denies denied false".split()
)

_AXES: Tuple[Tuple[str, frozenset, frozenset], ...] = (
    ("direction",
     frozenset("up rise rises rose rising risen increase increased increases increasing gain gains gained higher above "
               "bullish uptrend rally rallied surge surged climb climbed jump jumped grow grew growth expand expanded "
               "advance advanced outperform outperformed".split()),
     frozenset("down fall falls fell falling fallen decrease decreased decreases decreasing loss losses lost lower below "
               "bearish downtrend selloff sell-off plunge plunged drop dropped decline declined slump slumped shrink "
               "shrank contract contracted underperform underperformed".split())),
    ("truth",
     frozenset("true correct accurate confirmed valid genuine".split()),
     frozenset("incorrect inaccurate refuted invalid wrong debunked fake".split())),
    ("availability",
     frozenset("available online open operational working up".split()),
     frozenset("unavailable offline closed down broken failing".split())),
    ("approval",
     frozenset("approved accepted granted allowed passed".split()),
     frozenset("rejected denied refused banned blocked".split())),
    ("extremum",
     frozenset("highest largest biggest tallest greatest best most maximum longest fastest richest oldest strongest".split()),
     frozenset("lowest smallest shortest least worst minimum slowest poorest youngest weakest".split())),
    ("position",
     frozenset("long buy buying overweight".split()),
     frozenset("short sell selling underweight".split())),
    ("strength",
     frozenset("positive strong stronger healthy good improving improved".split()),
     frozenset("negative weak weaker unhealthy bad deteriorating deteriorated worsening".split())),
    ("temperature",
     frozenset("hot warm warmer hotter".split()),
     frozenset("cold cool colder cooler".split())),
)

_NUMBER = re.compile(
    r"(?P<cur>[$€£₹])?\s?(?P<num>-?\d[\d,]*(?:\.\d+)?)\s?(?P<unit>%|percent|pct|k|mm|m|bn|b|million|billion|trillion|usd|eur|inr|dollars)?(?![\w])",
    re.I,
)
_SCALE = {"k": 1e3, "m": 1e6, "mm": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9, "trillion": 1e12}


@dataclass
class ContradictionFinding:
    kind: str                      # NEGATION | DIRECTION | NUMERIC
    strength: float
    explanation: str
    between: Tuple[str, str] = ("", "")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "strength": round(self.strength, 3),
            "explanation": self.explanation,
            "between": list(self.between),
            "method": "heuristic",
        }


def _content_tokens_raw(text: str) -> List[str]:
    skip = set(_NEGATIONS)

    for _, up, down in _AXES:
        skip |= up | down

    return [token for token in tokenize(text) if token not in skip and not re.fullmatch(r"[\d.,%$]+", token)]


def _numbers_raw(text: str) -> List[Tuple[str, float]]:
    found: List[Tuple[str, float]] = []

    for match in _NUMBER.finditer(text or ""):
        raw = match.group("num").replace(",", "")

        try:
            value = float(raw)
        except ValueError:
            continue

        unit = (match.group("unit") or "").lower()
        cur = match.group("cur")

        if unit in ("%", "percent", "pct"):
            klass = "pct"
        elif cur or unit in ("usd", "eur", "inr", "dollars"):
            klass = "cur"
        else:
            klass = "num"

        if unit in _SCALE:
            value *= _SCALE[unit]

        if klass == "num" and not unit and 1900 <= value <= 2100 and float(value).is_integer():
            continue                                      # a year, not a quantity

        found.append((klass, value))

    return found


class _Features(NamedTuple):
    content: Tuple[str, ...]
    content_set: frozenset
    tokens: Tuple[str, ...]
    token_set: frozenset
    numbers: Tuple[Tuple[str, float], ...]


@lru_cache(maxsize=1024)
def _features(text: str) -> _Features:
    """Everything compare_statements needs about one text, computed once."""

    content = tuple(_content_tokens_raw(text))
    tokens = tuple(tokenize(text, keep_stopwords=True))
    return _Features(content, frozenset(content), tokens, frozenset(tokens), tuple(_numbers_raw(text)))


def _content_tokens(text: str) -> List[str]:
    return list(_features(str(text or "")[:1200]).content)


def _numbers(text: str) -> List[Tuple[str, float]]:
    return list(_features(str(text or "")[:1200]).numbers)


def _polarity(tokens: Iterable[str]) -> int:
    return sum(1 for token in tokens if token in _NEGATIONS) % 2


def compare_statements(a: str, b: str) -> List[ContradictionFinding]:
    """Contradiction CANDIDATES between two statements about the same subject."""

    findings: List[ContradictionFinding] = []

    fa, fb = _features(str(a or "")[:1200]), _features(str(b or "")[:1200])
    shared = fa.content_set & fb.content_set

    if not shared:
        return findings

    union = len(fa.content_set | fb.content_set)
    subject_overlap = len(shared) / union if union else 0.0

    if len(shared) < 2 and subject_overlap < 0.3:
        return findings

    tokens_a, tokens_b = fa.token_set, fb.token_set

    # Opposite direction / truth / availability / approval / extremes / position
    for axis, up, down in _AXES:
        has_up_a, has_down_a = not tokens_a.isdisjoint(up), not tokens_a.isdisjoint(down)
        has_up_b, has_down_b = not tokens_b.isdisjoint(up), not tokens_b.isdisjoint(down)

        if (has_up_a and not has_down_a and has_down_b and not has_up_b) or \
                (has_down_a and not has_up_a and has_up_b and not has_down_b):
            findings.append(ContradictionFinding(
                "DIRECTION", 0.75,
                f"opposite {axis} wording about the same subject ({', '.join(sorted(shared)[:4])})",
                (clip(a, 80), clip(b, 80)),
            ))
            break

    # Negation
    if not findings and _polarity(fa.tokens) != _polarity(fb.tokens) and subject_overlap >= 0.4:
        findings.append(ContradictionFinding(
            "NEGATION", 0.70,
            "one statement negates what the other asserts about the same subject",
            (clip(a, 80), clip(b, 80)),
        ))

    # Numeric disagreement
    nums_a, nums_b = fa.numbers, fb.numbers

    if nums_a and nums_b and subject_overlap >= 0.3:
        for klass in ("pct", "cur", "num"):
            values_a = [v for k, v in nums_a if k == klass]
            values_b = [v for k, v in nums_b if k == klass]

            if not values_a or not values_b:
                continue

            agree = any(
                abs(x - y) <= 0.05 * max(abs(x), abs(y), 1e-9) for x in values_a for y in values_b
            )

            if not agree:
                gap = min(abs(x - y) / max(abs(x), abs(y), 1e-9) for x in values_a for y in values_b)
                findings.append(ContradictionFinding(
                    "NUMERIC", min(0.9, 0.5 + gap / 2.0),
                    f"the {'percentages' if klass == 'pct' else 'amounts' if klass == 'cur' else 'figures'} "
                    f"disagree by about {round(gap * 100)}%",
                    (clip(a, 80), clip(b, 80)),
                ))
                break

    return findings


# ---------------------------------------------------------------------------
# Normalising what other brains hand over
# ---------------------------------------------------------------------------

def _first_text(data: Mapping[str, Any], keys: Sequence[str]) -> str:
    for key in keys:
        value = data.get(key)

        if isinstance(value, str) and value.strip():
            return value.strip()

        if isinstance(value, (list, tuple)) and value and all(isinstance(item, str) for item in value):
            return " ".join(value)

    return ""


_USER_SOURCES = ("user", "user_statement", "conversation", "explicit", "stated")
_STANCES = {"supports": Stance.SUPPORTS, "support": Stance.SUPPORTS, "supporting": Stance.SUPPORTS,
            "confirms": Stance.SUPPORTS, "contradicts": Stance.CONTRADICTS, "contradict": Stance.CONTRADICTS,
            "refutes": Stance.CONTRADICTS, "against": Stance.CONTRADICTS, "neutral": Stance.NEUTRAL}


def as_evidence(item: Any, producer: str = "unknown", default_stance: str = Stance.UNSPECIFIED) -> Optional[Evidence]:
    """Turn a string, id, dict or Evidence into Evidence. Returns None if empty."""

    if isinstance(item, Evidence):
        return item

    if isinstance(item, str):
        text = item.strip()

        if not text:
            return None

        return Evidence(
            content=text if " " in text else f"ref:{text}",
            provenance=Provenance(source=producer, kind="brain" if producer != "unknown" else "unknown", locator=text[:200]),
            stance=default_stance,
            metadata={"ref_only": " " not in text},
        )

    if isinstance(item, Mapping):
        content = _first_text(item, ("content", "text", "snippet", "summary", "highlights", "description", "claim"))
        title = _first_text(item, ("title", "name"))
        body = f"{title}. {content}".strip(". ") if title and content else (content or title)

        if not body:
            return None

        source = str(item.get("source") or item.get("publisher") or item.get("origin") or producer)
        locator = str(item.get("url") or item.get("locator") or item.get("id") or "")
        evidence_type = str(item.get("evidence_type") or item.get("kind") or "").lower()

        if locator.startswith(("http://", "https://")):
            kind = "web"
        elif source.lower() in _USER_SOURCES or evidence_type in _USER_SOURCES:
            kind = "user"
        elif evidence_type in ("memory", "trusted_memory"):
            kind = "memory"
        elif evidence_type in ("knowledge", "external_knowledge"):
            kind = "knowledge"
        elif source.upper() in ("LEGEND", "ALPHA", "HEROIC", "MARCO", "FEELINGS", "FEELING", "SUPERVISOR", "UNITY", "DRIVER", "COGNITIVE"):
            kind = "brain"
        else:
            kind = "unknown"

        provenance = Provenance.from_any({
            "source": source, "kind": kind, "locator": locator,
            "observed_at": item.get("observed_at") or item.get("published") or item.get("published_at")
            or item.get("publishedDate") or item.get("published_date") or item.get("date_published")
            or item.get("timestamp") or item.get("as_of") or item.get("date"),
            "retrieved_at": item.get("retrieved_at") or item.get("fetched_at"),
        })

        raw_stance = str(item.get("stance") or "").lower()

        return Evidence(
            content=body,
            provenance=provenance,
            stance=_STANCES.get(raw_stance, default_stance),
            reliability=item.get("reliability") if isinstance(item.get("reliability"), (int, float)) else None,
            id=str(item.get("id")) if item.get("id") else new_id("evd"),
            value=float(item["value"]) if isinstance(item.get("value"), (int, float)) and not isinstance(item.get("value"), bool) else None,
            unit=str(item.get("unit") or ""),
            metadata={k: item[k] for k in ("claim_origin", "claim_id", "adapter_note") if k in item},
        )

    return None


def as_claim(item: Any, producer: str = "unknown", default_kind: Optional[str] = None) -> Optional[Claim]:
    """Turn a string, dict, challenge or Claim into a Claim. Returns None if there is no text."""

    if isinstance(item, Claim):
        return item

    if isinstance(item, str):
        text = item.strip()
        return Claim(text=text, producer=producer, kind=infer_kind(text, default_kind)) if text else None

    if not isinstance(item, Mapping):
        return None

    text = _first_text(item, ("claim", "text", "statement", "content", "assertion"))

    if not text:
        return None

    declared_kind = item.get("kind") or item.get("claim_type") or item.get("epistemic_label") \
        or item.get("epistemic") or item.get("label") or default_kind

    producer_name = str(item.get("producer") or item.get("source_engine") or item.get("source_brain") or producer)

    evidence: List[Evidence] = []
    raw_evidence = item.get("evidence")

    if raw_evidence is None:
        raw_evidence = item.get("sources") or item.get("refs") or []

    if isinstance(raw_evidence, (str, Mapping)):
        raw_evidence = [raw_evidence]

    for entry in list(raw_evidence)[:VerificationPolicy.max_evidence_per_claim]:
        # Evidence a producer attaches to its own claim is declared support.
        built = as_evidence(entry, producer=producer_name, default_stance=Stance.SUPPORTS)

        if built is not None:
            evidence.append(built)

    confidence = item.get("confidence")
    volatility = str(item.get("volatility") or "").upper() or None
    consequence = str(item.get("consequence") or "").upper() or None

    return Claim(
        text=text,
        id=str(item.get("id") or item.get("claim_id") or item.get("challenge_id") or new_id("clm")),
        kind=infer_kind(text, str(declared_kind) if declared_kind else None),
        producer=producer_name,
        confidence=confidence if isinstance(confidence, (int, float)) and not isinstance(confidence, bool) else None,
        evidence=evidence,
        volatility=volatility if volatility in Volatility.MAX_AGE else None,
        consequence=consequence if consequence in Consequence.ORDER else None,
        subject=str(item.get("subject") or ""),
        metadata={k: item[k] for k in ("verify_by", "dataset", "claim_type") if k in item},
    )


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------

@dataclass
class EvidenceAssessment:
    evidence_id: str
    counted: bool
    stance: str
    stance_source: str                  # declared | inferred | none
    weight: float
    independent: bool
    group: str
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "counted": self.counted,
            "stance": self.stance,
            "stance_source": self.stance_source,
            "weight": round(self.weight, 3),
            "independent": self.independent,
            "group": self.group,
            "notes": list(self.notes),
        }


@dataclass
class ClaimVerdict:
    claim_id: str
    claim: str
    status: str
    action: str
    kind: str
    volatility: str
    consequence: str
    support: float = 0.0
    against: float = 0.0
    independent_sources: int = 0
    required_sources: int = 1
    claimed_confidence: Optional[float] = None
    revised_confidence: float = 0.0
    confidence_cap: float = 0.0
    producer: str = "unknown"
    missing: List[str] = field(default_factory=list)
    critical_missing: List[str] = field(default_factory=list)
    contradictions: List[Dict[str, Any]] = field(default_factory=list)
    reasons: List[str] = field(default_factory=list)
    evidence: List[EvidenceAssessment] = field(default_factory=list)
    needs_independent_verification: bool = False
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "claim_id": self.claim_id,
            "claim": clip(self.claim, 400),
            "status": self.status,
            "action": self.action,
            "kind": self.kind,
            "volatility": self.volatility,
            "consequence": self.consequence,
            "support": round(self.support, 3),
            "against": round(self.against, 3),
            "independent_sources": self.independent_sources,
            "required_sources": self.required_sources,
            "claimed_confidence": self.claimed_confidence,
            "revised_confidence": round(self.revised_confidence, 3),
            "confidence_cap": round(self.confidence_cap, 3),
            "producer": self.producer,
            "missing": list(self.missing),
            "critical_missing": list(self.critical_missing),
            "contradictions": list(self.contradictions),
            "reasons": list(self.reasons),
            "needs_independent_verification": self.needs_independent_verification,
            "evidence": [item.to_dict() for item in self.evidence],
            "error": self.error,
        }


def _noisy_or(weights: Iterable[float]) -> float:
    product = 1.0

    for weight in weights:
        product *= 1.0 - clamp01(weight)

    return 1.0 - product


_STRICTNESS = {Action.ALLOW: 0, Action.DOWNGRADE: 1, Action.BLOCK: 2}


def _human_window(seconds: Optional[float]) -> str:
    if not seconds:
        return "period"

    if seconds < 3600:
        return f"{int(seconds // 60)} minutes"

    if seconds < 2 * 86400:
        return f"{int(round(seconds / 3600))} hours"

    return f"{int(round(seconds / 86400))} days"


# ---------------------------------------------------------------------------
# MCVL
# ---------------------------------------------------------------------------

class MCVL:
    def __init__(self, policy: Optional[VerificationPolicy] = None) -> None:
        self.policy = policy or VerificationPolicy()
        self._lock = threading.RLock()
        self._checkers: Dict[str, Callable[[Claim], Any]] = {}
        self._references: Dict[str, Callable[[Claim], Iterable[Evidence]]] = {}
        self._penalties: List[Dict[str, Any]] = []
        self._stats = {
            "reports": 0, "claims_checked": 0, "verified": 0, "rejected": 0,
            "uncertain": 0, "failed": 0, "blocked": 0, "downgraded": 0,
            "contradictions": 0, "total_ms": 0.0, "max_ms": 0.0,
        }

    # ------------------------------------------------------------------
    # Extension points
    # ------------------------------------------------------------------

    def register_checker(self, name: str, checker: Callable[[Claim], Any]) -> None:
        """
        An INDEPENDENT recomputation supplied by someone other than the claim's
        producer. It receives the Claim and returns a mapping
        {stance, content, reliability, observed_at} or None. Its output is
        treated as evidence from `derived:<name>`, never as a verdict.
        """

        with self._lock:
            self._checkers[str(name)] = checker

    def penalize_source(self, pattern: str, factor: float, reason: str, ttl_s: Optional[float] = 3600.0) -> None:
        """
        Lower trust in a source (matched against the evidence's origin group or
        source name) for a while, e.g. after SUPERVISOR reports its data feed
        is stale or malformed. The weight is multiplied by `factor` (0..1).
        """

        until = time.monotonic() + float(ttl_s) if ttl_s else None

        with self._lock:
            self._penalties = [p for p in self._penalties if p["until"] is None or p["until"] > time.monotonic()][-49:]
            self._penalties.append({"pattern": str(pattern).lower(), "factor": clamp01(factor, 0.5),
                                    "until": until, "reason": clip(reason, 120)})

    def _penalty(self, group: str, source: str) -> Tuple[float, str]:
        factor, reason = 1.0, ""
        now = time.monotonic()

        with self._lock:
            for item in self._penalties:
                if item["until"] is not None and item["until"] <= now:
                    continue

                if item["pattern"] in group.lower() or item["pattern"] in str(source).lower():
                    if item["factor"] < factor:
                        factor, reason = item["factor"], item["reason"]

        return factor, reason

    def register_reference(self, name: str, provider: Callable[[Claim], Iterable[Evidence]]) -> None:
        """Memory / knowledge lookups that return Evidence for a claim."""

        with self._lock:
            self._references[str(name)] = provider

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def verify_claim(
        self,
        claim: Any,
        evidence: Optional[Iterable[Any]] = None,
        context: Optional[Mapping[str, Any]] = None,
        producer: str = "unknown",
    ) -> ClaimVerdict:
        built = as_claim(claim, producer=producer)

        if built is None:
            return self._failed("", "", "claim has no text", context)

        pool = [item for item in (as_evidence(entry) for entry in (evidence or [])) if item is not None]

        return self._verify(built, pool, dict(context or {}), [])

    def verify_claims(
        self,
        claims: Iterable[Any],
        evidence_pool: Optional[Iterable[Any]] = None,
        context: Optional[Mapping[str, Any]] = None,
        producer: str = "unknown",
    ) -> Dict[str, Any]:
        """Verify a batch of claims against a shared evidence pool. Never raises."""

        started = time.monotonic()
        ctx = dict(context or {})
        policy = self.policy

        built: List[Claim] = []
        skipped = 0

        for raw in list(claims or []):
            claim = as_claim(raw, producer=producer)

            if claim is None:
                skipped += 1
                continue

            if len(built) >= policy.max_claims:
                skipped += 1
                continue

            built.append(claim)

        pool = [item for item in (as_evidence(entry) for entry in (evidence_pool or [])) if item is not None]

        consequences = [self._consequence(claim, ctx) for claim in built]
        top = max_consequence(*consequences) if consequences else Consequence.LOW
        depth = "DEEP" if top == Consequence.HIGH else ("STANDARD" if top == Consequence.MEDIUM or len(built) > 1 else "LIGHT")

        # Cross-claim contradictions (skipped for LIGHT checks on a single claim)
        pair_findings: Dict[str, List[Dict[str, Any]]] = {claim.id: [] for claim in built}
        all_contradictions: List[Dict[str, Any]] = []

        scan = {"pairs_checked": 0, "truncated": False}
        scan_started = time.monotonic()

        if depth != "LIGHT" and len(built) > 1:
            pairs = 0

            for i in range(len(built)):
                if scan["truncated"]:
                    break

                for j in range(i + 1, len(built)):
                    pairs += 1

                    if pairs > 1800 or (pairs % 64 == 0 and time.monotonic() - scan_started > policy.scan_budget_s):
                        scan["truncated"] = True
                        break

                    scan["pairs_checked"] = pairs

                    for finding in compare_statements(built[i].text, built[j].text):
                        entry = finding.to_dict()
                        entry["claims"] = [built[i].id, built[j].id]
                        all_contradictions.append(entry)
                        pair_findings[built[i].id].append(entry)
                        pair_findings[built[j].id].append(entry)

        verdicts = [self._verify(claim, pool, ctx, pair_findings.get(claim.id, [])) for claim in built]

        gate = self._task_gate(ctx, pool, built)

        report = self._report(verdicts, all_contradictions, pool, depth, gate, skipped, ctx)
        report["contradiction_scan"] = scan

        if scan["truncated"]:
            report.setdefault("warnings", []).append(
                "the cross-claim contradiction scan hit its limit and was cut short; some pairs were not compared")

        elapsed = (time.monotonic() - started) * 1000.0

        with self._lock:
            self._stats["reports"] += 1
            self._stats["claims_checked"] += len(verdicts)
            self._stats["contradictions"] += len(all_contradictions)
            self._stats["total_ms"] += elapsed
            self._stats["max_ms"] = max(self._stats["max_ms"], elapsed)

            for verdict in verdicts:
                self._stats[verdict.status.lower()] = self._stats.get(verdict.status.lower(), 0) + 1

                if verdict.action == Action.BLOCK:
                    self._stats["blocked"] += 1
                elif verdict.action == Action.DOWNGRADE:
                    self._stats["downgraded"] += 1

        report["elapsed_ms"] = round(elapsed, 3)

        return report

    # ------------------------------------------------------------------
    # Interfaces other parts of VALE already speak
    # ------------------------------------------------------------------

    def verify_request(self, request: Mapping[str, Any]) -> Dict[str, Any]:
        """
        UNITY VerificationGateway request:
            {"verification_id", "task_id", "claim", "payload", "metadata"}
        Reply carries status / confidence / uncertainty / evidence / findings /
        contradictions, which is exactly what UNITY's adapter reads.
        """

        request = dict(request or {})
        payload = request.get("payload") if isinstance(request.get("payload"), Mapping) else {}
        metadata = request.get("metadata") if isinstance(request.get("metadata"), Mapping) else {}
        raw_claim = request.get("claim")

        evidence_in: List[Any] = []

        for source in (payload, metadata, request):
            for key in ("evidence", "sources", "evidence_pool"):
                value = source.get(key) if isinstance(source, Mapping) else None

                if isinstance(value, (list, tuple)):
                    evidence_in.extend(value)

        context = {
            key: value
            for key, value in {**dict(metadata), **dict(payload)}.items()
            if key in ("volatility", "consequence", "time_sensitive", "now", "producer")
        }

        producer = str(payload.get("producer") or metadata.get("producer") or request.get("producer") or "unknown")

        if isinstance(raw_claim, (list, tuple)):
            report = self.verify_claims(raw_claim, evidence_in, context, producer)
            return self._to_gateway(report, request)

        verdict = self.verify_claim(raw_claim, evidence_in, context, producer)

        report = self._report([verdict], [], [item for item in (as_evidence(e) for e in evidence_in) if item], "LIGHT", None, 0, context)

        return self._to_gateway(report, request)

    def challenge(self, challenge: Mapping[str, Any]) -> Dict[str, Any]:
        """
        FEELING MCVLChallenge -> MCVLChallengeResult shape.

        Challenges unsupported assumptions, excessive confidence, missing
        evidence, alternative explanations, fact/inference confusion and
        contradictions.
        """

        data = dict(challenge or {})
        challenge_id = str(data.get("challenge_id") or new_id("chl"))
        claim = as_claim(data, producer=str(data.get("source_engine") or "FEELINGS"))

        if claim is None:
            return {
                "challenge_id": challenge_id, "accepted": False, "revised_confidence": 0.0,
                "verified_claims": [], "rejected_claims": [], "uncertain_claims": [],
                "missing_evidence": ["the challenge contained no claim text"],
                "alternative_explanations": [], "contradictions": [],
                "reasoning_notes": ["nothing could be checked"],
                "metadata": {"verifier": VERIFIER_NAME, "status": Verdict.FAILED},
            }

        # Evidence FEELING attaches is declared by the producing engine, so it is
        # not independent of the claim. Treat it as unspecified supporting context.
        verdict = self.verify_claim(claim, claim.evidence, {"producer": claim.producer})

        alternatives = [str(a) for a in list(data.get("alternatives") or [])][:8]
        declared_uncertainty = [str(u) for u in list(data.get("uncertainty") or [])][:8]
        requested = [str(r) for r in list(data.get("requested_checks") or [])][:8]

        notes = [
            "Stated information is stronger evidence than inferred psychological interpretation.",
            "MCVL checks support; it does not read minds or manufacture evidence.",
        ]

        if verdict.kind in (Epistemic.HYPOTHESIS, Epistemic.SCENARIO, Epistemic.INFERENCE, Epistemic.UNKNOWN):
            notes.append(f"the claim is classified as {verdict.kind}: it cannot be presented as established fact")

        if claim.confidence is not None and verdict.revised_confidence < claim.confidence:
            notes.append(
                f"confidence lowered from {round(claim.confidence, 2)} to {round(verdict.revised_confidence, 2)}: "
                "the available evidence does not justify the original level"
            )

        if not alternatives and verdict.status != Verdict.VERIFIED:
            notes.append("no alternative explanations were supplied; at least one should be considered")

        missing = list(dict.fromkeys(verdict.critical_missing + verdict.missing))

        for check in requested:
            missing.append(f"requested check not performed by MCVL: {clip(check, 100)}")

        return {
            "challenge_id": challenge_id,
            "accepted": verdict.status == Verdict.VERIFIED,
            "revised_confidence": round(verdict.revised_confidence, 3),
            "verified_claims": [claim.text] if verdict.status == Verdict.VERIFIED else [],
            "rejected_claims": [claim.text] if verdict.status == Verdict.REJECTED else [],
            "uncertain_claims": [claim.text] if verdict.status in (Verdict.UNCERTAIN, Verdict.FAILED) else [],
            "missing_evidence": missing,
            "alternative_explanations": alternatives,
            "contradictions": [item.get("explanation", "") for item in verdict.contradictions],
            "reasoning_notes": notes + declared_uncertainty,
            "metadata": {
                "verifier": VERIFIER_NAME,
                "status": verdict.status,
                "action": verdict.action,
                "kind": verdict.kind,
                "confidence_cap": round(verdict.confidence_cap, 3),
            },
        }

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            data = dict(self._stats)

        reports = max(1, data["reports"])
        data["avg_ms"] = round(data["total_ms"] / reports, 3)
        data["total_ms"] = round(data["total_ms"], 3)
        data["max_ms"] = round(data["max_ms"], 3)
        data["checkers"] = sorted(self._checkers)
        data["references"] = sorted(self._references)
        return data

    # ------------------------------------------------------------------
    # Core
    # ------------------------------------------------------------------

    def _consequence(self, claim: Claim, ctx: Mapping[str, Any]) -> str:
        return max_consequence(claim.consequence, infer_consequence(claim.text), ctx.get("consequence"))

    def _failed(self, claim_id: str, text: str, error: str, ctx: Optional[Mapping[str, Any]]) -> ClaimVerdict:
        return ClaimVerdict(
            claim_id=claim_id or new_id("clm"), claim=text, status=Verdict.FAILED, action=Action.BLOCK,
            kind=Epistemic.UNKNOWN, volatility=Volatility.SLOW, consequence=Consequence.LOW,
            reasons=[f"{Failure.INVALID}: {error}"], error=error,
        )

    def _verify(
        self,
        claim: Claim,
        pool: Sequence[Evidence],
        ctx: Mapping[str, Any],
        cross: Sequence[Dict[str, Any]],
    ) -> ClaimVerdict:
        try:
            return self._verify_unsafe(claim, pool, ctx, cross)
        except Exception as exc:                                 # verification must never raise
            return self._failed(claim.id, claim.text, f"{type(exc).__name__}: {clip(exc, 160)}", ctx)

    def _verify_unsafe(
        self,
        claim: Claim,
        pool: Sequence[Evidence],
        ctx: Mapping[str, Any],
        cross: Sequence[Dict[str, Any]],
    ) -> ClaimVerdict:
        policy = self.policy
        now = parse_time(ctx.get("now"))

        kind = claim.kind if claim.kind != Epistemic.UNKNOWN else infer_kind(claim.text)
        volatility = claim.volatility or ctx.get("volatility") or infer_volatility(claim.text, kind)

        if volatility not in Volatility.MAX_AGE:
            volatility = Volatility.SLOW

        if ctx.get("time_sensitive") and volatility in (Volatility.STATIC, Volatility.SLOW):
            volatility = Volatility.FAST

        consequence = self._consequence(claim, ctx)
        required = policy.min_independent_sources.get(consequence, 1)
        threshold = policy.min_support.get(consequence, 0.55)

        verdict = ClaimVerdict(
            claim_id=claim.id, claim=claim.text, status=Verdict.UNCERTAIN, action=Action.DOWNGRADE,
            kind=kind, volatility=volatility, consequence=consequence, required_sources=required,
            claimed_confidence=claim.confidence, producer=claim.producer,
        )

        # --- gather evidence -------------------------------------------------
        gathered: List[Tuple[Evidence, bool]] = [(item, True) for item in claim.evidence[: policy.max_evidence_per_claim]]
        claim_tokens = tokenize(claim.text)

        for item in pool:
            if item in claim.evidence:
                continue

            if overlap(claim_tokens, tokenize(item.content)) >= policy.relevance_threshold \
                    or item.stance in (Stance.SUPPORTS, Stance.CONTRADICTS) and item.metadata.get("claim_id") == claim.id:
                gathered.append((item, False))

        with self._lock:
            references = list(self._references.items())
            checkers = list(self._checkers.items())

        for name, provider in references:
            try:
                for item in list(provider(claim) or [])[:10]:
                    gathered.append((item, False))
            except Exception as exc:
                verdict.reasons.append(f"reference '{name}' unavailable: {type(exc).__name__}")

        for name, checker in checkers:
            try:
                out = checker(claim)

                if isinstance(out, Mapping) and out.get("content"):
                    gathered.append((as_evidence({
                        "content": out.get("content"), "source": f"checker:{name}", "kind": "derived",
                        "stance": out.get("stance"), "reliability": out.get("reliability"),
                        "observed_at": out.get("observed_at") or iso(),
                    }) or Evidence(content=""), False))
            except Exception as exc:
                verdict.reasons.append(f"checker '{name}' failed: {type(exc).__name__}")

        gathered = [(item, own) for item, own in gathered if item.content]

        # --- assess each piece of evidence -----------------------------------
        support_by_group: Dict[str, float] = {}
        against_by_group: Dict[str, float] = {}
        producer_group = f"brain:{claim.producer.strip().lower()}"
        fresh_timestamped = 0
        self_only = True
        evidence_seen = 0

        origin_groups = {item.group for item in claim.evidence if item.metadata.get("claim_origin")}

        for issue in claim.metadata.get("integrity_issues", []):
            verdict.missing.append(f"INTEGRITY: {clip(issue, 160)}")

        for item, attached in gathered:
            assessment = self._assess_evidence(claim, item, attached, volatility, producer_group, now, origin_groups)
            verdict.evidence.append(assessment)
            evidence_seen += 1

            if not assessment.counted:
                continue

            if assessment.stance == Stance.SUPPORTS and assessment.independent:
                self_only = False
                support_by_group[assessment.group] = max(support_by_group.get(assessment.group, 0.0), assessment.weight)

                if "fresh" in assessment.notes:
                    fresh_timestamped += 1

            elif assessment.stance == Stance.CONTRADICTS:
                against_by_group[assessment.group] = max(against_by_group.get(assessment.group, 0.0), assessment.weight)

                for finding in compare_statements(claim.text, item.content):
                    entry = finding.to_dict()
                    entry["evidence_id"] = item.id
                    verdict.contradictions.append(entry)

        # contradictions found while inferring stance are attached above;
        # add cross-claim ones
        for entry in cross:
            if entry not in verdict.contradictions:
                verdict.contradictions.append(entry)

        support = _noisy_or(support_by_group.values())
        against = _noisy_or(against_by_group.values())
        independent_sources = len(support_by_group)

        verdict.support, verdict.against, verdict.independent_sources = support, against, independent_sources

        # --- what is missing -------------------------------------------------
        if evidence_seen == 0:
            verdict.critical_missing.append("NO_EVIDENCE: no evidence was supplied or found for this claim")
        elif independent_sources == 0 and against == 0:
            own = any(a.group == producer_group for a in verdict.evidence)

            if own:
                verdict.critical_missing.append(
                    "NO_INDEPENDENT_EVIDENCE: the only support comes from the claim's own producer"
                )
                verdict.needs_independent_verification = True

                if claim.metadata.get("verify_by"):
                    verdict.reasons.append(f"the producer asked for: {clip(claim.metadata['verify_by'], 160)}")
            else:
                verdict.critical_missing.append("NO_USABLE_EVIDENCE: no evidence was relevant, timely and attributable")

        if independent_sources and independent_sources < required:
            verdict.missing.append(
                f"INSUFFICIENT_INDEPENDENT_SOURCES: {independent_sources} of {required} required independent origins"
            )

        if volatility == Volatility.LIVE and fresh_timestamped == 0:
            verdict.critical_missing.append(
                "LIVE_DATA_MISSING: a live claim needs timestamped evidence from the last "
                f"{int((Volatility.MAX_AGE['LIVE'] or 0) // 60)} minutes"
            )
        elif volatility in Volatility.TIME_CRITICAL and fresh_timestamped == 0 and independent_sources:
            verdict.missing.append("FRESHNESS_UNCONFIRMED: no evidence is dated within the freshness window")

        if any("TIMESTAMP_MISSING" in note for a in verdict.evidence for note in a.notes) and volatility != Volatility.STATIC:
            verdict.missing.append("TIMESTAMP_MISSING: some evidence has no date, so its freshness is unknown")

        strong_cross = [c for c in verdict.contradictions if c.get("strength", 0) >= policy.strong_contradiction]

        # --- decide ----------------------------------------------------------
        refuted = against >= policy.reject_floor and (against - support) >= policy.reject_margin

        if refuted:
            verdict.status = Verdict.REJECTED
            verdict.reasons.append(
                f"contradicting evidence ({round(against, 2)}) outweighs supporting evidence ({round(support, 2)})"
            )
        elif strong_cross and (support - against) < 0.30:
            verdict.status = Verdict.UNCERTAIN
            verdict.reasons.append("an unresolved contradiction prevents verification")
        elif verdict.critical_missing:
            verdict.status = Verdict.UNCERTAIN
            verdict.reasons.append("critical information is missing: " + "; ".join(m.split(":")[0] for m in verdict.critical_missing))
        elif support >= threshold and independent_sources >= required:
            if kind in _UNVERIFIABLE_KINDS:
                verdict.status = Verdict.UNCERTAIN
                verdict.reasons.append(
                    f"a {kind.lower()} cannot be verified as true; the evidence is consistent with it"
                )
            else:
                verdict.status = Verdict.VERIFIED
                verdict.reasons.append(
                    f"supported by {independent_sources} independent origin(s), combined support {round(support, 2)}"
                )
        else:
            verdict.status = Verdict.UNCERTAIN
            verdict.reasons.append(
                f"support {round(support, 2)} from {independent_sources} independent origin(s) "
                f"is below what a {consequence.lower()}-consequence claim needs "
                f"({threshold} from {required})"
            )

        # --- action and confidence ------------------------------------------
        blocking = bool(verdict.critical_missing or strong_cross)

        if verdict.status == Verdict.VERIFIED:
            verdict.action = Action.ALLOW
            cap = 0.5 + 0.5 * support

            if independent_sources < 2:
                cap *= policy.single_origin_factor

            if kind == Epistemic.INFERENCE:
                cap = min(cap, policy.inference_cap)
            elif kind == Epistemic.UNKNOWN:
                cap = min(cap, policy.unknown_kind_cap)

            verdict.confidence_cap = min(policy.verified_cap, cap)
        elif verdict.status == Verdict.REJECTED:
            verdict.action = Action.BLOCK
            verdict.confidence_cap = policy.rejected_cap
        else:
            verdict.confidence_cap = policy.uncertain_cap.get(consequence, 0.45)

            if consequence == Consequence.HIGH:
                verdict.action = Action.BLOCK
            elif consequence == Consequence.MEDIUM or blocking:
                verdict.action = Action.DOWNGRADE
            else:
                verdict.action = Action.ALLOW
                verdict.reasons.append("allowed with a caveat: low consequence, but not corroborated")

        base = claim.confidence if claim.confidence is not None else verdict.confidence_cap
        verdict.revised_confidence = min(base, verdict.confidence_cap)

        return verdict

    def _assess_evidence(
        self,
        claim: Claim,
        item: Evidence,
        attached: bool,
        volatility: str,
        producer_group: str,
        now: Any,
        origin_groups: Optional[set] = None,
    ) -> EvidenceAssessment:
        policy = self.policy
        provenance = item.provenance
        notes: List[str] = []

        assessment = EvidenceAssessment(
            evidence_id=item.id, counted=False, stance=Stance.NEUTRAL, stance_source="none",
            weight=0.0, independent=True, group=item.group or independence_group(provenance), notes=notes,
        )

        # Independence: a producer cannot support itself, and the source a claim
        # was extracted from cannot corroborate that same claim.
        if assessment.group == producer_group:
            assessment.independent = False
            notes.append("self-produced: not independent")
        elif item.metadata.get("claim_origin") or assessment.group in (origin_groups or ()):
            assessment.independent = False
            notes.append("the claim was extracted from this source: not independent corroboration")

        # Stance: declared beats inferred
        if item.stance in (Stance.SUPPORTS, Stance.CONTRADICTS):
            assessment.stance, assessment.stance_source = item.stance, "declared"
            declared = True
        else:
            declared = False
            relevance = overlap(tokenize(claim.text), tokenize(item.content))

            if relevance < policy.relevance_threshold:
                assessment.stance = Stance.NEUTRAL
                notes.append("not relevant to the claim")
                return assessment

            findings = compare_statements(claim.text, item.content)
            claim_content = set(_content_tokens(claim.text))
            coverage = len(claim_content & set(tokenize(item.content))) / max(1, len(claim_content))

            if findings and max(f.strength for f in findings) >= 0.5:
                assessment.stance, assessment.stance_source = Stance.CONTRADICTS, "inferred"
                notes.append("text disagrees with the claim")
            elif relevance >= 0.25 and coverage >= policy.min_coverage:
                # Overlap alone is not agreement: the evidence must actually
                # cover what the claim asserts.
                assessment.stance, assessment.stance_source = Stance.SUPPORTS, "inferred"
                notes.append("text agrees with the claim")
            else:
                assessment.stance = Stance.NEUTRAL
                notes.append("related but does not clearly support or contradict")
                return assessment

        # Reference-only evidence (an id with no content) carries no checkable content
        if item.metadata.get("ref_only"):
            notes.append("reference only: its content cannot be inspected here")

        # Reliability
        reliability = item.reliability

        if reliability is None:
            reliability = policy.default_reliability.get(provenance.kind, policy.default_reliability["unknown"])
            notes.append("reliability not stated; default used")

        weight = reliability
        penalty, penalty_reason = self._penalty(assessment.group, provenance.source)

        if penalty < 1.0:
            weight *= penalty
            notes.append(f"source distrusted: {penalty_reason}")

        if provenance.missing_fields():
            missing = provenance.missing_fields()

            if "source" in missing:
                weight *= 0.7
                notes.append("SOURCE_MISSING")

        # Freshness
        max_age = Volatility.MAX_AGE.get(volatility)
        observed_age = age_seconds(provenance.observed_at, now)
        retrieved_age = age_seconds(provenance.retrieved_at, now)

        if max_age is None:
            pass                                                     # STATIC never goes stale
        elif observed_age is not None:
            if observed_age > max_age:
                notes.append(f"stale: {int(observed_age)}s old for a {volatility} claim")
                assessment.stance_source = assessment.stance_source or "none"
                return assessment                                    # stale evidence does not count
            notes.append("fresh")
        elif retrieved_age is not None:
            if volatility in Volatility.TIME_CRITICAL:
                weight *= policy.content_date_unknown_factor
                notes.append("CONTENT_DATE_UNKNOWN: only the fetch time is known")
            else:
                notes.append("fetched recently; content date unknown")
        else:
            weight *= policy.untimed_factor
            notes.append("TIMESTAMP_MISSING")

        if provenance.kind == "memory":
            weight *= policy.memory_factor
            notes.append("remembered, not verified")

        if not declared:
            weight *= policy.inferred_stance_factor

        if item.metadata.get("ref_only"):
            weight *= 0.5

        # Evidence the producer attached to its own claim is supported by the
        # producer and gets no independence credit (handled above), but an
        # independent origin attached by the producer still counts.
        assessment.weight = clamp01(weight)
        assessment.counted = assessment.weight > 0.0 and (assessment.independent or assessment.stance == Stance.CONTRADICTS)

        if not assessment.independent and assessment.stance == Stance.SUPPORTS:
            assessment.counted = False

        return assessment

    # ------------------------------------------------------------------
    # Reports
    # ------------------------------------------------------------------

    def _task_gate(self, ctx: Mapping[str, Any], pool: Sequence[Evidence], claims: Sequence[Claim]) -> Optional[Dict[str, Any]]:
        """
        Task-level readiness check for requests that depend on current
        information (blueprint scenario A): if the data the request needs is
        absent or stale, the system must say so instead of presenting a strong
        conclusion. The window follows what was asked: "right now" needs
        minutes, "today" a day, "this week" about a week.
        """

        if not ctx.get("time_sensitive"):
            return None

        now = parse_time(ctx.get("now"))
        freshness_class = ctx.get("freshness_class")

        if freshness_class not in Volatility.MAX_AGE or Volatility.MAX_AGE[freshness_class] is None:
            freshness_class = Volatility.LIVE

        limit = Volatility.MAX_AGE[freshness_class]
        fresh = stale = untimed = 0

        for item in pool:
            observed = age_seconds(item.provenance.observed_at, now)

            if observed is None:
                untimed += 1
            elif limit is not None and observed <= limit:
                fresh += 1
            else:
                stale += 1

        present = fresh > 0
        consequence = ctx.get("consequence") or Consequence.MEDIUM
        label = "LIVE_DATA_MISSING" if freshness_class == Volatility.LIVE else "CURRENT_DATA_MISSING"

        return {
            "live_data_required": True,
            "live_data_present": present,
            "freshness_class": freshness_class,
            "fresh_items": fresh,
            "stale_items": stale,
            "untimed_items": untimed,
            "window_s": limit,
            "action": Action.ALLOW if present else (Action.BLOCK if consequence == Consequence.HIGH else Action.DOWNGRADE),
            "finding": None if present else (
                f"{label}: this request depends on current information, but no evidence dated within the last "
                f"{_human_window(limit)} is available. Do not present a strong conclusion as if it were current."
            ),
        }

    def _report(
        self,
        verdicts: Sequence[ClaimVerdict],
        contradictions: Sequence[Dict[str, Any]],
        pool: Sequence[Evidence],
        depth: str,
        gate: Optional[Dict[str, Any]],
        skipped: int,
        ctx: Mapping[str, Any],
    ) -> Dict[str, Any]:
        counts = {Verdict.VERIFIED: 0, Verdict.REJECTED: 0, Verdict.UNCERTAIN: 0, Verdict.FAILED: 0}

        for verdict in verdicts:
            counts[verdict.status] = counts.get(verdict.status, 0) + 1

        if not verdicts:
            overall_status = "NOT_APPLICABLE"
            overall_action = Action.ALLOW
            note = "no material claims were supplied, so nothing was verified"
        else:
            if counts[Verdict.REJECTED]:
                overall_status = Verdict.REJECTED
            elif counts[Verdict.FAILED]:
                overall_status = Verdict.FAILED
            elif counts[Verdict.UNCERTAIN]:
                overall_status = Verdict.UNCERTAIN
            else:
                overall_status = Verdict.VERIFIED

            overall_action = max((v.action for v in verdicts), key=lambda a: _STRICTNESS[a])
            note = ""

        if gate and _STRICTNESS[gate["action"]] > _STRICTNESS[overall_action]:
            overall_action = gate["action"]

        blocking = [
            {"claim_id": v.claim_id, "issues": v.critical_missing or v.reasons[:1]}
            for v in verdicts if v.action == Action.BLOCK
        ]

        missing = []

        for verdict in verdicts:
            for entry in verdict.critical_missing:
                missing.append({"claim_id": verdict.claim_id, "missing": entry})

        if gate and gate.get("finding"):
            missing.append({"claim_id": None, "missing": gate["finding"]})

        now = parse_time(ctx.get("now"))
        fresh = stale = untimed = 0

        for item in pool:
            observed = age_seconds(item.provenance.observed_at, now)

            if observed is None:
                untimed += 1
            elif observed > (Volatility.MAX_AGE["FAST"] or 0):
                stale += 1
            else:
                fresh += 1

        cap = min((v.confidence_cap for v in verdicts), default=1.0)

        return {
            "performed": bool(verdicts),
            "verifier": VERIFIER_NAME,
            "version": SYSTEM_VERSION,
            "contract_version": CONTRACT_VERSION,
            "at": iso(),
            "depth": depth,
            "overall": {
                "status": overall_status,
                "action": overall_action,
                "strongest_allowed_confidence": round(cap, 3) if verdicts else None,
                "note": note,
            },
            "summary": {
                "claims": len(verdicts),
                "verified": counts[Verdict.VERIFIED],
                "rejected": counts[Verdict.REJECTED],
                "uncertain": counts[Verdict.UNCERTAIN],
                "failed": counts[Verdict.FAILED],
                "blocked": sum(1 for v in verdicts if v.action == Action.BLOCK),
                "downgraded": sum(1 for v in verdicts if v.action == Action.DOWNGRADE),
                "contradictions": len(contradictions),
                "skipped_inputs": skipped,
            },
            "claims": [verdict.to_dict() for verdict in verdicts],
            "contradictions": list(contradictions),
            "blocking": blocking,
            "missing_critical": missing,
            "task_gate": gate,
            "evidence_pool": {"items": len(pool), "dated_recent": fresh, "dated_old": stale, "undated": untimed},
            "limits": LIMITS_STATEMENT,
        }

    def _to_gateway(self, report: Mapping[str, Any], request: Mapping[str, Any]) -> Dict[str, Any]:
        """Shape a report into the reply UNITY's MCVL adapter reads."""

        overall = report["overall"]["status"]
        claims = report["claims"]

        status = overall if overall in (Verdict.VERIFIED, Verdict.REJECTED) else (
            Verdict.FAILED if overall == Verdict.FAILED else Verdict.UNCERTAIN
        )

        if claims:
            confidence = min(c["revised_confidence"] for c in claims)
            uncertainty = round(1.0 - min(c["support"] for c in claims), 3) if status != Verdict.REJECTED else round(
                1.0 - max(c["against"] for c in claims), 3)
        else:
            confidence, uncertainty = 0.0, 1.0

        findings: List[str] = []

        for claim in claims:
            findings.extend(claim["reasons"][:2])
            findings.extend(claim["critical_missing"][:2])

        return {
            "ok": status != Verdict.FAILED,
            "success": status != Verdict.FAILED,
            "status": status,
            "confidence": round(confidence, 3),
            "uncertainty": uncertainty,
            "action": report["overall"]["action"],
            "evidence": [e for c in claims for e in c["evidence"]][:20],
            "findings": findings[:20],
            "contradictions": [x.get("explanation", "") for c in claims for x in c["contradictions"]][:20]
            + [x.get("explanation", "") for x in report["contradictions"]][:10],
            "provenance": [{"source": VERIFIER_NAME, "kind": "system", "retrieved_at": report["at"]}],
            "verification_id": request.get("verification_id"),
            "verifier": VERIFIER_NAME,
            "limits": LIMITS_STATEMENT,
            "result": report,
        }


__all__ = [
    "MCVL", "VerificationPolicy", "ClaimVerdict", "EvidenceAssessment", "ContradictionFinding",
    "as_claim", "as_evidence", "compare_statements", "infer_kind", "infer_volatility", "_LIVE", "_DAY", "_FAST", "_RECENT",
    "infer_consequence", "max_consequence", "VERIFIER_NAME", "LIMITS_STATEMENT",
]
