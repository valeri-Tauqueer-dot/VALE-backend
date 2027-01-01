"""
VALE Wikidata importer - batch 3 of the plan.

Finds real organisations with a real official website, straight from
Wikidata's own public data, and saves each one as a small candidate row in
storage (url, title, source="wikidata-import"). Nothing here is marked as a
checked, working feed yet - that is the next batch's job (the link finder
and health checker). This file only answers one question: "what
organisations exist, and where is their homepage?"

Today it covers eight groups:
    - central banks (one per country - Wikidata property P1582)
    - stock exchanges (Wikidata class Q11691)
    - newspapers (Wikidata class Q11032)
    - news agencies (Wikidata class Q1193236)
    - television stations (Wikidata class Q1616075)
    - radio stations (Wikidata class Q14350)
    - finance ministries (Wikidata class Q15711797 - confirmed by
      cross-checking real entries: Netherlands, Canada and Bavaria's
      finance ministries all carry this same class)
    - financial regulators (filtered from Wikidata class Q327333,
      "government agency" - confirmed real, 100,000+ real entities
      worldwide, most unrelated to markets. Kept only if the entity's
      own English label matches a finance-regulator word - securities,
      exchange commission, financial conduct, monetary authority,
      insurance regulator, banking supervision, financial services
      authority, anti-money-laundering, and similar - the exact same
      "huge real pool, keyword-filtered" approach api_directory_import.py
      already uses on the APIs.guru directory. This is the single
      biggest safe lever added so far: one real, confirmed Wikidata
      class, filtered down to the slice that actually matters for
      market evidence, with zero invented rows)

The first two move markets directly; the rest are where DRIVER's actual
evidence (news) comes from, and Wikidata holds thousands of them
worldwide with a real official-website property - by far the biggest real
lever for growing the candidate list toward a much bigger real number,
without inventing a single fake row.

A "credit rating agency" group was looked for again and still has no
single clean, confirmed Wikidata class (same conclusion as before) -
not added, rather than guess at one.

More groups can be added later just by adding another entry to QUERIES
below - nothing else needs to change.

Run it on its own:
    python -m search_engine.wikidata_import

Or import and call run() from anywhere else (a GitHub Actions job, a
manual button, a future wave runner).
"""
from __future__ import annotations

import sys
import time
from typing import Any, Dict, List

import requests

SPARQL_ENDPOINT = "https://query.wikidata.org/sparql"
USER_AGENT = "VALE-research-bot/0.2 (personal learning project; wikidata-import)"
TIMEOUT = (10, 60)  # connect, read - Wikidata's shared query service can be slow
ROW_LIMIT = 5000     # a safety cap per group, not a target to reach - raised
                      # from 2000 since groups like newspaper/TV/radio very
                      # likely have more than 2000 real matches worldwide and
                      # were being cut off early. Still a cap, not a push to
                      # fake a number - if Render's free tier ever struggles
                      # with a save this size, lower this back down

# One line per group: a short name, and the SPARQL query that finds it.
# Every query asks for an official website (P856) in the same breath as the
# organisation itself, so a row with no website is simply never returned -
# nothing extra to filter out afterwards. Every query uses the same
# ?item / ?itemLabel / ?website names so one parser works for all of them.
QUERIES: Dict[str, str] = {
    "central bank": f"""
        SELECT DISTINCT ?item ?itemLabel ?website WHERE {{
            ?country wdt:P1582 ?item .
            ?item wdt:P856 ?website .
            SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
        }}
        LIMIT {ROW_LIMIT}
    """,
    "stock exchange": f"""
        SELECT DISTINCT ?item ?itemLabel ?website WHERE {{
            ?item wdt:P31 wd:Q11691 .
            ?item wdt:P856 ?website .
            SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
        }}
        LIMIT {ROW_LIMIT}
    """,
    "newspaper": f"""
        SELECT DISTINCT ?item ?itemLabel ?website WHERE {{
            ?item wdt:P31 wd:Q11032 .
            ?item wdt:P856 ?website .
            SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
        }}
        LIMIT {ROW_LIMIT}
    """,
    "news agency": f"""
        SELECT DISTINCT ?item ?itemLabel ?website WHERE {{
            ?item wdt:P31 wd:Q1193236 .
            ?item wdt:P856 ?website .
            SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
        }}
        LIMIT {ROW_LIMIT}
    """,
    "television station": f"""
        SELECT DISTINCT ?item ?itemLabel ?website WHERE {{
            ?item wdt:P31 wd:Q1616075 .
            ?item wdt:P856 ?website .
            SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
        }}
        LIMIT {ROW_LIMIT}
    """,
    "radio station": f"""
        SELECT DISTINCT ?item ?itemLabel ?website WHERE {{
            ?item wdt:P31 wd:Q14350 .
            ?item wdt:P856 ?website .
            SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
        }}
        LIMIT {ROW_LIMIT}
    """,
    "finance ministry": f"""
        SELECT DISTINCT ?item ?itemLabel ?website WHERE {{
            ?item wdt:P31 wd:Q15711797 .
            ?item wdt:P856 ?website .
            SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
        }}
        LIMIT {ROW_LIMIT}
    """,
    # "government agency" (Q327333) is real and confirmed but huge and
    # mostly unrelated to markets (NASA, embassies, parks agencies, ...).
    # Filtered here, server-side, down to just the ones whose own English
    # label reads like a financial regulator - same idea as
    # api_directory_import.py's KEYWORDS filter, applied to Wikidata
    # instead of APIs.guru. Add a word to the REGEX below any time and
    # more of the real 100,000+ pool opens up - nothing else needs to
    # change.
    "financial regulator": f"""
        SELECT DISTINCT ?item ?itemLabel ?website WHERE {{
            ?item wdt:P31 wd:Q327333 .
            ?item wdt:P856 ?website .
            ?item rdfs:label ?enLabel .
            FILTER(LANG(?enLabel) = "en")
            FILTER(
                REGEX(?enLabel, "securities|exchange commission|financial conduct|monetary authority|insurance regulat|banking supervis|capital markets authority|financial services authority|financial supervisory|financial regulat|anti-?money laundering|deposit insurance|financial ombudsman|exchange control", "i")
            )
            SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
        }}
        LIMIT {ROW_LIMIT}
    """,
    # Confirmed real, direct from wikidata.org itself: Q1061648 is
    # "sovereign wealth fund" (29 real Wikipedia sitelinks). These move
    # real money at a national scale - Norway's, Singapore's, UAE's, etc.
    "sovereign wealth fund": f"""
        SELECT DISTINCT ?item ?itemLabel ?website WHERE {{
            ?item wdt:P31 wd:Q1061648 .
            ?item wdt:P856 ?website .
            SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
        }}
        LIMIT {ROW_LIMIT}
    """,
    # Confirmed real, direct from wikidata.org itself: Q182103 is
    # "pension fund". Some of the largest real institutional investors
    # in the world (Japan's GPIF alone holds well over a trillion
    # dollars) - real, market-moving, and currently missing entirely.
    "pension fund": f"""
        SELECT DISTINCT ?item ?itemLabel ?website WHERE {{
            ?item wdt:P31 wd:Q182103 .
            ?item wdt:P856 ?website .
            SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
        }}
        LIMIT {ROW_LIMIT}
    """,
}


def _run_query(sparql: str) -> List[Dict[str, str]]:
    """Ask Wikidata's own query service one question. Never raises."""

    try:
        response = requests.get(
            SPARQL_ENDPOINT,
            params={"query": sparql, "format": "json"},
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/sparql-results+json",
            },
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        bindings = response.json().get("results", {}).get("bindings", [])

        rows: List[Dict[str, str]] = []
        for entry in bindings:
            name = entry.get("itemLabel", {}).get("value", "").strip()
            website = entry.get("website", {}).get("value", "").strip()
            if name and website:
                rows.append({"name": name, "website": website})
        return rows

    except Exception as error:
        print("WIKIDATA IMPORT: query failed:", type(error).__name__, flush=True)
        return []


def run() -> int:
    """
    Run every group's query and save each result as a tiny candidate row.
    Returns how many new rows were actually saved (duplicates don't count).
    """

    saved_total = 0

    for group, sparql in QUERIES.items():
        rows = _run_query(sparql)
        print(f"WIKIDATA IMPORT: {group} -> {len(rows)} found", flush=True)

        docs = [
            {
                "url": row["website"],
                "title": row["name"],
                "body": f"{group} (imported from Wikidata)",
                "source": "wikidata-import",
                "market": "global",
            }
            for row in rows
        ]

        try:
            from search_engine import storage
            saved = storage.save_many(docs)
        except Exception as error:
            print("WIKIDATA IMPORT: storage save failed:", type(error).__name__, flush=True)
            saved = 0

        saved_total += saved
        print(f"WIKIDATA IMPORT: {group} -> {saved} new rows saved", flush=True)

        # Be polite to Wikidata's shared, free query service between groups.
        time.sleep(1)

    print(f"WIKIDATA IMPORT: done, {saved_total} new rows total", flush=True)
    return saved_total


if __name__ == "__main__":
    sys.exit(0 if run() >= 0 else 1)
