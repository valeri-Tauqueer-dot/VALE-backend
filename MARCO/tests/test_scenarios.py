"""MARCO engine suite: scenario / problem / comparison / analogy frameworks. Run: python MARCO/tests/test_scenarios.py"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _harness import Harness  # noqa: E402

from MARCO.engine.ledger import EpistemicLedger  # noqa: E402
from MARCO.engine.scenarios import AnalogyChecklist, ComparisonFramework, NOT_ASSESSED, ProblemStructurer, ScenarioBuilder  # noqa: E402

H = Harness("scenarios")
check = H.check
SB = ScenarioBuilder()
DRIVERS = [
    {"name": "central bank rate", "baseline": "unchanged", "alternative": "raised by 1 point", "stress": "raised by 3 points",
     "indicator": "policy rate announcements", "effect": "borrowing falls", "effect_source": "OWNER"},
    {"name": "energy supply", "alternative": "restricted"},
]


def kinds(out):
    return [s["kind"] for s in out["scenarios"]]


H.section("1) no drivers: MARCO returns a GAP, not invented scenarios")
out = SB.build("oil prices", horizon="next year", domains=["economics"])
check("no scenarios are built", out["scenarios"] == [])
gap = next(g for g in out["gaps"] if g["kind"] == "SCENARIO_DRIVERS_UNSPECIFIED")
check("the gap is MATERIAL, labelled UNKNOWN, and says how to resolve it", gap["material"] is True and gap["label"] == "UNKNOWN" and gap["how_to_resolve"])
check("the gap says MARCO has no built-in knowledge to choose drivers", "no built-in knowledge" in gap["description"])
cats = out["candidate_driver_categories"]
check("generic categories for the domain are offered, labelled as not claims about this question",
      cats and cats[0]["domain"] == "economics" and cats[0]["categories"] and "not a claim" in cats[0]["origin"] and "not claims" in out["note"], cats)
check("junk drivers (None, numbers, blanks) count as no drivers", SB.build("x", horizon="1y", drivers=[None, 5, {}, {"name": ""}, {"name": "  "}])["scenarios"] == [])

H.section("2) a missing horizon is stated, not hidden")
out = SB.build("oil prices", drivers=DRIVERS)
check("a non-material gap records the missing horizon", any(g["kind"] == "SCENARIO_HORIZON_UNSPECIFIED" and not g["material"] for g in out["gaps"]))
check("every scenario then says the horizon was not stated", all(s["horizon"] == "not stated by the question" for s in out["scenarios"]))

H.section("3) scenarios over the drivers that were supplied")
out = SB.build("oil prices", horizon="next 12 months", drivers=DRIVERS, domains=["economics"])
S = out["scenarios"]
check("baseline + alternative + stress for the first driver + alternative for the second", kinds(out) == ["BASELINE", "ALTERNATIVE", "STRESS", "ALTERNATIVE"], kinds(out))
check("ids are SC1..SC4", [s["id"] for s in S] == ["SC1", "SC2", "SC3", "SC4"])
check("the baseline lists every driver's baseline state, and says when it is not specified",
      "central bank rate: unchanged" in S[0]["assumptions"] and any(a.startswith("energy supply: continues as it currently is") for a in S[0]["assumptions"]), S[0]["assumptions"])
check("an alternative states its changed driver AND that the rest stay as in the baseline", S[1]["assumptions"] == ["central bank rate: raised by 1 point", "all other drivers stay as in the baseline"])
check("every scenario has assumptions, a horizon, triggers and indicators", all(s["assumptions"] and s["horizon"] == "next 12 months" and s["triggers"] and s["indicators"] for s in S))
check("the supplied indicator is used; otherwise a default 'published, dated values'", "policy rate announcements" in S[1]["indicators"] and any("published, dated values of energy supply" in i for i in S[3]["indicators"]))
check("EVERY scenario carries probability None and says why", all(s["probability"] is None and "defensible basis" in s["probability_note"] for s in S))
check("a supplied effect is shown only as 'supplied by X; not assessed by MARCO'", "borrowing falls (supplied by OWNER; not assessed by MARCO)" == S[1]["effect_on_subject"])
check("an effect that nobody supplied is 'not assessed', never invented", S[3]["effect_on_subject"] == NOT_ASSESSED and S[0]["effect_on_subject"] == NOT_ASSESSED)
check("scenario statements are conditional wording, not predictions", all("will " not in s["statement"].lower() for s in S))
check("discriminating indicators compare observation with each scenario's assumed state", out["discriminating_indicators"] and all("compare the observed" in d for d in out["discriminating_indicators"]))
check("the basis says conditional possibilities, not predictions", "not predictions" in out["basis"])

H.section("4) incomplete drivers")
out = SB.build("x", horizon="1y", drivers=[{"name": "interest rate"}])
check("a driver with no states: baseline only, and a gap that names the driver", kinds(out) == ["BASELINE"] and any(g["kind"] == "DRIVER_HAS_NO_STATES" and "interest rate" in g["description"] for g in out["gaps"]))
check("no alternative anywhere -> a MATERIAL SCENARIO_ALTERNATIVES_UNSPECIFIED gap", any(g["kind"] == "SCENARIO_ALTERNATIVES_UNSPECIFIED" and g["material"] for g in out["gaps"]))
check("no discriminating indicators with a single scenario", out["discriminating_indicators"] == [])
out = SB.build("x", horizon="1y", drivers=["rates", "demand"])
check("drivers may be plain strings", kinds(out) == ["BASELINE"] and len(out["scenarios"][0]["assumptions"]) == 2)
out = SB.build("x", horizon="1y", drivers=[{"name": f"driver {i}", "alternative": "up", "stress": "down"} for i in range(10)])
check("at most 6 drivers are used (6 baseline assumptions) and at most 9 scenarios are built", len(out["scenarios"][0]["assumptions"]) == 6 and len(out["scenarios"]) == 9, (len(out["scenarios"][0]["assumptions"]), len(out["scenarios"])))
check("an empty subject falls back to wording that says so", "the subject of the question" in SB.build(None, horizon="1y", drivers=DRIVERS)["scenarios"][0]["statement"])

H.section("5) the output fits the ledger's rules (scenario invariants)")
L = EpistemicLedger()
out = SB.build("oil prices", horizon="next 12 months", drivers=DRIVERS)
added = 0
for s in out["scenarios"]:
    L.add_scenario(s["statement"], s["assumptions"], s["horizon"], triggers=s["triggers"], indicators=s["indicators"])
    added += 1
check("every scenario is accepted by the ledger as a SCENARIO", added == len(out["scenarios"]) and L.validate() == [] and L.counts()["SCENARIO"] == added)
check("JSON-serialisable and deterministic", json.dumps(out, sort_keys=True) == json.dumps(SB.build("oil prices", horizon="next 12 months", drivers=DRIVERS), sort_keys=True))

H.section("6) problem structuring: a frame, not an answer")
PS = ProblemStructurer()
p = PS.structure("How can we reduce customer churn without increasing prices, within 3 months and under $5,000?", ["economics"])
check("the goal is picked out", p["goal_stated"] and "reduce customer churn" in p["goal_stated"], p["goal_stated"])
ck = {c["kind"] for c in p["constraints_stated"]}
check("constraints are recognised: an exclusion and a limit", {"exclusion", "limit"} <= ck, p["constraints_stated"])
check("quantified constraints keep their units", "$5,000" in p["quantified_constraints"], p["quantified_constraints"])
check("a stated goal and constraints are NOT listed as missing", not any(m["input"] in ("success criteria", "constraints") for m in p["missing_inputs"]))
check("current state and what was tried are always listed as missing", {"current state", "what has already been tried"} <= {m["input"] for m in p["missing_inputs"]})
check("an eight-step decomposition that points to the causal scaffold", len(p["decomposition"]) == 8 and "causal scaffold" in p["decomposition"][2]["prompt"])
check("the frame refers to the question's own terms", any("churn" in s["prompt"] or "customer" in s["prompt"] for s in p["decomposition"][:1]), p["decomposition"][0])
check("second-order prompts are listed", len(p["second_order_prompts"]) >= 4)
check("it says it does NOT solve the problem or recommend an option", "does not solve" in p["basis"] and "recommend" in p["basis"])
vague = PS.structure("Fix it")
check("a vague problem lists success criteria AND constraints as missing", {"success criteria", "constraints"} <= {m["input"] for m in vague["missing_inputs"]}, vague["missing_inputs"])
check("empty / None / huge input never raises and stays bounded", PS.structure("")["goal_stated"] is None and PS.structure(None)["problem"] == "" and len(PS.structure("word " * 20000)["problem"]) <= 300)
check("the problem frame is JSON-serialisable", bool(json.dumps(p)))

H.section("7) comparison grid")
CF = ComparisonFramework()
ev = [{"id": "E1", "text": "Keynesian economics emphasises demand management."},
      {"id": "E2", "text": "Monetarism focuses on the money supply."},
      {"id": "E3", "text": "Monetarism was influential in the 1980s."},
      {"id": "E4", "text": "Critics of monetarism point to unstable velocity."},
      {"id": "E5", "text": "Monetarism and policy rules."}, "junk", None, {"id": "E9"}]
c = CF.build(["keynesian economics", "monetarism"], ["economics"], ev)
check("named items: no gap", c["gaps"] == [] and c["items"] == ["keynesian economics", "monetarism"])
check("the dimensions come from the domain list", c["dimensions"][0] == "core assumptions" and "empirical support" in c["dimensions"])
check("the grid has a row per dimension and a cell per item, ALL 'NOT_RESEARCHED'", len(c["matrix"]) == len(c["dimensions"]) and all(cell["status"] == "NOT_RESEARCHED" for row in c["matrix"] for cell in row["cells"].values()))
check("cells say they are filled only from evidence, never memory", "never from memory" in c["matrix"][0]["cells"]["monetarism"]["note"])
check("coverage lists the evidence that MENTIONS each item", c["coverage"]["monetarism"]["evidence_mentioning"] == ["E2", "E3", "E4", "E5"] and c["coverage"]["keynesian economics"]["count"] == 1)
check("lopsided evidence is called out", c["balance_warning"] and "lopsided" in c["balance_warning"])
c2 = CF.build(["keynesian economics", "monetarism"], ["economics"], [{"id": "E1", "text": "monetarism only"}])
check("an item with no evidence is flagged", c2["coverage"]["keynesian economics"]["status"] == "NO_EVIDENCE_MENTIONS_THIS_ITEM")
c = CF.build([], ["economics"], ev, requested_count=2)
gap = c["gaps"][0]
check("NO items named: MATERIAL gap, no grid, and it says MARCO cannot choose them", gap["kind"] == "COMPARE_ITEMS_UNSPECIFIED" and gap["material"] and "cannot choose" in gap["description"] and c["matrix"] == [], c["gaps"])
check("the gap says how many were asked for and how many were named", "2 items were asked for and 0 named" in gap["description"])
check("one of two named is still a gap", CF.build(["monetarism"], ["economics"])["gaps"][0]["kind"] == "COMPARE_ITEMS_UNSPECIFIED")
check("three asked for, two named -> gap", "3 items were asked for and 2 named" in CF.build(["a", "b"], None, None, requested_count=3)["gaps"][0]["description"])
check("without a domain, generic dimensions are used", CF.build(["a", "b"])["dimensions"][0] == "what each one is (definition)")
check("an item name is matched as a whole word ('ai' is not found in 'said')", CF.build(["ai", "ml"], None, [{"id": "E1", "text": "She said the plan was fine."}])["coverage"]["ai"]["count"] == 0)
H.raises_nothing("names with regex characters do not raise", CF.build, ["C++", "(a|b)*", "[x"], None, [{"id": "E1", "text": "C++ and (a|b)* [x"}])
check("at most 6 items are used", len(CF.build([f"item{i}" for i in range(20)])["items"]) == 6)
check("two domains: both contribute dimensions (capped at 8)", 6 < len(CF.build(["a", "b"], ["economics", "history"])["dimensions"]) <= 8)

H.section("8) analogy checklist")
AC = AnalogyChecklist()
a = AC.build(["the Roman Empire", "a modern economy"], ["history"])
check("both cases are named in every prompt", all("the Roman Empire" in d["prompt"] and "a modern economy" in d["prompt"] for d in a["dimensions"]))
check("the standard dimensions are listed, plus the history 'differences' dimension", {"institutions", "incentives", "technology", "data quality and measurement"} <= {d["dimension"] for d in a["dimensions"]} and any("differ" in d["dimension"] for d in a["dimensions"][7:]), [d["dimension"] for d in a["dimensions"]])
check("all dimensions start NEEDS_EVIDENCE", all(d["status"] == "NEEDS_EVIDENCE" for d in a["dimensions"]))
check("the rule: similarity is not proof", "similarity is not proof" in a["rule"])
check("where the analogy breaks down is a required input, not filled in", a["where_it_breaks_down"]["status"] == "NEEDS_INPUT")
check("without named cases it falls back to neutral wording", "the past case" in AC.build()["cases"] and "the present case" in AC.build()["cases"])
check("it says the analogy is a source of hypotheses, not evidence", "not evidence" in a["basis"])

raise SystemExit(H.finish())
