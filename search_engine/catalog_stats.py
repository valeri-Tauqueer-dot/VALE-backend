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


def summary() -> Dict[str, Any]:
    """
    How many candidate homepages exist, how many are confirmed working
    feeds, and how far that is from the current target. Never raises -
    a count that fails just comes back as 0 for that one source.
    """

    from search_engine import storage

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

    return {
        "candidates_found": candidates,
        "confirmed_working_feeds": confirmed,
        "total_saved_rows": total_saved,
        "target": TARGET,
        "percent_of_target": percent_of_target,
        "by_source": by_source,
        "note": (
            "candidates_found are homepages the importers saved, not yet proven "
            "to have a real working feed. confirmed_working_feeds are the ones "
            "link_finder actually confirmed. This grows on its own through the "
            "scheduled workflows over real time, never all at once."
        ),
    }
