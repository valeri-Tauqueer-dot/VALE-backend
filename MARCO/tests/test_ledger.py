"""MARCO engine suite: epistemic ledger. Run from anywhere: python MARCO/tests/test_ledger.py"""
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _harness import Harness  # noqa: E402

from MARCO.engine.ledger import MAX_CLAIMS, EpistemicLedger, LedgerError, evidence_quality, is_marco  # noqa: E402

H = Harness("ledger")
check = H.check
FIXED = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def refuses(label, fn, *a, **k):
    try:
        fn(*a, **k)
    except LedgerError as exc:
        H.check(label, True)
        return str(exc)
    except Exception as exc:  # any other exception type is a bug
        H.check(label, False, f"raised {type(exc).__name__}: {exc}")
        return None
    H.check(label, False, "was accepted")
    return None


def make():
    ledger = EpistemicLedger(clock=lambda: FIXED)
    for i, text in enumerate(["Euro area inflation was 2.1% in March.", "Inflation in the euro area was 3.4% in March.", "Core inflation excluding energy was lower."], 1):
        ledger.add_evidence({"id": f"E{i}", "source_id": f"S{i}", "text": text}, evidence_quality("GENERAL", 0.8, "FRESH"))
    return ledger


H.section("1) the quality score is a documented rubric, never a probability")
q = evidence_quality("OFFICIAL", 1.0, "FRESH")
check("OFFICIAL x relevance 1 x FRESH = 0.9", q["score"] == 0.9, q)
check("it says it is not a probability", "NOT a probability" in q["basis"])
check("components are exposed", q["components"]["reliability_weight"] == 0.9 and q["components"]["freshness_factor"] == 1.0)
check("STALE and UNDATED weigh less than FRESH", evidence_quality("GENERAL", 1, "STALE")["score"] < evidence_quality("GENERAL", 1, "FRESH")["score"]
      and evidence_quality("GENERAL", 1, "UNDATED")["score"] < evidence_quality("GENERAL", 1, "ACCEPTABLE")["score"])
check("UNDATED matters less for a HISTORICAL question", evidence_quality("GENERAL", 1, "UNDATED", "HISTORICAL")["score"] > evidence_quality("GENERAL", 1, "UNDATED", "CURRENT")["score"])
check("relevance is clamped; garbage relevance is 0", evidence_quality("GENERAL", 5, "FRESH")["score"] == 0.5 and evidence_quality("GENERAL", "x", "FRESH")["score"] == 0.0)
check("an unknown class falls back to the UNKNOWN weight", evidence_quality("???", 1, "FRESH")["score"] == 0.3)

H.section("2) evidence")
L = make()
e = L.get("E1")
check("evidence keeps its own id, source, text; label EVIDENCE", e.label == "EVIDENCE" and e.source_id == "S1" and e.statement.startswith("Euro area"))
check("the score is attached WITH its basis", e.confidence == 0.4 and "NOT a probability" in e.confidence_basis)
refuses("duplicate evidence id refused", L.add_evidence, {"id": "E1", "text": "again"})
refuses("an id that does not start with E refused", L.add_evidence, {"id": "X1", "text": "x"})
refuses("evidence with no text refused", L.add_evidence, {"id": "E9", "text": "  "})
long = EpistemicLedger()
long.add_evidence({"id": "E1", "text": "w " * 1000})
check("a very long statement is bounded", len(long.get("E1").statement) <= 600 and long.get("E1").statement.endswith("..."))

H.section("3) FACT: evidence, context, no open contradiction")
refuses("no evidence refs refused", L.add_fact, "x", [], "ctx")
refuses("unknown evidence ref refused", L.add_fact, "x", ["E99"], "ctx")
refuses("a missing context refused", L.add_fact, "x", ["E1"], "  ")
refuses("an empty statement refused", L.add_fact, " ", ["E1"], "ctx")
h = L.add_hypothesis("A causes B", ["B moves after A"])
refuses("a FACT cannot cite a HYPOTHESIS as its evidence", L.add_fact, "x", [h.id], "ctx")
f = L.add_fact("Source S1 states euro area inflation was 2.1% in March.", ["E1"], "as reported by S1 for March")
check("a valid FACT: label, id, evidence, context", f.label == "FACT" and f.id == "F1" and f.evidence_refs == ["E1"] and f.context)
c = L.add_contradiction(["E1", "E2"], "2.1% vs 3.4% for the same month")
check("a contradiction starts OPEN", c.status == "OPEN" and c in L.open_contradictions())
msg = refuses("a FACT on contested evidence is refused while the contradiction is open", L.add_fact, "y", ["E2"], "ctx")
check("the refusal names the evidence", msg and "E2" in msg, msg)
refuses("only a non-MARCO party may resolve it (MARCO refused)", L.resolve_contradiction, c.id, "MARCO", "I looked")
refuses("resolution needs a basis", L.resolve_contradiction, c.id, "MCVL", " ")
L.resolve_contradiction(c.id, "MCVL", "different periods: one is the flash estimate")
check("resolved by MCVL, with who and why recorded", L.get(c.id).status == "RESOLVED" and L.get(c.id).verification["by"] == "MCVL")
check("a FACT on that evidence is now allowed", L.add_fact("y", ["E2"], "ctx").label == "FACT")

H.section("4) INFERENCE: premises, a rule, and conditionality")
refuses("no premises refused", L.add_inference, "x", [], "rule")
refuses("no rule refused", L.add_inference, "x", ["E1"], "  ")
k = L.add_unknown("the survey period is not stated", material=True)
refuses("an UNKNOWN cannot be a premise", L.add_inference, "x", [k.id], "rule")
i1 = L.add_inference("S1 and S2 report different March figures", ["E1", "E2"], "two sources give different values for one statistic")
check("an inference from evidence is ASSERTED, not conditional", i1.status == "ASSERTED" and i1.conditional_on == [])
i2 = L.add_inference("If A causes B then B should follow A", [h.id], "implication of the hypothesis")
check("an inference on a hypothesis is automatically CONDITIONAL on it", i2.conditional_on == [h.id] and i2.status == "CONDITIONAL", i2.to_dict())
i3 = L.add_inference("a further step", [i2.id, "E3"], "chained")
check("conditionality is inherited through a chain", h.id in i3.conditional_on, i3.conditional_on)
refuses("conditional_on may only name hypotheses", L.add_inference, "x", ["E1"], "rule", conditional_on=["E2"])

H.section("5) HYPOTHESIS and SCENARIO carry no confidence or probability")
refuses("a hypothesis with no prediction refused", L.add_hypothesis, "x", [])
refuses("a hypothesis whose predictions are blank refused", L.add_hypothesis, "x", ["", "  "])
refuses("a hypothesis with a confidence refused", L.add_hypothesis, "x", ["p"], confidence=0.7)
h2 = L.add_hypothesis("B causes A", [{"observation": "A moves after B", "would_weaken": "A moves first"}, "B leads A"])
check("hypothesis: UNTESTED, no confidence, predictions normalised", h2.status == "UNTESTED" and h2.confidence is None and len(h2.predictions) == 2 and h2.predictions[1] == {"observation": "B leads A"})
refuses("a scenario with no assumptions refused", L.add_scenario, "x", [], "12 months")
refuses("a scenario with no horizon refused", L.add_scenario, "x", ["a"], " ")
refuses("a scenario with ANY probability refused (even 0.0)", L.add_scenario, "x", ["a"], "12 months", probability=0.0)
s = L.add_scenario("If rates rise, borrowing falls", ["rates rise"], "next 12 months", triggers=["a rate decision"], indicators=["loan volumes"])
check("scenario: CONDITIONAL, no confidence, assumptions + horizon kept", s.status == "CONDITIONAL" and s.confidence is None and s.assumptions == ["rates rise"] and s.horizon == "next 12 months")
refuses("an uncertainty with confidence refused", L.add_uncertainty, "x", confidence=0.3)
refuses("an unknown with confidence refused", L.add_unknown, "x", confidence=0.3)
check("uncertainty and unknown carry no confidence", L.add_uncertainty("figures may be revised", material=False).confidence is None and k.confidence is None)
refuses("a contradiction needs two items", L.add_contradiction, ["E1"], "x")
refuses("a contradiction on unknown ids refused", L.add_contradiction, ["E1", "E99"], "x")

H.section("6) promotion happens ONLY through an independent verifier")
for who in ("MARCO", "marco", "marco_brain", "MARCO-Self-Critic", "verifier:MARCO", "self", "", None):
    refuses(f"verifier {who!r} is refused", L.apply_verification, h2.id, who, "CONFIRMED", "x")
check("is_marco: a person called Marco Rossi is not MARCO; MCVL is not MARCO", not is_marco("Marco Rossi") and not is_marco("MCVL") and is_marco("MARCO"))
refuses("an unknown verdict refused", L.apply_verification, h2.id, "MCVL", "PROBABLY", "x")
refuses("a SCENARIO can never be promoted", L.apply_verification, s.id, "MCVL", "CONFIRMED", "x")
refuses("an UNKNOWN is not verified this way", L.apply_verification, k.id, "MCVL", "CONFIRMED", "x")
refuses("EVIDENCE is not verified this way", L.apply_verification, "E1", "MCVL", "CONFIRMED", "x")
refuses("an unknown claim id refused", L.apply_verification, "H99", "MCVL", "CONFIRMED", "x")

before = len(L.claims("FACT"))
res = L.apply_verification(h2.id, "MCVL", "CONFIRMED", "checked against the primary dataset")
promoted = L.get(res["promoted_to"])
check("CONFIRMED hypothesis -> new FACT with promoted_from", promoted.label == "FACT" and promoted.promoted_from == h2.id and len(L.claims("FACT")) == before + 1)
check("the hypothesis is marked PROMOTED", L.get(h2.id).status == "PROMOTED")
check("the FACT cites the verifier's record as evidence", res["record"] in promoted.evidence_refs and L.get(res["record"]).origin == "verifier:MCVL")
check("the FACT states who confirmed it", "MCVL" in promoted.context and promoted.verification["verifier"] == "MCVL")
check("the verification time comes from the injected clock", promoted.verification["at"] == FIXED.isoformat())

res = L.apply_verification(h.id, "COGNITIVE", "REFUTED", "contradicted by the central bank series")
check("REFUTED -> status REFUTED and no FACT created", L.get(h.id).status == "REFUTED" and res["promoted_to"] is None)
h3 = L.add_hypothesis("C causes D", ["D follows C"])
res = L.apply_verification(h3.id, "MCVL", "INCONCLUSIVE", "data too sparse")
check("INCONCLUSIVE -> status INCONCLUSIVE and no FACT", L.get(h3.id).status == "INCONCLUSIVE" and res["promoted_to"] is None)
f2 = L.add_fact("Source S3 states core inflation was lower.", ["E3"], "as reported by S3")
res = L.apply_verification(f2.id, "OWNER", "CONFIRMED", "matches the published release")
check("CONFIRMED FACT: status + record, stays a FACT", L.get(f2.id).status == "CONFIRMED_BY_VERIFIER" and L.get(f2.id).label == "FACT" and res["promoted_to"] is None)

M = make()
hh = M.add_hypothesis("A causes B", ["B follows A"], evidence_refs=["E1"])
M.add_contradiction(["E1", "E2"], "disagree")
res = M.apply_verification(hh.id, "MCVL", "CONFIRMED", "ok")
check("CONFIRMED but an open contradiction touches its evidence -> verdict kept, NOT promoted", res["promoted_to"] is None and "promotion_blocked" in res and M.get(hh.id).status == "CONFIRMED_BY_VERIFIER", res)

H.section("7) validate() catches tampering")
check("a well-formed ledger has no violations", L.validate() == [] and M.validate() == [], (L.validate(), M.validate()))
T = make()
fa = T.add_fact("x", ["E1"], "ctx")
hy = T.add_hypothesis("h", ["p"])
sc = T.add_scenario("sc", ["a"], "1 year")
inf = T.add_inference("i", [hy.id], "r")
un = T.add_unknown("u")
rules = lambda: {v["rule"] for v in T.validate()}  # noqa: E731

fa.evidence_refs = []
check("FACT_NEEDS_EVIDENCE", "FACT_NEEDS_EVIDENCE" in rules()); fa.evidence_refs = ["E1"]
fa.context = ""
check("FACT_NEEDS_CONTEXT", "FACT_NEEDS_CONTEXT" in rules()); fa.context = "ctx"
fa.evidence_refs = [hy.id]
check("FACT_BAD_REFERENCE", "FACT_BAD_REFERENCE" in rules()); fa.evidence_refs = ["E1"]
hy.confidence = 0.8
check("NO_CONFIDENCE_ALLOWED + BARE_NUMBER", {"NO_CONFIDENCE_ALLOWED", "BARE_NUMBER"} <= rules()); hy.confidence = None
hy.predictions = []
check("HYPOTHESIS_UNTESTABLE", "HYPOTHESIS_UNTESTABLE" in rules()); hy.predictions = [{"observation": "p"}]
hy.status = "PROVEN"
check("HYPOTHESIS_PROVEN", "HYPOTHESIS_PROVEN" in rules()); hy.status = "UNTESTED"
hy.status = "PROMOTED"
check("HYPOTHESIS_PROMOTED_WITHOUT_VERIFIER", "HYPOTHESIS_PROMOTED_WITHOUT_VERIFIER" in rules()); hy.status = "UNTESTED"
sc.meta["probability"] = 0.3
check("SCENARIO_WITH_PROBABILITY", "SCENARIO_WITH_PROBABILITY" in rules()); sc.meta.pop("probability")
sc.status = "PROMOTED"
check("SCENARIO_PROMOTED", "SCENARIO_PROMOTED" in rules()); sc.status = "CONDITIONAL"
sc.assumptions = []
check("SCENARIO_NEEDS_ASSUMPTIONS", "SCENARIO_NEEDS_ASSUMPTIONS" in rules()); sc.assumptions = ["a"]
inf.conditional_on = []
check("INFERENCE_NOT_CONDITIONAL", "INFERENCE_NOT_CONDITIONAL" in rules()); inf.conditional_on = [hy.id]
fa.status = "CONFIRMED_BY_VERIFIER"
check("VERIFIED_WITHOUT_RECORD", "VERIFIED_WITHOUT_RECORD" in rules())
fa.verification = {"verifier": "MARCO", "verdict": "CONFIRMED"}
check("VERIFIER_IS_MARCO", "VERIFIER_IS_MARCO" in rules()); fa.status = "ASSERTED"; fa.verification = None
cc = T.add_contradiction(["E1", "E2"], "x")
check("FACT_IN_OPEN_CONTRADICTION", "FACT_IN_OPEN_CONTRADICTION" in rules()); cc.status = "RESOLVED"; cc.verification = {"by": "MCVL"}
cc.verification = {"by": "MARCO"}
check("CONTRADICTION_RESOLVED_BY_MARCO", "CONTRADICTION_RESOLVED_BY_MARCO" in rules()); cc.verification = {"by": "MCVL"}
fa.confidence, fa.confidence_basis = 7.0, "rubric"
check("CONFIDENCE_RANGE", "CONFIDENCE_RANGE" in rules()); fa.confidence = None
un.label = "MAYBE"
check("UNKNOWN_LABEL", "UNKNOWN_LABEL" in rules()); un.label = "UNKNOWN"
check("all tampering repaired -> clean again", T.validate() == [], T.validate())

H.section("8) bounds, export and determinism")
B = EpistemicLedger()
refused = False
try:
    for i in range(MAX_CLAIMS + 5):
        B.add_unknown(f"gap {i}")
except LedgerError as exc:
    refused = "full" in str(exc)
check("the ledger refuses to grow past its bound", refused and len(B) == MAX_CLAIMS)
d = L.to_dict()
check("to_dict is JSON-serialisable and reports counts + violations", bool(json.dumps(d)) and d["counts"]["EVIDENCE"] >= 3 and d["violations"] == [])
check("claim dicts are compact (no empty fields)", all("premises" not in c or c["premises"] for c in d["claims"]))
check("all eight labels are counted", set(d["counts"]) == {"EVIDENCE", "FACT", "INFERENCE", "HYPOTHESIS", "SCENARIO", "UNCERTAINTY", "CONTRADICTION", "UNKNOWN"})
A, C = make(), make()
for X in (A, C):
    X.add_fact("x", ["E1"], "ctx"); X.add_hypothesis("h", ["p"]); X.add_unknown("u")
check("deterministic with an injected clock", json.dumps(A.to_dict(), sort_keys=True) == json.dumps(C.to_dict(), sort_keys=True))
check("ids are issued per prefix in order", [c.id for c in A.claims("FACT")] == ["F1"] and [c.id for c in A.claims("HYPOTHESIS")] == ["H1"] and [c.id for c in A.claims("UNKNOWN")] == ["K1"])

H.section("9) restoring a stored ledger (verification arrives later)")
R0 = make()
R0.add_fact("Source S3 states a figure.", ["E3"], "as reported by S3")
hh = R0.add_hypothesis("A leads to B", ["B follows A"], evidence_refs=["E3"])
R0.add_scenario("If rates rise, loans fall", ["rates rise"], "12 months", triggers=["a decision"], indicators=["loan volumes"])
R0.add_unknown("the period is not stated", how_to_resolve="ask", material=True)
R0.add_contradiction(["E1", "E2"], "disagree")
stored = json.loads(json.dumps(R0.to_dict()))
R1 = EpistemicLedger.from_dict(stored, clock=lambda: FIXED)
check("a round trip through JSON gives an identical ledger", json.dumps(R1.to_dict(), sort_keys=True) == json.dumps(R0.to_dict(), sort_keys=True))
check("the restored ledger validates clean", R1.validate() == [], R1.validate())
n_before = len(R1)
newf = R1.add_hypothesis("C causes D", ["D follows C"])
check("new ids continue after the restored ones (no collision)", newf.id == "H2" and len(R1) == n_before + 1 and R1.get("H1").statement.startswith("A leads"))
res = R1.apply_verification("H1", "MCVL", "CONFIRMED", "checked later")
check("a verdict can be applied to a restored ledger", res["verdict"] == "CONFIRMED" and res["record"] == "EV1")
R2 = EpistemicLedger.from_dict(json.loads(json.dumps(R1.to_dict())), clock=lambda: FIXED)
res2 = R2.apply_verification("H2", "COGNITIVE", "INCONCLUSIVE", "sparse")
check("a second restore keeps counting verification records", res2["record"] == "EV2")
check("a tampered stored ledger is caught by validate()", (lambda L: (setattr(L.get("F1"), "evidence_refs", []), L.validate())[1])(EpistemicLedger.from_dict(stored)) != [])
check("an empty or missing dict restores to an empty ledger", len(EpistemicLedger.from_dict({})) == 0 and len(EpistemicLedger.from_dict(None)) == 0)
dup = {"claims": [{"id": "E1", "label": "EVIDENCE", "statement": "x"}, {"id": "E1", "label": "EVIDENCE", "statement": "y"}]}
refuses("a stored ledger with duplicate ids is refused", EpistemicLedger.from_dict, dup)

raise SystemExit(H.finish())
