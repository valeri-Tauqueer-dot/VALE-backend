"""
VALE MARCO - Synthesis (lifecycle engine and the section-9 contract)

File:
    MARCO/engine/synthesis.py

Purpose (MARCO architecture, sections 6 and 9):
    Run MARCO's reasoning lifecycle -

        1 Understand   2 Scope    3 Gather   4 Model     5 Explore
        6 Test         7 Synthesize   8 Critique   9 Share   10 Learn

    - over ONE question and the evidence MARCO is handed, and assemble the
    structured contract other VALE systems can consume and verify.

What makes the result honest:
    * Gather uses ONLY the evidence supplied. MARCO does not search here.
    * Every statement lives in the epistemic ledger under one of the eight
      labels; the ledger refuses to let a statement drift upward.
    * The conclusion follows fixed rules and is one of:
          BLOCKED                a material gap exists
          INSUFFICIENT_EVIDENCE  no usable, on-topic evidence
          PARTIALLY_SUPPORTED    evidence exists, with stated limits
          SUPPORTED              two or more independent, relevant, acceptable,
                                 fresh-enough sources agree and nothing
                                 material is contradicted - and even then the
                                 statement is attributed quotation, never a
                                 MARCO-authored claim about the world.
      Causal, forecast, scenario, analogy, comparison, problem, how-to,
      pattern, explanation and decision questions cannot be SUPPORTED by
      agreement of sources alone: SUPPORTED is reachable only for factual,
      definitional and historical look-ups (or a question with no recognised
      intent).
    * The self-critic reviews the result. A HIGH issue downgrades the
      conclusion one level; an inconsistent ledger, a role-boundary breach, or
      a HIGH issue that survives the downgrade FAILS CLOSED (BLOCKED, with only
      a fixed holding sentence - or nothing, if even that fails the check).
    * MARCO never says anything is "verified". Verification requests go out;
      verdicts come back only through the ledger.
"""

from __future__ import annotations

import hashlib
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from . import patterns as P
from .causal import CausalScaffold, HypothesisEngine
from .critic import SelfCritic, downgrade
from .evidence import agreement_clusters, find_contradictions
from .ledger import EpistemicLedger, LedgerError, evidence_quality
from .lexicon import DOMAIN_GUIDANCE
from .models import RELIABILITY_WEIGHT, Conclusion, Label, jsonable
from .question import QuestionAnalyzer
from .scenarios import AnalogyChecklist, ComparisonFramework, ProblemStructurer, ScenarioBuilder
from .sources import SourceEvaluator
from .temporal import build_timeline, parse_datetime
from .verification import VerificationAdapter
from .world import WorldModel

CONTRACT_VERSION = "1.0"
QUOTE_LIMIT = 200
MAX_FACTS = 5
MAX_VOICE = 600
CAPPED_INTENTS = ("CAUSAL", "FORECAST", "SCENARIO", "ANALOGY", "PROBLEM", "HOWTO", "EVALUATE", "COMPARE", "PATTERN", "EXPLAIN")
NOT_FACTOR_WORDS = ("measurement", "definition", "selection", "bias", "reporting")
_HORIZON = re.compile(
    r"\b(?:(?:in|over|within|for)\s+the\s+(?:next|coming)\s+\w+(?:\s+\w+)?|(?:next|this|coming)\s+(?:week|month|quarter|year|decade)|"
    r"(?:in|within|over)\s+(?:the\s+next\s+)?\d+\s+(?:days?|weeks?|months?|quarters?|years?)|by\s+(?:the\s+)?(?:end\s+of\s+)?(?:20\d\d|q[1-4])|"
    r"(?:short|medium|long)[- ]term)\b", re.I)
GLOBAL_LIMITS = (
    "MARCO has no language model and no built-in world knowledge: everything here comes from the question and the evidence supplied",
    "the analysis is lexical; it can miss meaning and can match words that mean different things",
    "nothing in this analysis has been independently verified; verification belongs to MCVL or the designated verifier",
    "a conclusion is not a prediction, a recommendation or a forecast",
)


def _horizon_text(text: str) -> Optional[str]:
    match = _HORIZON.search(text or "")
    return match.group(0) if match else None


def _quote(text: str, limit: int = QUOTE_LIMIT) -> str:
    """A quotation of evidence, whitespace-normalised, with inner quote marks neutralised so the quote stays one unit."""

    clean = " ".join(str(text or "").replace("\u201c", "'").replace("\u201d", "'").replace('"', "'").split())
    return f"\u201c{clean}\u201d" if len(clean) <= limit else f"\u201c{clean[:limit].rstrip()} [cut]\u201d"


def _who(source: Dict[str, Any]) -> str:
    when = f", {source['published'][:10]}" if source.get("published") else ", undated"
    return f"{source['id']} ({source.get('domain') or 'unknown site'}{when})"


def _join(items: Iterable[str], limit: int = 3) -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    shown = items[:limit]
    return ", ".join(shown[:-1]) + " and " + shown[-1] + (f" (+{len(items) - limit} more)" if len(items) > limit else "")


class MarcoEngine:
    VERSION = "1.0.0"

    def __init__(self, *, clock: Optional[Callable[[], datetime]] = None, verification: Optional[VerificationAdapter] = None) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self.questions = QuestionAnalyzer()
        self.sources = SourceEvaluator()
        self.world = WorldModel()
        self.scaffold = CausalScaffold()
        self.scenarios = ScenarioBuilder()
        self.problems = ProblemStructurer()
        self.comparisons = ComparisonFramework()
        self.analogies = AnalogyChecklist()
        self.critic = SelfCritic()
        self.verification = verification or VerificationAdapter(clock=self._clock)

    # ==================================================================
    # the lifecycle
    # ==================================================================

    def analyze(self, text: Any, *, evidence_results: Any = None, heroic_tasks: Optional[Iterable[Dict[str, Any]]] = None,
                request_id: Optional[str] = None, task_id: Optional[str] = None, options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        options = dict(options or {})
        started = time.perf_counter()
        stages: List[Dict[str, Any]] = []

        def mark(name: str, t0: float) -> None:
            stages.append({"stage": name, "ms": round((time.perf_counter() - t0) * 1000.0, 3)})

        as_of = options.get("as_of") or self._clock()
        if isinstance(as_of, str):
            parsed = parse_datetime(as_of)
            as_of = parsed[0] if parsed else self._clock()
        if as_of.tzinfo is None:
            as_of = as_of.replace(tzinfo=timezone.utc)
        text = " ".join(str(text or "").split())[:2000]
        rid = request_id or "MARCO-" + hashlib.sha1(f"{text}|{as_of.isoformat()}".encode("utf-8")).hexdigest()[:10]

        # 1-2 UNDERSTAND + SCOPE ---------------------------------------------------------------------
        t = time.perf_counter()
        analysis = self.questions.analyze(text).to_dict()
        time_info = analysis.get("time") or {}
        sensitivity = time_info.get("sensitivity", "TIMELESS")
        intents = [i["type"] for i in analysis.get("intents", [])]
        domains = [d["domain"] for d in analysis.get("domains", [])]
        gaps: List[Dict[str, Any]] = [dict(g) for g in analysis.get("gaps", [])]
        for extra in options.get("extra_gaps") or []:
            # gaps the caller knows about (e.g. HEROIC required external information but none arrived); never material
            if isinstance(extra, dict) and extra.get("kind") and extra.get("description"):
                gaps.append({"kind": str(extra["kind"])[:60], "label": "UNKNOWN", "material": False, "description": str(extra["description"])[:300],
                             "how_to_resolve": str(extra.get("how_to_resolve") or "supply the missing information")[:300], "origin": "caller"})
        horizon = options.get("horizon") or _horizon_text(text)
        relation = analysis.get("relation") or {}
        comparison = analysis.get("comparison") or {}
        mark("understand+scope", t)

        # 3 GATHER (only what was supplied) -------------------------------------------------------------
        t = time.perf_counter()
        gathered = self.sources.evaluate(evidence_results, analysis.get("terms", []), as_of, sensitivity)
        sources, evidence, groups, summary = gathered["sources"], gathered["evidence"], gathered["groups"], gathered["summary"]
        source_by_id = {s["id"]: s for s in sources}
        mark("gather", t)

        # 4 MODEL ----------------------------------------------------------------------------------------
        t = time.perf_counter()
        timeline = build_timeline(evidence, source_by_id, as_of)
        world = self.world.build(analysis, evidence, sources, timeline)
        mark("model", t)

        # 5 EXPLORE --------------------------------------------------------------------------------------
        t = time.perf_counter()
        contra = find_contradictions(evidence, groups)
        agree = agreement_clusters(evidence, groups)
        pattern_results = self._run_patterns(options.get("series"))

        scaffold = {"hypotheses": [], "gaps": [], "basis": None}
        if relation.get("kind") in ("causal", "association") and (relation.get("a") or relation.get("b")):
            scaffold = self.scaffold.build(relation.get("a"), relation.get("b"), relation_kind=relation.get("kind", "causal"),
                                           confounders=self._confounders(domains), mediator=options.get("mediator"))
        frames: Dict[str, Any] = {}
        if "COMPARE" in intents:
            frames["comparison"] = self.comparisons.build(comparison.get("named_items") or options.get("items"), domains, evidence,
                                                          requested_count=comparison.get("requested_count"))
        if "PROBLEM" in intents:
            frames["problem"] = self.problems.structure(text, domains)
        if "ANALOGY" in intents:
            frames["analogy"] = self.analogies.build(options.get("cases"), domains)
        if "SCENARIO" in intents or "FORECAST" in intents or options.get("drivers"):
            subject = relation.get("b") or relation.get("a") or " ".join((analysis.get("terms") or [])[:3])
            frames["scenarios"] = self.scenarios.build(subject, horizon=horizon, drivers=options.get("drivers"), domains=domains)
        if pattern_results:
            frames["patterns"] = pattern_results
        if "scenarios" in frames and "SCENARIO" not in intents and not options.get("drivers"):
            # a plain forecast question is not BLOCKED just because no scenario drivers were named; only an explicit "what if" request is
            for g in frames["scenarios"].get("gaps", []):
                g["material"] = False
        for source_gaps in (scaffold.get("gaps", []), (frames.get("comparison") or {}).get("gaps", []), (frames.get("scenarios") or {}).get("gaps", [])):
            for g in source_gaps:
                if not any(existing["kind"] == g["kind"] for existing in gaps):
                    gaps.append(dict(g))
        mark("explore", t)

        # 6 TEST -----------------------------------------------------------------------------------------
        t = time.perf_counter()
        hyp_engine = HypothesisEngine()
        hyp_engine.register_all(scaffold.get("hypotheses", []))
        for result in pattern_results:
            hyp_engine.apply_pattern(result)
        mark("test", t)

        # 7 SYNTHESIZE (the ledger) -----------------------------------------------------------------------
        t = time.perf_counter()
        ledger = EpistemicLedger(clock=self._clock)
        built = self._build_ledger(ledger, analysis=analysis, sources=sources, evidence=evidence, summary=summary, sensitivity=sensitivity,
                                   contra=contra, agree=agree, gaps=gaps, hyp_engine=hyp_engine, scaffold=scaffold, frames=frames,
                                   pattern_results=pattern_results, gathered=gathered, horizon=horizon)
        status0, qualifying = self._decide_status(gaps=gaps, summary=summary, sources=sources, agree=agree, groups=groups, intents=intents,
                                                  sensitivity=sensitivity, ledger=ledger)
        concl0 = self._conclusion(status0, sources=sources, evidence=evidence, summary=summary, gaps=gaps, ledger=ledger, qualifying=qualifying,
                                  intents=intents, sensitivity=sensitivity, contra=contra, analysis=analysis, frames=frames, hyp_engine=hyp_engine)
        mark("synthesize", t)

        # 8 CRITIQUE ---------------------------------------------------------------------------------------
        t = time.perf_counter()
        authored = self._authored(ledger, concl0, hyp_engine, frames, None)
        critique = self._review(ledger, concl0, summary, time_info, intents, gaps, hyp_engine, pattern_results, frames, authored, as_of, sources)
        final_status, downgraded_from, withheld = status0, None, False
        if critique["fail_closed"]:
            final_status, withheld = Conclusion.BLOCKED, True
        elif critique["downgrade_levels"]:
            final_status = downgrade(status0, critique["downgrade_levels"])
        concl = concl0
        if final_status != status0:
            downgraded_from = status0
            concl = self._conclusion(final_status, sources=sources, evidence=evidence, summary=summary, gaps=gaps, ledger=ledger, qualifying=qualifying,
                                     intents=intents, sensitivity=sensitivity, contra=contra, analysis=analysis, frames=frames, hyp_engine=hyp_engine,
                                     downgrade_rules=sorted({i["rule"] for i in critique["issues"] if i["severity"] == "HIGH"}), withheld=withheld)
        voice = self._voice(final_status, gaps=gaps, analysis=analysis, concl=concl, withheld=withheld)
        authored = self._authored(ledger, concl, hyp_engine, frames, voice)
        final_review = self._review(ledger, concl, summary, time_info, intents, gaps, hyp_engine, pattern_results, frames, authored, as_of, sources)
        if (final_review["counts"]["HIGH"] or final_review["fail_closed"]) and not withheld:
            # the critic still rejects what MARCO is about to say: fail closed rather than publish it
            final_status, withheld, downgraded_from = Conclusion.BLOCKED, True, downgraded_from or status0
            concl = self._conclusion(final_status, sources=sources, evidence=evidence, summary=summary, gaps=gaps, ledger=ledger, qualifying=qualifying,
                                     intents=intents, sensitivity=sensitivity, contra=contra, analysis=analysis, frames=frames, hyp_engine=hyp_engine,
                                     downgrade_rules=sorted({i["rule"] for i in final_review["issues"] if i["severity"] == "HIGH"}), withheld=True)
            voice = self._voice(final_status, gaps=gaps, analysis=analysis, concl=concl, withheld=True)
            authored = self._authored(ledger, concl, hyp_engine, frames, voice)
            final_review = self._review(ledger, concl, summary, time_info, intents, gaps, hyp_engine, pattern_results, frames, authored, as_of, sources)
        if final_review["fail_closed"]:
            voice = None                                  # MARCO does not speak when its own checks failed
        first_pass = {"counts": critique["counts"], "issues": [i for i in critique["issues"] if i["severity"] == "HIGH"][:10]}
        critique = dict(final_review, downgraded_from=downgraded_from, final_status=final_status, withheld=withheld,
                        first_pass_issue_count=len(critique["issues"]), first_pass=first_pass)
        mark("critique", t)

        # 9-10 SHARE + LEARN ---------------------------------------------------------------------------------
        t = time.perf_counter()
        source_info = {s["id"]: {"reliability": s["reliability"], "freshness": s["freshness"]["class"], "domain": s["domain"]} for s in sources}
        tiers = {claim_id: hyp_engine.tier(scaffold_id) for scaffold_id, claim_id in built["hypothesis_ids"].items()}
        requests = self.verification.build_requests(ledger, analysis_id=rid, sensitivity=sensitivity, domains=domains, intents=intents, groups=groups,
                                                    source_info=source_info, hypothesis_tiers=tiers, high_impact=options.get("high_impact"),
                                                    as_of=as_of.isoformat())
        self.verification.register(requests)
        candidates = self._candidates(ledger, sources, evidence, analysis, domains, sensitivity, as_of, tiers, final_status)
        task_reports = self._task_reports(heroic_tasks, final_status, concl, hyp_engine, contra, agree, frames, gaps)
        research = self._research_plan(analysis, domains, sensitivity, frames, relation)
        mark("share+learn", t)

        counts = ledger.counts()
        claims_view = [c.to_dict() for c in ledger.claims() if c.label != Label.EVIDENCE]
        contract = {
            "contract_version": CONTRACT_VERSION, "request_id": rid, "task_id": task_id, "question": text[:500],
            "scope": {"domains": domains, "cross_domain": bool(analysis.get("cross_domain")), "intents": intents,
                      "primary_intent": analysis.get("primary_intent"), "time_horizon": horizon, "time_sensitivity": sensitivity,
                      "needs_live_data": bool(time_info.get("needs_live_data")), "as_of": as_of.isoformat(), "timezone": "UTC",
                      "language": analysis.get("language"), "analysable": bool(analysis.get("analysable")), "geography": None,
                      "constraints": (frames.get("problem") or {}).get("constraints_stated", [])},
            "analysis": {"confidence_in_parsing": analysis.get("confidence"), "basis": analysis.get("basis"), "limitations": analysis.get("limitations"),
                         "relation": relation or None, "comparison": comparison or None, "entities": analysis.get("entities"),
                         "methodology": analysis.get("methodology")},
            "research_plan": research,
            "claims": claims_view, "evidence": evidence, "sources": sources, "source_summary": summary,
            "relationships": {"world": world, "timeline": timeline},
            "alternatives": {"hypotheses": hyp_engine.summary(), "challenge": hyp_engine.challenge() if hyp_engine.ids() else [],
                             "contradiction_candidates": contra["candidates"], "contradiction_checks": {"checked": contra["checked"], "limits": contra["limits"]},
                             "agreement": agree},
            "frames": frames,
            "uncertainties": [c.to_dict() for c in ledger.claims() if c.label in (Label.UNCERTAINTY, Label.UNKNOWN)],
            "gaps": gaps,
            "contradictions": [c.to_dict() for c in ledger.claims(Label.CONTRADICTION)],
            "conclusion": concl, "tasks": task_reports, "verification_requests": requests, "knowledge_candidates": candidates,
            "critique": critique, "proposed_voice": voice,
            "quality": self._quality(ledger, summary, gaps, critique, contra, requests, analysis),
            "epistemic_labels": counts, "limits": list(GLOBAL_LIMITS) + list(gathered.get("limits", [])),
            "stages": stages, "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 3),
        }
        return {"analysis_id": rid, "status": final_status, "contract": jsonable(contract, max_items=400, max_str=1200),
                "ledger": ledger.to_dict(), "verification_requests": requests, "knowledge_candidates": candidates,
                "proposed_voice": voice, "withheld": withheld, "stages": stages, "elapsed_ms": contract["elapsed_ms"],
                "gap_kinds": [g["kind"] for g in gaps], "claim_counts": counts,
                "critique_counts": critique["counts"], "contradiction_candidates": len(contra["candidates"])}

    # ==================================================================
    # pieces of the lifecycle
    # ==================================================================

    @staticmethod
    def _confounders(domains: List[str]) -> List[str]:
        out: List[str] = []
        for domain in domains[:2]:
            for factor in DOMAIN_GUIDANCE.get(domain, {}).get("confounders", []):
                if not any(word in factor.lower() for word in NOT_FACTOR_WORDS) and factor not in out:
                    out.append(factor)
        return out

    @staticmethod
    def _run_patterns(series: Any) -> List[Dict[str, Any]]:
        if not isinstance(series, dict):
            return []
        out: List[Dict[str, Any]] = []
        values, x, y = series.get("values"), series.get("x"), series.get("y")
        if values is not None:
            out.extend([P.trend(values), P.anomalies(values), P.change_point(values), P.autocorrelation(values)])
        if x is not None and y is not None:
            out.extend([P.correlation(x, y), P.lead_lag(x, y, series.get("max_lag", 5))])
        return out

    def _build_ledger(self, ledger: EpistemicLedger, *, analysis, sources, evidence, summary, sensitivity, contra, agree, gaps, hyp_engine, scaffold,
                      frames, pattern_results, gathered, horizon) -> Dict[str, Any]:
        source_by_id = {s["id"]: s for s in sources}
        quality: Dict[str, float] = {}
        for item in evidence:
            s = source_by_id[item["source_id"]]
            q = evidence_quality(s["reliability"], s["relevance"], s["freshness"]["class"], sensitivity)
            quality[item["id"]] = q["score"]
            try:
                ledger.add_evidence(item, q)
            except LedgerError:
                continue

        # contradictions first: the ledger will then refuse any FACT that rests on contested evidence
        for cand in contra["candidates"]:
            detail = (f"{cand['a'].get('raw', '')} vs {cand['b'].get('raw', '')}" if cand["kind"] == "NUMERIC" else "similar wording, one side negated")
            try:
                ledger.add_contradiction(cand["evidence"], f"candidate {cand['kind'].lower()} disagreement between {_join(cand['sources'], 2)}: {detail}",
                                         kind=cand["kind"], material=True, meta={"candidate": cand["id"], "confidence": "LOW"})
            except LedgerError:
                continue

        # facts: attributed statements only, best evidence first, at most two per independence group
        per_group: Dict[str, int] = {}
        facts = 0
        corroborated = {r for c in agree if c["independent_sources"] >= 2 for r in c["evidence"]}
        ranked = sorted((e for e in evidence if not source_by_id[e["source_id"]]["off_topic"] and e["id"] not in corroborated),
                        key=lambda e: (-quality.get(e["id"], 0.0), e["id"]))
        for item in ranked:
            if facts >= MAX_FACTS:
                break
            s = source_by_id[item["source_id"]]
            if per_group.get(s["independence_group"], 0) >= 2:
                continue
            when = f"published {s['published'][:10]}" if s.get("published") else "publication date unknown"
            try:
                ledger.add_fact(f"{_who(s)} reports: {_quote(item['text'])}", [item["id"]], f"as reported by {s['id']}, {when}")
                facts += 1
                per_group[s["independence_group"]] = per_group.get(s["independence_group"], 0) + 1
            except LedgerError:
                ledger.add_uncertainty(f"{item['id']} is contested by an open contradiction, so no fact is stated from it", about=[item["id"]], material=False)
        for cluster in [c for c in agree if c["independent_sources"] >= 2][:3]:
            refs = [r for r in cluster["evidence"] if ledger.get(r) is not None][:6]
            try:
                ledger.add_fact(f"{cluster['independent_sources']} independent sources ({_join(cluster['sources'], 4)}) report consistent content: {_quote(cluster['representative'])}",
                                refs, f"agreement of independent sources by {cluster['basis']}; a lead, not proof")
            except LedgerError:
                continue

        # hypotheses and scenarios
        hypothesis_ids: Dict[str, str] = {}
        for h in scaffold.get("hypotheses", []):
            try:
                claim = ledger.add_hypothesis(h["statement"], h["predictions"], meta={"kind": h["kind"], "scaffold_id": h["id"], "needs_input": bool(h.get("needs_input")),
                                                                                  "discriminating_tests": h.get("discriminating_tests", [])})
                claim.status = hyp_engine.tier(h["id"])
                hypothesis_ids[h["id"]] = claim.id
            except LedgerError:
                continue
        for s in (frames.get("scenarios") or {}).get("scenarios", []):
            try:
                ledger.add_scenario(s["statement"], s["assumptions"], s["horizon"], triggers=s["triggers"], indicators=s["indicators"],
                                    meta={"scenario_id": s["id"], "kind": s["kind"], "effect_on_subject": s["effect_on_subject"]})
            except LedgerError:
                continue

        # patterns: the supplied series is evidence of an unverified kind, and each result is an inference from it
        for index, result in enumerate([p for p in pattern_results if p.get("strength") != "INSUFFICIENT"], 1):
            ev_id = f"ES{index}"
            try:
                ledger.add_evidence({"id": ev_id, "source_id": "SERIES", "text": f"Series supplied by the caller (not verified): {result['kind']} on {result['n']} usable points",
                                     "verbatim": False})
                ledger.add_inference(self._pattern_sentence(result), [ev_id], f"statistical test '{result['kind']}' applied to the supplied series; limits are listed in the result")
                for limit in result.get("limitations", [])[:2]:
                    ledger.add_uncertainty(f"{result['kind']}: {limit}", about=[ev_id], material=False)
            except LedgerError:
                continue
        for result in [p for p in pattern_results if p.get("strength") == "INSUFFICIENT"]:
            ledger.add_unknown(f"{result['kind']} could not be judged: " + (result["limitations"][0] if result.get("limitations") else "too little data"),
                               how_to_resolve="supply more usable data points", material=False)

        # inferences from the ledger's own contents
        stale = [s for s in sources if s["freshness"]["class"] in ("STALE", "UNDATED", "FUTURE_DATED")]
        if sensitivity in ("CURRENT", "FUTURE") and stale:
            refs = [e["id"] for e in evidence if e["source_id"] in {s["id"] for s in stale}][:3]
            if refs:
                try:
                    ledger.add_inference("Some of the supplied evidence is too old or undated to describe the current state.", refs,
                                         "evidence older than 45 days, or without a usable date, cannot show a state that changes over time")
                except LedgerError:
                    pass
        facts_now = [c.id for c in ledger.claims(Label.FACT)]
        if facts_now and summary["independent_relevant_source_count"] == 1:
            try:
                ledger.add_inference("The facts above rest on one independent source and are not independently corroborated.", facts_now[:3],
                                     "a claim that rests on a single independence group is not corroborated")
            except LedgerError:
                pass
        if hypothesis_ids:
            try:
                ledger.add_inference("The supplied evidence does not separate the competing explanations; every explanation remains untested.",
                                     list(hypothesis_ids.values())[:3],
                                     "no evidence was analysed for timing, controls or replication; those tests need data MARCO was not given")
            except LedgerError:
                pass

        # gaps and uncertainties
        for g in gaps:
            try:
                ledger.add_unknown(g["description"], how_to_resolve=g.get("how_to_resolve"), material=bool(g.get("material")), meta={"kind": g["kind"]})
            except LedgerError:
                continue
        for limit in (analysis.get("limitations") or [])[:2]:
            ledger.add_uncertainty(f"question analysis: {limit}", material=False)
        if summary["off_topic_sources"]:
            ledger.add_uncertainty(f"{len(summary['off_topic_sources'])} source(s) were judged off-topic and not used: {_join(summary['off_topic_sources'], 4)}", material=False)
        if summary["undated_sources"]:
            ledger.add_uncertainty(f"{len(summary['undated_sources'])} source(s) have no trustworthy publication date: {_join(summary['undated_sources'], 4)}", material=False)
        if any(e.get("truncated") for e in evidence):
            ledger.add_uncertainty("some evidence texts were cut at 400 characters", material=False)
        for warning in gathered.get("warnings", [])[:3]:
            ledger.add_uncertainty(f"source handling: {warning}", material=False)
        return {"hypothesis_ids": hypothesis_ids, "quality": quality}

    @staticmethod
    def _pattern_sentence(r: Dict[str, Any]) -> str:
        f, kind, strength = r.get("findings", {}), r.get("kind"), r.get("strength")
        if kind == "trend":
            if f.get("direction") in ("up", "down"):
                return f"The supplied series has a {f['direction']}ward trend of {f['slope']} per step (95% CI {f['slope_ci95'][0]} to {f['slope_ci95'][1]}); strength {strength}."
            return f"The supplied series shows {f.get('direction', 'no clear trend')}; strength {strength}."
        if kind == "anomalies":
            return f"{f.get('count', 0)} unusual value(s) found by {f.get('method', 'a statistical rule')}; an unusual value is not necessarily an error."
        if kind == "change_point":
            if r.get("detected"):
                return f"A possible shift in level at index {f['location_index']} (mean {f['mean_before']} to {f['mean_after']}, p {f['p_value']}); strength {strength}."
            return f"No clear shift in level was found (p {f.get('p_value')}); strength {strength}."
        if kind == "correlation":
            flag = "; a shared trend is suspected" if "SHARED_TREND_SUSPECTED" in (f.get("flags") or []) else ""
            ci = f.get("pearson_ci95") or [None, None]
            return f"The two supplied series have Pearson r {f.get('pearson_r')} (95% CI {ci[0]} to {ci[1]}); association only, not causation; strength {strength}{flag}."
        if kind == "lead_lag":
            return f"Best lag {f.get('best_lag')} (r {f.get('best_r')}); {f.get('tests_run')} lags were tested; association only, not causation; strength {strength}."
        if kind == "autocorrelation":
            return f"Significant autocorrelation at lags {f.get('significant_lags') or 'none'}; strength {strength}."
        return f"{kind}: strength {strength}."

    # ------------------------------------------------------------------
    # the conclusion
    # ------------------------------------------------------------------

    def _decide_status(self, *, gaps, summary, sources, agree, groups, intents, sensitivity, ledger) -> Tuple[str, List[Dict[str, Any]]]:
        if any(g.get("material") for g in gaps):
            return Conclusion.BLOCKED, []
        usable = [s for s in sources if s["highlight_count"] > 0 and not s["off_topic"]]
        if not usable:
            return Conclusion.INSUFFICIENT_EVIDENCE, []
        if sensitivity in ("CURRENT", "FUTURE") and not any(s["freshness"]["class"] in ("FRESH", "ACCEPTABLE") for s in usable):
            return Conclusion.INSUFFICIENT_EVIDENCE, []          # evidence that is stale or undated cannot describe a changing state
        ok_ids = set()
        for s in usable:
            fresh_ok = sensitivity not in ("CURRENT", "FUTURE") or s["freshness"]["class"] in ("FRESH", "ACCEPTABLE")
            if fresh_ok and RELIABILITY_WEIGHT.get(s["reliability"], 0) >= 0.5:
                ok_ids.add(s["id"])
        qualifying: List[Dict[str, Any]] = []
        for cluster in agree:
            good = [sid for sid in cluster["sources"] if sid in ok_ids]
            if len({groups.get(sid) for sid in good}) >= 2:
                qualifying.append(dict(cluster, qualifying_sources=good))
        capped = set(intents) & set(CAPPED_INTENTS)
        if qualifying and not capped and not ledger.open_contradictions():
            return Conclusion.SUPPORTED, qualifying
        return Conclusion.PARTIALLY_SUPPORTED, qualifying

    def _conclusion(self, status: str, *, sources, evidence, summary, gaps, ledger, qualifying, intents, sensitivity, contra, analysis, frames, hyp_engine,
                    downgrade_rules: Optional[List[str]] = None, withheld: bool = False) -> Dict[str, Any]:
        source_by_id = {s["id"]: s for s in sources}
        limits: List[str] = []
        change: List[str] = []
        supported_by: List[Dict[str, Any]] = []
        material = [g for g in gaps if g.get("material")]

        capped = sorted(set(intents) & set(CAPPED_INTENTS))
        if capped and status != Conclusion.BLOCKED:
            limits.append(f"a {'/'.join(c.lower() for c in capped)} question cannot be SUPPORTED by the agreement of sources alone")
        open_c = ledger.open_contradictions()
        if open_c:
            limits.append(f"the sources disagree or contradict each other on {len(open_c)} point(s) ({_join([c.id for c in open_c], 4)}); the contradictions are unresolved")
            change.append("a verifier's decision on the open contradictions")
        if summary["independent_relevant_source_count"] == 1:
            limits.append("everything rests on one independent source")
            change.append("a second independent source on the same point")
        if sensitivity in ("CURRENT", "FUTURE") and (summary["stale_sources"] or summary["undated_sources"]):
            limits.append(f"{len(summary['stale_sources']) + len(summary['undated_sources'])} source(s) are stale or undated for a {sensitivity.lower()} question")
            change.append("sources dated within the last 45 days (ideally the last 3)")
        if downgrade_rules:
            limits.append(f"the self-critic downgraded this conclusion ({_join(downgrade_rules, 3)})")
        if summary["off_topic_sources"]:
            limits.append(f"{len(summary['off_topic_sources'])} source(s) were off-topic and not used")
        limits.append("none of this has been verified")

        if status == Conclusion.BLOCKED:
            if withheld:
                statement = ("MARCO withheld its conclusion because one of its own consistency checks failed"
                             + (f" ({_join(downgrade_rules or [], 3)})" if downgrade_rules else "") + ". Nothing in this analysis should be relied on until it is re-run.")
                change.append("re-running the analysis after the failed check is fixed")
            else:
                needs = _join([g["how_to_resolve"] for g in material if g.get("how_to_resolve")], 3) or "the missing information"
                statement = (f"MARCO cannot analyse this question as asked: {_join([g['description'] for g in material], 3) or 'the question is not analysable'}. It needs: {needs}.")
                change.extend(g["how_to_resolve"] for g in material if g.get("how_to_resolve"))
        elif status == Conclusion.INSUFFICIENT_EVIDENCE:
            n_types = len(analysis.get("evidence_types_needed") or [])
            n_h = len(hyp_engine.ids())
            if summary["source_count"] == 0:
                lead = "No evidence on this question was supplied to MARCO, so no factual conclusion is drawn."
            else:
                why = []
                if summary["off_topic_sources"]:
                    why.append(f"{len(summary['off_topic_sources'])} off-topic")
                old_n = len(summary["stale_sources"]) + len(summary["undated_sources"])
                if sensitivity in ("CURRENT", "FUTURE") and old_n:
                    why.append(f"{old_n} stale or undated for a {sensitivity.lower()} question")
                lead = (f"The {summary['source_count']} source(s) supplied could not be used ({_join(why)}), so no factual conclusion is drawn."
                        if why else f"The {summary['source_count']} source(s) supplied contained nothing usable, so no factual conclusion is drawn.")
            statement = (lead + f" The question has been framed instead: {n_types} kind(s) of evidence that would answer it are listed"
                         + (f" and {n_h} competing explanation(s) are set out, all untested." if n_h else "."))
            change.append("relevant, recent, independent sources on the question")
        else:
            if status == Conclusion.SUPPORTED:
                best = qualifying[0]
                ids = best["qualifying_sources"]
                quote = _quote(best["representative"])
                statement = (f"{len(set(source_by_id[i]['independence_group'] for i in ids))} independent sources ({_join(ids, 4)}) report consistent content: {quote} "
                             "This is what the sources state; MARCO has not verified it.")
                for sid in ids[:6]:
                    s = source_by_id[sid]
                    ev = next((e for e in evidence if e["source_id"] == sid), None)
                    supported_by.append({"source_id": sid, "evidence_id": ev["id"] if ev else None, "domain": s["domain"], "published": s["published"],
                                         "reliability": s["reliability"], "quality": (ledger.get(ev["id"]).confidence if ev and ledger.get(ev["id"]) else None)})
                change.append("a fresh independent source reporting something different")
            else:
                facts = ledger.claims(Label.FACT)
                shown = [f for f in facts if f.promoted_from is None][:3]
                if open_c:
                    parts, refs = [], []
                    for ref in open_c[0].refs[:2]:
                        ev = ledger.get(ref)
                        src = source_by_id.get(ev.source_id) if ev is not None else None
                        if ev is not None and src is not None:
                            parts.append(f"{_who(src)} reports: {_quote(ev.statement)}")
                            refs.append((ev, src))
                    statement = ("The supplied sources disagree. " + " ".join(parts) + " MARCO cannot tell which is right: they may describe different periods, definitions or entities."
                                 + (f" ({len(open_c) - 1} further disagreement(s) are listed in the claims.)" if len(open_c) > 1 else ""))
                    for ev, src in refs:
                        supported_by.append({"source_id": ev.source_id, "evidence_id": ev.id, "domain": src["domain"], "published": src["published"],
                                             "reliability": src["reliability"], "quality": ev.confidence})
                elif shown:
                    statement = (f"{summary['source_count']} source(s), {summary['independent_relevant_source_count']} independent and relevant, were supplied. "
                                 "What they report, attributed and not verified: " + " ".join(f.statement for f in shown))
                    for f in shown:
                        ev = ledger.get(f.evidence_refs[0]) if f.evidence_refs else None
                        s = source_by_id.get(ev.source_id) if ev else None
                        supported_by.append({"source_id": ev.source_id if ev else None, "evidence_id": ev.id if ev else None, "domain": s["domain"] if s else None,
                                             "published": s["published"] if s else None, "reliability": s["reliability"] if s else None, "quality": ev.confidence if ev else None})
                else:
                    statement = (f"{summary['source_count']} source(s) were supplied but no statement could be attributed safely; see the claims and limits.")
                change.append("evidence that separates the explanations: timing, controls, replication" if hyp_engine.ids() else "independent confirmation of each reported statement")
        if analysis.get("language") == "unknown":
            limits.append("the question is not in a language MARCO's lexical analysis supports")
        change.append("a verifier's REFUTED verdict on any reported statement would reverse it")
        return {"status": status, "statement": statement, "supported_by": supported_by, "limits": list(dict.fromkeys(limits)),
                "what_would_change_it": list(dict.fromkeys(c for c in change if c)),
                "note": "a conclusion about what the supplied sources report; not a prediction, a recommendation or a verified fact"}

    def _voice(self, status: str, *, gaps, analysis, concl, withheld: bool) -> Optional[str]:
        """A short, honest sentence for UNITY or HEROIC to use. Only for non-SUPPORTED outcomes; never advice, never a claim of verification."""

        if status == Conclusion.SUPPORTED:
            return None
        material = [g for g in gaps if g.get("material")]
        if withheld:
            text = "I can't give an answer to this reliably right now: one of my own consistency checks failed, so I am holding the analysis back instead of guessing."
        elif status == Conclusion.BLOCKED:
            kind = (analysis.get("comparison") or {}).get("kind_requested")
            needs = _join([self._need(g, kind) for g in material], 2) or "a clearer question to work from"
            text = (f"I can't give an evidence-backed answer to this yet. To analyse it properly I would need {needs}. "
                    "I won't invent the missing details without that.")
        elif status == Conclusion.INSUFFICIENT_EVIDENCE:
            kinds = _join([e["evidence"] for e in (analysis.get("evidence_types_needed") or [])[:2]], 2) or "relevant, recent sources"
            text = (f"I can't give an evidence-backed answer to this yet: I was not given usable sources on it. To analyse it properly I would need {kinds}. "
                    "I won't guess the facts without them.")
        else:
            limits = _join([l for l in (concl.get("limits") or []) if "has been verified" not in l][:2] or ["it has limits"], 2)
            tail = f" Limits: {limits}. I have not verified it and I won't present it as settled."
            head = "Here is what the sources I was given report. "
            shown = (concl.get("statement") or "")
            marker = "attributed and not verified: "
            if marker in shown:
                shown = shown.split(marker, 1)[1]
            budget = MAX_VOICE - len(head) - len(tail) - 1
            first = shown[:budget].rstrip() if budget > 40 else ""
            text = head + (first + (" [cut]" if len(shown) > budget else "") if first else "") + tail
        return text[:MAX_VOICE]

    @staticmethod
    def _need(gap: Dict[str, Any], kind: Optional[str]) -> str:
        """What a gap means for the person, in plain words (the technical text stays in the contract)."""

        k = gap.get("kind")
        n = (gap.get("detail") or {}).get("requested") or 2
        words = {2: "two", 3: "three", 4: "four", 5: "five"}
        if k == "COMPARE_ITEMS_UNSPECIFIED":
            return f"to know which {words.get(n, str(n))} {kind or 'items'} you want compared"
        if k == "AMBIGUOUS_REFERENT":
            return "to know what you are referring to"
        if k in ("QUESTION_TOO_SHORT", "EMPTY_QUESTION"):
            return "a fuller question to work from"
        if k == "SCENARIO_DRIVERS_UNSPECIFIED":
            return "to know which factors the outcome depends on and which states of them you want considered"
        if k == "SCENARIO_ALTERNATIVES_UNSPECIFIED":
            return "at least one alternative state for those factors"
        text = str(gap.get("how_to_resolve") or gap.get("description") or "more information").strip()
        return text[:1].lower() + text[1:]

    # ------------------------------------------------------------------
    # the critic's inputs
    # ------------------------------------------------------------------

    @staticmethod
    def _authored(ledger: EpistemicLedger, concl: Dict[str, Any], hyp_engine: HypothesisEngine, frames: Dict[str, Any], voice: Optional[str]) -> List[Dict[str, Any]]:
        out = [{"where": "conclusion", "kind": "conclusion", "text": concl.get("statement", "")}]
        out += [{"where": "conclusion.limits", "kind": "claim", "text": l} for l in concl.get("limits", [])]
        out += [{"where": "conclusion.what_would_change_it", "kind": "claim", "text": c} for c in concl.get("what_would_change_it", [])]
        if voice:
            out.append({"where": "proposed_voice", "kind": "voice", "text": voice})
        for claim in ledger.claims():
            if claim.label in (Label.FACT, Label.INFERENCE, Label.UNCERTAINTY, Label.UNKNOWN, Label.CONTRADICTION):
                out.append({"where": claim.id, "kind": "claim", "text": claim.statement})
            elif claim.label == Label.HYPOTHESIS:
                out.append({"where": claim.id, "kind": "hypothesis", "text": claim.statement})
            elif claim.label == Label.SCENARIO:
                out.append({"where": claim.id, "kind": "scenario", "text": claim.statement})
        return out

    def _review(self, ledger, concl, summary, time_info, intents, gaps, hyp_engine, pattern_results, frames, authored, as_of, sources) -> Dict[str, Any]:
        return self.critic.review(
            ledger=ledger, conclusion=concl, summary=summary, time=time_info, intents=intents, gaps=gaps,
            hypotheses={"hypotheses": hyp_engine.summary()["hypotheses"]} if hyp_engine.ids() else None, patterns=pattern_results,
            scenarios=(frames.get("scenarios") or {}).get("scenarios", []), analogy=frames.get("analogy"), authored=authored, as_of=as_of.isoformat(),
            source_freshness={s["id"]: s["freshness"]["class"] for s in sources})

    # ------------------------------------------------------------------
    # sharing
    # ------------------------------------------------------------------

    @staticmethod
    def _candidates(ledger, sources, evidence, analysis, domains, sensitivity, as_of, tiers, status) -> List[Dict[str, Any]]:
        if status in (Conclusion.BLOCKED, Conclusion.INSUFFICIENT_EVIDENCE):
            return []
        source_by_id = {s["id"]: s for s in sources}
        out: List[Dict[str, Any]] = []

        def entry(claim, label_override=None):
            refs = [r for r in claim.evidence_refs if ledger.get(r) is not None]
            sids = list(dict.fromkeys(ledger.get(r).source_id for r in refs if ledger.get(r).source_id))
            srcs = [{k: source_by_id[s].get(k) for k in ("id", "domain", "url", "published", "reliability")} for s in sids if s in source_by_id]
            best = max((ledger.get(r).confidence or 0.0 for r in refs), default=0.0)
            return {"label": label_override or claim.label, "statement": claim.statement, "context": claim.context, "claim_id": claim.id, "evidence_refs": refs,
                    "sources": srcs, "domains": domains[:3], "question": analysis.get("text", "")[:200], "as_of": as_of.isoformat(),
                    "time_sensitive": sensitivity in ("CURRENT", "FUTURE"), "verification": None,
                    "quality": {"score": best, "basis": "rubric: reliability x relevance x freshness; NOT a probability"} if refs else None}

        for fact in ledger.claims(Label.FACT)[:MAX_FACTS]:
            out.append(entry(fact))
        for claim in ledger.claims(Label.HYPOTHESIS):
            if tiers.get(claim.id) in ("SUPPORTED_WEAK", "CONTESTED") and len([c for c in out if c["label"] == "HYPOTHESIS"]) < 2:
                out.append(entry(claim))
        return out[:8]

    def _task_reports(self, tasks, status, concl, hyp_engine, contra, agree, frames, gaps) -> List[Dict[str, Any]]:
        reports: List[Dict[str, Any]] = []
        for task in list(tasks or [])[:20]:
            if not isinstance(task, dict):
                continue
            name = str(task.get("name") or "task")[:60]
            meta = task.get("metadata") or {}
            objective = str((task.get("input_data") or {}).get("objective") or task.get("description") or "")[:400]
            # analyze_findings / challenge_findings work on the findings, not on a question: their generic wording is not analysed as one
            own = (self.questions.analyze(objective).to_dict() if objective and name not in ("analyze_findings", "challenge_findings")
                   else {"intents": [], "gaps": []})
            own_intents = [i["type"] for i in own.get("intents", [])]
            own_material = [g for g in own.get("gaps", []) if g.get("material")]
            delivered = ["research_plan"]
            if name == "challenge_findings":
                delivered = ["alternatives.hypotheses", "alternatives.challenge", "alternatives.contradiction_candidates"]
            elif name == "analyze_findings":
                delivered = ["claims", "alternatives.agreement", "alternatives.contradiction_candidates", "conclusion"]
            else:
                delivered += ["scope", "claims", "conclusion"]
                for intent, section in (("COMPARE", "frames.comparison"), ("CAUSAL", "alternatives.hypotheses"), ("EXPLAIN", "alternatives.hypotheses"),
                                        ("FORECAST", "frames.scenarios"), ("SCENARIO", "frames.scenarios"), ("PROBLEM", "frames.problem"),
                                        ("ANALOGY", "frames.analogy"), ("PATTERN", "frames.patterns")):
                    if intent in own_intents and section not in delivered:
                        delivered.append(section)
            if own_material or (name not in ("challenge_findings", "analyze_findings") and status == Conclusion.BLOCKED):
                t_status = "BLOCKED"
            elif name == "challenge_findings":
                t_status = "DELIVERED_PARTIAL" if (hyp_engine.ids() or contra["candidates"]) else "FRAMED_ONLY"
            elif status == Conclusion.SUPPORTED:
                t_status = "DELIVERED"
            elif status == Conclusion.PARTIALLY_SUPPORTED:
                t_status = "DELIVERED_PARTIAL"
            else:
                t_status = "FRAMED_ONLY"
            reports.append({
                "task_id": meta.get("task_id") or task.get("task_id"), "name": name, "mandatory": bool(meta.get("mandatory", False)), "objective": objective,
                "capability": task.get("capability"), "status": t_status,
                "answer_established": bool(t_status == "DELIVERED" and name != "challenge_findings"),
                "delivered": delivered, "gaps": [{"kind": g["kind"], "description": g["description"], "how_to_resolve": g.get("how_to_resolve")} for g in own_material],
                "note": ("counter-evidence was searched for only inside the evidence supplied (" + f"{len(contra['candidates'])} contradiction candidate(s))" if name == "challenge_findings"
                         else "MARCO reports what it delivered; it does not claim the objective is achieved unless the conclusion is SUPPORTED"),
            })
        return reports

    @staticmethod
    def _research_plan(analysis: Dict[str, Any], domains: List[str], sensitivity: str, frames: Dict[str, Any], relation: Dict[str, Any]) -> Dict[str, Any]:
        a, b = relation.get("a"), relation.get("b")
        questions: List[str] = []
        for intent in [i["type"] for i in analysis.get("intents", [])][:4]:
            if intent in ("CAUSAL", "EXPLAIN") and a and b:
                questions.append(f"What do reputable sources report about the relationship between {a} and {b}, over what period, and with what controls?")
            elif intent == "COMPARE":
                named = (analysis.get("comparison") or {}).get("named_items") or []
                questions.append("On which dimensions do sources compare " + (_join(named, 3) if named else "the items to be compared") + "?")
            elif intent in ("FORECAST", "SCENARIO"):
                questions.append("What do current, dated indicators show, and what scenarios have credible sources set out, with their assumptions?")
            elif intent == "ANALOGY":
                questions.append("How do the two cases differ in institutions, incentives, technology and data quality?")
            elif intent == "PROBLEM":
                questions.append("What is the current state, what has been tried, and what constraints apply?")
            elif intent in ("FACT", "DEFINE", "PATTERN"):
                questions.append("What do authoritative, dated sources state about the subject, and do independent sources agree?")
        if not questions:
            questions.append("What do authoritative, dated sources state about the subject of the question?")
        freshness = {"CURRENT": "dated within 3 days (45 at most)", "FUTURE": "dated within 3 days (45 at most)"}.get(sensitivity, "age is reported but not penalised")
        return {"questions": list(dict.fromkeys(questions)), "evidence_types_needed": analysis.get("evidence_types_needed", []),
                "source_requirements": {"freshness": freshness, "independence": "at least two independent sources before anything is called supported",
                                        "reliability": "official or reference sources preferred; unknown sources carry little weight"},
                "domains": domains, "origin": "methodology guidance, not evidence about this question"}

    @staticmethod
    def _quality(ledger, summary, gaps, critique, contra, requests, analysis) -> Dict[str, Any]:
        material = [c for c in ledger.claims() if c.label in (Label.FACT, Label.INFERENCE)]
        traced = [c for c in material if c.evidence_refs or c.premises]
        return {
            "evidence_traceability": {"material_claims": len(material), "traceable": len(traced), "ratio": round(len(traced) / len(material), 3) if material else None},
            "independent_sources": summary["independent_source_count"], "independent_relevant_sources": summary["independent_relevant_source_count"],
            "contradiction_candidates": len(contra["candidates"]), "gaps": {"material": sum(1 for g in gaps if g.get("material")), "other": sum(1 for g in gaps if not g.get("material"))},
            "critic_issues": critique["counts"], "ledger_violations": len(ledger.validate()), "verification_requests": len(requests),
            "parsing_confidence": analysis.get("confidence"),
            "calibration": "not measured: it needs a record of outcomes that MARCO does not have",
            "note": "descriptive indicators of how well supported the analysis is; none is a probability that the conclusion is correct",
        }


__all__ = ["CAPPED_INTENTS", "CONTRACT_VERSION", "GLOBAL_LIMITS", "MarcoEngine"]
