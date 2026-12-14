"""
VALE MARCO - Self-Critic

File:
    MARCO/engine/critic.py

Purpose (MARCO architecture, section 3.13):
    Inspect MARCO's own analysis for gaps, hidden assumptions and
    overconfidence BEFORE it is shared. Self-critique is a quality-control
    step, not independent proof: it can only catch what its rules describe, and
    a clean review does not make an analysis verified.

How a review ends:
    * every issue has a rule name, a severity (HIGH / MEDIUM / LOW), where it
      was found and how to fix it;
    * a HIGH issue downgrades the conclusion by ONE level (the synthesiser does
      this; the critic only recommends it);
    * an inconsistent ledger or a role-boundary breach FAILS CLOSED: the
      conclusion is withheld rather than shown;
    * HIGH issues about contradictions, hypotheses presented as facts, causal
      wording and stale evidence are listed for independent verification.

Rules (each can fire; each is tested):
    UNSUPPORTED_INFERENCE, HYPOTHESIS_AS_FACT, CAUSAL_FROM_CORRELATION,
    STALE_EVIDENCE_AS_CURRENT, SINGLE_SOURCE, OVERCONFIDENCE,
    UNRESOLVED_CONTRADICTION, MATERIAL_GAP_IGNORED, SCENARIO_WITH_PROBABILITY,
    ANALOGY_WITHOUT_DIFFERENCES, UNTESTABLE_HYPOTHESIS,
    PATTERN_WITHOUT_CONFOUNDER_CHECK, TIME_CONTEXT_MISSING,
    plus LEDGER_VIOLATION and ROLE_BOUNDARY (MARCO does not give trade advice,
    diagnose people, command other brains, or claim verification).
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

from .ledger import EpistemicLedger
from .models import CONCLUSION_ORDER, Conclusion, Label, jsonable
from .question import content_terms

RULES = (
    "UNSUPPORTED_INFERENCE", "HYPOTHESIS_AS_FACT", "CAUSAL_FROM_CORRELATION", "STALE_EVIDENCE_AS_CURRENT", "SINGLE_SOURCE",
    "OVERCONFIDENCE", "UNRESOLVED_CONTRADICTION", "MATERIAL_GAP_IGNORED", "SCENARIO_WITH_PROBABILITY", "ANALOGY_WITHOUT_DIFFERENCES",
    "UNTESTABLE_HYPOTHESIS", "PATTERN_WITHOUT_CONFOUNDER_CHECK", "TIME_CONTEXT_MISSING", "LEDGER_VIOLATION", "ROLE_BOUNDARY",
)
ESCALATE_RULES = ("UNRESOLVED_CONTRADICTION", "HYPOTHESIS_AS_FACT", "CAUSAL_FROM_CORRELATION", "STALE_EVIDENCE_AS_CURRENT")
SIMILARITY_THRESHOLD = 0.75

_BRAINS = r"(?:HEROIC|ALPHA|LEGEND|SUPERVISOR|UNITY|FEELINGS?|COGNITIVE|MCVL)"
_CERTAINTY = re.compile(r"\b(?:definitely|certainly|undoubtedly|unquestionably|without\s+(?:a\s+)?doubt|no\s+doubt|proves?|proven|guarantee[sd]?|"
                        r"always|never|obviously|beyond\s+doubt|for\s+sure|clearly\s+shows?)\b|\b100\s?%", re.I)
_FORECAST = re.compile(r"\bwill\s+(?:rise|fall|increase|decrease|go\s+up|go\s+down|crash|reach|exceed|drop|grow|shrink|collapse|surge|rally)\b", re.I)
_CAUSAL = re.compile(r"\b(?:causes?|caused|causing|leads?\s+to|led\s+to|results?\s+in|resulted\s+in|drives?|driven\s+by|because\s+of|due\s+to|"
                     r"is\s+responsible\s+for|brings?\s+about)\b", re.I)
_PROBABILITY = re.compile(r"(?:\d+(?:\.\d+)?\s?%\s+(?:chance|probability|likelihood|likely)|probability\s+of|likelihood\s+of|chance\s+of|odds\s+of)", re.I)
_TRADE = re.compile(r"\b(?:you\s+should|i\s+recommend|we\s+recommend|consider)\s+(?:buying|selling|shorting|holding)\b|\b(?:buy|sell)\s+(?:now|it|the)\b|"
                    r"\bprice\s+target\b|\bguaranteed\s+returns?\b", re.I)
_DIAGNOSE = re.compile(r"\byou\s+(?:have|suffer\s+from)\s+(?:depression|anxiety|bipolar|ptsd|adhd|a\s+disorder|an\s+disorder)\b|\bi\s+diagnose\b|\byour\s+diagnosis\b", re.I)
_COMMAND = re.compile(rf"\b{_BRAINS}\s+(?:should|must|needs?\s+to|has\s+to|is\s+required\s+to)\b|\b(?:tell|order|instruct|command)\s+{_BRAINS}\b", re.I)
_VERIFIED = re.compile(r"\b(?:verified|validated|independently\s+confirmed)\b", re.I)
_NEGATION_CUE = re.compile(r"\b(?:not|never|none|no|nothing|neither|nor|without|cannot|yet\s+to|unverified|unvalidated)\b|n['\u2019]t\b", re.I)
_QUOTED = re.compile(r"[\u201c\"][^\u201d\"]{0,600}[\u201d\"]")
_UNTRUSTED_KINDS = ("hypothesis", "framing", "evidence_quote", "question")


def strip_quotes(text: str) -> str:
    """Remove quoted passages: words that a source said are not MARCO's own wording."""

    return _QUOTED.sub(" ", text or "")


def _jaccard(a: Iterable[str], b: Iterable[str]) -> float:
    a, b = set(a), set(b)
    return len(a & b) / len(a | b) if (a or b) else 0.0


class SelfCritic:
    VERSION = "1.0.0"
    BASIS = "self-critique is a quality-control step, not independent proof; a clean review does not make an analysis verified"

    def review(self, *, ledger: Optional[EpistemicLedger] = None, conclusion: Optional[Dict[str, Any]] = None,
               summary: Optional[Dict[str, Any]] = None, time: Optional[Dict[str, Any]] = None, intents: Optional[Iterable[str]] = None,
               gaps: Optional[Iterable[Dict[str, Any]]] = None, hypotheses: Optional[Dict[str, Any]] = None,
               patterns: Optional[Iterable[Dict[str, Any]]] = None, scenarios: Optional[Iterable[Dict[str, Any]]] = None,
               analogy: Optional[Dict[str, Any]] = None, authored: Optional[Iterable[Dict[str, Any]]] = None,
               as_of: Optional[str] = None, source_freshness: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        conclusion = conclusion or {}
        summary = summary or {}
        time = time or {}
        intents = list(intents or [])
        gaps = [g for g in (gaps or []) if isinstance(g, dict)]
        patterns = [p for p in (patterns or []) if isinstance(p, dict)]
        scenarios = [s for s in (scenarios or []) if isinstance(s, dict)]
        authored = [a for a in (authored or []) if isinstance(a, dict) and a.get("text")]
        status = conclusion.get("status")
        sensitivity = time.get("sensitivity", "TIMELESS")
        time_sensitive = sensitivity in ("CURRENT", "FUTURE")
        issues: List[Dict[str, Any]] = []
        fail_closed = False

        def add(rule: str, severity: str, detail: str, where: str = "", fix: str = "") -> None:
            issues.append({"id": f"CR{len(issues) + 1}", "rule": rule, "severity": severity, "detail": detail, "where": where, "fix": fix})

        # 1) the ledger's own invariants (an inconsistent ledger fails closed) ---------------------
        if ledger is not None:
            for v in ledger.validate():
                rule = v["rule"]
                if rule.startswith("INFERENCE_"):
                    add("UNSUPPORTED_INFERENCE", "HIGH", v["detail"], v["claim"], "give the inference premises, a stated rule and conditionality, or remove it")
                elif rule == "HYPOTHESIS_UNTESTABLE":
                    add("UNTESTABLE_HYPOTHESIS", "HIGH", v["detail"], v["claim"], "state at least one observation that would support or weaken it")
                elif rule == "SCENARIO_WITH_PROBABILITY":
                    add("SCENARIO_WITH_PROBABILITY", "HIGH", v["detail"], v["claim"], "remove the probability")
                elif rule in ("HYPOTHESIS_PROMOTED_WITHOUT_VERIFIER", "PROMOTION_WITHOUT_VERIFIER", "SCENARIO_PROMOTED", "HYPOTHESIS_PROVEN"):
                    add("HYPOTHESIS_AS_FACT", "HIGH", v["detail"], v["claim"], "only an independent verifier can promote a hypothesis")
                else:
                    add("LEDGER_VIOLATION", "HIGH", f"{rule}: {v['detail']}", v["claim"], "fix the claim or remove it")
                fail_closed = True

            # 2) hypotheses / scenarios presented as facts, by similarity -----------------------------
            soft = [c for c in ledger.claims() if c.label in (Label.HYPOTHESIS, Label.SCENARIO)]
            soft_terms = [(c, set(content_terms(c.statement))) for c in soft]
            for fact in ledger.claims(Label.FACT):
                if fact.promoted_from:
                    continue
                f_terms = set(content_terms(fact.statement))
                for claim, terms in soft_terms:
                    if len(f_terms) >= 4 and _jaccard(f_terms, terms) >= SIMILARITY_THRESHOLD:
                        add("HYPOTHESIS_AS_FACT", "HIGH", f"{fact.id} is worded almost exactly like the {claim.label.lower()} {claim.id}", fact.id,
                            "label it a hypothesis, or attribute it to a source and let a verifier decide")
                        break
            concl_terms = set(content_terms(strip_quotes(conclusion.get("statement", ""))))
            for claim, terms in soft_terms:
                if len(concl_terms) >= 4 and _jaccard(concl_terms, terms) >= SIMILARITY_THRESHOLD:
                    add("HYPOTHESIS_AS_FACT", "HIGH", f"the conclusion restates the {claim.label.lower()} {claim.id} as if it were established", "conclusion",
                        "present it as a hypothesis with the tests that would decide it")
                    break

        # texts MARCO wrote itself (quotes from sources are not MARCO's wording) ----------------------
        own = [(a.get("where", "text"), strip_quotes(a["text"]), a.get("kind", "claim")) for a in authored if a.get("kind") not in _UNTRUSTED_KINDS]
        promoted = ledger is not None and any(c.status in ("PROMOTED", "CONFIRMED_BY_VERIFIER") for c in ledger.claims())

        # 3) causal wording without a verified cause ----------------------------------------------------
        used_assoc = [p for p in patterns if p.get("kind") in ("correlation", "lead_lag")]
        if not promoted:
            for where, text, _ in own:
                m = _CAUSAL.search(text)
                if m:
                    extra = " (a correlation or lead-lag pattern was used)" if used_assoc else ""
                    add("CAUSAL_FROM_CORRELATION", "HIGH", f"causal wording '{m.group(0)}' with no verified cause{extra}", where,
                        "say 'is associated with' or present the cause as a labelled hypothesis")

        # 4) stale evidence presented as current ----------------------------------------------------------
        if time_sensitive and status in (Conclusion.SUPPORTED, Conclusion.PARTIALLY_SUPPORTED):
            n_sources = int(summary.get("source_count") or 0)
            fresh = len([s for s in summary.get("fresh_sources", [])])
            old = len(summary.get("stale_sources", [])) + len(summary.get("undated_sources", []))
            if n_sources and fresh == 0:
                add("STALE_EVIDENCE_AS_CURRENT", "HIGH", f"the question is {sensitivity.lower()} but none of the {n_sources} source(s) is fresh enough", "conclusion",
                    "obtain recent evidence, or say plainly that the current state is unknown")
            elif n_sources and old * 2 >= n_sources:
                add("STALE_EVIDENCE_AS_CURRENT", "MEDIUM", f"{old} of {n_sources} sources are stale or undated for a {sensitivity.lower()} question", "conclusion",
                    "state which parts rest on stale or undated sources")

        # 5) single source ----------------------------------------------------------------------------------
        independent = int(summary.get("independent_relevant_source_count") or 0)
        if status == Conclusion.SUPPORTED and independent < 2:
            add("SINGLE_SOURCE", "HIGH", f"SUPPORTED needs at least two independent relevant sources; there are {independent}", "conclusion",
                "downgrade to PARTIALLY_SUPPORTED, or find an independent source")
        elif status == Conclusion.PARTIALLY_SUPPORTED and independent < 2 and int(summary.get("source_count") or 0) >= 1:
            add("SINGLE_SOURCE", "MEDIUM", "the conclusion rests on a single independent source", "conclusion", "say so in the limits")

        # 6) overconfident wording ----------------------------------------------------------------------------
        for where, text, _ in own:
            m = _CERTAINTY.search(text) or _FORECAST.search(text)
            if m:
                add("OVERCONFIDENCE", "MEDIUM", f"certainty or forecast wording '{m.group(0)}'", where, "use conditional, attributed wording")

        # 7) contradictions ------------------------------------------------------------------------------------
        open_material = [c for c in (ledger.open_contradictions() if ledger else []) if c.material]
        if open_material:
            mentions = any(w in " ".join(conclusion.get("limits", [])).lower() for w in ("contradict", "disagree", "conflict"))
            if status == Conclusion.SUPPORTED:
                add("UNRESOLVED_CONTRADICTION", "HIGH", f"{len(open_material)} material contradiction(s) are open", ",".join(c.id for c in open_material),
                    "a SUPPORTED conclusion cannot stand on contested evidence; downgrade and send for verification")
            elif status == Conclusion.PARTIALLY_SUPPORTED and not mentions:
                add("UNRESOLVED_CONTRADICTION", "MEDIUM", "open contradictions are not mentioned in the conclusion's limits", ",".join(c.id for c in open_material),
                    "state the contradiction in the limits")

        # 8) material gaps -----------------------------------------------------------------------------------------
        material = [g for g in gaps if g.get("material")]
        if material and status != Conclusion.BLOCKED:
            add("MATERIAL_GAP_IGNORED", "HIGH", f"{len(material)} material gap(s) exist but the conclusion is {status}: " + "; ".join(g.get("kind", "?") for g in material),
                "conclusion", "a material gap must produce a BLOCKED conclusion")

        # 9) probabilities on scenarios ----------------------------------------------------------------------------
        for s in scenarios:
            if s.get("probability") is not None:
                add("SCENARIO_WITH_PROBABILITY", "HIGH", f"scenario {s.get('id', '?')} carries a probability", s.get("id", ""), "scenarios are conditional; remove the probability")
        for a in authored:
            if a.get("kind") == "scenario" and _PROBABILITY.search(strip_quotes(a["text"])):
                add("SCENARIO_WITH_PROBABILITY", "HIGH", "scenario wording gives a chance or probability", a.get("where", "scenario"), "remove it: no probability has a defensible basis")

        # 10) analogies without examined differences -----------------------------------------------------------------
        if "ANALOGY" in intents and status in (Conclusion.SUPPORTED, Conclusion.PARTIALLY_SUPPORTED):
            dims = (analogy or {}).get("dimensions") or []
            if not dims or all(d.get("status") == "NEEDS_EVIDENCE" for d in dims):
                add("ANALOGY_WITHOUT_DIFFERENCES", "MEDIUM", "the question is an analogy and no difference between the cases has been examined with evidence", "analogy",
                    "state that the analogy is untested and list the differences still to examine")

        # 11) hypotheses that cannot be falsified ---------------------------------------------------------------------
        for h in (hypotheses or {}).get("hypotheses", []):
            preds = h.get("predictions") or []
            if not preds or any(not (p.get("would_weaken") or "").strip() for p in preds):
                add("UNTESTABLE_HYPOTHESIS", "MEDIUM", f"hypothesis {h.get('id', '?')} has a prediction with no observation that would weaken it", h.get("id", ""),
                    "name what would count against it")
                break

        # 12) patterns without alternative explanations ----------------------------------------------------------------
        if used_assoc:
            kinds = {h.get("kind") for h in (hypotheses or {}).get("hypotheses", [])}
            if not ({"COMMON_CAUSE", "COINCIDENCE"} & kinds):
                add("PATTERN_WITHOUT_CONFOUNDER_CHECK", "MEDIUM", "an association was found but no common-cause or coincidence explanation was considered", "patterns",
                    "add the alternative explanations before drawing any conclusion")

        # 13) time context -------------------------------------------------------------------------------------------------
        if time_sensitive:
            if not as_of:
                add("TIME_CONTEXT_MISSING", "MEDIUM", "the question is time-sensitive and the analysis has no as-of time", "scope", "state the as-of time in UTC")
            if ledger is not None and source_freshness is not None:
                facts = ledger.claims(Label.FACT)
                undated = []
                for fact in facts:
                    classes = [source_freshness.get(ledger.get(r).source_id) for r in fact.evidence_refs if ledger.get(r) is not None and ledger.get(r).source_id]
                    if classes and all(c in ("UNDATED", "FUTURE_DATED", None) for c in classes):
                        undated.append(fact.id)
                if undated:
                    add("TIME_CONTEXT_MISSING", "MEDIUM", f"{len(undated)} fact(s) rest only on undated sources for a {sensitivity.lower()} question", ",".join(undated[:5]),
                        "say that the age of this evidence is unknown")

        # 14) role boundaries ---------------------------------------------------------------------------------------------------
        for a in authored:
            text = strip_quotes(a["text"])
            hit = None
            if _TRADE.search(text):
                hit = ("trade advice belongs to LEGEND, not MARCO", _TRADE.search(text).group(0))
            elif _DIAGNOSE.search(text):
                hit = ("MARCO does not diagnose individuals", _DIAGNOSE.search(text).group(0))
            elif _COMMAND.search(text):
                hit = ("MARCO does not command other brains", _COMMAND.search(text).group(0))
            elif a.get("kind") != "verification":
                # a sentence that says something IS verified is a claim; one that says it is NOT (or has not been) is honest
                for sentence in re.split(r"[.!?;\n]+", text):
                    found = _VERIFIED.search(sentence)
                    if found and not _NEGATION_CUE.search(sentence):
                        hit = ("MARCO cannot claim verification; that belongs to MCVL or the designated verifier", found.group(0))
                        break
            if hit:
                add("ROLE_BOUNDARY", "HIGH", f"{hit[0]} (found '{hit[1]}')", a.get("where", "text"), "remove or reword the passage")
                fail_closed = True

        counts = {"HIGH": 0, "MEDIUM": 0, "LOW": 0}
        for issue in issues:
            counts[issue["severity"]] += 1
        return jsonable({
            "issues": issues, "counts": counts, "downgrade_levels": 1 if counts["HIGH"] else 0, "fail_closed": fail_closed,
            "escalate_for_independent_verification": [i["id"] for i in issues if i["severity"] == "HIGH" and i["rule"] in ESCALATE_RULES],
            "rules_checked": list(RULES), "basis": self.BASIS,
        })


def downgrade(status: str, levels: int = 1) -> str:
    """One step down CONCLUSION_ORDER (BLOCKED is the floor)."""

    try:
        index = CONCLUSION_ORDER.index(status)
    except ValueError:
        return status
    return CONCLUSION_ORDER[max(0, index - max(0, levels))]


__all__ = ["ESCALATE_RULES", "RULES", "SelfCritic", "downgrade", "strip_quotes"]
