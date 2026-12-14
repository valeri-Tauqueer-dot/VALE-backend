"""MARCO engine suite: source evaluation. Run from anywhere: python MARCO/tests/test_sources.py"""
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _harness import Harness  # noqa: E402

from MARCO.engine.question import content_terms  # noqa: E402
from MARCO.engine.sources import (  # noqa: E402
    SourceEvaluator, bm25_relevance, classify_url, published_from_text, registrable_domain, topic_terms,
)

H = Harness("sources")
check = H.check
AS_OF = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
EV = SourceEvaluator()


def rel(url):
    return classify_url(url)["reliability"]


H.section("1) registrable domain")
check("news.bbc.co.uk -> bbc.co.uk", registrable_domain("news.bbc.co.uk") == "bbc.co.uk")
check("a.b.example.com -> example.com", registrable_domain("a.b.example.com") == "example.com")
check("data.gov.in -> data.gov.in (three labels for gov.xx)", registrable_domain("data.gov.in") == "data.gov.in")
check("short hosts are kept", registrable_domain("localhost") == "localhost" and registrable_domain("example.com") == "example.com")

check("EU institutions are separate organisations: ecb.europa.eu vs ec.europa.eu", registrable_domain("www.ecb.europa.eu") == "ecb.europa.eu" and registrable_domain("ec.europa.eu") == "ec.europa.eu")

H.section("2) domain class (a class of site, never a verdict on content)")
check("imf.org is OFFICIAL (allow-list)", rel("https://www.imf.org/en/Publications") == "OFFICIAL")
check("a .gov site is OFFICIAL", rel("https://www.federalreserve.gov/x") == "OFFICIAL")
check("gov.uk is OFFICIAL", rel("https://www.ons.gov.uk/x") == "OFFICIAL")
check("ac.uk is OFFICIAL", rel("https://www.ox.ac.uk/x") == "OFFICIAL")
check(".edu is OFFICIAL", rel("https://mit.edu/x") == "OFFICIAL")
check("ecb.europa.eu is OFFICIAL", rel("https://www.ecb.europa.eu/stats") == "OFFICIAL")
check("wikipedia is REFERENCE", rel("https://en.wikipedia.org/wiki/Inflation") == "REFERENCE")
check("arxiv is REFERENCE", rel("https://arxiv.org/abs/1") == "REFERENCE")
check("an ordinary site is GENERAL", rel("https://www.example.com/a") == "GENERAL")
check("a co.uk site is GENERAL with the right domain", classify_url("https://blog.example.co.uk/a")["domain"] == "example.co.uk" and rel("https://blog.example.co.uk/a") == "GENERAL")
check("no URL -> UNKNOWN", rel("") == "UNKNOWN" and rel(None) == "UNKNOWN" and "no_url" in classify_url("")["flags"])
check("ftp is UNKNOWN", rel("ftp://files.example.com/x") == "UNKNOWN")
check("a bare IP address is UNKNOWN", rel("http://192.168.1.1/x") == "UNKNOWN" and "ip_host" in classify_url("http://192.168.1.1/x")["flags"])
check("text that is not a URL is UNKNOWN", rel("not a url at all") == "UNKNOWN")
check("a URL without a scheme still works", rel("www.imf.org/data") == "OFFICIAL")
check("ec.europa.eu and europa.eu itself are OFFICIAL", rel("https://ec.europa.eu/eurostat") == "OFFICIAL" and rel("https://europa.eu/") == "OFFICIAL")
check("SPOOF: europa.eu.evil.com and noteuropa.eu are NOT official", rel("https://europa.eu.evil.com/") == "GENERAL" and rel("https://noteuropa.eu/") == "GENERAL" and rel("https://x.noimf.org/") == "GENERAL")
check("SPOOF: imf.org.evil.com is NOT official", rel("https://imf.org.evil.com/report") == "GENERAL")
check("SPOOF: gov.evil.com is NOT official", rel("https://gov.evil.com") == "GENERAL" and rel("https://www.example.gov.evil.com") == "GENERAL")
check("SPOOF: a path that says gov.uk is NOT official", rel("https://evil.com/gov.uk/page") == "GENERAL")
check("SPOOF: user-info trick https://imf.org@evil.com is judged by the real host", rel("https://imf.org@evil.com/") == "GENERAL")
check("every basis says it is not a verdict on truth", all("NOT a judgement" in classify_url(u)["basis"] for u in ("https://imf.org", "", "https://a.com", "ftp://x.com")))

H.section("3) evaluating a set of results")
long_text = "Euro area inflation edged lower as energy prices eased across the region, analysts said. " * 12
results = [
    {"title": "Euro area inflation rate", "url": "https://www.ecb.europa.eu/stats",
     "highlights": ["Euro area inflation was 2.1% in March 2026.", "Core inflation excluding energy was lower."], "published": "2026-11-29"},
    {"title": "Inflation news", "url": "https://www.example.com/news", "highlights": ["Inflation in the euro area stood at 2.1% in March."]},
    {"title": "Football results", "url": "https://sports.example.org/x", "highlights": ["The match ended in a draw after extra time."]},
    {"title": "Inflation news (copy)", "url": "https://copycat.net/story", "highlights": ["Inflation in the euro area stood at 2.1% in March."]},
    {"title": "More inflation news", "url": "https://www.example.com/other", "highlights": ["Euro area inflation edged lower in the spring."]},
    {"title": "Long page", "url": "https://long.example.net/p", "highlights": [long_text]},
]
terms = content_terms("Explain euro area inflation")
out = EV.evaluate(results, terms, AS_OF, "CURRENT")
S = {s["id"]: s for s in out["sources"]}
check("six sources with sequential ids", [s["id"] for s in out["sources"]] == [f"S{i}" for i in range(1, 7)])
check("the official source is OFFICIAL with its weight", S["S1"]["reliability"] == "OFFICIAL" and S["S1"]["reliability_weight"] == 0.9)
check("a dated field is used and labelled as a field", S["S1"]["published_basis"] == "field" and S["S1"]["published"].startswith("2026-11-29"))
check("2 days old for a CURRENT question -> FRESH", S["S1"]["freshness"]["class"] == "FRESH", S["S1"]["freshness"])
check("an undated source is UNDATED, basis none", S["S2"]["freshness"]["class"] == "UNDATED" and S["S2"]["published_basis"] == "none" and S["S2"]["published"] is None)
check("off-topic source is flagged", S["S3"]["off_topic"] is True and S["S3"]["relevance"] < 0.15, S["S3"]["relevance"])
check("on-topic sources are not flagged", not S["S1"]["off_topic"] and S["S1"]["relevance"] > S["S3"]["relevance"])
check("same registrable domain -> same independence group", S["S2"]["independence_group"] == S["S5"]["independence_group"])
check("near-identical text on another domain -> same group", S["S2"]["independence_group"] == S["S4"]["independence_group"])
check("a distinct source has its own group", S["S1"]["independence_group"] not in (S["S2"]["independence_group"], S["S3"]["independence_group"]))
sm = out["summary"]
check("independent source count counts GROUPS (6 sources -> 4 groups)", sm["independent_source_count"] == 4, sm)
check("relevant independent count excludes the off-topic group", sm["independent_relevant_source_count"] == 3, sm)
check("undated sources are listed in the summary", set(sm["undated_sources"]) >= {"S2", "S3", "S4", "S5", "S6"}, sm["undated_sources"])
check("reliability counts add up", sum(sm["by_reliability"].values()) == 6)
check("groups map is returned for the contradiction finder", out["groups"]["S2"] == S["S2"]["independence_group"] and len(out["groups"]) == 6)
check("limits are stated", len(out["limits"]) >= 4 and any("not a judgement" in l for l in out["limits"]))

E = out["evidence"]
check("evidence = every highlight, verbatim and in order", [e["text"] for e in E[:3]] == ["Euro area inflation was 2.1% in March 2026.", "Core inflation excluding energy was lower.", "Inflation in the euro area stood at 2.1% in March."])
check("evidence ids are sequential and link to sources", [e["id"] for e in E] == [f"E{i}" for i in range(1, len(E) + 1)] and E[0]["source_id"] == "S1" and E[2]["source_id"] == "S2")
check("numbers are attached to evidence", E[0]["numbers"] and E[0]["numbers"][0]["value"] == 2.1)
check("dates mentioned are attached to evidence", E[0]["dates"] and E[0]["dates"][0]["iso"] == "2026-03")
long_item = next(e for e in E if e["source_id"] == "S6")
check("a long highlight is cut at 400 chars and flagged", len(long_item["text"]) == 400 and long_item["truncated"] is True and E[0]["truncated"] is False)
check("the cut text is an exact prefix of the original (verbatim)", long_text.startswith(long_item["text"]))

two = EV.evaluate([{"title": "ECB", "url": "https://www.ecb.europa.eu/a", "highlights": ["Euro area inflation was 2.1% in March."]},
                   {"title": "Eurostat", "url": "https://ec.europa.eu/eurostat/b", "highlights": ["Inflation in the euro area stood at 2.1% in March, Eurostat said."]}], terms, AS_OF, "CURRENT")
check("ECB and Eurostat are two independence groups (different institutions)", two["summary"]["independent_source_count"] == 2, two["groups"])

H.section("4) publication dates: fields, labelled text, and everything else")
r = EV.evaluate([{"title": "t", "url": "https://a.com", "highlights": ["Published: March 5, 2026 - inflation eased in the euro area."]}], terms, AS_OF, "CURRENT")
s = r["sources"][0]
check("an explicit 'Published:' label is used and marked as text-derived", s["published_basis"] == "text" and s["published"].startswith("2026-03-05"), s)
r = EV.evaluate([{"title": "t", "url": "https://a.com", "highlights": ["On March 5, 2026 the euro area inflation figure was released."]}], terms, AS_OF, "CURRENT")
check("a date that is merely MENTIONED is not a publication date -> UNDATED", r["sources"][0]["freshness"]["class"] == "UNDATED" and r["sources"][0]["published_basis"] == "none")
check("published_from_text finds 'Last updated 2026-02-01'", published_from_text("", ["Last updated 2026-02-01 by staff"])[0].month == 2)
check("published_from_text returns None for unlabelled dates", published_from_text("Report from 2026-02-01", ["nothing"]) is None)
r = EV.evaluate([{"title": "t", "url": "https://a.com", "highlights": ["x inflation"], "published": "n/a", "date": "2026-11-20"}], terms, AS_OF, "CURRENT")
check("an unusable date field is skipped; the next field is tried", r["sources"][0]["published"].startswith("2026-11-20"))
r = EV.evaluate([{"title": "t", "url": "https://a.com", "highlights": ["inflation euro area"], "published": "2027-05-01"}], terms, AS_OF, "CURRENT")
check("a future publication date is FUTURE_DATED and listed with the undated", r["sources"][0]["freshness"]["class"] == "FUTURE_DATED" and r["summary"]["undated_sources"] == ["S1"])
old = [{"title": "Old study", "url": "https://a.org", "highlights": ["Euro area inflation history."], "published": "1999-01-01"}]
r = EV.evaluate(old, terms, AS_OF, "HISTORICAL")
check("a HISTORICAL question does not penalise an old source", r["sources"][0]["freshness"]["class"] == "NOT_TIME_SENSITIVE" and r["summary"]["stale_sources"] == [])
r = EV.evaluate(old, terms, AS_OF, "CURRENT")
check("the same old source is STALE for a CURRENT question", r["sources"][0]["freshness"]["class"] == "STALE" and r["summary"]["stale_sources"] == ["S1"])

H.section("5) input shapes and limits")
check("None -> empty, no error", EV.evaluate(None, terms, AS_OF, "CURRENT")["sources"] == [])
r = EV.evaluate("not a list", terms, AS_OF, "CURRENT")
check("a non-list is ignored with a warning", r["sources"] == [] and r["warnings"])
r = EV.evaluate([None, 5, "x", {"url": "https://a.com"}, {"title": "ok", "highlights": ["inflation euro"]}], terms, AS_OF, "CURRENT")
check("junk entries are skipped and counted", len(r["sources"]) == 1 and any("skipped" in w for w in r["warnings"]), r["warnings"])
r = EV.evaluate([{"title": "t", "snippet": "inflation in the euro area rose"}], terms, AS_OF, "CURRENT")
check("a 'snippet' field is accepted when there are no highlights", r["evidence"] and r["evidence"][0]["text"].startswith("inflation"))
r = EV.evaluate([{"title": "t", "highlights": "a single string highlight about inflation"}], terms, AS_OF, "CURRENT")
check("a single-string highlight is accepted", len(r["evidence"]) == 1)
r = EV.evaluate([{"title": "t\x00\x07", "url": "https://a.com", "highlights": ["bad\x00chars\x1b here"]}], terms, AS_OF, "CURRENT")
check("control characters are replaced, not passed on", "\x00" not in r["evidence"][0]["text"] and "\x1b" not in r["evidence"][0]["text"])
many = [{"title": f"t{i}", "url": f"https://site{i}.com/x", "highlights": [f"inflation euro area item {i}"]} for i in range(100)]
r = EV.evaluate(many, terms, AS_OF, "CURRENT")
check("at most 60 sources are evaluated, with a warning", len(r["sources"]) == 60 and any("60" in w for w in r["warnings"]))
r = EV.evaluate([{"title": "t", "highlights": [f"inflation {i}" for i in range(50)]}], terms, AS_OF, "CURRENT")
check("at most 12 highlights per source", len(r["evidence"]) == 12)
r = EV.evaluate([{"title": "t", "highlights": ["x"]}], [], AS_OF, "CURRENT")
check("no topic terms -> relevance cannot be scored, and that is said", any("relevance" in w for w in r["warnings"]) and not r["sources"][0]["off_topic"])
check("a result carries no hidden state between calls", EV.evaluate(results, terms, AS_OF, "CURRENT")["summary"] == out["summary"])
check("output is JSON-serialisable", bool(json.dumps(out)))

H.section("6) relevance helpers")
check("instruction words are dropped from topic terms", topic_terms(["explain", "inflation", "two", "inflation", "compare"]) == ["inflation"])
docs = [content_terms("euro area inflation fell"), content_terms("football match draw"), content_terms("euro area")]
scores = bm25_relevance(docs, ["euro", "area", "inflation"])
check("full coverage scores highest, no coverage scores 0", scores[0] == max(scores) and scores[1] == 0.0 and 0 < scores[2] < scores[0], scores)
check("no terms -> zeros; no documents -> empty", bm25_relevance(docs, []) == [0.0, 0.0, 0.0] and bm25_relevance([], ["a"]) == [])
check("scores stay within 0..1", all(0.0 <= s <= 1.0 for s in bm25_relevance([["inflation"] * 50], ["inflation"])))

raise SystemExit(H.finish())
