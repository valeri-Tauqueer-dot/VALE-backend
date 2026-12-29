"""
VALE search providers - batch 8's other half (search providers and
allowance counter).

Everything in source_registry.py is free and unlimited. These are
different: real search companies with their own, much bigger index of
the whole web, free only up to a monthly amount, then paid. This file
calls them - but only through allowance_counter.py, which is checked
BEFORE every call and updated AFTER every call, so VALE can never go
over the free amount by accident.

Needs an API key to do anything:
    BRAVE_API_KEY      - https://brave.com/search/api/      (free tier: 2,000/month)
    TAVILY_API_KEY     - https://tavily.com                  (free tier: 1,000 credits/month)
    FIRECRAWL_API_KEY  - https://firecrawl.dev                (free tier: 1,000 credits/month;
                                                                search costs 2 credits per 10 results)
    SERPAPI_API_KEY    - https://serpapi.com                  (free tier: 250 searches/month)
    LINKUP_API_KEY     - https://app.linkup.so                (a recurring free credit top-up
                                                                each month - the reported amount
                                                                has changed more than once, seen
                                                                anywhere from $5 to $20/month on
                                                                Linkup's own pages. Treated here as
                                                                1,000 standard searches/month, a
                                                                conservative floor - check your
                                                                real account balance after signing
                                                                up and raise LINKUP's number in
                                                                allowance_counter.py if you have more)

None of these are required - a provider with no key configured is simply
skipped, the same safe way every optional piece of search_engine/
behaves when something it needs is missing.

Google's Custom Search JSON API (the other free option from the user's
original plan) is deliberately NOT included here: as of this file being
written, Google's own documentation says that API is closed to new
customers and is being fully discontinued on January 1, 2027 for
existing customers too - so there would be no way for the user to
actually get a working key for it.

All five providers now run AT ONCE through search_all() (a small thread
pool), not one after another and not held back as a last resort -
DRIVER (driver_brain.py) calls search_all() in parallel alongside its
own live catalog check and its stored-database check, every question.

Shares the exact shape every other search_engine piece uses:
    [{"title": str, "url": str, "snippet": str, "source": str}, ...]
"""
from __future__ import annotations

import concurrent.futures
import os
from typing import Any, Dict, List

import requests

from search_engine import allowance_counter

TIMEOUT = (5.0, 10.0)
HEADERS_BASE = {"User-Agent": "VALE-research-bot/0.2 (personal learning project)"}


def _brave_configured() -> bool:
    return bool(os.getenv("BRAVE_API_KEY", "").strip())


def _tavily_configured() -> bool:
    return bool(os.getenv("TAVILY_API_KEY", "").strip())


def _firecrawl_configured() -> bool:
    return bool(os.getenv("FIRECRAWL_API_KEY", "").strip())


def _serpapi_configured() -> bool:
    return bool(os.getenv("SERPAPI_API_KEY", "").strip())


def _linkup_configured() -> bool:
    return bool(os.getenv("LINKUP_API_KEY", "").strip())


def search_brave(query: str, num_results: int = 5) -> List[Dict[str, Any]]:
    """Ask Brave's own web index. Never raises; returns [] if not configured, out of allowance, or it fails."""

    key = os.getenv("BRAVE_API_KEY", "").strip()
    if not key or not query:
        return []

    if not allowance_counter.can_use("brave"):
        print("PROVIDERS: brave skipped - this month's free amount is used up", flush=True)
        return []

    try:
        response = requests.get(
            "https://api.search.brave.com/res/v1/web/search",
            params={"q": query, "count": max(1, min(num_results, 20))},
            headers={**HEADERS_BASE, "Accept": "application/json", "X-Subscription-Token": key},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        allowance_counter.record_use("brave")

        hits = response.json().get("web", {}).get("results", [])
        return [
            {
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "snippet": item.get("description", ""),
                "source": "brave",
            }
            for item in hits
        ]

    except Exception as error:
        print("PROVIDERS: brave call failed:", type(error).__name__, flush=True)
        return []


def search_tavily(query: str, num_results: int = 5) -> List[Dict[str, Any]]:
    """Ask Tavily's search API. Never raises; returns [] if not configured, out of allowance, or it fails."""

    key = os.getenv("TAVILY_API_KEY", "").strip()
    if not key or not query:
        return []

    if not allowance_counter.can_use("tavily"):
        print("PROVIDERS: tavily skipped - this month's free amount is used up", flush=True)
        return []

    try:
        response = requests.post(
            "https://api.tavily.com/search",
            json={"query": query, "max_results": max(1, min(num_results, 20))},
            headers={**HEADERS_BASE, "Content-Type": "application/json", "Authorization": f"Bearer {key}"},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        allowance_counter.record_use("tavily")

        hits = response.json().get("results", [])
        return [
            {
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "snippet": item.get("content", ""),
                "source": "tavily",
            }
            for item in hits
        ]

    except Exception as error:
        print("PROVIDERS: tavily call failed:", type(error).__name__, flush=True)
        return []


def search_firecrawl(query: str, num_results: int = 5) -> List[Dict[str, Any]]:
    """Ask Firecrawl's /v2/search. Never raises; returns [] if not configured, out of allowance, or it fails."""

    key = os.getenv("FIRECRAWL_API_KEY", "").strip()
    if not key or not query:
        return []

    limit = max(1, min(num_results, 20))
    # Firecrawl's own pricing: "2 credits per 10 results" - this is a
    # ceiling division so a small request is never undercharged against
    # the free amount (e.g. 5 results -> 1 credit, 11 results -> 3).
    cost = max(1, -(-2 * limit // 10))

    if not allowance_counter.can_use("firecrawl", cost=cost):
        print("PROVIDERS: firecrawl skipped - this month's free amount is used up", flush=True)
        return []

    try:
        response = requests.post(
            "https://api.firecrawl.dev/v2/search",
            json={"query": query, "limit": limit},
            headers={**HEADERS_BASE, "Content-Type": "application/json", "Authorization": f"Bearer {key}"},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        allowance_counter.record_use("firecrawl", cost=cost)

        payload = response.json().get("data", [])
        # Some Firecrawl responses group results by type
        # ({"web": [...], "news": [...]}) instead of one flat list -
        # handle either shape rather than assume one.
        hits = payload.get("web", []) if isinstance(payload, dict) else payload

        return [
            {
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "snippet": item.get("description", ""),
                "source": "firecrawl",
            }
            for item in hits
        ]

    except Exception as error:
        print("PROVIDERS: firecrawl call failed:", type(error).__name__, flush=True)
        return []


def search_serpapi(query: str, num_results: int = 5) -> List[Dict[str, Any]]:
    """Ask SerpApi's Google search. Never raises; returns [] if not configured, out of allowance, or it fails."""

    key = os.getenv("SERPAPI_API_KEY", "").strip()
    if not key or not query:
        return []

    if not allowance_counter.can_use("serpapi"):
        print("PROVIDERS: serpapi skipped - this month's free amount is used up", flush=True)
        return []

    try:
        response = requests.get(
            "https://serpapi.com/search.json",
            params={"q": query, "engine": "google", "num": max(1, min(num_results, 20)), "api_key": key},
            headers=HEADERS_BASE,
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        allowance_counter.record_use("serpapi")

        hits = response.json().get("organic_results", [])
        return [
            {
                "title": item.get("title", ""),
                "url": item.get("link", ""),
                "snippet": item.get("snippet", ""),
                "source": "serpapi",
            }
            for item in hits
        ]

    except Exception as error:
        print("PROVIDERS: serpapi call failed:", type(error).__name__, flush=True)
        return []


def search_linkup(query: str, num_results: int = 5) -> List[Dict[str, Any]]:
    """Ask Linkup's search. Never raises; returns [] if not configured, out of allowance, or it fails."""

    key = os.getenv("LINKUP_API_KEY", "").strip()
    if not key or not query:
        return []

    if not allowance_counter.can_use("linkup"):
        print("PROVIDERS: linkup skipped - this month's free amount is used up", flush=True)
        return []

    try:
        response = requests.post(
            "https://api.linkup.so/v1/search",
            json={"q": query, "depth": "standard", "outputType": "searchResults"},
            headers={**HEADERS_BASE, "Content-Type": "application/json", "Authorization": f"Bearer {key}"},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        allowance_counter.record_use("linkup")

        # Linkup's /search has no "limit" parameter of its own - slice
        # to num_results here instead, after the fact.
        hits = response.json().get("results", [])[: max(1, min(num_results, 20))]
        return [
            {
                "title": item.get("name") or item.get("title", ""),
                "url": item.get("url", ""),
                "snippet": item.get("content") or item.get("snippet", ""),
                "source": "linkup",
            }
            for item in hits
        ]

    except Exception as error:
        print("PROVIDERS: linkup call failed:", type(error).__name__, flush=True)
        return []


def search_all(query: str, num_results: int = 5) -> List[Dict[str, Any]]:
    """
    Try every configured provider, ALL AT ONCE - not one after another,
    using a small thread pool so five slow providers don't add up to
    five times the wait. The whole call takes roughly as long as the
    single slowest provider, not the sum of all of them. Whatever isn't
    back by the time budget below is simply left out of this answer, but
    keeps running quietly in the background. Never raises.
    """

    provider_fns = (search_brave, search_tavily, search_firecrawl, search_serpapi, search_linkup)

    combined: List[Dict[str, Any]] = []
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=len(provider_fns))
    try:
        futures = [executor.submit(fn, query, num_results) for fn in provider_fns]
        done, _still_running = concurrent.futures.wait(futures, timeout=TIMEOUT[1] + 5.0)
        for future in done:
            try:
                combined.extend(future.result())
            except Exception as error:
                print("PROVIDERS: a provider misbehaved:", type(error).__name__, flush=True)
    finally:
        executor.shutdown(wait=False)

    return combined


def any_configured() -> bool:
    """True if at least one paid-with-free-tier provider has a key set."""
    return any(
        [
            _brave_configured(),
            _tavily_configured(),
            _firecrawl_configured(),
            _serpapi_configured(),
            _linkup_configured(),
        ]
    )
