"""
VALE COGNITIVE — Knowledge System (blueprint section 3.6)

Organises validated or qualified information: entities, relationships,
statements, source records and reusable reference material.

    Status        ESTABLISHED  verified: needs a matching VERIFIED result from MCVL
                  QUALIFIED    supported, with stated caveats
                  ASSUMPTION   taken as a working premise
                  HYPOTHESIS   unverified (the default)
                  UNRESOLVED   in an open contradiction between established claims
                  REFUTED      shown false
    Provenance    every claim carries source, writer, time and confidence
    Validity      every claim has a validity window derived from how fast that
                  kind of fact goes stale; expired claims are not returned by
                  default and anything time-sensitive says a freshness check
                  is required
    Contradiction both sides are kept, linked, and flagged: nothing is
                  silently overwritten
    Ownership     the system gives specialist brains relevant knowledge; it
                  does not take over their reasoning

Knowledge is not a live market feed and not a guarantee of current truth.

Standard library only. Thread-safe. Persistence uses the same load()/save()
store protocol as the Memory System.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from .contracts import (
    Evidence,
    Failure,
    Provenance,
    Stance,
    Volatility,
    clamp01,
    clip,
    iso,
    looks_like_secret,
    new_id,
    overlap,
    parse_time,
    stable_hash,
    tokenize,
    utc_now,
)
from .mcvl import compare_statements, infer_volatility

ESTABLISHED, QUALIFIED, ASSUMPTION, HYPOTHESIS, UNRESOLVED, REFUTED = (
    "ESTABLISHED", "QUALIFIED", "ASSUMPTION", "HYPOTHESIS", "UNRESOLVED", "REFUTED"
)
STATUSES = (ESTABLISHED, QUALIFIED, ASSUMPTION, HYPOTHESIS, UNRESOLVED, REFUTED)
_RANK = {ESTABLISHED: 0, QUALIFIED: 1, ASSUMPTION: 2, HYPOTHESIS: 3, UNRESOLVED: 4, REFUTED: 5}

_VALIDITY = {
    Volatility.STATIC: None,
    Volatility.SLOW: timedelta(days=365),
    Volatility.RECENT: timedelta(days=8),
    Volatility.FAST: timedelta(days=2),
    Volatility.DAY: timedelta(hours=30),
    Volatility.LIVE: timedelta(minutes=15),
}

NOT_A_LIVE_FEED = "knowledge is not a live feed and not a guarantee of current truth"


def _key(value: Any) -> str:
    return " ".join(tokenize(str(value or ""), keep_stopwords=True))


@dataclass
class Source:
    title: str
    id: str = field(default_factory=lambda: new_id("src"))
    url: str = ""
    publisher: str = ""
    kind: str = "document"
    reliability: float = 0.5
    retrieved_at: str = field(default_factory=iso)

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class Entity:
    name: str
    id: str = field(default_factory=lambda: new_id("ent"))
    entity_type: str = "concept"
    aliases: List[str] = field(default_factory=list)
    attributes: Dict[str, Any] = field(default_factory=dict)
    provenance: Provenance = field(default_factory=Provenance)
    created_at: str = field(default_factory=iso)

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "name": self.name, "entity_type": self.entity_type, "aliases": list(self.aliases),
                "attributes": dict(self.attributes), "provenance": self.provenance.to_dict(), "created_at": self.created_at}


@dataclass
class KnowledgeClaim:
    statement: str
    status: str
    confidence: float
    provenance: Provenance
    writer: str
    id: str = field(default_factory=lambda: new_id("kno"))
    subject: str = ""
    predicate: str = ""
    object: str = ""
    volatility: str = Volatility.SLOW
    valid_from: str = field(default_factory=iso)
    valid_until: Optional[str] = None
    source_ids: List[str] = field(default_factory=list)
    verification: Optional[Dict[str, Any]] = None
    caveats: str = ""
    tags: List[str] = field(default_factory=list)
    contradicts: List[str] = field(default_factory=list)
    supersedes: Optional[str] = None
    superseded_by: Optional[str] = None
    refutation: Optional[Dict[str, Any]] = None
    created_at: str = field(default_factory=iso)
    updated_at: str = field(default_factory=iso)
    statement_hash: str = ""
    version: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id, "statement": self.statement, "status": self.status, "confidence": self.confidence,
            "provenance": self.provenance.to_dict(), "writer": self.writer, "subject": self.subject,
            "predicate": self.predicate, "object": self.object, "volatility": self.volatility,
            "valid_from": self.valid_from, "valid_until": self.valid_until, "source_ids": list(self.source_ids),
            "verification": self.verification, "caveats": self.caveats, "tags": list(self.tags),
            "contradicts": list(self.contradicts), "supersedes": self.supersedes, "superseded_by": self.superseded_by,
            "refutation": self.refutation, "created_at": self.created_at, "updated_at": self.updated_at,
            "statement_hash": self.statement_hash, "version": self.version,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "KnowledgeClaim":
        return cls(
            statement=str(data.get("statement", "")), status=str(data.get("status", HYPOTHESIS)),
            confidence=clamp01(data.get("confidence", 0.5), 0.5), provenance=Provenance.from_any(data.get("provenance")),
            writer=str(data.get("writer", "SYSTEM")), id=str(data.get("id") or new_id("kno")),
            subject=str(data.get("subject", "")), predicate=str(data.get("predicate", "")), object=str(data.get("object", "")),
            volatility=str(data.get("volatility", Volatility.SLOW)), valid_from=str(data.get("valid_from") or iso()),
            valid_until=data.get("valid_until"), source_ids=list(data.get("source_ids") or []),
            verification=data.get("verification"), caveats=str(data.get("caveats", "")), tags=list(data.get("tags") or []),
            contradicts=list(data.get("contradicts") or []), supersedes=data.get("supersedes"),
            superseded_by=data.get("superseded_by"), refutation=data.get("refutation"),
            created_at=str(data.get("created_at") or iso()), updated_at=str(data.get("updated_at") or iso()),
            statement_hash=str(data.get("statement_hash", "")), version=int(data.get("version", 1) or 1),
        )


@dataclass
class KnowledgeResult:
    ok: bool
    status: str
    claim_id: Optional[str] = None
    contradictions: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {"ok": self.ok, "status": self.status, "claim_id": self.claim_id,
                "contradictions": list(self.contradictions), "warnings": list(self.warnings), "reason": self.reason}


class KnowledgeSystem:
    def __init__(self, store: Any = None, *, autosave: bool = False, max_claims: int = 5000,
                 bus: Any = None, writers: Optional[Iterable[str]] = None) -> None:
        self._lock = threading.RLock()
        self._claims: Dict[str, KnowledgeClaim] = {}
        self._entities: Dict[str, Entity] = {}
        self._entity_index: Dict[str, str] = {}
        self._sources: Dict[str, Source] = {}
        self._functional: set = set()
        self._store = store
        self.autosave = autosave
        self.max_claims = max(10, int(max_claims))
        self._bus = bus
        self._writers = {str(w).upper() for w in (writers or (
            "COGNITIVE", "UNITY", "HEROIC", "ALPHA", "LEGEND", "MARCO", "FEELINGS", "FEELING",
            "SUPERVISOR", "DRIVER", "USER", "SYSTEM", "OPERATOR"))}
        self._stats = {"asserted": 0, "rejected": 0, "contradictions": 0, "promoted": 0, "refuted": 0, "queries": 0}
        self.last_save_error: Optional[str] = None

        if store is not None:
            try:
                for row in store.load():
                    kind = row.get("_t")
                    if kind == "claim":
                        claim = KnowledgeClaim.from_dict(row)
                        self._claims[claim.id] = claim
                    elif kind == "entity":
                        ent = Entity(name=row["name"], id=row["id"], entity_type=row.get("entity_type", "concept"),
                                     aliases=list(row.get("aliases") or []), attributes=dict(row.get("attributes") or {}),
                                     provenance=Provenance.from_any(row.get("provenance")))
                        self._entities[ent.id] = ent
                    elif kind == "source":
                        src = Source(**{k: v for k, v in row.items() if k != "_t"})
                        self._sources[src.id] = src
                for ent in self._entities.values():
                    for name in [ent.name] + ent.aliases:
                        self._entity_index[_key(name)] = ent.id
            except Exception as exc:
                self.last_save_error = f"load failed: {type(exc).__name__}: {clip(exc, 120)}"

    # ------------------------------------------------------------------
    def allow_writer(self, name: str) -> None:
        with self._lock:
            self._writers.add(str(name).upper())

    def register_predicate(self, name: str, functional: bool = True) -> None:
        """A functional predicate has one value per subject (e.g. 'capital_of')."""

        with self._lock:
            (self._functional.add if functional else self._functional.discard)(_key(name))

    def save(self) -> bool:
        if self._store is None:
            return False

        try:
            with self._lock:
                rows = ([dict(c.to_dict(), _t="claim") for c in self._claims.values()]
                        + [dict(e.to_dict(), _t="entity") for e in self._entities.values()]
                        + [dict(s.to_dict(), _t="source") for s in self._sources.values()])

            self._store.save(rows)
            self.last_save_error = None
            return True
        except Exception as exc:
            self.last_save_error = f"{type(exc).__name__}: {clip(exc, 120)}"
            return False

    def _persist(self) -> None:
        if self._store is not None and self.autosave:
            self.save()

    def _emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self._bus is None:
            return

        try:
            self._bus.publish(event_type, payload, source="COGNITIVE.KNOWLEDGE")
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Sources and entities
    # ------------------------------------------------------------------
    def add_source(self, title: str, *, url: str = "", publisher: str = "", kind: str = "document",
                   reliability: float = 0.5, retrieved_at: Optional[str] = None) -> str:
        source = Source(title=clip(title, 200), url=url[:500], publisher=publisher[:120], kind=kind,
                        reliability=clamp01(reliability, 0.5), retrieved_at=retrieved_at or iso())

        with self._lock:
            self._sources[source.id] = source
            self._persist()

        return source.id

    def add_entity(self, name: str, entity_type: str = "concept", aliases: Sequence[str] = (),
                   attributes: Optional[Mapping[str, Any]] = None, provenance: Any = None) -> str:
        with self._lock:
            existing = self._entity_index.get(_key(name))

            if existing:
                entity = self._entities[existing]

                if entity.name == _key(entity.name) and str(name).strip() != entity.name:
                    entity.name = str(name).strip()          # adopt the properly written display name

                for alias in aliases:
                    if _key(alias) not in self._entity_index:
                        entity.aliases.append(str(alias))
                        self._entity_index[_key(alias)] = entity.id
                if attributes:
                    entity.attributes.update(dict(attributes))
                return entity.id

            entity = Entity(name=str(name).strip(), entity_type=entity_type, aliases=[str(a) for a in aliases],
                            attributes=dict(attributes or {}), provenance=Provenance.from_any(provenance))
            self._entities[entity.id] = entity

            for label in [entity.name] + entity.aliases:
                self._entity_index[_key(label)] = entity.id

            self._persist()
            return entity.id

    def resolve_entity(self, name: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            ident = self._entity_index.get(_key(name))
            return self._entities[ident].to_dict() if ident else None

    # ------------------------------------------------------------------
    # Assert
    # ------------------------------------------------------------------
    def assert_claim(
        self,
        statement: str,
        *,
        writer: str,
        provenance: Any = None,
        confidence: float = 0.5,
        status: str = HYPOTHESIS,
        subject: str = "",
        predicate: str = "",
        object: str = "",
        volatility: Optional[str] = None,
        valid_from: Optional[str] = None,
        valid_until: Optional[str] = None,
        source_ids: Sequence[str] = (),
        verification: Optional[Mapping[str, Any]] = None,
        caveats: str = "",
        tags: Sequence[str] = (),
    ) -> KnowledgeResult:
        try:
            return self._assert(statement, writer, provenance, confidence, status, subject, predicate, object,
                                volatility, valid_from, valid_until, source_ids, verification, caveats, tags)
        except Exception as exc:
            return self._reject(f"{Failure.INVALID}: {type(exc).__name__}: {clip(exc, 120)}")

    def _reject(self, reason: str) -> KnowledgeResult:
        with self._lock:
            self._stats["rejected"] += 1

        return KnowledgeResult(False, "REJECTED", reason=reason)

    def _assert(self, statement, writer, provenance, confidence, status, subject, predicate, obj,
                volatility, valid_from, valid_until, source_ids, verification, caveats, tags) -> KnowledgeResult:
        text = str(statement or "").strip()
        status = str(status or HYPOTHESIS).upper()
        writer_name = str(writer or "").strip().upper()

        if not text:
            return self._reject("a statement is required")

        if writer_name not in self._writers:
            return self._reject(f"{Failure.UNAUTHORIZED}: '{writer}' is not an approved knowledge writer")

        if status not in STATUSES:
            return self._reject(f"unknown status '{status}'")

        if looks_like_secret(text):
            return self._reject("content looks like a credential; credentials are never stored")

        if not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not 0.0 <= float(confidence) <= 1.0:
            return self._reject("a confidence between 0 and 1 is required")

        prov = Provenance.from_any(Provenance.from_any(provenance, "knowledge").to_dict(), "knowledge")

        if prov.source in ("", "unknown"):
            return self._reject("provenance is required: where did this come from?")

        if not prov.retrieved_at:
            prov.retrieved_at = iso()

        verified = isinstance(verification, Mapping) and str(verification.get("status", "")).upper() == "VERIFIED"

        if status == ESTABLISHED:
            if not verified:
                return self._reject("an unverified claim cannot be ESTABLISHED; store it as HYPOTHESIS or attach a VERIFIED result")

            claimed = verification.get("claim") if isinstance(verification, Mapping) else None

            if isinstance(claimed, str) and _key(claimed) != _key(text):
                return self._reject("the verification result is for a different claim")

        if status == QUALIFIED and not str(caveats).strip():
            return self._reject("a QUALIFIED claim must state its caveats")

        bad_sources = [s for s in source_ids if s not in self._sources]

        if bad_sources:
            return self._reject(f"unknown source id(s): {', '.join(bad_sources)}")

        vol = str(volatility or infer_volatility(text)).upper()
        vol = vol if vol in _VALIDITY else Volatility.SLOW
        start = parse_time(valid_from) or utc_now()
        window = _VALIDITY[vol]
        end = parse_time(valid_until) or (start + window if window else None)

        claim = KnowledgeClaim(
            statement=text, status=status, confidence=float(confidence), provenance=prov, writer=writer_name,
            subject=_key(subject), predicate=_key(predicate), object=str(obj or "").strip().lower(),
            volatility=vol, valid_from=iso(start), valid_until=iso(end) if end else None,
            source_ids=list(source_ids), verification=dict(verification) if verified else None,
            caveats=str(caveats)[:300], tags=[str(t).lower()[:40] for t in list(tags)[:10]],
            statement_hash=stable_hash(_key(text)),
        )

        warnings: List[str] = []

        with self._lock:
            for existing in self._claims.values():
                if existing.statement_hash == claim.statement_hash and existing.status != REFUTED and existing.superseded_by is None:
                    if _RANK[existing.status] <= _RANK[claim.status]:
                        existing.confidence = max(existing.confidence, claim.confidence)
                        existing.updated_at = iso()
                        return KnowledgeResult(True, "UNCHANGED", existing.id, warnings=["already known"])

            if len(self._claims) >= self.max_claims:
                return self._reject(f"{Failure.BLOCKED}: KNOWLEDGE_FULL")

            if subject:
                self.add_entity(subject, provenance=prov.to_dict())

            if obj and predicate:
                self.add_entity(str(obj), provenance=prov.to_dict())

            conflicts = self._find_contradictions(claim)

            self._claims[claim.id] = claim
            self._stats["asserted"] += 1

            if conflicts:
                self._stats["contradictions"] += 1
                claim.contradicts = [c.id for c in conflicts]

                for other in conflicts:
                    if claim.id not in other.contradicts:
                        other.contradicts.append(claim.id)

                    if other.status == ESTABLISHED and claim.status == ESTABLISHED:
                        other.status = UNRESOLVED
                        claim.status = UNRESOLVED
                        warnings.append("two ESTABLISHED claims contradict each other; both are now UNRESOLVED")

                warnings.append("this contradicts existing knowledge; both are kept and linked")

            if vol in Volatility.TIME_CRITICAL:
                warnings.append("time-sensitive: re-check against a current source before relying on it")

            self._persist()

        self._emit("knowledge.asserted", {"claim_id": claim.id, "status": claim.status, "contradictions": len(conflicts)})

        return KnowledgeResult(True, "ASSERTED", claim.id, contradictions=[c.id for c in conflicts], warnings=warnings)

    def _find_contradictions(self, claim: KnowledgeClaim) -> List[KnowledgeClaim]:
        found: List[KnowledgeClaim] = []

        for other in self._claims.values():
            if other.status == REFUTED or other.superseded_by:
                continue

            if claim.subject and other.subject == claim.subject and claim.predicate and other.predicate == claim.predicate \
                    and claim.predicate in self._functional and other.object != claim.object:
                found.append(other)
                continue

            if any(f.strength >= 0.7 for f in compare_statements(claim.statement, other.statement)):
                found.append(other)

        return found

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def link_verification(self, claim_id: str, verification: Mapping[str, Any]) -> KnowledgeResult:
        """Apply an MCVL verdict: VERIFIED promotes to ESTABLISHED, REJECTED refutes."""

        with self._lock:
            claim = self._claims.get(claim_id)

            if claim is None:
                return KnowledgeResult(False, "NOT_FOUND", reason="no such claim")

            status = str((verification or {}).get("status", "")).upper()
            claimed = (verification or {}).get("claim")

            if isinstance(claimed, str) and _key(claimed) != _key(claim.statement):
                return KnowledgeResult(False, "REJECTED", claim_id, reason="the verification result is for a different claim")

            if status == "VERIFIED":
                claim.status = ESTABLISHED if claim.status != UNRESOLVED else UNRESOLVED
                claim.verification = dict(verification)
                claim.version += 1
                claim.updated_at = iso()
                self._stats["promoted"] += 1
                self._persist()
                return KnowledgeResult(True, "PROMOTED" if claim.status == ESTABLISHED else "UNCHANGED", claim.id,
                                       warnings=[] if claim.status == ESTABLISHED else ["claim is UNRESOLVED; resolve the contradiction first"])

            if status == "REJECTED":
                return self.refute(claim_id, by="COGNITIVE", reason="MCVL rejected this claim", evidence=verification)

            return KnowledgeResult(True, "UNCHANGED", claim.id, warnings=[f"verification result was {status or 'unreadable'}; status unchanged"])

    def refute(self, claim_id: str, *, by: str, reason: str, evidence: Any = None) -> KnowledgeResult:
        with self._lock:
            claim = self._claims.get(claim_id)

            if claim is None:
                return KnowledgeResult(False, "NOT_FOUND", reason="no such claim")

            if str(by or "").upper() not in self._writers:
                return KnowledgeResult(False, "REJECTED", reason=f"{Failure.UNAUTHORIZED}: '{by}' may not refute knowledge")

            claim.status = REFUTED
            claim.refutation = {"by": str(by), "reason": clip(reason, 200), "at": iso(), "evidence": evidence if isinstance(evidence, (dict, list, str)) else None}
            claim.version += 1
            claim.updated_at = iso()
            self._stats["refuted"] += 1
            self._persist()

        self._emit("knowledge.refuted", {"claim_id": claim_id})
        return KnowledgeResult(True, "REFUTED", claim_id)

    def supersede(self, claim_id: str, new_statement: str, *, writer: str, provenance: Any, confidence: float,
                  status: str = HYPOTHESIS, **kwargs: Any) -> KnowledgeResult:
        """Replace a claim with a newer one. The old claim is kept and marked superseded."""

        with self._lock:
            old = self._claims.get(claim_id)

            if old is None:
                return KnowledgeResult(False, "NOT_FOUND", reason="no such claim")

            result = self.assert_claim(new_statement, writer=writer, provenance=provenance, confidence=confidence,
                                       status=status, subject=kwargs.pop("subject", old.subject),
                                       predicate=kwargs.pop("predicate", old.predicate), **kwargs)

            if result.ok and result.claim_id and result.claim_id != old.id:
                new = self._claims[result.claim_id]
                new.supersedes = old.id
                old.superseded_by = new.id
                old.updated_at = iso()
                old.contradicts = [c for c in old.contradicts if c != new.id]
                new.contradicts = [c for c in new.contradicts if c != old.id]
                self._persist()

            return result

    # ------------------------------------------------------------------
    # Retrieval
    # ------------------------------------------------------------------
    def _view(self, claim: KnowledgeClaim, relevance: float, now: datetime) -> Dict[str, Any]:
        end = parse_time(claim.valid_until)
        start = parse_time(claim.valid_from)
        expired = bool(end and end <= now)
        row = claim.to_dict()
        row.update({
            "relevance": round(relevance, 3),
            "freshness": {
                "valid_now": not expired and bool(start and start <= now),
                "expired": expired,
                "age_s": round((now - start).total_seconds()) if start else None,
                "freshness_check_required": expired or claim.volatility in Volatility.TIME_CRITICAL,
            },
            "epistemic_status": claim.status,
            "note": NOT_A_LIVE_FEED,
        })
        return row

    def query(
        self,
        text: Optional[str] = None,
        *,
        entity: Optional[str] = None,
        predicate: Optional[str] = None,
        status: Optional[Sequence[str]] = None,
        min_confidence: float = 0.0,
        include_expired: bool = False,
        include_refuted: bool = False,
        limit: int = 10,
        min_relevance: float = 0.12,
        now: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        moment = now or utc_now()
        wanted = {str(s).upper() for s in status} if status else None
        tokens = tokenize(text) if text else []
        entity_key = _key(entity) if entity else ""
        predicate_key = _key(predicate) if predicate else ""
        rows: List[Dict[str, Any]] = []

        with self._lock:
            self._stats["queries"] += 1

            for claim in self._claims.values():
                if claim.superseded_by:
                    continue

                if claim.status == REFUTED and not include_refuted:
                    continue

                if wanted and claim.status not in wanted:
                    continue

                if claim.confidence < min_confidence:
                    continue

                if entity_key and entity_key not in (claim.subject, _key(claim.object)):
                    continue

                if predicate_key and claim.predicate != predicate_key:
                    continue

                if tokens:
                    pool = tokenize(claim.statement) + tokenize(claim.subject) + tokenize(claim.object) + list(claim.tags)
                    contained = len(set(tokens) & set(pool)) / max(1, len(set(tokens)))
                    relevance = max(overlap(tokens, pool), 0.8 * contained)

                    if relevance < min_relevance:
                        continue
                else:
                    relevance = 1.0

                view = self._view(claim, relevance, moment)

                if view["freshness"]["expired"] and not include_expired:
                    continue

                rows.append(view)

        rows.sort(key=lambda r: (_RANK[r["status"]], -r["relevance"] * max(0.01, r["confidence"])))
        return rows[: max(1, int(limit))]

    def neighbors(self, entity: str, limit: int = 20) -> List[Dict[str, Any]]:
        """Relationships that mention an entity as subject or object."""

        key = _key(entity)

        with self._lock:
            rows = [c for c in self._claims.values()
                    if c.predicate and (c.subject == key or _key(c.object) == key) and c.status != REFUTED and not c.superseded_by]

        return [{"subject": c.subject, "predicate": c.predicate, "object": c.object, "claim_id": c.id,
                 "status": c.status, "confidence": c.confidence} for c in rows[:limit]]

    def contradictions(self) -> List[Dict[str, Any]]:
        with self._lock:
            seen = set()
            pairs = []

            for claim in self._claims.values():
                for other_id in claim.contradicts:
                    pair = tuple(sorted((claim.id, other_id)))

                    if pair not in seen and other_id in self._claims:
                        seen.add(pair)
                        pairs.append({"a": claim.id, "b": other_id, "a_statement": clip(claim.statement, 120),
                                      "b_statement": clip(self._claims[other_id].statement, 120)})

            return pairs

    def get(self, claim_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            claim = self._claims.get(claim_id)
            return claim.to_dict() if claim else None

    def evidence_for(self, claim: Any, now: Optional[datetime] = None) -> List[Evidence]:
        """
        Present relevant knowledge to MCVL as evidence. Only claims that are
        currently valid and at least QUALIFIED support; a matching REFUTED
        claim contradicts. Hypotheses and assumptions are not evidence.
        """

        text = getattr(claim, "text", None) or str(claim or "")
        moment = now or utc_now()
        out: List[Evidence] = []

        for row in self.query(text, include_expired=False, include_refuted=True, limit=8, min_relevance=0.25, now=moment):
            if row["status"] in (ESTABLISHED, QUALIFIED):
                # Relevance is not agreement: leave the stance to MCVL, which
                # checks that the statement covers the claim and does not oppose it.
                stance = Stance.UNSPECIFIED
                reliability = row["confidence"] * (1.0 if row["status"] == ESTABLISHED else 0.8)
            elif row["status"] == REFUTED and overlap(tokenize(text), tokenize(row["statement"])) >= 0.6:
                stance, reliability = Stance.CONTRADICTS, row["confidence"]
            else:
                continue

            out.append(Evidence(
                content=row["statement"],
                provenance=Provenance(source=row["provenance"]["source"], kind="knowledge", locator=row["id"],
                                      observed_at=row["valid_from"], retrieved_at=iso()),
                stance=stance, reliability=reliability,
            ))

        return out

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            by_status: Dict[str, int] = {}

            for claim in self._claims.values():
                by_status[claim.status] = by_status.get(claim.status, 0) + 1

            return {**self._stats, "claims": len(self._claims), "entities": len(self._entities),
                    "sources": len(self._sources), "by_status": by_status, "persistent": self._store is not None,
                    "last_save_error": self.last_save_error, "note": NOT_A_LIVE_FEED}


__all__ = ["KnowledgeSystem", "KnowledgeClaim", "KnowledgeResult", "Entity", "Source", "STATUSES",
           "ESTABLISHED", "QUALIFIED", "ASSUMPTION", "HYPOTHESIS", "UNRESOLVED", "REFUTED", "NOT_A_LIVE_FEED"]
