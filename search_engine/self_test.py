"""
VALE self-test - batch 5 of the plan.

Everything else in search_engine/ either does work quietly in the
background, or stays silent until something goes wrong. This file is
different on purpose: run it, and it actually TRIES each piece, right
now, live, and reports in plain words what worked and what didn't - so
checking on VALE never means digging through logs.

Checks, in order:
    1. storage      - can VALE read anything it has already saved?
    2. DRIVER        - does a real live search actually return something?
    3. source state  - how many sources are tracked, how many are due
    4. optional extras - providers (Brave/Tavily) and the AI helper
                         (Groq) - "off" is a normal, healthy answer here,
                         not a failure, since neither needs a key to be
                         safe; this just says whether a key is set.

Never raises - a piece that fails just gets its own entry so you know
which one.
"""
from __future__ import annotations

import json
import time
from typing import Any, Dict


def _check_storage() -> Dict[str, Any]:
    try:
        from search_engine import storage
        total = storage.count()
        return {"ok": True, "total_saved": total}
    except Exception as error:
        return {"ok": False, "error": type(error).__name__}


def _check_driver() -> Dict[str, Any]:
    try:
        from DRIVER import driver_brain
        started = time.time()
        results = driver_brain.search_web("gold price today", 3)
        return {
            "ok": len(results) > 0,
            "results_found": len(results),
            "took_ms": int((time.time() - started) * 1000),
        }
    except Exception as error:
        return {"ok": False, "error": type(error).__name__}


def _check_source_state() -> Dict[str, Any]:
    try:
        from search_engine import source_state
        return {
            "ok": True,
            "known_sources": len(source_state.known_urls()),
            "due_for_check": len(source_state.due_for_check(max_age_hours=6, limit=2000)),
        }
    except Exception as error:
        return {"ok": False, "error": type(error).__name__}



def _check_local_search_components() -> Dict[str, Any]:
    """Offline checks for catalog integrity, query routing, parsers and ranking."""
    try:
        from collections import Counter
        from search_engine import live_fetch, meaning_search, searcher, source_registry

        sources = source_registry.SOURCES
        ids = [source.id for source in sources]
        duplicates = sorted(key for key, count in Counter(ids).items() if count > 1)
        unsupported = [source.id for source in sources if not live_fetch.can_search_live(source)]

        route_expectations = {
            "weather alerts": {"feed-noaa-weather"},
            "gold": {"feed-oilprice", "feed-investing-commodities"},
            "India RBI": {"feed-rbi-press"},
            "AI research paper": {"openalex-works"},
        }
        route_results = {}
        for query, expected in route_expectations.items():
            selected = {source.id for source in searcher._choose_live_sources(query)["sources"]}
            route_results[query] = {"ok": expected.issubset(selected), "expected": sorted(expected), "selected": sorted(selected)}

        fixtures = {
            "gdelt_doc": {"articles": [{"title": "T", "url": "https://example.test/a"}]},
            "wikipedia_search": {"query": {"search": [{"pageid": 1, "title": "T", "snippet": "S"}]}},
            "wikidata_search": {"search": [{"id": "Q1", "label": "T", "concepturi": "https://www.wikidata.org/wiki/Q1", "description": "S"}]},
            "openalex": {"results": [{"title": "T", "id": "https://example.test/a"}]},
            "crossref": {"message": {"items": [{"title": ["T"], "URL": "https://example.test/a"}]}},
            "openlibrary": {"docs": [{"title": "T", "key": "/works/OL1W"}]},
            "gutendex": {"results": [{"id": 1, "title": "T"}]},
            "federal_register": {"results": [{"title": "T", "html_url": "https://example.test/a"}]},
            "hn_algolia": {"hits": [{"title": "T", "url": "https://example.test/a", "objectID": "1"}]},
        }
        parser_results = {name: bool(parser(fixtures[name]) and parser(fixtures[name])[0].get("title"))
                          for name, parser in live_fetch.JSON_PARSERS.items()}
        meaning_ok = meaning_search.score("bitcoin market", "bitcoin market structure") > meaning_search.score("bitcoin market", "weather forecast")

        ok = bool(sources) and not duplicates and not unsupported and all(item["ok"] for item in route_results.values()) and all(parser_results.values()) and meaning_ok
        return {
            "ok": ok, "catalog_sources": len(sources), "enabled_sources": sum(source.enabled for source in sources),
            "verified_flags": sum(source.verified for source in sources), "duplicate_ids": duplicates,
            "unsupported_sources": unsupported, "route_checks": route_results,
            "parser_checks": parser_results, "meaning_ranker_ok": meaning_ok,
        }
    except Exception as error:
        return {"ok": False, "error": type(error).__name__}

def _check_extras() -> Dict[str, Any]:
    extras: Dict[str, Any] = {}

    try:
        from search_engine import providers
        extras["providers"] = "on" if providers.any_configured() else "off (no key set - this is fine)"
    except Exception as error:
        extras["providers"] = f"not loaded ({type(error).__name__})"

    try:
        from search_engine import ai_helper
        extras["ai_helper"] = "on" if ai_helper.is_configured() else "off (no key set - this is fine)"
    except Exception as error:
        extras["ai_helper"] = f"not loaded ({type(error).__name__})"

    try:
        from search_engine import meaning_search
        extras["meaning_search"] = "on" if meaning_search.score("test", "test") == 1.0 else "loaded but acting oddly"
    except Exception as error:
        extras["meaning_search"] = f"not loaded ({type(error).__name__})"

    try:
        from search_engine import source_reliability
        extras["source_reliability"] = {"ok": True, "most_seen": source_reliability.most_seen(limit=3)}
    except Exception as error:
        extras["source_reliability"] = f"not loaded ({type(error).__name__})"

    try:
        from DRIVER import bridge_to_legend  # noqa: F401 - only checking it loads; never called from here
        extras["bridge_to_legend"] = "loaded (call it yourself with a real LEGEND instance when ready)"
    except Exception as error:
        extras["bridge_to_legend"] = f"not loaded ({type(error).__name__})"

    return extras


def run() -> Dict[str, Any]:
    """The full self-test. Returns one plain, readable report."""

    storage_result = _check_storage()
    driver_result = _check_driver()
    state_result = _check_source_state()
    local_search_result = _check_local_search_components()
    extras_result = _check_extras()

    all_core_ok = (storage_result.get("ok") and driver_result.get("ok")
                   and state_result.get("ok") and local_search_result.get("ok"))

    return {
        "overall": "healthy" if all_core_ok else "needs attention",
        "storage": storage_result,
        "driver_live_search": driver_result,
        "source_state": state_result,
        "local_search_components": local_search_result,
        "optional_extras": extras_result,
    }


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, default=str))
