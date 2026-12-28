"""
VALE catalog stats - a small, read-only summary of how the source catalog
is really growing, for GET /catalog-stats. Never changes anything; only
counts what has already been saved for real, so the number on screen is
always the real one, not a guess.
"""
from __future__ import annotations

from typing import Any, Dict

IMPORT_SOURCES = ("wikidata-import", "api-directory-import")
CONFIRMED_SOURCE = "link-finder"
TARGET = 10_000  # the user's current real-growth target - a target, not a thing to fake
FAILING_MIN = 3  # a source counts as "failing" once it has missed this many checks in a row


def summary() -> Dict[str, Any]:
    """
    How many candidate homepages exist, how many are confirmed working
    feeds, how far that is from the current target, and which sources
    keep failing health checks. Never raises - a count that fails just
    comes back as 0 (or empty) for that one part.
    """

    from search_engine import storage
    from search_engine import source_state

    by_source: Dict[str, int] = {}
    for source in IMPORT_SOURCES + (CONFIRMED_SOURCE,):
        try:
            by_source[source] = storage.count_by_source(source)
        except Exception as error:
            print(f"CATALOG STATS: count failed for {source}:", type(error).__name__, flush=True)
            by_source[source] = 0

    candidates = sum(by_source.get(source, 0) for source in IMPORT_SOURCES)
    confirmed = by_source.get(CONFIRMED_SOURCE, 0)

    try:
        total_saved = storage.count()
    except Exception as error:
        print("CATALOG STATS: total count failed:", type(error).__name__, flush=True)
        total_saved = candidates + confirmed

    percent_of_target = None
    if TARGET:
        percent_of_target = round(min(100.0, (total_saved / TARGET) * 100), 1)

    try:
        failing_rows = source_state.failing(min_failures=FAILING_MIN, limit=100)
    except Exception as error:
        print("CATALOG STATS: failing list failed:", type(error).__name__, flush=True)
        failing_rows = []

    failing_sources = [
        {
            "url": row.get("url"),
            "name": row.get("name"),
            "consecutive_failures": row.get("consecutive_failures"),
            "last_error": row.get("last_error"),
        }
        for row in failing_rows
    ]

    return {
        "candidates_found": candidates,
        "confirmed_working_feeds": confirmed,
        "total_saved_rows": total_saved,
        "target": TARGET,
        "percent_of_target": percent_of_target,
        "by_source": by_source,
        "failing_sources_count": len(failing_sources),
        "failing_sources": failing_sources,
        "note": (
            "candidates_found are homepages the importers saved, not yet proven "
            "to have a real working feed. confirmed_working_feeds are the ones "
            "link_finder actually confirmed. This grows on its own through the "
            "scheduled workflows over real time, never all at once. "
            "failing_sources reports what has broken repeatedly - it never "
            "removes or hides anything automatically."
        ),
    }
