"""MARCO engine suite: verification adapter. Run from anywhere: python MARCO/tests/test_verification.py"""
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _harness import Harness  # noqa: E402

from MARCO.engine.ledger import EpistemicLedger, evidence_quality  # noqa: E402
from MARCO.engine.verification import MAX_REGISTRY, VerificationAdapter, VerificationError  # noqa: E402

H = Harness("verification")
check = H.check
FIXED = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
GROUPS = {"S1": "G1", "S2": "G2", "S3": "G1", "S4": "G3", "S5": "G4"}
INFO = {"S1": {"reliability": "OFFICIAL"}, "S2": {"reliability": "GENERAL"}, "S3": {"reliability": "UNKNOWN"}, "S4": {"reliability": "GENERAL"}, "S5": {"reliability": "GENERAL"}}


def refuses(label, fn, *a, **k):
    try:
        fn(*a, **k)
    except VerificationError:
        H.check(label, True)
        return
    except Exception as exc:  # noqa: BLE001
        H.check(label, False, f"raised {type(exc).__name__}: {exc}")
        return
    H.check(label, False, "was accepted")


def make_ledger():
    L = EpistemicLedger(clock=lambda: FIXED)
    for i in range(1, 6):
        L.add_evidence({"id": f"E{i}", "source_id": f"S{i}", "text": f"Source {i} says something about inflation figures."}, evidence_quality("GENERAL", 0.8, "FRESH"))
    L.add_fact("Source S1 reports a figure.", ["E1"], "as reported by S1")                  # F1: one group (G1)
    L.add_fact("Sources S1 and S2 report a figure.", ["E1", "E2"], "as reported by S1 and S2")   # F2: two groups
    L.add_fact("Source S3 reports a figure.", ["E3"], "as reported by S3")                  # F3: unknown reliability, one group
    return L


def adapter():
    return VerificationAdapter(clock=lambda: FIXED)


def build(L, **kw):
    base = dict(analysis_id="A1", sensitivity="TIMELESS", domains=["economics"], intents=["EXPLAIN"], groups=GROUPS, source_info=INFO)
    base.update(kw)
    return adapter().build_requests(L, **base)


def by_claim(reqs):
    return {r["claim_id"]: r for r in reqs}


H.section("1) which claims get a request, and why")
L = make_ledger()
reqs = by_claim(build(L))
check("a fact on one independence group -> SINGLE_SOURCE", reqs["F1"]["reasons"] == ["SINGLE_SOURCE"], reqs.get("F1"))
check("a fact on two groups needs nothing (TIMELESS)", "F2" not in reqs)
check("a fact on an UNKNOWN-reliability source -> SINGLE_SOURCE and LOW_RELIABILITY", reqs["F3"]["reasons"] == ["SINGLE_SOURCE", "LOW_RELIABILITY"], reqs.get("F3"))
check("MEDIUM priority when there is no contradiction or high impact", {r["priority"] for r in reqs.values()} == {"MEDIUM"})
cur = by_claim(build(L, sensitivity="CURRENT"))
check("a CURRENT question adds TIME_SENSITIVE to every fact, including the two-group one", "TIME_SENSITIVE" in cur["F1"]["reasons"] and cur["F2"]["reasons"] == ["TIME_SENSITIVE"], {k: v["reasons"] for k, v in cur.items()})
check("the time check names the as-of time", "2026-12-01" in cur["F2"]["requested_checks"][0])
fut = by_claim(build(L, sensitivity="FUTURE"))
check("a FUTURE question is time-sensitive too", "TIME_SENSITIVE" in fut["F2"]["reasons"])

H.section("2) contradictions are HIGH priority")
L = make_ledger()
c = L.add_contradiction(["E4", "E5"], "2.1% vs 3.4%")
reqs = by_claim(build(L))
check("an open material contradiction -> CONTRADICTION, HIGH", reqs[c.id]["reasons"] == ["CONTRADICTION"] and reqs[c.id]["priority"] == "HIGH")
check("it lists the conflicting evidence and their sources", reqs[c.id]["evidence_refs"] == ["E4", "E5"] and reqs[c.id]["sources"] == ["S4", "S5"])
check("HIGH priority requests are listed first", build(L)[0]["claim_id"] == c.id)
L2 = make_ledger(); c2 = L2.add_contradiction(["E4", "E5"], "x", material=False)
check("a non-material contradiction gets no request", c2.id not in by_claim(build(L2)))
L3 = make_ledger(); c3 = L3.add_contradiction(["E4", "E5"], "x"); L3.resolve_contradiction(c3.id, "MCVL", "different periods")
check("a resolved contradiction gets no request", c3.id not in by_claim(build(L3)))

H.section("3) high-impact decisions")
check("finance + a decision question counts as high impact", by_claim(build(make_ledger(), domains=["finance"], intents=["EVALUATE"]))["F1"]["priority"] == "HIGH")
check("...and adds HIGH_IMPACT to the reasons", "HIGH_IMPACT" in by_claim(build(make_ledger(), domains=["finance"], intents=["EVALUATE"]))["F1"]["reasons"])
check("finance without a decision is not high impact", by_claim(build(make_ledger(), domains=["finance"], intents=["EXPLAIN"]))["F1"]["priority"] == "MEDIUM")
check("high impact with nothing else to check adds no request", "F2" not in by_claim(build(make_ledger(), domains=["finance"], intents=["EVALUATE"])))
check("an explicit high_impact flag overrides the guess", by_claim(build(make_ledger(), high_impact=True))["F1"]["priority"] == "HIGH" and by_claim(build(make_ledger(), domains=["finance"], intents=["EVALUATE"], high_impact=False))["F1"]["priority"] == "MEDIUM")
check("health and law are high-impact domains too", all(by_claim(build(make_ledger(), domains=[d], intents=["EVALUATE"]))["F1"]["priority"] == "HIGH" for d in ("health", "law")))

H.section("4) hypotheses: only those with some support, and only causal ones")
L = make_ledger()
h1 = L.add_hypothesis("A contributes to B", ["B follows A"], evidence_refs=["E1"], meta={"kind": "DIRECT", "scaffold_id": "CH1"})
h2 = L.add_hypothesis("C contributes to D", ["D follows C"], meta={"kind": "DIRECT", "scaffold_id": "CH2"})
h3 = L.add_hypothesis("The association is chance", ["no replication"], meta={"kind": "COINCIDENCE", "scaffold_id": "CH3"})
tiers = {h1.id: "SUPPORTED_WEAK", h2.id: "UNTESTED", h3.id: "SUPPORTED_WEAK"}
reqs = by_claim(build(L, hypothesis_tiers=tiers))
check("a causal hypothesis with weak support -> CAUSAL_CLAIM", reqs[h1.id]["reasons"] == ["CAUSAL_CLAIM"])
check("an UNTESTED hypothesis has nothing to verify", h2.id not in reqs)
check("a non-causal (coincidence) hypothesis is not sent as a causal claim", h3.id not in reqs)
check("a CONTESTED causal hypothesis is sent", h2.id in by_claim(build(L, hypothesis_tiers={h2.id: "CONTESTED"})))
L = make_ledger(); s = L.add_scenario("s", ["a"], "1y"); u = L.add_unknown("u"); un = L.add_uncertainty("x")
check("scenarios, unknowns and uncertainties are never sent", not ({s.id, u.id, un.id} & set(by_claim(build(L)))))
L = make_ledger(); i = L.add_inference("S1 and S3 report different figures", ["E1", "E3"], "two sources")
check("an inference on two sources of the SAME group is SINGLE_SOURCE; the official source keeps it from LOW_RELIABILITY", by_claim(build(L))[i.id]["reasons"] == ["SINGLE_SOURCE"], by_claim(build(L)).get(i.id))
L = make_ledger(); hh = L.add_hypothesis("A leads to B", ["B follows A"]); ii = L.add_inference("The evidence does not separate the explanations.", [hh.id], "nothing was analysed")
check("an inference that rests on NO source gets no request (nothing to corroborate)", ii.id not in by_claim(build(L)))
L = make_ledger(); i = L.add_inference("S1 alone", ["F1"], "from the fact")
check("an inference built on a one-group fact -> SINGLE_SOURCE", by_claim(build(L))[i.id]["reasons"] == ["SINGLE_SOURCE"])

H.section("5) every request is complete and addressed to a verifier, not to MARCO")
reqs = build(make_ledger(), sensitivity="CURRENT")
check("ids are VR1.. in order", [r["id"] for r in reqs] == [f"VR{i}" for i in range(1, len(reqs) + 1)])
check("every request names the capability and suggested verifiers (COGNITIVE, MCVL)", all(r["verifier_capability"] == "verification" and r["suggested_verifiers"] == ["COGNITIVE", "MCVL"] for r in reqs))
check("MARCO is never a suggested verifier", all("MARCO" not in r["suggested_verifiers"] for r in reqs))
check("every request has one concrete check per reason", all(len(r["requested_checks"]) == len(r["reasons"]) and all(r["requested_checks"]) for r in reqs))
check("every request starts PENDING with no result and the as-of time", all(r["status"] == "PENDING" and r["result"] is None and r["created"].startswith("2026-12-01") for r in reqs))
check("the analysis id is carried", all(r["analysis_id"] == "A1" for r in reqs))
check("JSON-serialisable", bool(json.dumps(reqs)))
big = EpistemicLedger()
for i in range(1, 41):
    big.add_evidence({"id": f"E{i}", "source_id": f"X{i}", "text": f"evidence {i}"}, evidence_quality("GENERAL", 1, "FRESH"))
    big.add_fact(f"Source X{i} reports a figure", [f"E{i}"], "as reported")
check("at most 25 requests per analysis", len(adapter().build_requests(big, analysis_id="A", groups={f"X{i}": f"G{i}" for i in range(1, 41)})) == 25)

H.section("6) recording a verifier's verdict")
A = adapter()
L = make_ledger()
c = L.add_contradiction(["E4", "E5"], "2.1% vs 3.4%")
reqs = A.build_requests(L, analysis_id="A1", sensitivity="TIMELESS", domains=["economics"], intents=["EXPLAIN"], groups=GROUPS, source_info=INFO)
A.register(reqs)
rid_f1 = next(r["id"] for r in reqs if r["claim_id"] == "F1")
rid_c = next(r["id"] for r in reqs if r["claim_id"] == c.id)
check("registered requests are pending and listed", len(A.pending("A1")) == len(reqs) and A.pending("OTHER") == [])
refuses("an unknown request is refused", A.record_result, "VR999", "MCVL", "CONFIRMED", "x", L)
for who in ("MARCO", "marco_brain", "self", "", None):
    refuses(f"verifier {who!r} is refused", A.record_result, rid_f1, who, "CONFIRMED", "x", L)
refuses("a bad verdict is refused", A.record_result, rid_f1, "MCVL", "PROBABLY", "x", L)
check("refusals leave the request PENDING and the claim untouched", A.get(rid_f1)["status"] == "PENDING" and L.get("F1").status == "ASSERTED")

out = A.record_result(rid_f1, "MCVL", "CONFIRMED", "matches the published release", L)
check("CONFIRMED -> request CONFIRMED_BY_VERIFIER, ledger claim updated, record issued", out["request"]["status"] == "CONFIRMED_BY_VERIFIER" and L.get("F1").status == "CONFIRMED_BY_VERIFIER" and out["ledger_effect"]["record"].startswith("EV"))
check("the result records who, what and when", out["request"]["result"]["verifier"] == "MCVL" and out["request"]["result"]["at"] == FIXED.isoformat() and "published release" in out["request"]["result"]["basis"])
refuses("a second verdict on the same request is refused", A.record_result, rid_f1, "MCVL", "REFUTED", "x", L)
out = A.record_result(rid_c, "COGNITIVE", "CONFIRMED", "the two figures describe different months", L)
check("a verdict on a contradiction RESOLVES it, by the verifier", L.get(c.id).status == "RESOLVED" and L.get(c.id).verification["by"] == "COGNITIVE" and out["request"]["status"] == "RESOLVED")
check("the ledger is still consistent after all of that", L.validate() == [], L.validate())

A2 = adapter(); L2 = make_ledger(); c2 = L2.add_contradiction(["E4", "E5"], "x")
r2 = A2.build_requests(L2, analysis_id="A", groups=GROUPS, source_info=INFO)
A2.register(r2)
rc = next(r["id"] for r in r2 if r["claim_id"] == c2.id)
out = A2.record_result(rc, "MCVL", "INCONCLUSIVE", "cannot tell", L2)
check("INCONCLUSIVE leaves a contradiction OPEN", L2.get(c2.id).status == "OPEN" and out["request"]["status"] == "INCONCLUSIVE")
rf3 = next(r["id"] for r in r2 if r["claim_id"] == "F3")
out = A2.record_result(rf3, "OWNER", "REFUTED", "the source was retracted", L2)
check("REFUTED -> the fact is REFUTED in the ledger", L2.get("F3").status == "REFUTED" and out["request"]["status"] == "REFUTED")

A3 = adapter(); L3 = make_ledger(); h = L3.add_hypothesis("A contributes to B", ["B follows A"], evidence_refs=["E1"], meta={"kind": "DIRECT"})
r3 = A3.build_requests(L3, analysis_id="A", groups=GROUPS, source_info=INFO, hypothesis_tiers={h.id: "SUPPORTED_WEAK"})
A3.register(r3)
rh = next(r["id"] for r in r3 if r["claim_id"] == h.id)
out = A3.record_result(rh, "MCVL", "CONFIRMED", "replicated in an independent sample", L3)
check("CONFIRMED on a hypothesis request PROMOTES it to a FACT (through the ledger)", out["ledger_effect"]["promoted_to"] and L3.get(h.id).status == "PROMOTED" and L3.get(out["ledger_effect"]["promoted_to"]).label == "FACT")

A4 = adapter(); L4 = make_ledger(); r4 = A4.build_requests(L4, analysis_id="A", groups=GROUPS, source_info=INFO)
A4.register(r4)
out = A4.record_result(r4[0]["id"], "OWNER", "CONFIRMED", "ok")
check("without a ledger the request is still updated and ledger_effect is None", out["ledger_effect"] is None and A4.get(r4[0]["id"])["status"] == "CONFIRMED_BY_VERIFIER")
A5 = adapter(); r5 = A5.build_requests(make_ledger(), analysis_id="A", groups=GROUPS, source_info=INFO); A5.register(r5)
refuses("a claim that is not in the ledger is refused", A5.record_result, r5[0]["id"], "MCVL", "CONFIRMED", "x", EpistemicLedger())

H.section("7) the registry is bounded and keeps pending work")
A6 = adapter()
A6.register([{"id": f"VR{i}", "status": "PENDING", "priority": "MEDIUM", "analysis_id": "A"} for i in range(1, 51)])
A6.register([{"id": f"VX{i}", "status": "CONFIRMED_BY_VERIFIER", "priority": "MEDIUM", "analysis_id": "A"} for i in range(1, MAX_REGISTRY + 1)])
check("the registry never exceeds its bound", A6.summary()["registered"] <= MAX_REGISTRY)
check("pending requests are kept in preference to finished ones", len(A6.pending()) == 50)
check("junk entries are ignored", A6.register([None, 5, {"no": "id"}, "x"]) == 0)
check("the summary counts by status and priority", A6.summary()["pending_by_priority"] == {"MEDIUM": 50})

raise SystemExit(H.finish())
