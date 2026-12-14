"""MARCO engine suite: causal reasoning. Run from anywhere: python MARCO/tests/test_causal.py"""
import json
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _harness import Harness  # noqa: E402

from MARCO.engine import patterns as P  # noqa: E402
from MARCO.engine.causal import CausalError, CausalScaffold, HypothesisEngine, TIERS  # noqa: E402

H = Harness("causal")
check = H.check
SC = CausalScaffold()


def refuses(label, fn, *a, **k):
    try:
        fn(*a, **k)
    except CausalError:
        H.check(label, True)
        return
    except Exception as exc:  # noqa: BLE001
        H.check(label, False, f"raised {type(exc).__name__}: {exc}")
        return
    H.check(label, False, "was accepted")


def noise(seed, n, scale=1.0):
    rng = random.Random(seed)
    return [(rng.random() - 0.5) * 2 * scale for _ in range(n)]


def engine_with(**kw):
    out = SC.build("inflation", "currency values", confounders=["monetary policy", "global shocks"], **kw)
    eng = HypothesisEngine()
    eng.register_all(out["hypotheses"])
    return eng, {h["kind"]: h["id"] for h in out["hypotheses"] if h["kind"] != "COMMON_CAUSE"} | {"COMMON_CAUSE": [h["id"] for h in out["hypotheses"] if h["kind"] == "COMMON_CAUSE"][0]}


H.section("1) the scaffold lays out competing explanations")
out = SC.build("inflation", "currency values", confounders=["monetary policy", "global shocks", "expectations", "a fourth factor"])
kinds = [h["kind"] for h in out["hypotheses"]]
check("direct, reverse, three common causes (capped), mediated, coincidence, measurement", kinds == ["DIRECT", "REVERSE", "COMMON_CAUSE", "COMMON_CAUSE", "COMMON_CAUSE", "MEDIATED", "COINCIDENCE", "MEASUREMENT"], kinds)
check("ids are sequential", [h["id"] for h in out["hypotheses"]] == [f"CH{i}" for i in range(1, 9)])
check("every hypothesis has testable predictions with support AND weaken conditions",
      all(h["predictions"] and all(p["observation"] and p["would_support"] and p["would_weaken"] for p in h["predictions"]) for h in out["hypotheses"]))
check("every hypothesis names a discriminating test and the evidence needed", all(h["discriminating_tests"] and h["evidence_needed"] for h in out["hypotheses"]))
check("the direct hypothesis speaks about both named sides", "inflation" in out["hypotheses"][0]["statement"] and "currency values" in out["hypotheses"][0]["statement"])
check("the reverse hypothesis flips the direction", out["hypotheses"][1]["statement"].startswith("Changes in currency values contribute to changes in inflation"))
check("the confounders come from the supplied list", {h.get("confounder") for h in out["hypotheses"] if h["kind"] == "COMMON_CAUSE"} == {"monetary policy", "global shocks", "expectations"})
check("it says it is a methodology checklist, not a claim about the world", "not a claim about the world" in out["basis"] and "methodology" in out["basis"])
check("every hypothesis points to its rivals", all(h["rivals"] for h in out["hypotheses"]))
check("no SELECTION hypothesis for a causal question", "SELECTION" not in kinds)
check("deterministic", json.dumps(SC.build("a b", "c d"), sort_keys=True) == json.dumps(SC.build("a b", "c d"), sort_keys=True))
check("JSON-serialisable", bool(json.dumps(out)))

no_conf = SC.build("tariffs", "prices")
cc = [h for h in no_conf["hypotheses"] if h["kind"] == "COMMON_CAUSE"]
check("with no confounders given: one generic 'unmeasured third factor' hypothesis", len(cc) == 1 and "unmeasured third factor" in cc[0]["statement"])
check("an unnamed mediator -> MEDIATED needs input, with a gap", [h for h in no_conf["hypotheses"] if h["kind"] == "MEDIATED"][0]["needs_input"] is True and [g["kind"] for g in no_conf["gaps"]] == ["MEDIATOR_NOT_IDENTIFIED"])
named = SC.build("tariffs", "prices", mediator="import costs")
check("a named mediator -> no gap and the mediator is used", named["gaps"] == [] and any("import costs" in h["statement"] for h in named["hypotheses"]))
check("an association question adds SELECTION", "SELECTION" in [h["kind"] for h in SC.build("x y", "z w", relation_kind="association")["hypotheses"]])
check("include_selection adds it too", "SELECTION" in [h["kind"] for h in SC.build("x y", "z w", include_selection=True)["hypotheses"]])
long = SC.build("x" * 500, "y" * 500)
check("very long names are clipped", all(len(h["statement"]) < 400 for h in long["hypotheses"]))

H.section("2) a missing side is a GAP, never a guess")
g = SC.build(None, "recessions")
check("no cause named -> no hypotheses, a CAUSAL_SIDE_UNSPECIFIED gap that names the missing side", g["hypotheses"] == [] and g["gaps"][0]["kind"] == "CAUSAL_SIDE_UNSPECIFIED" and "the cause" in g["gaps"][0]["description"], g)
check("the gap says MARCO has no built-in knowledge to propose candidates", "no built-in knowledge" in g["gaps"][0]["description"])
check("no effect named -> 'the effect'", "the effect" in SC.build("inflation", None)["gaps"][0]["description"])
check("neither -> 'both sides'", "both sides" in SC.build("", "  ")["gaps"][0]["description"])
check("the gap is labelled UNKNOWN and says how to resolve it", g["gaps"][0]["label"] == "UNKNOWN" and g["gaps"][0]["how_to_resolve"])

H.section("3) the engine: registration and stances")
eng = HypothesisEngine()
h = SC.build("inflation", "currency values", confounders=["monetary policy"])["hypotheses"]
refuses("a hypothesis without an id is refused", eng.register, {"predictions": [1]})
refuses("a hypothesis without predictions is refused", eng.register, {"id": "X", "kind": "DIRECT", "statement": "s", "predictions": []})
eng.register_all(h)
refuses("a duplicate id is refused", eng.register, h[0])
check("everything starts UNTESTED", all(eng.tier(i) == "UNTESTED" for i in eng.ids()))
refuses("an unknown hypothesis is refused", eng.add_stance, "NOPE", "SUPPORTS", origin="external", basis="x", source="s")
refuses("a bad stance is refused", eng.add_stance, "CH1", "PROBABLY", origin="external", basis="x", source="s")
refuses("free text is not an origin", eng.add_stance, "CH1", "SUPPORTS", origin="text", basis="a source said so", source="s")
refuses("MARCO's own reading of evidence is not an origin", eng.add_stance, "CH1", "SUPPORTS", origin="marco", basis="x", source="s")
refuses("a stance needs a basis", eng.add_stance, "CH1", "SUPPORTS", origin="external", basis=" ", source="s")
refuses("an external stance needs a named source", eng.add_stance, "CH1", "SUPPORTS", origin="external", basis="x")
refuses("MARCO cannot be the verifier behind a stance", eng.add_stance, "CH1", "SUPPORTS", origin="verifier", basis="x", source="MARCO")

H.section("4) tiers are computed from stances, with a hard ceiling")
eng, ids = engine_with()
d, r, w = ids["DIRECT"], ids["REVERSE"], ids["COINCIDENCE"]
eng.add_stance(d, "NEUTRAL", origin="external", basis="no information", source="OWNER")
check("a NEUTRAL stance leaves it UNTESTED", eng.tier(d) == "UNTESTED")
eng.add_stance(d, "SUPPORTS", origin="external", basis="timing agrees", source="OWNER")
check("one supporting stance -> SUPPORTED_WEAK", eng.tier(d) == "SUPPORTED_WEAK")
for i in range(6):
    eng.add_stance(d, "SUPPORTS", origin="external", basis=f"more support {i}", source="OWNER", strength="STRONG")
check("seven supporting stances STILL give only SUPPORTED_WEAK (the ceiling)", eng.tier(d) == "SUPPORTED_WEAK")
eng.add_stance(d, "WEAKENS", origin="external", basis="vanishes under control", source="OWNER")
check("supporting AND weakening -> CONTESTED", eng.tier(d) == "CONTESTED")
eng.add_stance(r, "WEAKENS", origin="external", basis="timing runs the other way", source="OWNER")
check("weakening only -> WEAKENED", eng.tier(r) == "WEAKENED")
check("no tier called PROVEN exists, and none is ever produced", "PROVEN" not in TIERS and all(eng.tier(i) in TIERS for i in eng.ids()))
refuses("only a verifier other than MARCO can reject", eng.reject, d, "MARCO", "I looked")
refuses("a rejection needs a basis", eng.reject, d, "MCVL", " ")
eng.reject(d, "MCVL", "contradicted by the primary dataset")
check("REJECTED after a verifier rejects it, even though it had support", eng.tier(d) == "REJECTED")
check("the rejection records who and why", eng.get(d)["rejection"]["by"] == "MCVL")

H.section("5) patterns can only say what they can say")
eng, ids = engine_with()
corr = {"kind": "correlation", "n": 40, "strength": "MODERATE", "detected": True, "findings": {"flags": []}}
applied = eng.apply_pattern(corr)
check("a robust correlation WEAKENS coincidence", eng.tier(ids["COINCIDENCE"]) == "WEAKENED")
check("...but is NEUTRAL to direct / reverse / common cause: correlation is not causation",
      all(eng.tier(i) == "UNTESTED" for i in [ids["DIRECT"], ids["REVERSE"], ids["COMMON_CAUSE"]]))
check("every stance from a pattern is marked statistical, with the pattern named", all(a["origin"] == "statistical" and a["source"] == "patterns.correlation" for a in applied))
eng, ids = engine_with()
eng.apply_pattern({"kind": "correlation", "n": 40, "strength": "WEAK", "detected": True, "findings": {"flags": ["SHARED_TREND_SUSPECTED"]}})
check("a shared-trend correlation SUPPORTS coincidence (weakly) and says nothing for direct", eng.tier(ids["COINCIDENCE"]) == "SUPPORTED_WEAK" and eng.tier(ids["DIRECT"]) == "UNTESTED")
eng, ids = engine_with()
eng.apply_pattern({"kind": "correlation", "n": 40, "strength": "WEAK", "detected": False, "findings": {"flags": []}})
check("no association in 40 pairs WEAKENS direct, reverse and common cause", all(eng.tier(i) == "WEAKENED" for i in [ids["DIRECT"], ids["REVERSE"], ids["COMMON_CAUSE"]]))
check("the basis says absence of detection is not proof of absence", "not proof of absence" in eng.get(ids["DIRECT"])["stances"][0]["basis"])
eng, ids = engine_with()
eng.apply_pattern({"kind": "correlation", "n": 12, "strength": "WEAK", "detected": False, "findings": {"flags": []}})
check("no association in only 12 pairs is NEUTRAL: too few to rule anything out", all(eng.tier(i) == "UNTESTED" for i in eng.ids()))
eng, ids = engine_with()
eng.apply_pattern({"kind": "lead_lag", "n": 60, "strength": "MODERATE", "detected": True, "findings": {"best_lag": 2}})
check("the first series leading supports DIRECT and weakens REVERSE", eng.tier(ids["DIRECT"]) == "SUPPORTED_WEAK" and eng.tier(ids["REVERSE"]) == "WEAKENED")
check("...but a common cause is not ruled out (untouched)", eng.tier(ids["COMMON_CAUSE"]) == "UNTESTED")
eng, ids = engine_with()
eng.apply_pattern({"kind": "lead_lag", "n": 60, "strength": "MODERATE", "detected": True, "findings": {"best_lag": -3}})
check("the second series leading supports REVERSE and weakens DIRECT", eng.tier(ids["REVERSE"]) == "SUPPORTED_WEAK" and eng.tier(ids["DIRECT"]) == "WEAKENED")
eng, ids = engine_with()
eng.apply_pattern({"kind": "lead_lag", "n": 60, "strength": "MODERATE", "detected": True, "findings": {"best_lag": 0}})
check("a simultaneous best lag does not discriminate", eng.tier(ids["DIRECT"]) == "UNTESTED" and eng.tier(ids["REVERSE"]) == "UNTESTED")
eng, ids = engine_with()
check("an INSUFFICIENT pattern adds no stances", eng.apply_pattern({"kind": "correlation", "n": 3, "strength": "INSUFFICIENT", "detected": False, "findings": {}}) == [])
check("an undetected lead-lag adds no stances", eng.apply_pattern({"kind": "lead_lag", "n": 60, "strength": "WEAK", "detected": False, "findings": {"best_lag": 1}}) == [])
check("a pattern kind it cannot speak to adds no stances", eng.apply_pattern({"kind": "trend", "n": 40, "strength": "STRONG", "detected": True, "findings": {}}) == [])

H.section("6) with real patterns.py output")
trend_a = [0.5 * i + e for i, e in enumerate(noise(21, 40, 3.0))]
trend_b = [0.8 * i + e for i, e in enumerate(noise(22, 40, 3.0))]
real = P.correlation(trend_a, trend_b)
eng, ids = engine_with()
eng.apply_pattern(real)
check("two unrelated trending series: the engine ends up favouring COINCIDENCE, not DIRECT",
      eng.tier(ids["COINCIDENCE"]) == "SUPPORTED_WEAK" and eng.tier(ids["DIRECT"]) == "UNTESTED", (real["findings"]["flags"], [eng.tier(i) for i in eng.ids()]))
co = noise(31, 40, 1.0)
co2 = [a + 0.3 * b for a, b in zip(co, noise(32, 40, 1.0))]
eng, ids = engine_with()
eng.apply_pattern(P.correlation(co, co2))
check("co-moving series: coincidence is weakened, direct is NOT promoted", eng.tier(ids["COINCIDENCE"]) == "WEAKENED" and eng.tier(ids["DIRECT"]) == "UNTESTED")
lead = noise(51, 80, 1.0)
follow = [0.0, 0.0] + [lead[i] + 0.2 * e for i, e in enumerate(noise(52, 78, 1.0))]
eng, ids = engine_with()
eng.apply_pattern(P.lead_lag(lead, follow))
check("a real lead of 2 steps: DIRECT gains weak support, REVERSE is weakened", eng.tier(ids["DIRECT"]) == "SUPPORTED_WEAK" and eng.tier(ids["REVERSE"]) == "WEAKENED")

H.section("7) challenge: what would falsify each, and what else could explain it")
eng, ids = engine_with()
ch = eng.challenge([ids["DIRECT"]])[0]
check("the direct hypothesis lists the observations that would falsify it", len(ch["would_falsify"]) >= 3 and any("changes first" in w for w in ch["would_falsify"]), ch["would_falsify"])
check("it lists rival explanations by kind", {"REVERSE", "COMMON_CAUSE", "COINCIDENCE"} <= {r["kind"] for r in ch["rival_explanations"]}, ch["rival_explanations"])
check("it lists the tests that would separate them and the evidence needed", ch["tests"] and ch["evidence_needed"])
check("challenge of everything covers every hypothesis", len(eng.challenge()) == len(eng.ids()))
refuses("challenge of an unknown id is refused", eng.challenge, ["NOPE"])

H.section("8) summary")
s = eng.summary()
check("the summary counts tiers and states the ceiling", s["count"] == len(eng.ids()) and s["tiers"]["UNTESTED"] == s["count"] and "no PROVEN tier" in s["ceiling"])
check("the summary is JSON-serialisable", bool(json.dumps(s)))

raise SystemExit(H.finish())
