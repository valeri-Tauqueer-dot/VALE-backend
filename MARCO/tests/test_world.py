"""MARCO engine suite: world model. Run from anywhere: python MARCO/tests/test_world.py"""
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _harness import Harness  # noqa: E402

from MARCO.engine.question import QuestionAnalyzer  # noqa: E402
from MARCO.engine.sources import SourceEvaluator  # noqa: E402
from MARCO.engine.world import WorldModel, _mentions  # noqa: E402

H = Harness("world")
check = H.check
W = WorldModel()

ANALYSIS = {
    "entities": [{"text": "inflation", "source": "domain_term"}, {"text": "Federal Reserve", "source": "capitalised"},
                 {"text": "currency values", "source": "relation"}, {"text": "yield curve", "source": "domain_term"}],
    "domains": [{"domain": "economics", "weight": 2.0, "terms": ["inflation", "yield curve"]}],
    "relation": {"kind": "causal", "a": "inflation", "b": "currency values", "direction": "a_to_b"},
    "time": {"sensitivity": "CURRENT"},
}
EVIDENCE = [
    {"id": "E1", "source_id": "S1", "text": "The Federal Reserve said inflation eased to 3.1% in October.", "numbers": [{"unit": "percent", "value": 3.1}]},
    {"id": "E2", "source_id": "S2", "text": "Inflation and currency values moved together after the Federal Reserve decision.", "numbers": []},
    {"id": "E3", "source_id": "S2", "text": "Football results were announced on Sunday.", "numbers": []},
    {"id": "E4", "source_id": "S1", "text": "Wage growth was 4% according to Bureau of Labor Statistics releases.", "numbers": [{"unit": "percent", "value": 4.0}]},
    {"id": "E5", "source_id": "S3", "text": "Bureau of Labor Statistics data show prices rose 2% over the year.", "numbers": [{"unit": "percent", "value": 2.0}]},
]
SOURCES = [{"id": "S1", "freshness": {"class": "FRESH"}}, {"id": "S2", "freshness": {"class": "UNDATED"}}, {"id": "S3", "freshness": {"class": "STALE"}}]

H.section("1) entities: from the question first, then discovered in the evidence")
m = W.build(ANALYSIS, EVIDENCE, SOURCES)
E = {e["name"]: e for e in m["entities"]}
check("question entities come first, with ids N1.. and the right kind", m["entities"][0]["name"] == "inflation" and m["entities"][0]["id"] == "N1" and E["Federal Reserve"]["kind"] == "NAMED" and E["inflation"]["kind"] == "CONCEPT")
check("the domain of a term is carried over", E["inflation"]["domains"] == ["economics"])
check("each entity lists the evidence that mentions it", E["inflation"]["evidence"] == ["E1", "E2"] and E["Federal Reserve"]["evidence"] == ["E1", "E2"], E["inflation"])
check("a multi-word concept is found as a phrase", E["currency values"]["evidence"] == ["E2"])
check("an entity with no evidence is marked unsupported", E["yield curve"]["supported"] is False and E["yield curve"]["mentions"] == 0)
check("a name appearing in 2+ evidence items is DISCOVERED and labelled as from the evidence",
      "Bureau of Labor Statistics" in E and E["Bureau of Labor Statistics"]["origin"].startswith("evidence"), list(E))
check("a name in only one evidence item is NOT discovered", "Football" not in E and "Sunday" not in E)
check("known and missing lists are right", "currency values" in m["known"] and m["missing"] == ["yield curve"], (m["known"], m["missing"]))

H.section("2) relations: co-occurrence is never causal")
rel = m["relations"]
co = [r for r in rel if r["kind"] == "CO_OCCURRENCE"]
check("inflation and Federal Reserve share two sentences -> CO_OCCURRENCE with count 2", any({r["a_name"], r["b_name"]} == {"inflation", "Federal Reserve"} and r["count"] == 2 for r in co), co)
check("every co-occurrence says it is not a causal relationship", all("not a causal" in r["note"] for r in co))
check("no relation of any kind is labelled causal by MARCO itself", all(r["kind"] in ("CO_OCCURRENCE", "ASKED") for r in rel))
asked = [r for r in rel if r["kind"] == "ASKED"]
check("the relation the question assumes is ASKED and NOT_ESTABLISHED", len(asked) == 1 and asked[0]["status"] == "NOT_ESTABLISHED" and asked[0]["relation_kind"] == "causal" and "has not established" in asked[0]["note"])

H.section("3) state versus background")
sv = m["state_vs_background"]
check("fresh evidence with a figure is changing STATE", sv["changing_state"] == ["E1", "E4"], sv)
check("a figure from a stale source is 'possibly out of date'", sv["possibly_out_of_date"] == ["E5"])
check("text without a figure is background", set(sv["background"]) == {"E2", "E3"})
timeless = dict(ANALYSIS, time={"sensitivity": "TIMELESS"})
sv2 = W.build(timeless, EVIDENCE, SOURCES)["state_vs_background"]
check("for a TIMELESS question nothing is 'changing state'", sv2["changing_state"] == [] and sv2["possibly_out_of_date"] == [] and len(sv2["background"]) == 5)

H.section("4) honesty about what the model is")
check("always PARTIAL", m["completeness"] == "PARTIAL")
check("the limits say there is no built-in world knowledge and that co-occurrence is not a relationship", any("no built-in world knowledge" in l or "nothing comes from built-in world knowledge" in l for l in m["limits"]) and any("not a causal" in l for l in m["limits"]))
none = W.build(ANALYSIS, [], [])
check("with no evidence every question entity is unsupported, and it says so", all(not e["supported"] for e in none["entities"]) and any("no evidence" in n for n in none["notes"]) and none["relations"][-1]["kind"] == "ASKED" and len(none["relations"]) == 1)
check("with no evidence the missing list is every question entity", len(none["missing"]) == 4)

H.section("5) with the real analyzer and the real source evaluator")
q = "Why did the Federal Reserve raise interest rates when inflation was rising?"
analysis = QuestionAnalyzer().analyze(q).to_dict()
results = [{"title": "Fed raises rates", "url": "https://www.federalreserve.gov/news", "published": "2026-11-29",
            "highlights": ["The Federal Reserve raised interest rates by 0.25% as inflation was rising."]},
           {"title": "Markets", "url": "https://example.com/m", "highlights": ["The Federal Reserve decision on interest rates surprised markets while inflation stayed high."]}]
ev = SourceEvaluator().evaluate(results, analysis["terms"], datetime(2026, 12, 1, tzinfo=timezone.utc), analysis["time"]["sensitivity"])
real = W.build(analysis, ev["evidence"], ev["sources"])
names = {e["name"] for e in real["entities"]}
check("the Federal Reserve is found and supported by both sources", "Federal Reserve" in names and next(e for e in real["entities"] if e["name"] == "Federal Reserve")["mentions"] == 2, names)
check("co-occurrence relations exist and none is causal", any(r["kind"] == "CO_OCCURRENCE" for r in real["relations"]) and all(r["kind"] in ("CO_OCCURRENCE", "ASKED") for r in real["relations"]))

H.section("6) matching, bounds and robustness")
check("whole-phrase match, plural tolerant", _mentions("interest rate", "Interest rates rose.") and _mentions("inflation", "inflationary pressure") is False)
check("all-terms fallback for multi-word names", _mentions("currency values", "the values of the currency fell"))
check("a short name is matched as a whole word ('ai' is not in 'said')", not _mentions("ai", "she said it"))
many = {"entities": [{"text": f"Entity{i}", "source": "capitalised"} for i in range(100)], "domains": [], "time": {}}
check("at most 30 entities", len(W.build(many, [])["entities"]) == 30)
long = {"entities": [{"text": "x" * 200, "source": "capitalised"}, {"text": "ok", "source": "capitalised"}], "domains": [], "time": {}}
check("an over-long name is skipped", [e["name"] for e in W.build(long, [])["entities"]] == ["ok"])
for label, args in (("None analysis", (None,)), ("empty analysis", ({},)), ("junk evidence", (ANALYSIS, [None, 5, "x", {"id": "E1"}, {"text": None}], None)),
                    ("junk sources", (ANALYSIS, EVIDENCE, [None, 5, "x"]))):
    H.raises_nothing(f"{label} does not raise", W.build, *args)
check("JSON-serialisable", bool(json.dumps(m)))
check("deterministic", json.dumps(W.build(ANALYSIS, EVIDENCE, SOURCES), sort_keys=True) == json.dumps(W.build(ANALYSIS, EVIDENCE, SOURCES), sort_keys=True))

raise SystemExit(H.finish())
