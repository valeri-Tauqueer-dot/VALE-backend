"""
VALE monthly cleanup - deletes old, unused links from the storage.py
document pool (search_documents), so it does not grow forever with rows
that nothing has ever actually read.

Deliberately conservative - a row is only ever deleted if BOTH are true:
  1. it was saved more than UNUSED_DAYS ago (default 30 - about a month,
     giving newly-imported candidates real time to actually get picked
     up as evidence before being judged "unused"),
  2. its url_hash was NOT used as real evidence at any point in that
     same window (see link_usage.py).

If link_usage.py cannot confirm what has been used recently, for any
reason, this run deletes nothing and says so - it would rather skip a
month of cleanup than ever risk deleting a link that is actually in use.

Never touches source_catalog.csv or source_registry.py - the hand-
curated routing catalog is a completely separate thing from the big
storage pool this file cleans, and is never affected by this at all.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

UNUSED_DAYS = 30


def run() -> None:
    from search_engine import link_usage, storage

    before = storage.count()

    cutoff = (datetime.now(timezone.utc) - timedelta(days=UNUSED_DAYS)).isoformat(timespec="seconds")

    used_hashes = link_usage.recently_used_hashes(within_days=UNUSED_DAYS)
    if used_hashes is None:
        print(
            "CLEANUP: could not confirm which links are in use right now - "
            "skipping this run, deleting nothing",
            flush=True,
        )
        return

    deleted = storage.delete_unused_before(cutoff, used_hashes)
    after = storage.count()

    print(
        f"CLEANUP: removed {deleted} link(s) unused for {UNUSED_DAYS}+ days "
        f"(total saved: {before} -> {after})",
        flush=True,
    )


if __name__ == "__main__":
    run()
