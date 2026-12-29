"""
VALE DRIVER - the brain that connects storage to the brains.

What DRIVER does, for one question, all AT ONCE in parallel (not one
after another, and never "only if the others came up short"):
  - the fresh live internet check (the catalog of real feeds, GDELT,
    Wikipedia/Wikidata-found sources, and everything else "the eyes"
    reach - see search_engine.searcher),
  - the wide stored pool already saved from before (search_engine's own
    database),
  - the whole-internet providers, Tavily and Brave - always asked now,
    not held back as a last resort. Each one checks its own monthly free
    allowance before calling anything and simply returns nothing once
    that runs out, so asking every time is always safe.

All three run together, at the same time, using a small thread pool -
not sequentially. Whatever is ready when the overall deadline is up gets
used; anything still running at that point is left to finish quietly in
the background (so a slow source still gets to save what it finds for
next time) rather than making the person wait for it.

Once all three are in: the fresh, live results and the whole-internet
provider results go first (both just-checked, right now, real), and the
stored pool only ever fills in whatever room is left over, skipping
anything already found - never ahead of a fresh result, only ever a
backup and a cross-check.

The final evidence list - however it was built - is what goes to DRIVER's
own bridge_to_legend, which is how it reaches LEGEND and the rest of the
brains it is wired to, same as always; nothing about that handoff itself
changed here.

Every URL that actually makes it into a real answer is also remembered
by link_usage.py, so cleanup.py knows later which saved links are
genuinely still in use and must never be deleted, however old they get.

search_web(query, num_results) keeps the SAME SHAPE Exa used to return
([{"title", "url", "highlights": [...]}]), so VALEConnector can call DRIVER
exactly like it used to call Exa, with no other change needed anywhere else.

It never raises: if anything fails, it returns an empty list / empty evidence,
the same way search_engine.searcher already does.
"""
from __future__ import annotations

import concurrent.futures
import time
from typing import Any, Dict, List

from vale_brain_interface import VALEBrainInterface


def _live_checked(question: str, n: int, deadline: float) -> List[Dict[str, Any]]:
    """The fresh, right-now look: hands the question to searcher, which uses "the eyes" (live_fetch)."""

    try:
        from search_engine import searcher

        found = searcher.search(question, n=n, deadline=deadline, live=True, save=True)
        return found.get("results", [])

    except Exception as error:
        print("DRIVER: live check (the eyes) failed:", type(error).__name__, flush=True)
        return []


def _candidates(question: str, pool: int) -> List[Dict[str, Any]]:
    """The wide extra pool already sitting in storage - a backup/cross-check only, never ahead of anything fresh."""

    try:
        from search_engine import storage

        return storage.search(question, limit=pool)

    except Exception as error:
        print("DRIVER: storage search failed:", type(error).__name__, flush=True)
        return []


def _provider_checked(question: str, n: int) -> List[Dict[str, Any]]:
    """
    Tavily + Brave, in the same parallel batch as everything else now -
    never a last-resort fallback. Each provider checks its own monthly
    free allowance before calling anything and quietly returns nothing
    once that runs out, so calling this on every single question is
    always safe and never risks going over the free amount.
    """

    try:
        from search_engine import providers

        if not providers.any_configured():
            return []
        return providers.search_all(question, num_results=n)

    except Exception as error:
        print("DRIVER: providers check failed:", type(error).__name__, flush=True)
        return []


def gather_evidence(
    question: str,
    n: int = 30,
    pool: int = 200,
    deadline: float = 8.0,
) -> Dict[str, Any]:
    """
    The full funnel: fresh live check + stored pool + whole-internet
    providers, all fetched AT ONCE in parallel, joined into a short,
    ranked evidence list. Returns a dict a brain can read right away:

        {"question", "evidence": [...], "candidates_seen", "evidence_count",
         "elapsed_ms"}

    Each evidence item has the same fields as a search_engine Hit:
    title, url, snippet, source, published, via ("stored"/"live"/"both"/
    "provider"), score.
    """

    started = time.time()
    question = (question or "").strip()

    if not question:
        return {
            "question": "",
            "evidence": [],
            "candidates_seen": 0,
            "evidence_count": 0,
            "elapsed_ms": 0,
        }

    n = max(1, min(int(n), 100))
    pool = max(n, min(int(pool), 500))

    # All three run together, at the same time - not one after another,
    # and not gated behind each other. A generous overall wait (deadline
    # plus 5 seconds of slack) covers all three; whichever isn't done by
    # then is simply left out of THIS answer. shutdown(wait=False) means
    # a slow one keeps running quietly in the background (so it still
    # gets to save whatever it finds) instead of making the person wait.
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=3)
    try:
        fresh_future = executor.submit(_live_checked, question, n, deadline)
        wide_future = executor.submit(_candidates, question, pool)
        provider_future = executor.submit(_provider_checked, question, n)

        done, _still_running = concurrent.futures.wait(
            [fresh_future, wide_future, provider_future],
            timeout=deadline + 5.0,
        )

        fresh = fresh_future.result() if fresh_future in done else []
        wide = wide_future.result() if wide_future in done else []
        provider_hits = provider_future.result() if provider_future in done else []
    finally:
        executor.shutdown(wait=False)

    # When the free AI helper is configured, gather a slightly wider pool
    # than asked for so it has a real choice to rank and trim - with no
    # helper, there's no point gathering more than n since nothing will
    # narrow it down further.
    try:
        from search_engine import ai_helper
        pool_target = n + 10 if ai_helper.is_configured() else n
    except Exception:
        ai_helper = None
        pool_target = n

    seen_urls = set()
    evidence: List[Dict[str, Any]] = []

    # Everything fetched fresh, right now - the live catalog/GDELT/etc.
    # check, already ranked by searcher - goes first.
    for hit in fresh:
        url = hit.get("url")
        if url and url not in seen_urls:
            seen_urls.add(url)
            evidence.append(hit)

    # The whole-internet providers (Tavily/Brave) are just as fresh and
    # right-now, so they sit in this same first tier, not after it.
    for item in provider_hits:
        if len(evidence) >= pool_target:
            break
        url = item.get("url")
        if url and url not in seen_urls:
            seen_urls.add(url)
            evidence.append({**item, "published": "", "via": item.get("source", "provider"), "score": 0.0})

    # The stored database only ever fills in whatever room is left over,
    # skipping anything already picked up - never ahead of anything fresh.
    for doc in wide:
        if len(evidence) >= pool_target:
            break
        url = doc.get("url")
        if url and url not in seen_urls:
            seen_urls.add(url)
            evidence.append(
                {
                    "title": doc.get("title", ""),
                    "url": url,
                    "snippet": doc.get("body", ""),
                    "source": doc.get("source", ""),
                    "published": doc.get("published_at", ""),
                    "via": "stored",
                    "score": 0.0,
                }
            )

    # Free, instant, always-on: a plain word-overlap score against the
    # question (batch 14's meaning search), used to sort before the AI
    # helper gets a turn. No key, no network call, so this never has a
    # reason to be skipped - on any problem, it leaves evidence as-is.
    try:
        from search_engine import meaning_search
        evidence = meaning_search.rank(question, evidence)
    except Exception as error:
        print("DRIVER: meaning search failed:", type(error).__name__, flush=True)

    # Last step: if the free AI helper is configured, let it put the
    # truly most relevant items first and drop anything off-topic,
    # before trimming down to the final n. With no helper configured,
    # or if anything about this goes wrong, this changes nothing -
    # evidence is simply trimmed in its existing order, same as before.
    if ai_helper is not None:
        try:
            evidence = ai_helper.rank_evidence(question, evidence)
        except Exception as error:
            print("DRIVER: ai helper ranking failed:", type(error).__name__, flush=True)

    evidence = evidence[:n]

    # Purely informational: remember which sources actually made it into
    # a real answer. Never affects this answer or any future ranking by
    # itself - see source_reliability.py for exactly what it does and,
    # just as deliberately, does not do.
    try:
        from search_engine import source_reliability
        source_reliability.record_evidence_sources(evidence)
    except Exception:
        pass

    # Also remember, per individual link this time (not just per named
    # source), that these exact URLs were just used as real evidence -
    # this is what tells cleanup.py's monthly pass these links are not
    # "unused", however old they get.
    try:
        from search_engine import link_usage
        link_usage.record_used([item.get("url") for item in evidence if item.get("url")])
    except Exception:
        pass

    return {
        "question": question,
        "evidence": evidence,
        "candidates_seen": len(wide) + len(fresh) + len(provider_hits),
        "evidence_count": len(evidence),
        "elapsed_ms": int((time.time() - started) * 1000),
    }


def search_web(query: str, num_results: int = 5) -> List[Dict[str, Any]]:
    """
    Drop-in replacement for the old Exa gateway, built on the funnel above.
    Same shape Exa returned: [{"title", "url", "highlights": ["..."]}].
    """

    try:
        found = gather_evidence(query, n=num_results)
    except Exception as error:
        print("DRIVER: search_web failed:", type(error).__name__, flush=True)
        return []

    out = []
    for item in found["evidence"]:
        highlights = [item["snippet"]] if item.get("snippet") else []
        out.append({"title": item.get("title", ""), "url": item.get("url", ""), "highlights": highlights})
    return out


def is_ready() -> bool:
    """True if DRIVER can run (used instead of checking for an Exa key)."""
    return True


class DriverBrain(VALEBrainInterface):
    """
    DRIVER as a full brain - now wired into the network like any other
    brain, through think(). Other brains (or a direct call) can ask it
    a question and get real evidence back.
    """

    def __init__(self, connector=None, network=None):
        super().__init__(brain_name="DRIVER", connector=connector, network=network)

    def gather_evidence(self, question: str, n: int = 30, pool: int = 200) -> Dict[str, Any]:
        """The same funnel as the module-level function, callable on the brain."""
        return gather_evidence(question, n=n, pool=pool)

    def think(self, state: Any) -> Dict[str, Any]:
        """
        DRIVER's entry point when the network (or another brain) asks it
        something directly. Pulls the question from state.user_message -
        the same place every other brain already reads it from - and
        runs it through the same gather_evidence() funnel.
        """
        user_message = str(getattr(state, "user_message", "") or "").strip()

        found = self.gather_evidence(user_message)

        result = {
            "brain": self.brain_name,
            "status": "READY",
            "input": {"user_message": user_message},
            "evidence_count": found.get("evidence_count", 0),
            "candidates_seen": found.get("candidates_seen", 0),
            "elapsed_ms": found.get("elapsed_ms", 0),
            "evidence": found.get("evidence", []),
        }

        self.contribute(
            state,
            kind="driver_evidence_gathered",
            content=result,
            confidence=0.0,
            importance=0.6,
            metadata={"evidence_count": result["evidence_count"]},
        )

        return result
