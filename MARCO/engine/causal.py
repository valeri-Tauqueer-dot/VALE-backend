"""
VALE MARCO - Causal Reasoner

File:
    MARCO/engine/causal.py

Purpose (MARCO architecture, sections 3.6 and 3.8):
    Reason about mechanisms and alternatives instead of correlating. For a
    relationship the question names, lay out the competing explanations and,
    for each, the observations that would SUPPORT it and the observations that
    would WEAKEN it - so that evidence can later decide between them.

What this module is, honestly:
    MARCO has no language model and no world knowledge. The scaffold below is a
    GENERIC causal-inference checklist (direct, reverse, common cause,
    mediated, coincidence, measurement error). It does not say which
    explanation is right and it never asserts a mechanism about the world.
    Every hypothesis starts UNTESTED.

How a hypothesis can move (and how far):
    UNTESTED -> SUPPORTED_WEAK / CONTESTED / WEAKENED -> REJECTED
    * A stance (supports / weakens / neutral) is recorded ONLY from a
      statistical result computed by patterns.py or supplied by an external
      party. Free text is never read as support.
    * Pattern evidence alone can never lift a hypothesis above SUPPORTED_WEAK.
    * There is no PROVEN tier. REJECTED needs a verifier that is not MARCO.
    * A hypothesis becomes a FACT only through the ledger's verification path.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from .ledger import is_marco
from .models import jsonable

TIERS = ("UNTESTED", "SUPPORTED_WEAK", "CONTESTED", "WEAKENED", "REJECTED")
STANCES = ("SUPPORTS", "WEAKENS", "NEUTRAL")
ORIGINS = ("statistical", "external", "verifier")
BASIS = "generic causal-inference checklist (methodology); not evidence about this question and not a claim about the world"
MAX_CONFOUNDERS = 3


class CausalError(ValueError):
    """A hypothesis operation that would break the rules above."""


def _clip(text: Any, limit: int = 70) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 3] + "..."


def _prediction(observation: str, support: str, weaken: str) -> Dict[str, str]:
    return {"observation": observation, "would_support": support, "would_weaken": weaken}


class CausalScaffold:
    VERSION = "1.0.0"

    def build(self, a: Optional[str], b: Optional[str], *, relation_kind: str = "causal",
              confounders: Optional[Iterable[str]] = None, mediator: Optional[str] = None,
              include_selection: bool = False) -> Dict[str, Any]:
        """
        ``a`` and ``b`` are the two sides named in the question (``a`` the suspected cause when the relation is
        causal). Returns ``{"hypotheses": [...], "gaps": [...], "basis": ...}``. With a side missing, MARCO cannot
        propose candidates (it has no world knowledge), so it returns a gap instead of guessing.
        """

        A, B = _clip(a), _clip(b)
        if not A or not B:
            missing = "the cause" if not A and B else ("the effect" if not B and A else "both sides")
            return {"hypotheses": [], "basis": BASIS, "gaps": [{
                "kind": "CAUSAL_SIDE_UNSPECIFIED", "label": "UNKNOWN", "material": False,
                "description": f"{missing} of the relationship is not stated, and MARCO has no built-in knowledge from which to propose candidates",
                "how_to_resolve": "state both sides, or supply sources that name candidate causes (a research step)",
            }]}

        conf = [_clip(c, 60) for c in (confounders or []) if str(c or "").strip()][:MAX_CONFOUNDERS]
        conf_text = ", ".join(conf) if conf else "other factors that could affect both"
        gaps: List[Dict[str, Any]] = []
        hyps: List[Dict[str, Any]] = []

        def add(kind: str, statement: str, predictions: List[Dict[str, str]], tests: List[str], needs: List[str],
                rivals: List[str], **extra: Any) -> None:
            hyps.append({"id": f"CH{len(hyps) + 1}", "kind": kind, "statement": statement, "predictions": predictions,
                         "discriminating_tests": tests, "evidence_needed": needs, "rivals": rivals,
                         "origin": "causal scaffold", **extra})

        add("DIRECT", f"Changes in {A} contribute to changes in {B}.",
            [_prediction(f"Changes in {A} come BEFORE the corresponding changes in {B}", "the order is consistently first A, then B", f"{B} changes first, or the order varies"),
             _prediction(f"Larger changes in {A} are followed by larger changes in {B}", "a graded (dose-response) pattern", "no graded pattern"),
             _prediction(f"The association survives controlling for {conf_text}", "it persists under control", "it shrinks or disappears"),
             _prediction(f"Where {A} did not change, {B} did not change in the same way (comparable cases)", "no comparable change without A", f"{B} changes just as much without A")],
            ["timing test: which changes first? (separates DIRECT from REVERSE)",
             "control test: does the association survive controls? (separates DIRECT from COMMON_CAUSE)"],
            ["a documented mechanism linking the two, from a reputable source", "data that can separate association from cause (timing, controls, natural experiments)"],
            ["REVERSE", "COMMON_CAUSE", "MEDIATED", "COINCIDENCE", "MEASUREMENT"])

        add("REVERSE", f"Changes in {B} contribute to changes in {A} (the opposite direction).",
            [_prediction(f"Changes in {B} come BEFORE the corresponding changes in {A}", "the order is consistently first B, then A", f"{A} changes first"),
             _prediction(f"{A} responds to past or expected values of {B}", "A moves after B moves", f"A moves without any earlier move in {B}")],
            ["timing test: which changes first? (separates REVERSE from DIRECT)"],
            ["time-ordered data on both, with dates", "evidence of a feedback or response mechanism from B to A"],
            ["DIRECT", "COMMON_CAUSE"])

        for c in conf:
            add("COMMON_CAUSE", f"{c} influences both {A} and {B}, so they move together without one causing the other.",
                [_prediction(f"Holding {c} fixed weakens or removes the association between {A} and {B}", "the association shrinks under control", "the association is unchanged"),
                 _prediction(f"{A} and {B} both change when {c} changes", "they co-move with the third factor", f"{c} changes with no effect on either")],
                [f"control test: hold {c} fixed (separates COMMON_CAUSE from DIRECT)"],
                [f"data on {c} for the same periods and units", "a documented link from the factor to each side"],
                ["DIRECT", "REVERSE"], confounder=c)
        if not conf:
            add("COMMON_CAUSE", f"An unmeasured third factor influences both {A} and {B}.",
                [_prediction("Adding any plausible third factor as a control weakens the association", "the association shrinks under control", "the association is unchanged")],
                ["control test with candidate third factors (separates COMMON_CAUSE from DIRECT)"],
                ["a list of candidate third factors with data on them"], ["DIRECT", "REVERSE"], confounder=None)

        if mediator:
            M = _clip(mediator, 60)
            add("MEDIATED", f"{A} affects {B} only through {M}.",
                [_prediction(f"The association disappears when {M} is held fixed", f"no link remains once {M} is fixed", "the link remains"),
                 _prediction(f"Changes in {M} come after changes in {A} and before changes in {B}", "the three-step order holds", "the order does not hold")],
                [f"mediator test: hold {M} fixed (separates MEDIATED from DIRECT)"], [f"data on {M} over time"], ["DIRECT"], mediator=M)
        else:
            add("MEDIATED", f"{A} affects {B} only through an intermediate factor that the question does not name.",
                [_prediction("The association disappears when the intermediate factor is held fixed", "no link remains once it is fixed", "the link remains"),
                 _prediction("Changes in the intermediate factor lie between the changes in A and in B", "the three-step order holds", "the order does not hold")],
                ["mediator test: identify and hold the intermediate factor fixed (separates MEDIATED from DIRECT)"],
                ["a candidate intermediate factor, from a source, with time-ordered data"], ["DIRECT"], needs_input=True, mediator=None)
            gaps.append({"kind": "MEDIATOR_NOT_IDENTIFIED", "label": "UNKNOWN", "material": False,
                         "description": "no intermediate factor is named, so the MEDIATED explanation cannot be tested yet",
                         "how_to_resolve": "supply a candidate mediator or a source that names one"})

        add("COINCIDENCE", f"The association between {A} and {B} is produced by chance, a shared trend or a shared season.",
            [_prediction("The association disappears after removing trends or seasons, or in an independent period or sample", "it does not replicate", "it replicates in independent data"),
             _prediction("The association between the CHANGES in the two (first differences) is weak", "the changes do not move together", "the changes also move together")],
            ["replication test: independent period or sample, with trends removed (separates COINCIDENCE from every other explanation)"],
            ["time series long enough to check more than one period", "the same relationship measured in an independent sample"],
            ["DIRECT", "REVERSE", "COMMON_CAUSE"])

        add("MEASUREMENT", f"The association between {A} and {B} comes from how they are defined or measured.",
            [_prediction("The association changes materially under an alternative definition or data source", "it is not robust to the definition", "it is the same under other definitions"),
             _prediction("The two measures share components, a source or a method", "they are not independent measurements", "they are independent")],
            ["measurement test: repeat with an alternative definition (separates MEASUREMENT from the others)"],
            ["the definitions and sources of both measures"], ["DIRECT", "COINCIDENCE"])

        if include_selection or relation_kind == "association":
            add("SELECTION", f"The cases examined were selected in a way that creates an association between {A} and {B}.",
                [_prediction("The association disappears in a sample chosen without regard to either", "it does not appear in an unselected sample", "it appears in an unselected sample")],
                ["sampling test: how were the cases chosen? (separates SELECTION from the others)"],
                ["how the sample or the examples were chosen"], ["COINCIDENCE", "DIRECT"])

        return {"hypotheses": hyps, "gaps": gaps, "basis": BASIS, "relation_kind": relation_kind}


class HypothesisEngine:
    """Holds hypotheses and their stances. Tiers are computed from the stances; MARCO cannot assign them freely."""

    VERSION = "1.0.0"

    def __init__(self) -> None:
        self._h: Dict[str, Dict[str, Any]] = {}
        self._order: List[str] = []

    # --- registration ------------------------------------------------------

    def register(self, hypothesis: Dict[str, Any]) -> str:
        hid = str(hypothesis.get("id") or "")
        if not hid:
            raise CausalError("a hypothesis needs an id")
        if hid in self._h:
            raise CausalError(f"duplicate hypothesis id {hid}")
        if not hypothesis.get("predictions"):
            raise CausalError("a hypothesis needs at least one testable prediction")
        record = dict(hypothesis)
        record["stances"] = []
        record["rejection"] = None
        self._h[hid] = record
        self._order.append(hid)
        return hid

    def register_all(self, hypotheses: Iterable[Dict[str, Any]]) -> List[str]:
        return [self.register(h) for h in hypotheses]

    def ids(self) -> List[str]:
        return list(self._order)

    def get(self, hid: str) -> Dict[str, Any]:
        if hid not in self._h:
            raise CausalError(f"unknown hypothesis {hid!r}")
        return self._h[hid]

    # --- stances -------------------------------------------------------------

    def add_stance(self, hid: str, stance: str, *, origin: str, basis: str, source: Optional[str] = None,
                   evidence_ref: Optional[str] = None, strength: str = "WEAK") -> Dict[str, Any]:
        """
        Record that something SUPPORTS / WEAKENS / is NEUTRAL toward a hypothesis. ``origin`` must be
        'statistical' (a patterns.py result), 'external' (another brain or person) or 'verifier'.
        Free text is not an origin: MARCO does not read support into sentences.
        """

        record = self.get(hid)
        stance = str(stance or "").upper()
        if stance not in STANCES:
            raise CausalError(f"stance must be one of {STANCES}")
        if origin not in ORIGINS:
            raise CausalError(f"origin must be one of {ORIGINS}; a stance cannot come from MARCO's reading of text")
        if not str(basis or "").strip():
            raise CausalError("a stance needs a stated basis")
        if origin in ("external", "verifier") and not str(source or "").strip():
            raise CausalError(f"a {origin} stance needs a named source")
        if origin == "verifier" and is_marco(source):
            raise CausalError("MARCO cannot be its own verifier")
        entry = {"stance": stance, "origin": origin, "basis": " ".join(str(basis).split())[:300], "source": source,
                 "evidence_ref": evidence_ref, "strength": strength}
        record["stances"].append(entry)
        return entry

    def reject(self, hid: str, by: str, basis: str) -> Dict[str, Any]:
        """REJECTED is only reachable through a verifier that is not MARCO."""

        record = self.get(hid)
        if not str(by or "").strip() or is_marco(by):
            raise CausalError("only a verifier that is not MARCO can reject a hypothesis")
        if not str(basis or "").strip():
            raise CausalError("a rejection needs a stated basis")
        record["rejection"] = {"by": str(by)[:60], "basis": " ".join(str(basis).split())[:300]}
        return record["rejection"]

    def apply_pattern(self, pattern: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Turn one patterns.py result into stances on the hypotheses it can speak to. A correlation does NOT
        discriminate between direct / reverse / common-cause, so it is NEUTRAL to them; it can only weaken
        COINCIDENCE (when it survives the first-difference check) or support it (when a shared trend is suspected).
        """

        kind = pattern.get("kind")
        f = pattern.get("findings") or {}
        strength = str(pattern.get("strength", "WEAK"))
        n = int(pattern.get("n") or 0)
        applied: List[Dict[str, Any]] = []

        def put(kinds: Iterable[str], stance: str, basis: str) -> None:
            for hid in self._order:
                if self._h[hid]["kind"] in kinds:
                    applied.append({"hypothesis": hid, **self.add_stance(hid, stance, origin="statistical", basis=basis,
                                                                          source=f"patterns.{kind}", strength=strength)})

        if strength == "INSUFFICIENT":
            return applied
        if kind == "correlation":
            flags = f.get("flags") or []
            if pattern.get("detected") and "SHARED_TREND_SUSPECTED" in flags:
                put(["COINCIDENCE"], "SUPPORTS", "the series correlate in levels but their changes do not move together (shared trend suspected)")
                put(["DIRECT", "REVERSE", "COMMON_CAUSE"], "NEUTRAL", "the level correlation is probably produced by a shared trend, so it says little about these")
            elif pattern.get("detected"):
                put(["COINCIDENCE"], "WEAKENS", "the association survived the first-difference check, which a pure shared trend would not")
                put(["DIRECT", "REVERSE", "COMMON_CAUSE"], "NEUTRAL", "an association exists, but it is compatible with direct, reverse and common-cause explanations")
            elif n >= 30:
                put(["DIRECT", "REVERSE", "COMMON_CAUSE"], "WEAKENS", f"no detectable association in {n} paired points (absence of detection is not proof of absence)")
            else:
                put(["DIRECT", "REVERSE", "COMMON_CAUSE"], "NEUTRAL", f"only {n} paired points: too few to rule an association out")
        elif kind == "lead_lag" and pattern.get("detected"):
            lag = f.get("best_lag", 0)
            if lag > 0:
                put(["DIRECT"], "SUPPORTS", f"the first series moves {lag} step(s) before the second (timing consistent with it; common causes remain possible)")
                put(["REVERSE"], "WEAKENS", "the timing runs from the first series to the second, not the reverse")
            elif lag < 0:
                put(["REVERSE"], "SUPPORTS", f"the second series moves {-lag} step(s) before the first")
                put(["DIRECT"], "WEAKENS", "the timing runs from the second series to the first")
            else:
                put(["DIRECT", "REVERSE"], "NEUTRAL", "the strongest association is simultaneous, so timing does not discriminate")
        return applied

    # --- reading -------------------------------------------------------------

    def tier(self, hid: str) -> str:
        record = self.get(hid)
        if record["rejection"]:
            return "REJECTED"
        supports = sum(1 for s in record["stances"] if s["stance"] == "SUPPORTS")
        weakens = sum(1 for s in record["stances"] if s["stance"] == "WEAKENS")
        if supports and weakens:
            return "CONTESTED"
        if supports:
            return "SUPPORTED_WEAK"        # the ceiling: stances never reach a stronger tier
        if weakens:
            return "WEAKENED"
        return "UNTESTED"

    def view(self, hid: str) -> Dict[str, Any]:
        record = self.get(hid)
        return jsonable({"id": hid, "kind": record["kind"], "statement": record["statement"], "tier": self.tier(hid),
                         "predictions": record["predictions"], "stances": record["stances"], "rejection": record["rejection"],
                         "needs_input": bool(record.get("needs_input"))})

    def summary(self) -> Dict[str, Any]:
        tiers = {t: 0 for t in TIERS}
        for hid in self._order:
            tiers[self.tier(hid)] += 1
        return {"count": len(self._order), "tiers": tiers, "ceiling": "SUPPORTED_WEAK (there is no PROVEN tier)",
                "hypotheses": [self.view(h) for h in self._order]}

    def challenge(self, hids: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
        """
        The work of HEROIC's ``challenge_findings`` task: for each hypothesis, the specific observations that would
        FALSIFY it, the rival explanations, and the tests that would separate them.
        """

        out = []
        for hid in (list(hids) if hids is not None else self._order):
            record = self.get(hid)
            rivals = [{"id": other, "kind": self._h[other]["kind"], "statement": self._h[other]["statement"]}
                      for other in self._order if other != hid and self._h[other]["kind"] in (record.get("rivals") or [])]
            out.append({
                "hypothesis": hid, "kind": record["kind"], "statement": record["statement"], "tier": self.tier(hid),
                "would_falsify": [p["would_weaken"] for p in record["predictions"] if p.get("would_weaken")],
                "rival_explanations": rivals, "tests": list(record.get("discriminating_tests") or []),
                "evidence_needed": list(record.get("evidence_needed") or []),
            })
        return jsonable(out)


__all__ = ["BASIS", "CausalError", "CausalScaffold", "HypothesisEngine", "STANCES", "TIERS"]
