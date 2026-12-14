"""MARCO engine suite: evidence analysis. Run from anywhere: python MARCO/tests/test_evidence.py"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _harness import Harness  # noqa: E402

from MARCO.engine.evidence import agreement_clusters, extract_numbers, find_contradictions, split_sentences  # noqa: E402

H = Harness("evidence")
check = H.check


def num(text, **kw):
    return extract_numbers(text)


def ev(eid, sid, text):
    return {"id": eid, "source_id": sid, "text": text}


H.section("1) sentence splitting")
check("four sentences", len(split_sentences("Rates rose. Prices fell! Why? Because of supply.")) == 4)
check("'U.S.' and 'Dr.' do not end a sentence", split_sentences("The U.S. economy grew. Dr. Smith said so.") == ["The U.S. economy grew.", "Dr. Smith said so."])
check("a decimal does not end a sentence", len(split_sentences("Growth was 3.5% last year. Next year may differ.")) == 2)
check("empty / whitespace -> []", split_sentences("") == [] and split_sentences("   ") == [] and split_sentences(None) == [])

H.section("2) extracting numbers")
n = num("Inflation was 3.2% in March 2026.")
check("one number: 3.2 percent; the year inside the date is NOT a number", len(n) == 1 and n[0]["value"] == 3.2 and n[0]["unit"] == "percent", n)
check("context terms are attached", "inflation" in n[0]["context_terms"], n[0]["context_terms"])
n = num("The central bank raised rates by 25 bps.")
check("basis points are normalised to percent, and say so", n and n[0]["value"] == 0.25 and n[0]["unit"] == "percent" and n[0]["normalised_from"] == "bps", n)
check("25 bps and 0.25% become the same figure", num("up 25 basis points")[0]["value"] == num("up 0.25%")[0]["value"])
n = num("GDP was about $2.5 trillion last year.")
check("currency + scale word -> 2.5e12 in '$'", n and n[0]["value"] == 2.5e12 and n[0]["unit"] == "currency:$" and n[0]["qualifier"] == "approximate", n)
check("'2,500 billion dollars' equals '$2.5 trillion'", num("it is 2,500 billion dollars")[0]["value"] == 2.5e12)
check("'$3.4m' is a currency amount", num("worth $3.4m")[0]["value"] == 3.4e6)
check("a euro symbol keeps its own currency", num("costs €120")[0]["unit"] == "currency:EUR")
check("'5m people' is ambiguous (metres? minutes?) and is skipped", num("about 5m people") == [])
check("identifiers are not numbers (COVID-19, 5G, H5N1)", num("COVID-19 and 5G and H5N1") == [])
check("a bare year and a tiny count are not numbers", num("In 2008 there were three theories and 3 methods") == [])
check("a number with a comma is kept even when unitless", num("sales of 1,234 units")[0]["unit"] == "number")
check("a negative number", num("it fell -3.2% overall")[0]["value"] == -3.2)
check("'over 5%' is marked as an inequality", num("growth over 5% annually")[0]["qualifier"] == "inequality")
check("percentage points are not percent", num("rose by 2 percentage points")[0]["unit"] == "percentage_points")
check("numbers inside full dates are ignored", num("On 15 March 2026 prices rose 4%.")[0]["value"] == 4.0 and len(num("On 15 March 2026 prices rose 4%.")) == 1)
check("at most 12 numbers per text", len(num(" ".join(f"{i}.5%" for i in range(40)))) == 12)
check("empty / None", num("") == [] and num(None) == [])

H.section("3) numeric contradiction CANDIDATES")
groups = {"S1": "G1", "S2": "G2", "S3": "G1", "S4": "G3"}
r = find_contradictions([ev("E1", "S1", "Inflation in the euro area was 2.1% in March, the statistics office reported."),
                         ev("E2", "S2", "Euro area inflation reached 3.4% in March, official data showed.")], groups)
c = r["candidates"]
check("two independent sources 2.1% vs 3.4% -> one NUMERIC candidate", len(c) == 1 and c[0]["kind"] == "NUMERIC", c)
check("it is LOW confidence and needs verification", c[0]["confidence"] == "LOW" and c[0]["needs_verification"] is True)
check("it says the sources may mean different periods or definitions", "different periods" in c[0]["note"])
check("it carries both figures and the evidence ids", c[0]["evidence"] == ["E1", "E2"] and {c[0]["a"]["raw"], c[0]["b"]["raw"]} == {"2.1%", "3.4%"})
check("candidates get ids", c[0]["id"] == "CAND1" and "_key" not in c[0])
check("limits are stated", len(r["limits"]) >= 3)

r = find_contradictions([ev("E1", "S1", "Inflation in the euro area was 2.1% in March, the statistics office reported."),
                         ev("E3", "S3", "Euro area inflation reached 3.4% in March, official data showed.")], groups)
check("the SAME independence group is never compared", r["candidates"] == [])
r = find_contradictions([ev("E1", "S1", "Euro area inflation was 2.10% in March, official data."),
                         ev("E2", "S2", "Euro area inflation was 2.15% in March, official data.")], groups)
check("figures within 5% are not a contradiction", r["candidates"] == [])
r = find_contradictions([ev("E1", "S1", "Inflation was 2.1% in March."), ev("E2", "S2", "Unemployment was 3.4% in June.")], groups)
check("different subjects (fewer than 2 shared context terms) are not compared", r["candidates"] == [])
r = find_contradictions([ev("E1", "S1", "Euro area inflation was 2.1% in March."), ev("E2", "S2", "Euro area inflation was over 5% in March.")], groups)
check("'over 5%' vs 2.1% is not a contradiction", r["candidates"] == [])
r = find_contradictions([ev("E1", "S1", "Euro area inflation was about 2.1% in March."), ev("E2", "S2", "Euro area inflation was 2.2% in March.")], groups)
check("'about 2.1%' vs 2.2% is within the looser tolerance", r["candidates"] == [])
r = find_contradictions([ev("E1", "S1", "Euro area inflation was about 2.1% in March."), ev("E2", "S2", "Euro area inflation was 2.5% in March.")], groups)
check("'about 2.1%' vs 2.5% IS a candidate", len(r["candidates"]) == 1)
r = find_contradictions([ev("E1", "S1", "Euro area inflation was 2.1% in March."), ev("E2", "S2", "Euro area inflation cost $3.4 billion in March.")], groups)
check("different units are never compared", r["candidates"] == [])
r = find_contradictions([ev("E1", "S1", "The euro area had sales of 1,000 in March for inflation."), ev("E2", "S2", "The euro area had sales of 5,000 in March for inflation.")], groups)
check("unitless numbers are never compared", r["candidates"] == [])
r = find_contradictions([ev("E1", "S1", "Euro area inflation was 0.25% in March."), ev("E2", "S2", "Euro area inflation was 25 bps in March.")], groups)
check("25 bps vs 0.25% agree after normalising (no candidate)", r["candidates"] == [])

H.section("4) negation candidates")
a = "The central bank did raise interest rates at its March meeting this year."
b = "The central bank did not raise interest rates at its March meeting this year."
r = find_contradictions([ev("E1", "S1", a), ev("E2", "S2", b)], groups)
check("same wording, one negation -> NEGATION candidate (LOW, needs verification)",
      len(r["candidates"]) == 1 and r["candidates"][0]["kind"] == "NEGATION" and r["candidates"][0]["confidence"] == "LOW", r["candidates"])
r = find_contradictions([ev("E1", "S1", a), ev("E3", "S3", b)], groups)
check("negation across the SAME group is not flagged", r["candidates"] == [])
r = find_contradictions([ev("E1", "S1", b), ev("E2", "S2", b)], groups)
check("both negated -> no candidate", r["candidates"] == [])
r = find_contradictions([ev("E1", "S1", a), ev("E2", "S2", "Football season starts in August and ends in May for most clubs.")], groups)
check("unrelated sentences -> no candidate", r["candidates"] == [])

H.section("5) agreement clusters count INDEPENDENT sources")
cl = agreement_clusters([ev("E1", "S1", "Euro area inflation was 2.1% in March, official data."),
                         ev("E2", "S2", "Inflation in the euro area stood at 2.1% in March.")], groups)
check("same figure from two independent groups -> cluster of 2 independent sources", len(cl) == 1 and cl[0]["independent_sources"] == 2, cl)
check("the cluster says agreement is a lead, not proof", "not proof" in cl[0]["note"])
cl = agreement_clusters([ev("E1", "S1", "Euro area inflation was 2.1% in March, official data."),
                         ev("E3", "S3", "Inflation in the euro area stood at 2.1% in March.")], groups)
check("the same figure from ONE group counts once", len(cl) == 1 and cl[0]["independent_sources"] == 1, cl)
t = "The central bank raised interest rates at its March meeting after months of debate among members."
cl = agreement_clusters([ev("E1", "S1", t), ev("E2", "S2", t + " "), ev("E4", "S4", t)], groups)
check("near-identical text across 3 groups -> counted by group", cl and cl[0]["independent_sources"] == 3 and len(cl[0]["evidence"]) == 3)
check("unrelated evidence forms no cluster", agreement_clusters([ev("E1", "S1", "Oil output rose sharply in the northern fields."), ev("E2", "S2", "A new vaccine trial began for seasonal influenza.")], groups) == [])

H.section("6) robustness and bounds")
bad = [None, "text", 5, {"id": "E9"}, {"id": "E8", "source_id": "S1", "text": None}, {"id": "E7", "source_id": "ZZ", "text": "inflation 3% euro area march"}]
H.raises_nothing("junk items do not raise (contradictions)", find_contradictions, bad, groups)
H.raises_nothing("junk items do not raise (agreement)", agreement_clusters, bad, groups)
started = time.perf_counter()
many = [ev(f"E{i}", f"S{i % 40}", f"Euro area inflation was {2 + (i % 7) * 0.5}% in month {i % 12} according to report {i}.") for i in range(300)]
big_groups = {f"S{i}": f"G{i}" for i in range(40)}
r = find_contradictions(many, big_groups)
elapsed = time.perf_counter() - started
check(f"300 evidence items are compared in bounded time ({elapsed:.2f}s)", elapsed < 6.0, elapsed)
check("candidate list is capped at 20", len(r["candidates"]) <= 20)
started = time.perf_counter()
extract_numbers("9" * 5000 + " $" * 3000 + " 1.2.3.4.5" * 500)
check("hostile number text is bounded", time.perf_counter() - started < 2.0)
check("outputs are JSON-serialisable", bool(json.dumps(find_contradictions(many[:30], big_groups))) and bool(json.dumps(agreement_clusters(many[:30], big_groups))))
check("deterministic", json.dumps(find_contradictions(many[:60], big_groups), sort_keys=True) == json.dumps(find_contradictions(many[:60], big_groups), sort_keys=True))

raise SystemExit(H.finish())
