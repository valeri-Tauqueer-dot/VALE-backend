"""MARCO engine suite: self-critic. Run from anywhere: python MARCO/tests/test_critic.py"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _harness import Harness  # noqa: E402

from MARCO.engine.critic import RULES, SelfCritic, downgrade, strip_quotes  # noqa: E402
from MARCO.engine.ledger import EpistemicLedger, evidence_quality  # noqa: E402

H = Harness("critic")
check = H.check
C = SelfCritic()

SUMMARY_OK = {"source_count": 3, "independent_relevant_source_count": 2, "fresh_sources": ["S1", "S2", "S3"], "stale_sources": [], "undated_sources": []}
CONCL_OK = {"status": "PARTIALLY_SUPPORTED", "statement": "Two sources report a figure; MARCO has not verified it.", "limits": ["based on two sources"], "what_would_change_it": ["a third source"]}


def ledger(with_fact=True):
    L = EpistemicLedger()
    for i in (1, 2):
        L.add_evidence({"id": f"E{i}", "source_id": f"S{i}", "text": f"Source {i} text about inflation rates."}, evidence_quality("GENERAL", 0.8, "FRESH"))
    if with_fact:
        L.add_fact("Source S1 reports that inflation eased in October.", ["E1"], "as reported by S1")
    return L


def run(**kw):
    base = dict(ledger=ledger(), conclusion=CONCL_OK, summary=SUMMARY_OK, time={"sensitivity": "TIMELESS"}, intents=["EXPLAIN"], gaps=[], as_of="2026-12-01T00:00:00+00:00")
    base.update(kw)
    return C.review(**base)


def rules(r):
    return {i["rule"] for i in r["issues"]}


def sev(r, rule):
    return [i["severity"] for i in r["issues"] if i["rule"] == rule]


H.section("1) a clean analysis raises nothing")
r = run()
check("no issues, no downgrade, not fail-closed", r["issues"] == [] and r["downgrade_levels"] == 0 and r["fail_closed"] is False, r["issues"])
check("all 15 rules are listed as checked", set(r["rules_checked"]) == set(RULES) and len(RULES) == 15)
check("it says it is not independent proof", "not independent proof" in r["basis"])
check("the output is JSON-serialisable", bool(json.dumps(r)))

H.section("2) ledger problems fail CLOSED")
L = ledger()
L.get("F1").evidence_refs = []
r = run(ledger=L)
check("a FACT with no evidence -> LEDGER_VIOLATION (HIGH) and fail_closed", "LEDGER_VIOLATION" in rules(r) and r["fail_closed"] is True and r["downgrade_levels"] == 1)
L = ledger(); h = L.add_hypothesis("A causes B", ["p"]); inf = L.add_inference("i", [h.id], "r"); inf.conditional_on = []
r = run(ledger=L)
check("an inference resting on an unflagged hypothesis -> UNSUPPORTED_INFERENCE", "UNSUPPORTED_INFERENCE" in rules(r) and r["fail_closed"])
L = ledger(); h = L.add_hypothesis("A causes B", ["p"]); h.predictions = []
check("a hypothesis with no prediction -> UNTESTABLE_HYPOTHESIS (HIGH)", sev(run(ledger=L), "UNTESTABLE_HYPOTHESIS") == ["HIGH"])
L = ledger(); s = L.add_scenario("s", ["a"], "1y"); s.meta["probability"] = 0.4
check("a scenario with a probability in the ledger -> SCENARIO_WITH_PROBABILITY", "SCENARIO_WITH_PROBABILITY" in rules(run(ledger=L)))
L = ledger(); h = L.add_hypothesis("A causes B", ["p"]); h.status = "PROMOTED"
check("a hypothesis promoted without a verifier -> HYPOTHESIS_AS_FACT", "HYPOTHESIS_AS_FACT" in rules(run(ledger=L)))

H.section("3) HYPOTHESIS_AS_FACT by similarity of wording")
L = ledger(); L.add_hypothesis("Changes in inflation contribute to changes in currency values.", ["B follows A"])
L.add_fact("Changes in inflation contribute to changes in currency values.", ["E1"], "ctx")
r = run(ledger=L)
check("a FACT worded like a hypothesis is flagged", "HYPOTHESIS_AS_FACT" in rules(r) and sev(r, "HYPOTHESIS_AS_FACT") == ["HIGH"], r["issues"])
L = ledger(); L.add_hypothesis("Changes in inflation contribute to changes in currency values.", ["B follows A"])
check("an attributed fact is not flagged", "HYPOTHESIS_AS_FACT" not in rules(run(ledger=L)))
L = ledger(); L.add_hypothesis("Changes in inflation contribute to changes in currency values.", ["B follows A"])
r = run(ledger=L, conclusion=dict(CONCL_OK, statement="Changes in inflation contribute to changes in currency values."))
check("a conclusion that restates a hypothesis is flagged", any(i["rule"] == "HYPOTHESIS_AS_FACT" and i["where"] == "conclusion" for i in r["issues"]))
L = ledger(); h = L.add_hypothesis("Changes in inflation contribute to changes in currency values.", ["B follows A"], evidence_refs=["E1"])
L.apply_verification(h.id, "MCVL", "CONFIRMED", "checked")
check("a promoted fact (via a verifier) is not flagged", "HYPOTHESIS_AS_FACT" not in rules(run(ledger=L)))

H.section("4) CAUSAL_FROM_CORRELATION")
r = run(authored=[{"where": "conclusion", "kind": "conclusion", "text": "Inflation causes currency values to fall."}])
check("causal wording in MARCO's own text -> HIGH", sev(r, "CAUSAL_FROM_CORRELATION") == ["HIGH"], r["issues"])
r = run(authored=[{"where": "conclusion", "kind": "conclusion", "text": "Inflation led to a fall."}], patterns=[{"kind": "correlation"}])
check("...and the detail notes that a correlation was used", "correlation or lead-lag" in r["issues"][0]["detail"])
check("a labelled hypothesis may use causal wording", "CAUSAL_FROM_CORRELATION" not in rules(run(authored=[{"where": "H1", "kind": "hypothesis", "text": "A causes B."}])))
check("a framing text may use causal wording", "CAUSAL_FROM_CORRELATION" not in rules(run(authored=[{"where": "frame", "kind": "framing", "text": "what causes recessions?"}])))
check("words inside a quotation from a source are not MARCO's wording", "CAUSAL_FROM_CORRELATION" not in rules(run(authored=[{"where": "c", "kind": "conclusion", "text": 'Source S1 says \u201cinflation causes declines\u201d; this is attributed.'}])))
L = ledger(); h = L.add_hypothesis("A and B", ["p"], evidence_refs=["E1"]); L.apply_verification(h.id, "MCVL", "CONFIRMED", "ok")
check("after an independent verifier confirmed a cause, causal wording is allowed", "CAUSAL_FROM_CORRELATION" not in rules(run(ledger=L, authored=[{"where": "c", "kind": "conclusion", "text": "A causes B."}])))
check("'because of', 'due to' and 'results in' are caught too", all("CAUSAL_FROM_CORRELATION" in rules(run(authored=[{"where": "c", "kind": "conclusion", "text": t}])) for t in ("Prices fell because of rates.", "It is due to supply.", "This results in delays.")))

H.section("5) STALE_EVIDENCE_AS_CURRENT")
cur = {"sensitivity": "CURRENT"}
r = run(time=cur, summary=dict(SUMMARY_OK, fresh_sources=[], stale_sources=["S1", "S2", "S3"]))
check("a CURRENT question with no fresh source -> HIGH", sev(r, "STALE_EVIDENCE_AS_CURRENT") == ["HIGH"])
r = run(time=cur, summary=dict(SUMMARY_OK, fresh_sources=["S1"], stale_sources=["S2"], undated_sources=["S3"]))
check("mostly stale or undated -> MEDIUM", sev(r, "STALE_EVIDENCE_AS_CURRENT") == ["MEDIUM"])
check("fresh evidence -> nothing", "STALE_EVIDENCE_AS_CURRENT" not in rules(run(time=cur)))
check("a TIMELESS question is never flagged for age", "STALE_EVIDENCE_AS_CURRENT" not in rules(run(summary=dict(SUMMARY_OK, fresh_sources=[], stale_sources=["S1", "S2", "S3"]))))
check("a FUTURE question is judged like CURRENT", sev(run(time={"sensitivity": "FUTURE"}, summary=dict(SUMMARY_OK, fresh_sources=[], stale_sources=["S1", "S2", "S3"])), "STALE_EVIDENCE_AS_CURRENT") == ["HIGH"])
check("an INSUFFICIENT_EVIDENCE conclusion is not flagged (it claims nothing)", "STALE_EVIDENCE_AS_CURRENT" not in rules(run(time=cur, conclusion=dict(CONCL_OK, status="INSUFFICIENT_EVIDENCE"), summary=dict(SUMMARY_OK, fresh_sources=[]))))

H.section("6) SINGLE_SOURCE")
one = dict(SUMMARY_OK, independent_relevant_source_count=1)
check("SUPPORTED on one independent source -> HIGH", sev(run(conclusion=dict(CONCL_OK, status="SUPPORTED"), summary=one), "SINGLE_SOURCE") == ["HIGH"])
check("PARTIALLY_SUPPORTED on one -> MEDIUM", sev(run(summary=one), "SINGLE_SOURCE") == ["MEDIUM"])
check("two independent sources -> nothing", "SINGLE_SOURCE" not in rules(run(conclusion=dict(CONCL_OK, status="SUPPORTED"))))
check("BLOCKED / INSUFFICIENT -> nothing", all("SINGLE_SOURCE" not in rules(run(conclusion=dict(CONCL_OK, status=s), summary=one)) for s in ("BLOCKED", "INSUFFICIENT_EVIDENCE")))

H.section("7) OVERCONFIDENCE")
for text in ("This definitely explains it.", "It will rise next year.", "The data proves the point.", "This is always true.", "A 100% match.", "Without doubt, yes."):
    check(f"flagged: {text!r}", "OVERCONFIDENCE" in rules(run(authored=[{"where": "c", "kind": "conclusion", "text": text}])))
check("quoted certainty from a source is not MARCO's", "OVERCONFIDENCE" not in rules(run(authored=[{"where": "c", "kind": "conclusion", "text": 'Source S1 says \u201cit will rise\u201d and \u201cdefinitely\u201d.'}])))
check("careful, conditional wording is fine", "OVERCONFIDENCE" not in rules(run(authored=[{"where": "c", "kind": "conclusion", "text": "Source S1 reports a figure of 2.1%; MARCO has not verified it."}])))

H.section("8) UNRESOLVED_CONTRADICTION")
L = ledger(); L.add_contradiction(["E1", "E2"], "2.1% vs 3.4%")
check("SUPPORTED with an open material contradiction -> HIGH", sev(run(ledger=L, conclusion=dict(CONCL_OK, status="SUPPORTED")), "UNRESOLVED_CONTRADICTION") == ["HIGH"])
check("PARTIALLY_SUPPORTED that does not mention it -> MEDIUM", sev(run(ledger=L), "UNRESOLVED_CONTRADICTION") == ["MEDIUM"])
check("...and mentioning it in the limits clears it", "UNRESOLVED_CONTRADICTION" not in rules(run(ledger=L, conclusion=dict(CONCL_OK, limits=["the sources disagree on the figure"]))))
L2 = ledger(); c = L2.add_contradiction(["E1", "E2"], "x"); L2.resolve_contradiction(c.id, "MCVL", "different periods")
check("a resolved contradiction is not flagged", "UNRESOLVED_CONTRADICTION" not in rules(run(ledger=L2)))
L3 = ledger(); L3.add_contradiction(["E1", "E2"], "x", material=False)
check("a non-material contradiction is not flagged", "UNRESOLVED_CONTRADICTION" not in rules(run(ledger=L3)))

H.section("9) MATERIAL_GAP_IGNORED")
gap = [{"kind": "COMPARE_ITEMS_UNSPECIFIED", "material": True}]
check("a material gap with a non-BLOCKED conclusion -> HIGH", sev(run(gaps=gap), "MATERIAL_GAP_IGNORED") == ["HIGH"])
check("with BLOCKED it is fine", "MATERIAL_GAP_IGNORED" not in rules(run(gaps=gap, conclusion=dict(CONCL_OK, status="BLOCKED"))))
check("a non-material gap is fine", "MATERIAL_GAP_IGNORED" not in rules(run(gaps=[{"kind": "FORECAST_HORIZON_UNSPECIFIED", "material": False}])))

H.section("10) SCENARIO_WITH_PROBABILITY")
check("a scenario dict with a probability -> HIGH", sev(run(scenarios=[{"id": "SC1", "probability": 0.3}]), "SCENARIO_WITH_PROBABILITY") == ["HIGH"])
check("scenario wording with a chance -> HIGH", "SCENARIO_WITH_PROBABILITY" in rules(run(authored=[{"where": "SC1", "kind": "scenario", "text": "There is a 40% chance this happens."}])))
check("probability None is fine", "SCENARIO_WITH_PROBABILITY" not in rules(run(scenarios=[{"id": "SC1", "probability": None}])))

H.section("11) ANALOGY_WITHOUT_DIFFERENCES")
dims = [{"dimension": "institutions", "status": "NEEDS_EVIDENCE"}]
check("an analogy question with no examined difference -> MEDIUM", sev(run(intents=["ANALOGY"], analogy={"dimensions": dims}), "ANALOGY_WITHOUT_DIFFERENCES") == ["MEDIUM"])
check("an examined difference clears it", "ANALOGY_WITHOUT_DIFFERENCES" not in rules(run(intents=["ANALOGY"], analogy={"dimensions": dims + [{"dimension": "technology", "status": "EXAMINED"}]})))
check("no conclusion drawn -> nothing to flag", "ANALOGY_WITHOUT_DIFFERENCES" not in rules(run(intents=["ANALOGY"], analogy={"dimensions": dims}, conclusion=dict(CONCL_OK, status="INSUFFICIENT_EVIDENCE"))))

H.section("12) UNTESTABLE_HYPOTHESIS and PATTERN_WITHOUT_CONFOUNDER_CHECK")
good = {"hypotheses": [{"id": "CH1", "kind": "DIRECT", "predictions": [{"observation": "o", "would_weaken": "w"}]}]}
bad = {"hypotheses": [{"id": "CH1", "kind": "DIRECT", "predictions": [{"observation": "o", "would_weaken": ""}]}]}
check("a prediction with no falsifier -> MEDIUM", sev(run(hypotheses=bad), "UNTESTABLE_HYPOTHESIS") == ["MEDIUM"])
check("falsifiable hypotheses are fine", "UNTESTABLE_HYPOTHESIS" not in rules(run(hypotheses=good)))
check("a correlation used with only a DIRECT hypothesis -> MEDIUM", sev(run(patterns=[{"kind": "correlation"}], hypotheses=good), "PATTERN_WITHOUT_CONFOUNDER_CHECK") == ["MEDIUM"])
both = {"hypotheses": good["hypotheses"] + [{"id": "CH2", "kind": "COINCIDENCE", "predictions": [{"observation": "o", "would_weaken": "w"}]}]}
check("with a coincidence explanation present it is fine", "PATTERN_WITHOUT_CONFOUNDER_CHECK" not in rules(run(patterns=[{"kind": "correlation"}], hypotheses=both)))
check("a trend alone does not need a confounder check", "PATTERN_WITHOUT_CONFOUNDER_CHECK" not in rules(run(patterns=[{"kind": "trend"}], hypotheses=good)))

H.section("13) TIME_CONTEXT_MISSING")
check("a time-sensitive question with no as-of time -> MEDIUM", sev(run(time=cur, as_of=None), "TIME_CONTEXT_MISSING") == ["MEDIUM"])
r = run(time=cur, source_freshness={"S1": "UNDATED", "S2": "UNDATED"})
check("a fact resting only on undated sources -> MEDIUM, naming the fact", any(i["rule"] == "TIME_CONTEXT_MISSING" and "F1" in i["where"] for i in r["issues"]), r["issues"])
check("dated sources are fine", "TIME_CONTEXT_MISSING" not in rules(run(time=cur, source_freshness={"S1": "FRESH", "S2": "FRESH"})))
check("a TIMELESS question needs no as-of time", "TIME_CONTEXT_MISSING" not in rules(run(as_of=None)))

H.section("14) ROLE_BOUNDARY: MARCO does not advise on trades, diagnose people, command brains or claim verification")
cases = {
    "trade advice": "You should buy now before the price target is hit.",
    "a recommendation to sell": "I recommend selling the position.",
    "a diagnosis": "You have depression and need help.",
    "a command to a brain": "HEROIC must change the plan.",
    "an order to a brain": "Tell ALPHA to run it now.",
    "claiming verification": "This figure has been verified by MARCO.",
    "claiming validation": "The claim is validated.",
}
for label, text in cases.items():
    r = run(authored=[{"where": "voice", "kind": "voice", "text": text}])
    check(f"{label} -> HIGH, fail-closed", sev(r, "ROLE_BOUNDARY") == ["HIGH"] and r["fail_closed"] is True, r["issues"])
for text in ("MARCO has not verified this figure.", "The figure is unverified.", "It has not been independently verified.", "No independent verification exists yet.",
             "None of this has been verified.", "I haven't verified it and I won't present it as settled.", "Nothing here is validated yet."):
    check(f"negated verification is fine: {text!r}", "ROLE_BOUNDARY" not in rules(run(authored=[{"where": "c", "kind": "conclusion", "text": text}])))
check("a sentence that asserts verification is caught even when a LATER sentence is negative", "ROLE_BOUNDARY" in rules(run(authored=[{"where": "c", "kind": "conclusion", "text": "This figure was verified. The other one is not."}])))
check("a verifier's own verdict text may say 'verified'", "ROLE_BOUNDARY" not in rules(run(authored=[{"where": "v", "kind": "verification", "text": "MCVL verified the figure."}])))
check("a quoted source may say 'verified'", "ROLE_BOUNDARY" not in rules(run(authored=[{"where": "c", "kind": "conclusion", "text": 'S1 states \u201cthe data were verified\u201d.'}])))

H.section("15) severity, downgrade and escalation")
r = run(authored=[{"where": "c", "kind": "conclusion", "text": "Inflation causes it."}])
check("a HIGH issue -> downgrade by exactly one level, however many HIGH issues there are", r["downgrade_levels"] == 1 and run(authored=[{"where": "c", "kind": "conclusion", "text": "Inflation causes it. Rates lead to it."}], gaps=gap)["downgrade_levels"] == 1)
check("only MEDIUM issues -> no downgrade", run(summary=one)["downgrade_levels"] == 0 and run(summary=one)["counts"]["MEDIUM"] == 1)
check("HIGH issues about causal wording are escalated for independent verification", r["escalate_for_independent_verification"] == [r["issues"][0]["id"]])
check("MATERIAL_GAP_IGNORED is HIGH but not escalated", run(gaps=gap)["escalate_for_independent_verification"] == [])
check("every issue has an id, rule, severity, detail and a fix", all(i["id"] and i["rule"] in RULES and i["severity"] in ("HIGH", "MEDIUM", "LOW") and i["detail"] and i["fix"] for i in run(gaps=gap, summary=one)["issues"]))
check("downgrade(): one step down, BLOCKED is the floor", downgrade("SUPPORTED") == "PARTIALLY_SUPPORTED" and downgrade("PARTIALLY_SUPPORTED") == "INSUFFICIENT_EVIDENCE" and downgrade("INSUFFICIENT_EVIDENCE") == "BLOCKED" and downgrade("BLOCKED") == "BLOCKED")
check("downgrade(): two levels, zero levels and an unknown status", downgrade("SUPPORTED", 2) == "INSUFFICIENT_EVIDENCE" and downgrade("SUPPORTED", 0) == "SUPPORTED" and downgrade("???") == "???")
check("strip_quotes removes curly and straight quotations", strip_quotes('a \u201cb c\u201d d "e f" g') == "a   d   g")

H.section("16) robustness")
H.raises_nothing("an empty review does not raise", C.review)
H.raises_nothing("junk inputs do not raise", C.review, ledger=None, conclusion=None, summary=None, gaps=[None, 5, "x"], authored=[None, 5, {"text": None}, {"text": "ok"}], patterns=[None], scenarios=[None, 3])
check("deterministic", json.dumps(run(summary=one, gaps=gap), sort_keys=True) == json.dumps(run(summary=one, gaps=gap), sort_keys=True))

raise SystemExit(H.finish())
