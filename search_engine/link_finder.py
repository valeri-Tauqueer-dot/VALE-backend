"""
VALE link finder - batch 4 of the plan (the "find feeds" half).

wikidata_import.py and api_directory_import.py only ever save an
organisation's plain homepage - a guess, not a confirmed working feed.
This file visits each one, looks for the feed link the website itself
already advertises (the same <link rel="alternate" type="application/
rss+xml"> tag every feed reader looks for), and - only if that feed
actually loads and has real entries in it - saves it as a new, confirmed
row.

Nothing from the importers is ever deleted or changed here; a real,
working feed is simply added alongside it, with source="link-finder" so
later batches can tell a confirmed feed apart from a plain guess.

Every homepage this file attempts - whether or not a feed was found - is
remembered through source_state.py, the same "have we seen this?" ledger
wave_runner.py already uses. Without this, _candidates() would just keep
handing back the same newest rows forever; with it, each run naturally
moves on to homepages never tried before. SHARD_INDEX / SHARD_COUNT work
the same way they do in wave_runner.py, so a scheduled workflow can run
several shards in parallel and work through a large, growing candidate
list far faster than one worker alone.

Run it on its own:
    python -m search_engine.link_finder

Or one shard of many (SHARD_COUNT=1 means "I am the only worker"):
    SHARD_INDEX=0 SHARD_COUNT=1 python -m search_engine.link_finder

The other half of this batch - testing every saved link again and again,
every day, to catch ones that break later - is the health checker, coming
as the next file.
"""
from __future__ import annotations

import os
import sys
import time
from typing import Any, Dict, List
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from search_engine.live_fetch import CONNECT_TIMEOUT, HEADERS, READ_TIMEOUT, parse_feed_bytes

IMPORT_SOURCES = ("wikidata-import", "api-directory-import")
MAX_PER_RUN = 200     # a safety cap so one worker's run can't take forever
POOL_SIZE = 2000      # how wide a net _candidates() casts per import source, before filtering
PAUSE_SECONDS = 0.5   # be polite between different websites


def _find_feed_link(homepage_url: str, html: bytes) -> str:
    """Look for the feed link a page itself advertises. Never raises."""

    try:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup.find_all("link", rel="alternate"):
            kind = (tag.get("type") or "").lower()
            href = tag.get("href") or ""
            if href and ("rss" in kind or "atom" in kind or "xml" in kind):
                return urljoin(homepage_url, href)
    except Exception as error:
        print("LINK FINDER: could not read a page's links:", type(error).__name__, flush=True)

    return ""


def _confirmed_feed(feed_url: str) -> bool:
    """True only if the feed actually loads and has real entries inside it."""

    try:
        response = requests.get(feed_url, headers=HEADERS, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
        response.raise_for_status()
        return len(parse_feed_bytes(response.content)) > 0

    except Exception as error:
        print("LINK FINDER: feed did not check out:", type(error).__name__, flush=True)
        return False


def _my_slice(items: List[Dict[str, Any]], shard_index: int, shard_count: int) -> List[Dict[str, Any]]:
    """Only the items this one worker is responsible for - every item goes
    to exactly one worker. Same split wave_runner.py already uses."""

    if shard_count <= 1:
        return items
    return [item for position, item in enumerate(items) if position % shard_count == shard_index]


def _candidates() -> List[Dict[str, Any]]:
    """
    Homepages the importers saved that link_finder has never attempted
    before, widest pool first (POOL_SIZE per import source). Already-
    attempted URLs - whether a feed was found or not - are skipped using
    source_state.known_urls(), so this naturally moves on to new
    candidates each time instead of handing back the same newest rows
    forever. Never raises.
    """

    try:
        from search_engine import storage, source_state
    except Exception as error:
        print("LINK FINDER: storage is not available:", type(error).__name__, flush=True)
        return []

    rows: List[Dict[str, Any]] = []
    for source in IMPORT_SOURCES:
        try:
            rows.extend(storage.list_by_source(source, limit=POOL_SIZE))
        except Exception as error:
            print("LINK FINDER: could not read candidates:", type(error).__name__, flush=True)

    already_tried = source_state.known_urls()
    return [row for row in rows if row.get("url") and row["url"] not in already_tried]


def run() -> int:
    """
    Visit this worker's slice of never-yet-tried homepages, look for a
    real feed, and save only the ones confirmed to actually work. Every
    attempt - found or not - is remembered through source_state, so the
    next run (by hand, or the next scheduled shard) naturally advances to
    new candidates instead of re-checking the same ones.

    Reads SHARD_INDEX / SHARD_COUNT the same way wave_runner.py does, so
    a scheduled workflow can run several shards in parallel to work
    through a large candidate list faster. SHARD_COUNT=1 (the default)
    means "I am the only worker."
    Returns how many new, confirmed feeds were saved.
    """

    from search_engine import source_state

    shard_index = int(os.environ.get("SHARD_INDEX", "0"))
    shard_count = max(1, int(os.environ.get("SHARD_COUNT", "1")))

    candidates = _my_slice(_candidates(), shard_index, shard_count)[:MAX_PER_RUN]
    print(
        f"LINK FINDER: shard {shard_index}/{shard_count} -> checking {len(candidates)} never-tried homepages",
        flush=True,
    )

    found: List[Dict[str, Any]] = []

    for doc in candidates:
        homepage = doc.get("url", "")
        name = doc.get("title", "")
        if not homepage:
            continue

        feed_url = ""
        error_text = ""
        try:
            response = requests.get(homepage, headers=HEADERS, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
            response.raise_for_status()
            feed_url = _find_feed_link(homepage, response.content)
        except Exception as error:
            error_text = type(error).__name__
            print(f"LINK FINDER: could not open {homepage}:", error_text, flush=True)

        confirmed = bool(feed_url) and _confirmed_feed(feed_url)

        if confirmed:
            found.append(
                {
                    "url": feed_url,
                    "title": name,
                    "body": "confirmed working feed",
                    "source": "link-finder",
                    "market": doc.get("market", ""),
                }
            )
            print(f"LINK FINDER: found a real feed for {name}", flush=True)

        source_state.remember(
            homepage,
            name=name,
            source=doc.get("source", "link-finder"),
            healthy=confirmed,
            error="" if confirmed else (error_text or "no feed link found"),
        )

        time.sleep(PAUSE_SECONDS)

    try:
        from search_engine import storage
        saved = storage.save_many(found)
    except Exception as error:
        print("LINK FINDER: storage save failed:", type(error).__name__, flush=True)
        saved = 0

    print(f"LINK FINDER: done, {saved} confirmed feeds saved", flush=True)
    return saved


if __name__ == "__main__":
    sys.exit(0 if run() >= 0 else 1)
