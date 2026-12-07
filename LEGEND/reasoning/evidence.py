"""Evidence ledger, contradictions, uncertainty and an ordinal evidence-strength scale.

Every observation gets an id and a provenance chain back to the dataset it came from. Contradictions are kept visible,
never averaged away. Strength is an ordinal label from a written table; it is not a probability and no percentage is
ever produced from it.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..core.models import Dataset
from ..core.util import iso

STRENGTH_TABLE = {
    "STRONG": "at least 5 checks were testable, 70% or more of them support it and at most 1 opposes, the data rating is GOOD, there are at least 250 bars, no timeframe conflict and no unresolved contradiction",
    "MODERATE": "at least 4 checks were testable, 60% or more support it, the data rating is FAIR or better and no critical contradiction is open",
    "LIMITED": "at least 4 checks were testable but a condition for MODERATE is not met",
    "INSUFFICIENT": "fewer than 4 checks were testable, or the data rating is POOR",
    "MIXED": "the testable checks point both ways (status CONTESTED)",
    "AGAINST": "most testable checks oppose it (status WEAK)",
    "cap": "STRONG and MODERATE also need at least one supporting check from an independent source of information (volume, a higher timeframe or a second data source). Structure, ADX, averages and regime all come from the same price series, so agreement among them alone is capped at LIMITED.",
    "note": "an ordinal label for how well the evidence stands up. It is not a probability and is never turned into a percentage.",
}
ROLE_MEANING = {"FACT": "measured from validated data", "ESTIMATE": "an estimate from a stated method", "PROXY": "an indirect measure of something not observed",
                "INTERPRETATION": "a reading of facts", "HYPOTHESIS": "an explanation that has not been established"}


class EvidenceLedger:
    def __init__(self, ds: Optional[Dataset] = None) -> None:
        self.items: List[Dict[str, Any]] = []
        self._by_kind: Dict[str, List[str]] = {}
        self.ds = ds
        self._chain = None if ds is None else {"dataset": ds.id, "source": ds.source, "content_hash": ds.content_hash, "as_of": iso(ds.as_of),
                                               "quality": (ds.quality or {}).get("rating"), "transformations": list(ds.transformations)}

    def add(self, obs: Dict[str, Any], timeframe: str = "", via: str = "") -> str:
        i = f"E{len(self.items) + 1}"
        item = {"id": i, "kind": obs.get("kind"), "text": obs.get("text"), "role": obs.get("role", "FACT"), "method": obs.get("method"), "timeframe": timeframe,
                "role_meaning": ROLE_MEANING.get(obs.get("role", "FACT")), "chain": self._chain, "value": obs.get("value")}
        if via:
            item["via"] = via
        self.items.append(item)
        self._by_kind.setdefault(str(obs.get("kind")), []).append(i)
        return i

    def add_all(self, observations: List[Dict[str, Any]], timeframe: str = "") -> List[str]:
        return [self.add(o, timeframe) for o in observations]

    def ids(self, *kinds: str) -> List[str]:
        out: List[str] = []
        for k in kinds:
            out += self._by_kind.get(k, [])
        return out

    def get(self, i: str) -> Optional[Dict[str, Any]]:
        return next((x for x in self.items if x["id"] == i), None)

    def external(self, claim: str, source: str, payload: Any = None, supports: Optional[bool] = None, quality: Optional[float] = None,
                 relevance: Optional[float] = None, timestamp: Optional[str] = None) -> Dict[str, Any]:
        """Evidence from outside the candles (for example web research handed over by DRIVER). It carries its source and is never treated as a measurement."""
        i = f"X{sum(1 for x in self.items if x['id'].startswith('X')) + 1}"
        item = {"id": i, "kind": "external_evidence", "text": claim, "role": "CLAIM", "method": "external", "timeframe": "", "supports": supports,
                "source": source, "quality": quality, "relevance": relevance, "timestamp": timestamp, "payload": payload,
                "role_meaning": "reported by a source LEGEND did not measure; kept apart from measurements and not verified"}
        self.items.append(item)
        self._by_kind.setdefault("external_evidence", []).append(i)
        return item

    def provenance(self, i: str) -> List[str]:
        it = self.get(i)
        if not it:
            return []
        ch = it.get("chain") or {}
        if it.get("kind") == "external_evidence":
            return [f"source: {it.get('source')}", f"reported claim {i} (not measured by LEGEND, not verified)"]
        return [f"raw source: {ch.get('source')} (content hash {ch.get('content_hash')})", f"as of {ch.get('as_of')}", f"validated: data rating {ch.get('quality')}",
                "normalised: " + "; ".join(ch.get("transformations") or []), f"metric: {it.get('method')} on {it.get('timeframe') or 'base'} timeframe", f"observation {i}: {it.get('kind')}"]


# ---------------------------------------------------------------- contradictions
def contradictions(structs: Dict[str, Dict[str, Any]], regimes: Dict[str, Dict[str, Any]], state: Optional[Dict[str, Any]], hyps: List[Dict[str, Any]],
                   tf_conflicts: List[Dict[str, Any]], ledger: EvidenceLedger) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    def add(typ: str, text: str, refs: List[str], note: str) -> None:
        out.append({"id": f"C{len(out) + 1}", "type": typ, "text": text, "refs": refs, "status": "UNRESOLVED", "note": note})
    for c in tf_conflicts:
        a, b = c["timeframes"]
        add("TIMEFRAME", f"The {a} and {b} timeframes disagree on trend direction ({c['says'][a]} against {c['says'][b]}).", ledger.ids("structure"),
            "A move can be an uptrend on one timeframe and a pullback on another. Both are reported; neither is averaged away.")
    base = next(iter(structs.values()), {}) if structs else {}
    tsb = base.get("trend_structure") or {}
    label = tsb.get("label")
    sdir = tsb.get("direction")
    interp = {i["kind"]: i for i in (state or {}).get("interpretations", [])}
    st = interp.get("short_term_trend", {}).get("label")
    if sdir == "UP" and st == "DOWN" or sdir == "DOWN" and st == "UP":
        add("INDICATOR", f"The swing structure is a {sdir.lower()}trend but the short-term trend measures point {st.lower()}.", ledger.ids("structure", "sma", "slope"),
            "This is the pattern of a pullback inside a trend, or of an early reversal. The data alone does not tell which.")
    rg = next(iter(regimes.values()), {}) if regimes else {}
    rt = (rg.get("current") or {}).get("trend")
    if rt == "TRENDING_UP" and sdir == "DOWN" or rt == "TRENDING_DOWN" and sdir == "UP":
        add("INDICATOR", f"The regime measures say {rt.replace('_', ' ').lower()} but the swing structure is a {sdir.lower()}trend.", ledger.ids("regime", "structure"),
            "The regime measures look at the last 20 bars and the structure at confirmed swings, so they can differ around a turning point.")
    dv = (state or {}).get("divergence")
    if dv and sdir == "UP" and dv.get("type") == "bearish" or dv and sdir == "DOWN" and dv.get("type") == "bullish":
        add("INDICATOR", f"Price and RSI diverge ({dv['type']}) against the {sdir.lower()}trend structure.", ledger.ids("divergence"),
            "A divergence is a fact about two series. It has often been followed by nothing at all.")
    sup = [h for h in hyps if h.get("status") == "SUPPORTED"]
    for i, a in enumerate(sup):
        for b in sup[i + 1:]:
            if frozenset((a["id"], b["id"])) in _EXCLUSIVE:
                add("HYPOTHESIS", f"Two mutually exclusive explanations both look supported: {a['title']} and {b['title']}.", [],
                    "Both stay on the table until further evidence separates them.")
    return out


_EXCLUSIVE = {frozenset(x) for x in (("CONTINUATION", "REVERSAL"), ("RANGE_FORMATION", "REVERSAL"), ("RANGE_FORMATION", "CONTINUATION"),
                                     ("TEMPORARY_VOLATILITY", "REVERSAL"))}


def compare_datasets(a: Dataset, b: Dataset, tol: float = 0.005) -> Optional[Dict[str, Any]]:
    """Two datasets for the same instrument: where do the closes at the same time disagree by more than tol?"""
    ia = {t: c for t, c in zip(a.bars.ts, a.bars.c)}
    common = [(t, ia[t], c) for t, c in zip(b.bars.ts, b.bars.c) if t in ia]
    if len(common) < 20:
        return None
    bad = [(t, x, y) for t, x, y in common if abs(x / y - 1.0) > tol]
    return {"compared": len(common), "disagreements": len(bad), "tolerance": tol,
            "examples": [{"time": iso(t), a.id: x, b.id: y} for t, x, y in bad[:3]],
            "status": "UNRESOLVED" if bad else "CONSISTENT", "note": "sources that disagree are not averaged; the disagreement is the finding"}


# ---------------------------------------------------------------- uncertainty
def uncertainty_register(ds: Optional[Dataset], gate_rep: Dict[str, Any], hyps: List[Dict[str, Any]], contras: List[Dict[str, Any]],
                         analyses: Dict[str, Any], tf_count: int) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    def add(what: str, source: str, impact: str, reducible_by: str) -> None:
        out.append({"id": f"U{len(out) + 1}", "what": what, "source": source, "impact": impact, "reducible_by": reducible_by})
    if ds is not None:
        for lim in (ds.quality or {}).get("limitations", []):
            add(lim, "data quality", "MEDIUM", "better or additional data")
        fr = ds.freshness or {}
        if fr.get("fresh") is False:
            add(fr.get("statement", "the data is not current"), "freshness", "HIGH", "a current data feed")
        add("The data comes from one source and was not cross-checked against a second.", "single source", "MEDIUM", "a second independent data source")
        if len(ds.bars) < 250:
            add(f"Only {len(ds.bars)} bars: patterns may be chance.", "sample size", "HIGH", "a longer history")
    for b in gate_rep.get("degraded", []):
        add(b["text"], "missing information", "MEDIUM" if b["severity"] == "MATERIAL" else "HIGH", "supplying the missing input")
    for h in hyps:
        if h.get("status") == "CONTESTED":
            add(f"'{h['title']}' is contested: evidence points both ways.", "evidence conflict", "HIGH", "more bars, or a longer-timeframe view")
        untested = [c for c in h.get("checks", []) if c["result"] == "UNTESTED"]
        if untested and h.get("status") in ("SUPPORTED", "CONTESTED"):
            add(f"{len(untested)} check(s) for '{h['title']}' could not be tested: " + "; ".join(c["text"] for c in untested[:2]) + ".", "untested checks", "LOW", "data that the checks need")
    for c in contras:
        add(f"Unresolved contradiction: {c['text']}", "contradiction", "MEDIUM", "more evidence that separates the readings")
    dna = analyses.get("dna") or {}
    if (dna.get("stability") or {}).get("structural_break_flag"):
        add("A structural break was found inside the sample: behaviour before and after may differ.", "structural break", "MEDIUM", "analysing the periods separately")
    if tf_count < 2:
        add("Only one timeframe was analysed.", "single timeframe", "LOW", "data on a longer timeframe")
    return out


INDEPENDENT_FAMILIES = ("volume", "higher_timeframe", "second_source", "external")


def strength(h: Dict[str, Any], rating: Optional[str], n_bars: int, tf_conflict: bool, critical_contradiction: bool, independent: bool = True) -> str:
    """How well the evidence FOR a hypothesis stands up. It follows the hypothesis status: only a SUPPORTED hypothesis can be STRONG, MODERATE or LIMITED."""
    sup = sum(1 for c in h["checks"] if c["result"] == "SUPPORTS")
    opp = sum(1 for c in h["checks"] if c["result"] == "OPPOSES")
    tested = sup + opp
    status = h.get("status")
    if tested < 4 or rating in ("POOR", "UNUSABLE", None) or status == "UNTESTED":
        return "INSUFFICIENT"
    if status == "CONTESTED":
        return "MIXED"
    if status == "WEAK":
        return "AGAINST"
    share = sup / tested
    if not independent:
        return "LIMITED"
    if tested >= 5 and share >= 0.7 and opp <= 1 and rating == "GOOD" and n_bars >= 250 and not tf_conflict and not critical_contradiction:
        return "STRONG"
    if tested >= 4 and share >= 0.6 and rating in ("GOOD", "FAIR") and not critical_contradiction:
        return "MODERATE"
    return "LIMITED"
