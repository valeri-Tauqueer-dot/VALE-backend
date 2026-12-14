"""MARCO engine suite: question analyzer. Run from anywhere: python MARCO/tests/test_question.py"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _harness import Harness  # noqa: E402

from MARCO.engine.question import QuestionAnalyzer, content_terms, stem, tokenize  # noqa: E402

H = Harness("question")
check = H.check
QA = QuestionAnalyzer()


def gap_kinds(a, material=None):
    return {g["kind"] for g in a.gaps if material is None or g["material"] is material}


H.section("1) the user's real general-reasoning prompt")
a = QA.analyze("Explain why inflation affects currency values and compare two economic theories")
check("primary intent COMPARE, with CAUSAL and EXPLAIN also found", a.primary_intent == "COMPARE" and a.has_intent("CAUSAL") and a.has_intent("EXPLAIN"), a.intents)
check("domain economics", a.domains and a.domains[0]["domain"] == "economics")
check("causal relation: inflation -> currency values",
      a.relation and a.relation["kind"] == "causal" and a.relation["a"] == "inflation" and a.relation["b"] == "currency values", a.relation)
check("the two theories are NOT named -> material gap COMPARE_ITEMS_UNSPECIFIED", "COMPARE_ITEMS_UNSPECIFIED" in gap_kinds(a, True), a.gaps)
check("the gap says what was asked and what was named",
      a.comparison["requested_count"] == 2 and a.comparison["named_items"] == [] and a.comparison["unspecified"])
check("not time-sensitive", a.time["sensitivity"] == "TIMELESS" and not a.time["needs_live_data"])
check("every gap is labelled UNKNOWN and says how to resolve it", all(g["label"] == "UNKNOWN" and g["how_to_resolve"] for g in a.gaps))

H.section("2) comparisons")
a = QA.analyze("Compare Keynesian economics and monetarism")
check("two named items -> no gap", a.comparison["named_items"] == ["keynesian economics", "monetarism"] and not a.gaps, (a.comparison, a.gaps))
a = QA.analyze("Compare two theories of inflation")
check("'two theories' with none named -> material gap", "COMPARE_ITEMS_UNSPECIFIED" in gap_kinds(a, True))
a = QA.analyze("Compare three approaches to climate policy")
check("asks for three, names none", a.comparison["requested_count"] == 3 and a.comparison["unspecified"])
a = QA.analyze("Compare Python, Rust and Go")
check("a list of three named items is complete", a.comparison["named_count"] == 3 and not a.comparison["unspecified"], a.comparison)
a = QA.analyze("Bitcoin vs Ethereum")
check("'vs' counts as a comparison with two named items", a.has_intent("COMPARE") and a.comparison["named_count"] == 2, a.comparison)
a = QA.analyze("What are the differences between SQL and NoSQL databases?")
check("'differences between A and B'", a.comparison and a.comparison["named_count"] == 2 and not a.comparison["unspecified"], a.comparison)
a = QA.analyze("Compare them")
check("'Compare them' has two material gaps", {"COMPARE_ITEMS_UNSPECIFIED", "AMBIGUOUS_REFERENT"} <= gap_kinds(a, True), a.gaps)

H.section("3) cross-domain, time and forecast handling")
a = QA.analyze("Why did the Roman Empire collapse and could it happen to a modern economy?")
check("cross-domain: history + economics", a.cross_domain and {d["domain"] for d in a.domains[:2]} == {"history", "economics"}, a.domains)
check("analogy intent found; historical, no live data needed", a.has_intent("ANALOGY") and a.time["sensitivity"] == "HISTORICAL" and not a.time["needs_live_data"])
check("a present-day comparison is recorded", a.time["present_day_reference"])

a = QA.analyze("Why did the 2008 financial crisis happen and what are the lessons from it for today?")
check("'for today' in a historical analogy is NOT a request for live data", a.time["sensitivity"] == "HISTORICAL" and not a.time["needs_live_data"] and a.time["present_day_reference"], a.time)

a = QA.analyze("Will oil prices rise next year?")
check("forecast -> FUTURE, live data needed (energy/economics)", a.time["sensitivity"] == "FUTURE" and a.time["needs_live_data"])
check("horizon stated -> no horizon gap", a.time["horizon_stated"] and "FORECAST_HORIZON_UNSPECIFIED" not in gap_kinds(a))
a = QA.analyze("Will oil prices rise?")
check("no horizon -> non-material gap only", "FORECAST_HORIZON_UNSPECIFIED" in gap_kinds(a, False) and not gap_kinds(a, True), a.gaps)

a = QA.analyze("Is it a good time to buy ETH right now?")
check("'right now' -> CURRENT + live data", a.primary_intent == "EVALUATE" and a.time["sensitivity"] == "CURRENT" and a.time["needs_live_data"])
a = QA.analyze("What is the price of gold today?")
check("'today' with no history -> CURRENT", a.time["sensitivity"] == "CURRENT")
a = QA.analyze("What is the current account deficit?")
check("'current account' is an economics term, not a request for current data", a.time["sensitivity"] == "TIMELESS", a.time)
a = QA.analyze("What happened in 2008?")
check("a dated past reference -> HISTORICAL", a.time["sensitivity"] == "HISTORICAL")

H.section("4) relations: causal vs association")
a = QA.analyze("How does inflation affect currency values?")
check("causal, direction a -> b", a.relation["kind"] == "causal" and a.relation["direction"] == "a_to_b")
a = QA.analyze("What is the relationship between interest rates and housing prices?")
check("'relationship between' is ASSOCIATION, never causal", a.relation["kind"] == "association" and a.relation["direction"] == "undirected", a.relation)
a = QA.analyze("What causes recessions?")
check("only the effect is stated -> non-material CAUSAL_SIDE_UNSPECIFIED", a.relation["a"] is None and "CAUSAL_SIDE_UNSPECIFIED" in gap_kinds(a, False), a.relation)
check("plural terms match the lexicon ('recessions' -> economics)", a.domains and a.domains[0]["domain"] == "economics", a.domains)

H.section("5) questions that must be refused or flagged, not guessed at")
a = QA.analyze("hi")
check("'hi' -> not analysable, material QUESTION_TOO_SHORT", not a.analysable and "QUESTION_TOO_SHORT" in gap_kinds(a, True) and a.confidence <= 0.2)
a = QA.analyze("it")
check("'it' -> AMBIGUOUS_REFERENT", "AMBIGUOUS_REFERENT" in gap_kinds(a, True))
for empty in ("", "   ", None):
    a = QA.analyze(empty)
    check(f"empty input {empty!r} -> EMPTY_QUESTION, confidence 0", "EMPTY_QUESTION" in gap_kinds(a, True) and a.confidence == 0.0 and not a.analysable)
a = QA.analyze("Explique pourquoi l'inflation affecte la monnaie")
check("non-English: language flagged, non-material gap, low confidence", a.language == "unknown" and "LANGUAGE_UNSUPPORTED" in gap_kinds(a, False) and a.confidence <= 0.3)
a = QA.analyze("为什么通货膨胀会影响货币价值")
check("non-Latin script is flagged, not crashed on", a.language == "unknown" and not a.analysable)

H.section("6) other intents")
check("fact lookup is FACT, not an open DEFINE", (lambda x: x.primary_intent == "FACT" and not x.has_intent("DEFINE"))(QA.analyze("What is the capital of France?")))
check("what-if is SCENARIO", QA.analyze("What if the central bank doubles rates?").has_intent("SCENARIO"))
check("'should I' is EVALUATE", QA.analyze("Should I sell my Tesla stock").primary_intent == "EVALUATE")
check("'solve the problem' is PROBLEM", QA.analyze("Solve the problem of low adoption in our app").primary_intent == "PROBLEM")
check("'could it happen again' is ANALOGY and not a forecast",
      (lambda x: x.has_intent("ANALOGY") and not x.has_intent("FORECAST"))(QA.analyze("Could the 1929 crash happen again?")))
check("'what was ... in March 2026' is a FACT lookup", QA.analyze("What was euro area inflation in March 2026?").has_intent("FACT"))
check("'when did', 'how many' and 'how much' are FACT lookups", all(QA.analyze(q).has_intent("FACT") for q in ("When did the euro launch?", "How many members does the EU have?", "How much did oil cost in 2020?")))
check("'what was the cause of' is CAUSAL (so it is never treated as a plain fact)", QA.analyze("What was the cause of the 2008 crisis?").has_intent("CAUSAL"))
check("'trend' is PATTERN", QA.analyze("What is the trend in wages over the last decade?").has_intent("PATTERN"))

H.section("7) entities and domains")
a = QA.analyze("Why did Tesla stock fall after the Federal Reserve raised interest rates?")
names = {e["text"].lower() for e in a.entities}
check("capitalised names are found", "federal reserve" in names and "tesla" in names, names)
check("finance and economics are both found", {"finance", "economics"} <= {d["domain"] for d in a.domains}, a.domains)
check("a question with no known domain still gets analysed", QA.analyze("Why is the sky blue?").analysable)

H.section("8) methodology guidance is labelled as guidance, not evidence")
a = QA.analyze("Why does inflation affect currency values?")
check("evidence types needed are listed with their origin", a.evidence_types_needed and all(e["origin"] == "methodology guidance" for e in a.evidence_types_needed))
check("candidate confounders present for an economics causal question", a.methodology["candidate_confounders"], a.methodology)
check("generic pitfalls include 'association is not causation'", any("not causation" in p for p in a.methodology["pitfalls"]))
check("the methodology block says it is not evidence", "not evidence" in a.methodology["origin"])
check("the analyzer states its own limits", any("no language model" in l for l in a.limitations) and "lexical" in a.basis)

H.section("9) robustness")
big = "Why does inflation affect currency values? " * 3000
a = H.raises_nothing("a 130 KB question does not raise", QA.analyze, big)
check("and the output stays small", a is not None and len(json.dumps(a.to_dict())) < 20000, len(json.dumps(a.to_dict())) if a else None)
for name, nasty in {"control chars": "why\x00 does\x07 inflation\x1b[31m affect\n\n\t prices?", "only punctuation": "?!?!?!", "huge number": "9" * 5000,
                    "quotes": "\"\"\"''' why? \"\"\"", "emoji": "why 📈 does 💥 inflation affect 🪙 prices?", "regex chars": "compare (a|b)* vs [x-z]+?"}.items():
    H.raises_nothing(f"hostile input does not raise: {name}", QA.analyze, nasty)
check("to_dict is JSON-serialisable", bool(json.dumps(QA.analyze("Compare Keynesian economics and monetarism").to_dict())))
check("deterministic: same input, same output", QA.analyze("Why did the Roman Empire collapse?").to_dict() == QA.analyze("Why did the Roman Empire collapse?").to_dict())
check("to_dict truncates the echoed text", len(QA.analyze("x " * 2000).to_dict()["text"]) <= 500)

H.section("10) small helpers")
check("tokenize lower-cases and keeps numbers", tokenize("Inflation hit 3.5% in 2024!") == ["inflation", "hit", "3.5", "in", "2024"])
check("stem handles plurals only", stem("policies") == "policy" and stem("rates") == "rate" and stem("class") == "class" and stem("gas") == "gas")
check("content_terms drops stop-words", "the" not in content_terms("the rate of inflation") and "inflation" in content_terms("the rate of inflation"))

raise SystemExit(H.finish())
