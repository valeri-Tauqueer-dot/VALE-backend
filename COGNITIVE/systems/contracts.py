"""
VALE COGNITIVE — Shared contracts and data discipline (blueprint section 5)

Without common contracts every brain invents its own field names, timestamps
and message formats. This module freezes the vocabulary the supporting
systems share:

    Identity       stable ids for task, event, claim, evidence, record ...
    Time           explicit UTC timestamps and age/freshness helpers
    Provenance     origin, source, transformation and retrieval context
    Versioning     contract version with a MAJOR-must-match rule
    Uncertainty    confidence and missing information are explicit
    Ownership      declared by the systems that use these types
    Correlation    task / correlation / causation ids on every envelope
    Failure state  explicit TIMEOUT / UNAVAILABLE / STALE / REJECTED /
                   BLOCKED / RETRY_EXHAUSTED instead of silent success

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple
from urllib.parse import urlparse
from uuid import uuid4

# Frozen core contract version. Same rule UNITY uses: MAJOR must match.
CONTRACT_VERSION = "1.0"

# Version of this implementation of the Supporting Cognitive Systems.
SYSTEM_VERSION = "2.0.0"
SYSTEM_NAME = "VALE SUPPORTING COGNITIVE SYSTEMS"
BLUEPRINT_REFERENCE = "1.0"


# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

class Failure:
    """Explicit failure states. A failure is never reported as success."""

    TIMEOUT = "TIMEOUT"
    UNAVAILABLE = "UNAVAILABLE"
    STALE = "STALE"
    REJECTED = "REJECTED"
    BLOCKED = "BLOCKED"
    RETRY_EXHAUSTED = "RETRY_EXHAUSTED"
    INVALID = "INVALID"
    DUPLICATE = "DUPLICATE"
    UNAUTHORIZED = "UNAUTHORIZED"
    DEGRADED = "DEGRADED"


class Verdict:
    """Status values shared with UNITY's VerificationGateway."""

    VERIFIED = "VERIFIED"
    REJECTED = "REJECTED"
    UNCERTAIN = "UNCERTAIN"
    FAILED = "FAILED"


class Action:
    """What the rest of VALE may do with a conclusion that was checked."""

    ALLOW = "ALLOW"
    DOWNGRADE = "DOWNGRADE"
    BLOCK = "BLOCK"


class Epistemic:
    """Facts, observations, inferences, hypotheses, scenarios, unknowns."""

    FACT = "FACT"
    OBSERVATION = "OBSERVATION"
    INFERENCE = "INFERENCE"
    HYPOTHESIS = "HYPOTHESIS"
    SCENARIO = "SCENARIO"
    UNKNOWN = "UNKNOWN"

    ALL = (FACT, OBSERVATION, INFERENCE, HYPOTHESIS, SCENARIO, UNKNOWN)


class Consequence:
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"

    ORDER = (LOW, MEDIUM, HIGH)


class Volatility:
    """How quickly a fact goes stale, and therefore how fresh its evidence must be."""

    STATIC = "STATIC"      # does not expire
    SLOW = "SLOW"          # months
    RECENT = "RECENT"      # about this week
    FAST = "FAST"          # yesterday, breaking news
    DAY = "DAY"            # today, this session
    LIVE = "LIVE"          # right now, a current quote

    # Maximum age (seconds) before evidence stops supporting a claim of that
    # volatility. None = does not expire.
    MAX_AGE = {
        "STATIC": None,
        "SLOW": 90 * 86400.0,
        "RECENT": 8 * 86400.0,
        "FAST": 2 * 86400.0,
        "DAY": 30 * 3600.0,
        "LIVE": 15 * 60.0,
    }

    # Which classes demand dated evidence (a page of unknown date is not enough)
    TIME_CRITICAL = ("LIVE", "DAY", "FAST", "RECENT")


class Stance:
    SUPPORTS = "SUPPORTS"
    CONTRADICTS = "CONTRADICTS"
    NEUTRAL = "NEUTRAL"
    UNSPECIFIED = "UNSPECIFIED"


# ---------------------------------------------------------------------------
# Time and ids
# ---------------------------------------------------------------------------

def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: Optional[datetime] = None) -> str:
    return (value or utc_now()).astimezone(timezone.utc).isoformat()


def parse_time(value: Any) -> Optional[datetime]:
    """Best-effort conversion to an aware UTC datetime. Never raises."""

    if value is None or value == "":
        return None

    try:
        if isinstance(value, datetime):
            return value if value.tzinfo else value.replace(tzinfo=timezone.utc)

        if isinstance(value, bool):
            return None

        if isinstance(value, (int, float)):
            seconds = float(value)
            if seconds > 1e11:          # milliseconds
                seconds /= 1000.0
            if seconds <= 0:
                return None
            return datetime.fromtimestamp(seconds, tz=timezone.utc)

        text = str(value).strip()

        if not text:
            return None

        if text.endswith("Z") or text.endswith("z"):
            text = text[:-1] + "+00:00"

        parsed = datetime.fromisoformat(text)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)

    except Exception:
        return None


def age_seconds(value: Any, now: Optional[datetime] = None) -> Optional[float]:
    moment = parse_time(value)

    if moment is None:
        return None

    return max(0.0, ((now or utc_now()) - moment).total_seconds())


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def clamp01(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default

    if number != number:                # NaN
        return default

    return max(0.0, min(1.0, number))


def clip(text: Any, limit: int = 300) -> str:
    value = text if isinstance(text, str) else repr(text)
    return value if len(value) <= limit else value[: max(0, limit - 3)] + "..."


def stable_hash(value: Any) -> str:
    try:
        raw = json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)
    except Exception:
        raw = repr(value)

    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:20]


def major(version: Any) -> str:
    return str(version).strip().split(".")[0]


def versions_compatible(a: Any, b: Any) -> bool:
    return major(a) == major(b)


def bounded(value: Any, depth: int = 4, items: int = 40, text: int = 400) -> Any:
    """JSON-safe, size-limited copy of anything. Never raises."""

    try:
        if depth < 0:
            return clip(repr(value), 80)

        if value is None or isinstance(value, (bool, int, float)):
            return value

        if isinstance(value, str):
            return clip(value, text)

        if isinstance(value, Mapping):
            return {
                clip(str(key), 80): bounded(item, depth - 1, items, text)
                for key, item in list(value.items())[:items]
            }

        if isinstance(value, (list, tuple, set, frozenset)):
            return [bounded(item, depth - 1, items, text) for item in list(value)[:items]]

        if isinstance(value, datetime):
            return iso(value)

        to_dict = getattr(value, "to_dict", None)

        if callable(to_dict):
            return bounded(to_dict(), depth - 1, items, text)

        return clip(repr(value), text)

    except Exception:
        return "<unrepresentable>"


_STOPWORDS = frozenset(
    "a an and are as at be been being but by can could did do does for from had has have "
    "how i if in into is it its me my of on or our so than that the their them then there "
    "these they this to was we were what when where which who why will with would you your".split()
)

_TOKEN = re.compile(r"[a-z0-9]+(?:[.'\-][a-z0-9]+)*")


def tokenize(text: Any, keep_stopwords: bool = False) -> List[str]:
    tokens = _TOKEN.findall(str(text or "").lower())

    if keep_stopwords:
        return tokens

    return [token for token in tokens if token not in _STOPWORDS and len(token) > 1]


def overlap(a: Iterable[str], b: Iterable[str]) -> float:
    """Jaccard overlap of two token collections, 0..1."""

    set_a, set_b = set(a), set(b)

    if not set_a or not set_b:
        return 0.0

    return len(set_a & set_b) / len(set_a | set_b)


# Best-effort refusal of credential-looking content in memory, knowledge and
# state. This is a safety net, not a guarantee.
_SECRET_PATTERNS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("aws access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("api secret key", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b")),
    ("github token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}\b")),
    ("private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("json web token", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b")),
    (
        "credential assignment",
        re.compile(r"(?i)\b(api[_\- ]?key|secret|passw(?:or)?d|token|bearer)\b\s*[:=]\s*['\"]?[^\s'\"]{8,}"),
    ),
)

_SECRET_KEY = re.compile(r"(?i)(passw(or)?d|secret|token|api[_\-]?key|credential|private[_\-]?key)")


def looks_like_secret(value: Any) -> Optional[str]:
    """Return a short reason if `value` looks like a credential, else None."""

    try:
        text = value if isinstance(value, str) else json.dumps(value, default=str)
    except Exception:
        text = repr(value)

    for label, pattern in _SECRET_PATTERNS:
        if pattern.search(text[:20000]):
            return label

    return None


def secret_key_name(key: Any) -> bool:
    return bool(_SECRET_KEY.search(str(key)))


# ---------------------------------------------------------------------------
# Provenance, evidence, claims
# ---------------------------------------------------------------------------

@dataclass
class Provenance:
    """Where something came from and how it got here."""

    source: str = "unknown"
    kind: str = "unknown"             # brain | web | user | memory | knowledge | derived | system | unknown
    locator: str = ""                 # url, record id, dataset id ...
    observed_at: Optional[str] = None     # when the fact was observed / true
    retrieved_at: Optional[str] = None    # when it was fetched / produced
    transformations: List[str] = field(default_factory=list)
    content_hash: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "kind": self.kind,
            "locator": self.locator,
            "observed_at": self.observed_at,
            "retrieved_at": self.retrieved_at,
            "transformations": list(self.transformations),
            "content_hash": self.content_hash,
        }

    @classmethod
    def from_any(cls, value: Any, default_kind: str = "unknown") -> "Provenance":
        if isinstance(value, Provenance):
            return value

        if isinstance(value, str) and value.strip():
            return cls(source=value.strip()[:120], kind=default_kind)

        # UNITY's gateways pass provenance as a list of source names or records.
        if isinstance(value, (list, tuple)):
            parts = [cls.from_any(item, default_kind) for item in list(value)[:5] if item]
            parts = [part for part in parts if part.source not in ("", "unknown")]

            if not parts:
                return cls(kind=default_kind)

            first = parts[0]
            first.source = "; ".join(dict.fromkeys(part.source for part in parts))[:120]
            first.transformations = list(first.transformations) + [f"multiple sources: {len(parts)}"] if len(parts) > 1 else first.transformations
            return first

        if isinstance(value, Mapping):
            observed = value.get("observed_at") or value.get("timestamp") or value.get("published") \
                or value.get("published_at") or value.get("as_of")
            retrieved = value.get("retrieved_at") or value.get("fetched_at") or value.get("created_at")
            transformations = value.get("transformations") or []

            if isinstance(transformations, str):
                transformations = [transformations]

            return cls(
                source=str(value.get("source") or value.get("origin") or value.get("publisher") or "unknown")[:120],
                kind=str(value.get("kind") or default_kind),
                locator=str(value.get("locator") or value.get("url") or value.get("id") or "")[:500],
                observed_at=iso(parse_time(observed)) if parse_time(observed) else None,
                retrieved_at=iso(parse_time(retrieved)) if parse_time(retrieved) else None,
                transformations=[str(item)[:120] for item in list(transformations)[:10]],
                content_hash=str(value.get("content_hash") or "")[:80],
            )

        return cls(kind=default_kind)

    def missing_fields(self) -> List[str]:
        """Provenance fields that are needed to trust something but are absent."""

        missing: List[str] = []

        if not self.source or self.source == "unknown":
            missing.append("source")

        if not (self.observed_at or self.retrieved_at):
            missing.append("timestamp")

        if self.kind in ("web", "brain", "knowledge", "memory") and not self.locator:
            missing.append("locator")

        return missing

    def reference_time(self) -> Optional[str]:
        return self.observed_at or self.retrieved_at


def independence_group(provenance: Provenance) -> str:
    """
    Two pieces of evidence from the same origin are one voice, not two.
    Web evidence groups by site, everything else by kind + source.
    """

    if provenance.kind == "web" and provenance.locator:
        try:
            host = urlparse(provenance.locator).netloc.lower()
            host = host[4:] if host.startswith("www.") else host
            if host:
                return f"web:{host}"
        except Exception:
            pass

    return f"{provenance.kind}:{(provenance.source or 'unknown').strip().lower()}"


@dataclass
class Evidence:
    content: str
    provenance: Provenance = field(default_factory=Provenance)
    stance: str = Stance.UNSPECIFIED
    reliability: Optional[float] = None
    id: str = field(default_factory=lambda: new_id("evd"))
    group: str = ""
    value: Optional[float] = None
    unit: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.content = str(self.content if self.content is not None else "")
        self.provenance = Provenance.from_any(self.provenance)

        if self.reliability is not None:
            self.reliability = clamp01(self.reliability, 0.5)

        if not self.group:
            self.group = independence_group(self.provenance)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "content": clip(self.content, 400),
            "provenance": self.provenance.to_dict(),
            "stance": self.stance,
            "reliability": self.reliability,
            "group": self.group,
            "value": self.value,
            "unit": self.unit,
        }


@dataclass
class Claim:
    text: str
    id: str = field(default_factory=lambda: new_id("clm"))
    kind: str = Epistemic.UNKNOWN
    producer: str = "unknown"
    confidence: Optional[float] = None
    evidence: List[Evidence] = field(default_factory=list)
    volatility: Optional[str] = None
    consequence: Optional[str] = None
    subject: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.text = str(self.text if self.text is not None else "")

        if self.kind not in Epistemic.ALL:
            self.kind = Epistemic.UNKNOWN

        if self.confidence is not None:
            self.confidence = clamp01(self.confidence)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "text": clip(self.text, 500),
            "kind": self.kind,
            "producer": self.producer,
            "confidence": self.confidence,
            "volatility": self.volatility,
            "consequence": self.consequence,
            "subject": self.subject,
            "evidence_count": len(self.evidence),
        }


# ---------------------------------------------------------------------------
# Message envelope
# ---------------------------------------------------------------------------

MAX_PAYLOAD_BYTES = 256_000


@dataclass
class Envelope:
    """
    Typed message with identity, correlation, provenance, time and version.

    Carries what the Cognitive Fabric needs to route, authorise, deduplicate
    and trace a message, without caring what the payload means.
    """

    type: str
    source: str
    payload: Dict[str, Any] = field(default_factory=dict)
    target: Optional[str] = None
    task_id: Optional[str] = None
    correlation_id: Optional[str] = None
    causation_id: Optional[str] = None
    id: str = field(default_factory=lambda: new_id("msg"))
    version: str = CONTRACT_VERSION
    created_at: str = field(default_factory=iso)
    ttl_s: Optional[float] = None
    priority: int = 5
    idempotency_key: Optional[str] = None
    provenance: List[Dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.correlation_id:
            self.correlation_id = self.task_id or self.id

    def validate(self, now: Optional[datetime] = None) -> List[str]:
        problems: List[str] = []

        if not isinstance(self.type, str) or not self.type.strip():
            problems.append("message type is required")

        if not isinstance(self.source, str) or not self.source.strip():
            problems.append("message source is required")

        if not isinstance(self.payload, dict):
            problems.append("payload must be a mapping")
        else:
            try:
                size = len(json.dumps(self.payload, default=str))
                if size > MAX_PAYLOAD_BYTES:
                    problems.append(f"payload too large ({size} bytes; limit {MAX_PAYLOAD_BYTES})")
            except Exception:
                problems.append("payload is not serialisable")

        if not versions_compatible(self.version, CONTRACT_VERSION):
            problems.append(
                f"incompatible contract version {self.version} (this system speaks {CONTRACT_VERSION})"
            )

        if not isinstance(self.priority, int) or isinstance(self.priority, bool) or not 0 <= self.priority <= 10:
            problems.append("priority must be an integer 0..10")

        if self.ttl_s is not None:
            created = age_seconds(self.created_at, now)
            try:
                if created is not None and created > float(self.ttl_s):
                    problems.append("message expired (ttl elapsed)")
            except (TypeError, ValueError):
                problems.append("ttl_s must be a number")

        return problems

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "source": self.source,
            "target": self.target,
            "task_id": self.task_id,
            "correlation_id": self.correlation_id,
            "causation_id": self.causation_id,
            "version": self.version,
            "created_at": self.created_at,
            "ttl_s": self.ttl_s,
            "priority": self.priority,
            "idempotency_key": self.idempotency_key,
            "payload": bounded(self.payload),
        }

    @classmethod
    def from_any(cls, value: Any, default_source: str = "UNKNOWN") -> "Envelope":
        """Accept an Envelope, a mapping, or a UNITY FabricMessage-like object."""

        if isinstance(value, Envelope):
            return value

        if isinstance(value, Mapping):
            data = dict(value)
            return cls(
                type=str(data.get("type") or data.get("message_type") or ""),
                source=str(data.get("source") or default_source),
                payload=dict(data.get("payload") or {}) if isinstance(data.get("payload") or {}, Mapping) else {},
                target=data.get("target"),
                task_id=data.get("task_id"),
                correlation_id=data.get("correlation_id"),
                causation_id=data.get("causation_id"),
                id=str(data.get("id") or data.get("message_id") or new_id("msg")),
                version=str(data.get("version") or CONTRACT_VERSION),
                created_at=str(data.get("created_at") or iso()),
                ttl_s=data.get("ttl_s"),
                priority=data.get("priority", 5) if isinstance(data.get("priority", 5), int) else 5,
                idempotency_key=data.get("idempotency_key"),
            )

        payload = getattr(value, "payload", None)

        return cls(
            type=str(getattr(value, "message_type", "") or getattr(value, "type", "") or ""),
            source=str(getattr(value, "source", default_source) or default_source),
            payload=dict(payload) if isinstance(payload, Mapping) else {},
            target=getattr(value, "target", None),
            task_id=getattr(value, "task_id", None),
            correlation_id=getattr(value, "correlation_id", None),
            id=str(getattr(value, "message_id", "") or new_id("msg")),
        )


__all__ = [
    "CONTRACT_VERSION", "SYSTEM_VERSION", "SYSTEM_NAME", "BLUEPRINT_REFERENCE",
    "Failure", "Verdict", "Action", "Epistemic", "Consequence", "Volatility", "Stance",
    "utc_now", "iso", "parse_time", "age_seconds", "new_id", "clamp01", "clip",
    "stable_hash", "major", "versions_compatible", "bounded", "tokenize", "overlap",
    "looks_like_secret", "secret_key_name",
    "Provenance", "Evidence", "Claim", "Envelope", "independence_group",
]
