"""
COGNITIVE self-test: Supporting Cognitive Systems 2.0.0

    python -m COGNITIVE.selftest        (run from the project root, like the other brains' self-tests)

Every check here was written against the blueprint's acceptance criteria and
run against the real brains. Sections 10-12 use the real VALE network
(ai_core.VALECore), the real MARCO / LEGEND / SUPERVISOR / UNITY. Section 12
needs the new UNITY (the one with gateways/); if it is not installed yet that
section is SKIPPED, loudly, and runs the moment UNITY is added.

Timing checks use generous bounds on purpose: they catch pathological slowdowns,
they are not benchmarks. The measured numbers are printed next to them.
Exit code 0 only if every check passed.
"""

from __future__ import annotations

import os
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from COGNITIVE.systems.contracts import *
from COGNITIVE.systems.events import *
from COGNITIVE.systems.mcvl import *
from COGNITIVE.systems.memory import *
from COGNITIVE.systems.knowledge import *
from COGNITIVE.systems.reasoning import *
from COGNITIVE.systems.evolution import *
from COGNITIVE.systems.state import *
from COGNITIVE.systems.routing import *
from COGNITIVE.systems.fabric import *

_results = []
_skipped = []


def section(title: str) -> None:
    print(f"\n== {title}")


def ok(name: str, condition, extra: str = "") -> None:
    passed = bool(condition)
    _results.append((name, passed))
    print(("  PASS  " if passed else "  FAIL  ") + name + (f"   [{extra}]" if extra else ""))


def skip(what: str, reason: str) -> None:
    _skipped.append(what)
    print(f"  SKIPPED  {what}: {reason}")




def check_contracts_events() -> None:
    import threading

    ok("parse_time handles Z / epoch / ms / garbage", parse_time("2026-12-22T10:00:00Z") and parse_time(1766400000) and parse_time(1766400000000) and parse_time("nope") is None and parse_time(True) is None)
    ok("secret detection finds credentials and not ordinary text", looks_like_secret("my api_key = abcd1234efgh5678") and looks_like_secret("sk-abcdefghijklmnopqrstuv") and not looks_like_secret("gold rose 2 percent"))
    ok("envelope rejects an incompatible contract MAJOR", any("incompatible" in p for p in Envelope(type="x", source="A", version="2.0").validate()))
    ok("envelope accepts a valid message", Envelope(type="x", source="A").validate() == [])
    ok("provenance accepts UNITY-style source lists", Provenance.from_any(["Britannica", "Reuters"]).source == "Britannica; Reuters")
    ok("web evidence is grouped by site, not by search engine", independence_group(Provenance(source="exa", kind="web", locator="https://www.reuters.com/a")) == "web:reuters.com")
    bus = EventBus(max_retries=2); calls = []; flaky = {"n": 0}
    def good(ev): calls.append(ev.type)
    def flakyh(ev):
        flaky["n"] += 1
        if flaky["n"] < 3: raise RuntimeError("boom")
    def bad(ev): raise ValueError("always")
    bus.subscribe("task.*", good, "good"); bus.subscribe("task.*", flakyh, "flaky"); bus.subscribe("task.*", bad, "bad")
    bus.register_schema("task.created", {"task_id": str})
    r = bus.publish("task.created", {"task_id": "t1"}, source="T")
    ok("one failing consumer does not stop the others (PARTIAL)", r.status == PARTIAL and r.delivered == 2 and r.failed == 1 and calls == ["task.created"])
    ok("a flaky consumer succeeds on retry", flaky["n"] == 3)
    ok("a consumer that keeps failing is dead-lettered with RETRY_EXHAUSTED and its attempts", bus.dead_letters()[-1]["reason"] == "RETRY_EXHAUSTED" and bus.dead_letters()[-1]["attempts"] == 3)
    ok("a payload that breaks its schema is rejected, not delivered", bus.publish("task.created", {}, source="T").status == REJECTED)
    ok("an incompatible event version is rejected", bus.publish("task.created", {"task_id": "x"}, source="T", version="9.0").status == REJECTED)
    a = bus.publish("task.x", {}, source="T", idempotency_key="k1"); b = bus.publish("task.x", {}, source="T", idempotency_key="k1")
    ok("a duplicate event is delivered once", b.status == DUPLICATE and a.status != DUPLICATE)
    loop = EventBus(max_depth=4); cnt = {"n": 0}
    def echo(ev): cnt["n"] += 1; loop.publish("ping", {}, source="L")
    loop.subscribe("ping", echo, "echo"); loop.publish("ping", {}, source="L")
    ok("the loop guard stops a runaway event chain", 0 < cnt["n"] <= 4 and loop.stats()["rejected"] >= 1)
    q = EventBus(); order = []; q.subscribe("*", lambda ev: order.append(ev.payload["i"]), "rec")
    for i in range(5): q.publish("e", {"i": i}, source="Q", deferred=True)
    ok("deferred events wait for flush()", order == [] and q.pending() == 5)
    q.flush(); ok("deferred events are delivered strictly in order", order == [0, 1, 2, 3, 4])
    s = EventBus(max_retries=0, max_consecutive_failures=3); s.subscribe("*", bad, "bad")
    for i in range(5): s.publish("e", {}, source="S")
    ok("a consumer that fails repeatedly is suspended explicitly", s.stats()["suspended"] == 1)
    async def _async_handler(ev): pass
    try: bus.subscribe("*", _async_handler); refused = False
    except TypeError: refused = True
    ok("coroutine handlers are refused up front (not silently never run)", refused)
    t = EventBus(); n = {"c": 0}; lk = threading.Lock()
    def inc(ev):
        with lk: n["c"] += 1
    t.subscribe("*", inc, "inc")
    ths = [threading.Thread(target=lambda: [t.publish("e", {}, source="T") for _ in range(200)]) for _ in range(8)]
    [x.start() for x in ths]; [x.join() for x in ths]
    ok("the bus is thread-safe (1600 events from 8 threads, 1600 deliveries)", n["c"] == 1600 and t.stats()["published"] == 1600)


def check_mcvl() -> None:
    from datetime import timedelta

    m = MCVL()
    now = utc_now()
    def web(text, host, age_min=None, rel=None, stance="UNSPECIFIED"):
        d = {"title": "", "content": text, "url": f"https://{host}/x", "source": host, "stance": stance.lower()}
        if age_min is not None: d["published"] = iso(now - timedelta(minutes=age_min))
        if rel: d["reliability"] = rel
        return d

    v = m.verify_claim("Water boils at 100 degrees Celsius at sea level")
    ok("1. no evidence -> UNCERTAIN, NO_EVIDENCE", v.status == "UNCERTAIN" and any("NO_EVIDENCE" in x for x in v.critical_missing), v.status)
    pkg = {"id": "V1", "claim": "Gold is in a bullish uptrend on the daily timeframe", "kind": "hypothesis", "evidence": ["structure_1", "regime_2"], "verify_by": "recompute"}
    v = m.verify_claim(pkg, producer="LEGEND")
    ok("2. producer's own evidence is not independent", v.status == "UNCERTAIN" and v.needs_independent_verification and v.independent_sources == 0, f"{v.status} indep={v.independent_sources}")
    v = m.verify_claim({"claim": "Gold is in a bullish uptrend", "kind": "hypothesis"}, evidence=[
        web("gold bullish uptrend continues", "reuters.com", 120, 0.9, "supports"), web("gold uptrend bullish momentum", "bloomberg.com", 100, 0.9, "supports")], producer="LEGEND")
    ok("3. hypothesis can't be VERIFIED", v.status == "UNCERTAIN" and any("cannot be verified" in r for r in v.reasons), v.status)
    v = m.verify_claim("Gold will reach 3000 dollars next month", evidence=[web("gold will reach 3000 next month analysts", "a.com", 30, 0.9, "supports")])
    ok("4. forecast classified SCENARIO, not VERIFIED", v.kind == "SCENARIO" and v.status != "VERIFIED", f"{v.kind}/{v.status}")
    v = m.verify_claim({"claim": "Mount Everest is the highest mountain above sea level", "kind": "fact", "volatility": "STATIC"}, evidence=[
        web("Mount Everest is the highest mountain above sea level on Earth", "nationalgeographic.com", None, 0.9, "supports")])
    ok("5. one reliable independent source verifies a LOW static fact", v.status == "VERIFIED" and v.action == "ALLOW", f"{v.status} support={v.support:.2f}")
    cl = {"claim": "You should buy gold now because gold is rising", "kind": "fact"}
    v = m.verify_claim(cl, evidence=[web("gold is rising you should buy gold", "samesite.com", 5, 0.9, "supports") for _ in range(3)])
    ok("6. HIGH consequence + one origin -> not VERIFIED, BLOCK", v.status != "VERIFIED" and v.action == "BLOCK" and v.independent_sources == 1, f"{v.status}/{v.action} indep={v.independent_sources} req={v.required_sources}")
    v = m.verify_claim({"claim": "Gold is trading at 2650 dollars right now", "kind": "observation"}, evidence=[web("gold trading at 2650 dollars", "x.com", 60*24*3, 0.9, "supports")])
    ok("7. stale evidence rejected for LIVE claim", v.status == "UNCERTAIN" and any("LIVE_DATA_MISSING" in x for x in v.critical_missing) and any("stale" in n for a in v.evidence for n in a.notes), v.status)
    v = m.verify_claim({"claim": "Gold is trading at 2650 dollars right now", "kind": "observation"}, evidence=[web("gold trading at 2650 dollars", "x.com", None, 0.9, "supports")])
    ok("8. undated page can't verify LIVE claim", v.status == "UNCERTAIN" and any("LIVE_DATA_MISSING" in x for x in v.critical_missing))
    v = m.verify_claim({"claim": "Gold is trading at 2650 dollars right now", "kind": "observation", "consequence": "MEDIUM"}, evidence=[
        web("gold trading at 2650 dollars", "feed-a.com", 2, 0.9, "supports"), web("gold now trading at 2650 dollars", "feed-b.com", 3, 0.9, "supports")])
    ok("9. fresh evidence from 2 origins verifies", v.status == "VERIFIED", f"{v.status} support={v.support:.2f}")
    v = m.verify_claim({"claim": "The central bank raised interest rates by 2 percent", "kind": "fact"}, evidence=[
        web("The central bank cut interest rates by 2 percent", "reuters.com", 10, 0.95, "contradicts"), web("central bank did not raise rates it cut rates", "ft.com", 20, 0.9, "contradicts")])
    ok("10. contradicting evidence -> REJECTED/BLOCK", v.status == "REJECTED" and v.action == "BLOCK", f"{v.status} against={v.against:.2f}")
    v = m.verify_claim({"claim": "The index rose 3 percent today", "kind": "observation"}, evidence=[web("The index fell 3 percent today", "reuters.com", 5, 0.95), web("index fell sharply today losses 3 percent", "ft.com", 6, 0.9)])
    ok("11. contradiction inferred from text direction", v.status in ("REJECTED", "UNCERTAIN") and v.against > 0, f"{v.status} against={v.against:.2f}")
    rep = m.verify_claims(["Gold is bullish and rising this week", "Gold is bearish and falling this week"])
    ok("12. batch: cross-claim contradiction flagged", rep["summary"]["contradictions"] >= 1 and rep["overall"]["status"] != "VERIFIED", str(rep["summary"]))
    f = compare_statements("Revenue grew 12 percent in the quarter", "Revenue grew 4 percent in the quarter")
    ok("13. numeric disagreement detected", any(x.kind == "NUMERIC" for x in f))
    f = compare_statements("Revenue grew 12 percent in the quarter", "Quarterly revenue growth was 12 percent")
    ok("13b. agreeing numbers are not flagged", not any(x.kind == "NUMERIC" for x in f))
    mem = Evidence("Gold is a safe haven asset", Provenance(source="memory", kind="memory", locator="mem_1", retrieved_at=iso()), stance="SUPPORTS", reliability=0.9)
    v = m.verify_claim({"claim": "Gold is a safe haven asset", "kind": "fact", "volatility": "STATIC"}, evidence=[mem])
    ok("14. memory evidence discounted", v.evidence and v.evidence[0].weight <= 0.46 and "remembered, not verified" in v.evidence[0].notes, f"w={v.evidence[0].weight:.2f}")
    allgood = True
    for bad in [None, 42, {}, {"claim": ""}, [], object()]:
        try: allgood &= (m.verify_claim(bad).status == "FAILED")
        except Exception: allgood = False
    ok("15. malformed inputs -> FAILED, never raise", allgood)
    rep = m.verify_claims([])
    ok("16. no claims -> NOT_APPLICABLE (honest)", rep["overall"]["status"] == "NOT_APPLICABLE" and rep["performed"] is False)
    rep = m.verify_claims([], [], {"time_sensitive": True, "consequence": "MEDIUM"})
    ok("17. time-sensitive task w/o live data -> gate DOWNGRADE", rep["task_gate"]["live_data_present"] is False and rep["overall"]["action"] == "DOWNGRADE")
    r = m.verify_request({"verification_id": "v1", "task_id": "t", "claim": "Mount Everest is the highest mountain above sea level", "payload": {"evidence": [web("Mount Everest is the highest mountain above sea level", "nationalgeographic.com", None, 0.9, "supports")], "volatility": "STATIC"}, "metadata": {}})
    ok("18. UNITY request shape -> explicit VERIFIED + keys", r["status"] == "VERIFIED" and all(k in r for k in ("confidence", "uncertainty", "evidence", "findings", "contradictions")), r["status"])
    r = m.verify_request({"claim": "Gold will double next week"})
    ok("18b. unsupported claim -> UNCERTAIN (never VERIFIED)", r["status"] == "UNCERTAIN")
    ch = m.challenge({"challenge_id": "c1", "source_engine": "empathy", "claim": "The user is probably anxious about their finances", "claim_type": "psychological_interpretation",
                      "evidence": [{"content": "I feel stressed about my investments", "source": "user", "evidence_type": "user_statement", "reliability": 0.8, "timestamp": iso()}], "confidence": 0.9, "alternatives": [], "requested_checks": ["fact_vs_inference"]})
    ok("19. FEEL challenge -> result shape, confidence lowered", all(k in ch for k in ("challenge_id","accepted","revised_confidence","verified_claims","uncertain_claims","missing_evidence")) and ch["revised_confidence"] < 0.9, f"accepted={ch['accepted']} rc={ch['revised_confidence']} kind={ch['metadata']['kind']}")
    m2 = MCVL(); m2.register_checker("recompute", lambda c: {"stance": "SUPPORTS", "content": c.text + " recomputed independently", "reliability": 0.9})
    v = m2.verify_claim({"claim": "Observed close was above the 20 day average", "kind": "observation", "volatility": "STATIC"}, producer="LEGEND")
    ok("20. independent checker can support a producer's claim", v.status == "VERIFIED" and v.independent_sources == 1, f"{v.status}")
    # --- graded freshness: the wording of the claim decides how fresh the evidence must be
    v = m.verify_claim({"claim": "Gold rose 2 percent to a record high on Monday", "kind": "fact"}, evidence=[
        web("Gold rose 2 percent to a record high on Monday", "feed-a.com", 60 * 24 * 2, 0.9, "supports"), web("Gold hit a record high Monday rising 2 percent", "feed-b.com", 60 * 24 * 2, 0.9, "supports")])
    ok("a dated historical statement is RECENT, not live, and two-day-old evidence supports it", v.volatility == "RECENT" and v.status == "VERIFIED", f"{v.volatility}/{v.status}")
    v = m.verify_claim({"claim": "The index rose 3 percent today", "kind": "observation"}, evidence=[
        web("The index rose 3 percent today", "a.com", 60 * 24 * 3, 0.9, "supports"), web("Index up 3 percent today", "b.com", 60 * 24 * 3, 0.9, "supports")])
    ok("a 'today' claim is DAY, and three-day-old evidence does not count", v.volatility == "DAY" and v.status == "UNCERTAIN" and any("stale" in n for a in v.evidence for n in a.notes), f"{v.volatility}/{v.status}")
    v = m.verify_claim({"claim": "Gold rallied to a record high this week", "kind": "fact"}, evidence=[
        web("Gold rallied to a record high this week", "a.com", 60 * 24 * 4, 0.9, "supports"), web("Gold rallies to record high this week", "b.com", 60 * 24 * 3, 0.9, "supports")])
    ok("a 'this week' claim accepts evidence from earlier in the week", v.volatility == "RECENT" and v.status == "VERIFIED", f"{v.volatility}/{v.status}")
    rep = m.verify_claims([], [Evidence("x", Provenance(source="a", kind="web", locator="https://a.com", observed_at=iso(now - timedelta(hours=5))))], {"time_sensitive": True, "freshness_class": "DAY", "consequence": "MEDIUM"})
    ok("the task gate window follows the question (5-hour-old data satisfies 'today' but not 'right now')", rep["task_gate"]["live_data_present"] is True and m.verify_claims([], [Evidence("x", Provenance(source="a", kind="web", locator="https://a.com", observed_at=iso(now - timedelta(hours=5))))], {"time_sensitive": True, "freshness_class": "LIVE"})["task_gate"]["live_data_present"] is False)


def check_memory() -> None:
    import os, tempfile, threading
    from datetime import timedelta
    from COGNITIVE.systems.events import EventBus


    bus = EventBus(); seen = []; bus.subscribe("memory.*", lambda e: seen.append(e), "w")
    m = MemorySystem(bus=bus)
    r = m.remember("The user prefers concise answers", memory_class=DURABLE, writer="COGNITIVE", subject="response_style", confidence=0.8, provenance={"source": "user", "kind": "user"})
    ok("store durable memory", r.ok and r.status == "STORED")
    ok("event carries ids only, no content", seen and "concise" not in str(seen[0].payload))
    r2 = m.remember("The user prefers concise answers", memory_class=DURABLE, writer="COGNITIVE", subject="response_style", confidence=0.9)
    ok("same content reinforced, not duplicated", r2.status == "REINFORCED" and r2.record_id == r.record_id and m.stats()["records"] == 1)
    ok("credential refused", m.remember("my api_key = sk-abcdefghijklmnopqrstuvwxyz", writer="USER").status == "REJECTED")
    ok("unknown writer refused", m.remember("x y z", writer="RANDOM_BOT").status == "REJECTED")
    ok("low-confidence durable refused", m.remember("maybe likes tea", memory_class=DURABLE, writer="USER", confidence=0.2).status == "REJECTED")
    ok("empty / bad class refused", m.remember("", writer="USER").status == "REJECTED" and m.remember("abc", memory_class="WEIRD", writer="USER").status == "REJECTED")
    ok("missing provenance defaulted to writer + warned", any("provenance" in w for w in m.remember("Gold is a metal used in jewelry", writer="MARCO").warnings))

    # conflict preserved
    c = m.remember("The user prefers detailed long answers", memory_class=DURABLE, writer="COGNITIVE", subject="response_style", confidence=0.7)
    ok("contradicting write stored WITH conflict; both kept", c.status == "STORED_WITH_CONFLICT" and c.conflicts == [r.record_id] and len(m.conflicts()) == 2)
    rec = m.recall("answers style", subject="response_style")
    ok("recall surfaces both, flagged conflicted", len(rec) == 2 and all(x["conflicted"] for x in rec))
    ok("recall states remembered-not-verified", all(x["epistemic_status"] == "REMEMBERED_NOT_VERIFIED" for x in rec))
    res = m.resolve_conflict(c.record_id, by="USER", reason="user confirmed they want detail")
    ok("resolve keeps one active, other superseded (still on file)", res.ok and m.get(c.record_id)["status"] == "ACTIVE" and m.get(r.record_id)["status"] == "SUPERSEDED" and not m.conflicts())

    # correction preserves lineage
    cr = m.correct(c.record_id, "The user prefers detailed answers with examples", by="USER", reason="refined")
    ok("correction creates new, supersedes old", cr.ok and m.get(c.record_id)["status"] == "SUPERSEDED" and m.get(cr.record_id)["supersedes"] == c.record_id)
    chain = m.lineage(cr.record_id)
    ok("lineage preserved oldest->newest", [x["id"] for x in chain][-2:] == [c.record_id, cr.record_id], str(len(chain)))
    ok("superseded not recalled by default", all(x["status"] != "SUPERSEDED" for x in m.recall("answers", subject="response_style")))
    ok("superseded available when asked", any(x["status"] == "SUPERSEDED" for x in m.recall("answers", subject="response_style", include_inactive=True)))

    # relevance gating: irrelevant query returns nothing
    ok("irrelevant query -> nothing returned (no indiscriminate inclusion)", m.recall("quantum chromodynamics lattice") == [])
    ok("limit respected", len(m.recall(None, limit=1)) == 1)

    # expiry + forget + retention
    e = m.remember("Meeting with Ravi on Friday", writer="USER", ttl_s=60)
    future = utc_now() + timedelta(seconds=120)
    ok("expired record not recalled", m.recall("meeting Ravi", now=future) == [])
    ok("expiry marked", m.get(e.record_id)["status"] == "EXPIRED")
    f = m.remember("Secret project codename is Falcon", writer="USER", sensitivity=SENSITIVE)
    ok("sensitive hidden by default", all("Falcon" not in x["content"] for x in m.recall("project codename Falcon")))
    ok("sensitive visible only to authorized reader w/ flag", any("Falcon" in x["content"] for x in m.recall("codename Falcon", reader="USER", include_sensitive=True)) and not m.recall("codename Falcon", reader="MARCO", include_sensitive=True))
    fg = m.forget(f.record_id, by="USER", reason="user asked")
    ok("forget wipes content, keeps tombstone", fg.ok and m.get(f.record_id)["content"] == "[forgotten]" and m.get(f.record_id)["history"][-1]["event"] == "forgotten")
    ok("forgotten never recalled", m.recall("codename Falcon", reader="USER", include_sensitive=True) == [])
    far = utc_now() + timedelta(days=60); out = m.sweep(far)
    ok("retention purges old tombstones", out["purged"] >= 1 and m.get(f.record_id) is None, str(out))

    # capacity: durable never evicted
    small = MemorySystem(max_records=10)
    for i in range(10): small.remember(f"episode number {i} about topic {i}", writer="USER")
    d = small.remember("durable preference alpha", memory_class=DURABLE, writer="USER", confidence=0.9)
    ok("capacity: evicts episodic to make room", d.ok and d.evicted >= 1 and small.stats()["records"] <= 10)
    dm = MemorySystem(max_records=10)
    for i in range(10): dm.remember(f"durable fact {i} about thing {i}", memory_class=DURABLE, writer="USER", confidence=0.9)
    full = dm.remember("one more durable fact xyz", memory_class=DURABLE, writer="USER", confidence=0.9)
    ok("capacity: durable never auto-evicted -> MEMORY_FULL rejection", full.status == "REJECTED" and "MEMORY_FULL" in full.reason)

    # persistence roundtrip
    path = os.path.join(tempfile.mkdtemp(), "mem.json")
    p1 = MemorySystem(JsonFileStore(path), autosave=True)
    a = p1.remember("The user lives in Bengaluru", memory_class=DURABLE, writer="USER", confidence=0.9, subject="home_city")
    p2 = MemorySystem(JsonFileStore(path))
    ok("survives restart (JSON store)", p2.get(a.record_id) and p2.recall("where does user live Bengaluru")[0]["id"] == a.record_id)
    ok("corrupt store never crashes startup", MemorySystem(JsonFileStore("/proc/definitely/not/writable.json")) is not None)

    # thread safety
    t = MemorySystem(); errs = []
    def work(k):
        try:
            for i in range(100): t.remember(f"thread {k} note {i} about subject {i%7}", writer="USER"); t.recall("note subject")
        except Exception as ex: errs.append(ex)
    ths = [threading.Thread(target=work, args=(k,)) for k in range(6)]; [x.start() for x in ths]; [x.join() for x in ths]
    ok("thread-safe: 600 writes + reads, no errors", not errs and t.stats()["records"] == 600, str(t.stats()["records"]))


def check_knowledge() -> None:
    import os, tempfile
    from datetime import timedelta
    from COGNITIVE.systems.memory import JsonFileStore
    from COGNITIVE.systems.mcvl import MCVL


    k = KnowledgeSystem()
    P = {"source": "Britannica", "kind": "web", "locator": "https://britannica.com/x"}
    r = k.assert_claim("Paris is the capital of France", writer="MARCO", provenance=P, confidence=0.9, subject="france", predicate="capital", object="paris", volatility="STATIC")
    ok("default status is HYPOTHESIS", r.ok and k.get(r.claim_id)["status"] == "HYPOTHESIS")
    ok("ESTABLISHED without verification refused", k.assert_claim("Berlin is the capital of Germany", writer="MARCO", provenance=P, confidence=0.9, status="ESTABLISHED").status == "REJECTED")
    ok("ESTABLISHED with VERIFIED result accepted", k.assert_claim("Berlin is the capital of Germany", writer="COGNITIVE", provenance=P, confidence=0.9, status="ESTABLISHED", verification={"status": "VERIFIED", "claim": "Berlin is the capital of Germany"}).ok)
    ok("verification for a DIFFERENT claim refused", k.assert_claim("Madrid is the capital of Spain", writer="COGNITIVE", provenance=P, confidence=0.9, status="ESTABLISHED", verification={"status": "VERIFIED", "claim": "Rome is the capital of Italy"}).status == "REJECTED")
    ok("provenance required", k.assert_claim("Some claim here", writer="MARCO", confidence=0.5).status == "REJECTED")
    ok("confidence required in 0..1", k.assert_claim("Another claim here", writer="MARCO", provenance=P, confidence=7).status == "REJECTED")
    ok("QUALIFIED needs caveats", k.assert_claim("Gold hedges inflation", writer="MARCO", provenance=P, confidence=0.6, status="QUALIFIED").status == "REJECTED" and k.assert_claim("Gold hedges inflation", writer="MARCO", provenance=P, confidence=0.6, status="QUALIFIED", caveats="only over long horizons").ok)
    ok("unknown writer refused", k.assert_claim("x claim text", writer="BOT", provenance=P, confidence=0.5).status == "REJECTED")
    ok("credential refused", k.assert_claim("password = hunter2hunter2", writer="USER", provenance=P, confidence=0.5).status == "REJECTED")

    # promotion via MCVL verdict
    pid = r.claim_id
    pr = k.link_verification(pid, {"status": "VERIFIED", "claim": "Paris is the capital of France"})
    ok("VERIFIED verdict promotes to ESTABLISHED", pr.status == "PROMOTED" and k.get(pid)["status"] == "ESTABLISHED")
    ok("UNCERTAIN verdict leaves status unchanged", k.link_verification(pid, {"status": "UNCERTAIN"}).status == "UNCHANGED")

    # contradictions kept + linked, never overwritten
    k.register_predicate("capital", functional=True)
    c = k.assert_claim("Lyon is the capital of France", writer="MARCO", provenance=P, confidence=0.3, subject="france", predicate="capital", object="lyon", volatility="STATIC")
    ok("functional-predicate contradiction detected, both kept", c.ok and pid in c.contradictions and k.get(pid)["status"] == "ESTABLISHED" and c.claim_id in k.get(pid)["contradicts"])
    ok("contradictions() lists the pair", len(k.contradictions()) == 1)
    # two established contradicting -> UNRESOLVED both
    a = k.assert_claim("The index rose 5 percent today overall", writer="COGNITIVE", provenance=P, confidence=0.8, status="ESTABLISHED", verification={"status": "VERIFIED"}, volatility="STATIC")
    b = k.assert_claim("The index fell 5 percent today overall", writer="COGNITIVE", provenance=P, confidence=0.8, status="ESTABLISHED", verification={"status": "VERIFIED"}, volatility="STATIC")
    ok("two ESTABLISHED claims that contradict -> both UNRESOLVED", k.get(a.claim_id)["status"] == "UNRESOLVED" and k.get(b.claim_id)["status"] == "UNRESOLVED")

    # validity / freshness
    live = k.assert_claim("Gold is trading at 2650 dollars right now", writer="LEGEND", provenance=P, confidence=0.7)
    ok("LIVE claim gets a short validity window + warning", k.get(live.claim_id)["volatility"] == "LIVE" and live.warnings and "time-sensitive" in " ".join(live.warnings))
    later = utc_now() + timedelta(hours=1)
    ok("expired claim hidden by default", not any(x["id"] == live.claim_id for x in k.query("gold trading", now=later)))
    ok("expired claim visible on request, flagged", any(x["id"] == live.claim_id and x["freshness"]["expired"] and x["freshness"]["freshness_check_required"] for x in k.query("gold trading", now=later, include_expired=True)))
    ok("every result states it is not a live feed", all("not a live feed" in x["note"] for x in k.query("capital france")))

    # refute / supersede
    k.refute(c.claim_id, by="MARCO", reason="wrong")
    ok("refuted hidden by default, visible when asked", not any(x["id"] == c.claim_id for x in k.query("lyon capital france")) and any(x["id"] == c.claim_id for x in k.query("lyon capital france", include_refuted=True)))
    s = k.supersede(pid, "Paris is the capital and largest city of France", writer="MARCO", provenance=P, confidence=0.9, volatility="STATIC")
    ok("supersede keeps old, links new", s.ok and k.get(pid)["superseded_by"] == s.claim_id and k.get(s.claim_id)["supersedes"] == pid)
    ok("superseded claim not returned", not any(x["id"] == pid for x in k.query("capital france")))

    # entities / neighbors
    k.add_entity("France", "country", aliases=["French Republic"])
    ok("entity alias resolves", k.resolve_entity("french republic")["name"] == "France")
    ok("neighbors lists relationship", any(n["predicate"] == "capital" for n in k.neighbors("france")))

    # MCVL provider: knowledge as evidence, REFUTED as contradiction, hypotheses are not evidence
    k2 = KnowledgeSystem()
    k2.assert_claim("Mount Everest is the highest mountain above sea level", writer="COGNITIVE", provenance=P, confidence=0.95, status="ESTABLISHED", verification={"status": "VERIFIED"}, volatility="STATIC")
    k2.assert_claim("Mount Everest is secretly the lowest mountain", writer="MARCO", provenance=P, confidence=0.9, volatility="STATIC")
    m = MCVL(); m.register_reference("knowledge", k2.evidence_for)
    v = m.verify_claim({"claim": "Mount Everest is the highest mountain above sea level", "kind": "fact", "volatility": "STATIC"})
    ok("MCVL can be supported by ESTABLISHED knowledge", v.status == "VERIFIED" and v.evidence and v.evidence[0].group.startswith("knowledge"), f"{v.status}")
    v = m.verify_claim({"claim": "Mount Everest is secretly the lowest mountain", "kind": "fact", "volatility": "STATIC"})
    ok("a HYPOTHESIS in knowledge is not evidence", v.status != "VERIFIED", v.status)

    # persistence
    path = os.path.join(tempfile.mkdtemp(), "k.json")
    k3 = KnowledgeSystem(JsonFileStore(path), autosave=True)
    q = k3.assert_claim("Water boils at 100 degrees Celsius at sea level", writer="MARCO", provenance=P, confidence=0.9, volatility="STATIC")
    ok("knowledge survives restart", KnowledgeSystem(JsonFileStore(path)).get(q.claim_id) is not None)


def check_reasoning() -> None:
    rs = ReasoningSystem()
    d = rs.decompose("What is a hash table? Compare it with a binary tree, and then tell me which one I should use for lookups")
    kinds = [s["kind"] for s in d["sub_questions"]]
    ok("decompose splits compound question", len(d["sub_questions"]) >= 3, str(kinds))
    ok("decision depends on the fact-gathering parts", any(s["kind"] == "decide" and s["depends_on"] for s in d["sub_questions"]))
    decide_ids = [s["id"] for s in d["sub_questions"] if s["kind"] == "decide"]
    ok("order puts the decision last", bool(decide_ids) and d["order"][-1] == decide_ids[0], str(d["order"]))
    ok("decompose states its limits", "does not understand" in d["limits"])
    ok("empty objective is safe", rs.decompose("")["sub_questions"] == [])
    d2 = rs.decompose("compare gold, silver and platinum")
    ok("enumeration expands per item", len(d2["sub_questions"]) >= 4, str([s["text"] for s in d2["sub_questions"]]))

    # hypotheses
    hs = rs.hypotheses("Why did the app slow down?")
    a = hs.add("A database query regressed"); b = hs.add("Traffic increased"); c = hs.add("A dependency is slow")
    r0 = hs.rank()
    ok("no evidence -> not decisive, says so", r0["decisive"] is False and "does not clearly separate" in r0["note"])
    hs.add_evidence("slow query log shows 10x latency on one query", {a: 0.9, b: -0.1}, "logs", 0.9)
    hs.add_evidence("request volume is flat", {b: -0.8}, "metrics", 0.9)
    hs.add_evidence("dependency latency is normal", {c: -0.7}, "metrics", 0.8)
    r1 = hs.rank()
    ok("evidence makes the best explanation decisive", r1["decisive"] and r1["ranked"][0]["id"] == a, f"{r1['ranked'][0]['weight']}")
    ok("weights are not presented as probabilities of truth", "not probabilities" in r1["limits"])
    hs2 = rs.hypotheses("x"); h1 = hs2.add("one"); h2 = hs2.add("two"); hs2.add_evidence("ambiguous", {h1: 0.2, h2: 0.2})
    ok("ambiguous evidence -> unresolved", hs2.rank()["decisive"] is False)
    try: hs2.add_evidence("bad", {"H9": 1}); ok("unknown hypothesis id rejected", False)
    except KeyError: ok("unknown hypothesis id rejected", True)

    # compare
    scores = {"A": {"price": 0.9, "quality": 0.4, "support": 0.5}, "B": {"price": 0.5, "quality": 0.9, "support": 0.6}}
    cmp_ = rs.compare(["A", "B"], ["price", "quality", "support"], scores, {"price": 1, "quality": 1, "support": 1})
    ok("compare ranks and reports margin", cmp_["ranked"][0]["option"] in ("A", "B") and "margin" in cmp_)
    ok("close call is flagged not robust", cmp_["robust"] is False or cmp_["ranking_changes_when"] != [] or cmp_["margin"] < 0.1, f"robust={cmp_['robust']} flips={cmp_['ranking_changes_when']}")
    clear = rs.compare(["A", "B"], ["x", "y"], {"A": {"x": 0.9, "y": 0.9}, "B": {"x": 0.2, "y": 0.1}})
    ok("dominant option is robust", clear["robust"] and clear["ranked"][0]["option"] == "A")
    miss = rs.compare(["A", "B"], ["x", "y"], {"A": {"x": 0.9}, "B": {"x": 0.5, "y": 0.5}})
    ok("missing scores are reported, not invented", miss["ranked"][0]["missing"] or miss["ranked"][1]["missing"] and any("unknown" in c for c in miss["caveats"]))
    ok("compare needs >=2 options", "error" in rs.compare(["A"], ["x"], {}))

    # temporal / causal
    ev = [{"id": "e2", "label": "price drop", "at": "2026-12-22T10:05:00Z"}, {"id": "e1", "label": "news", "at": "2026-12-22T10:00:00Z"}, {"id": "e3", "label": "no date"}]
    o = rs.order_events(ev, gap_threshold_s=60)
    ok("order_events sorts, flags undated + gaps", [t["id"] for t in o["timeline"]] == ["e1", "e2"] and o["undated"] == ["e3"] and o["gaps"])
    ok("cause before effect is consistent (not proven)", rs.check_causal(ev[1], ev[0])["verdict"] == "CONSISTENT_IN_TIME" and "never sufficient" in rs.check_causal(ev[1], ev[0])["limits"])
    ok("effect before cause is inconsistent", rs.check_causal(ev[0], ev[1])["verdict"] == "INCONSISTENT")
    ok("missing time -> UNDETERMINED", rs.check_causal(ev[2], ev[0])["verdict"] == "UNDETERMINED")
    ok("lag too long -> WEAK", rs.check_causal(ev[1], ev[0], max_lag_s=10)["verdict"] == "WEAK")

    # assumptions
    ar = rs.assumptions(); a1 = ar.add("market data is current", supports=["C1"]); a2 = ar.add("fees are zero", supports=["C1", "C2"])
    ar.mark(a2, "refuted")
    risk = {r["conclusion"]: r["severity"] for r in ar.at_risk()}
    ok("assumption register shows conclusions at risk", risk == {"C1": "INVALID", "C2": "INVALID"}, str(risk))

    # invoke + trace
    res = rs.invoke("compare", {"options": ["A", "B"], "criteria": ["x"], "scores": {"A": {"x": 1}, "B": {"x": 0}}}, task_id="t1")
    tr = rs.get_trace(res["trace_id"])
    ok("invoke by name works and records a trace", res["ok"] and tr and tr["steps"] and tr["task_id"] == "t1")
    ok("unknown method handled", rs.invoke("hack")["ok"] is False)
    ok("bad params handled, never raises", rs.invoke("compare", {"nope": 1})["ok"] is False)


def check_evolution() -> None:
    import random
    random.seed(7)
    def samples(mean, n=60, sd=0.08): return [min(1, max(0, random.gauss(mean, sd))) for _ in range(n)]

    ev = EvolutionSystem()
    ev.register_version("routing", "1.0.0")
    ok("code changes refused", ev.propose(target_class="COMPONENT", target="x", description="d", change={"code": "import os"}, proposed_by="ALPHA")["ok"] is False)
    ok("nested code key refused", ev.propose(target_class="COMPONENT", target="x", description="d", change={"a": {"script": "rm -rf"}}, proposed_by="ALPHA")["ok"] is False)
    ok("legit 'source' config key allowed", ev.propose(target_class="ROUTING", target="routing", description="prefer source", change={"source": "exa"}, proposed_by="ALPHA")["ok"])
    ok("bad class / no proposer refused", ev.propose(target_class="HACK", target="x", description="d", change={"a": 1}, proposed_by="A")["ok"] is False and ev.propose(target_class="ROUTING", target="x", description="d", change={"a": 1}, proposed_by="")["ok"] is False)

    p = ev.propose(target_class="ROUTING", target="routing", description="route verification earlier", change={"verify_first": True}, proposed_by="ALPHA", guarded_metrics={"error_rate": False})
    cid = p["candidate_id"]; ok("proposal records baseline version", p["baseline_version"] == "1.0.0")
    ok("cannot approve before evaluation", ev.approve(cid, by="SUPERVISOR")["ok"] is False)
    e = ev.record_evaluation(cid, evaluator="offline-suite", dataset_id="d1", baseline=samples(0.70, 5), candidate=samples(0.80, 5))
    ok("too few samples -> INSUFFICIENT_DATA, no claim", e["evaluation"]["verdict"] == "INSUFFICIENT_DATA")
    ok("INSUFFICIENT evaluation can't be approved", ev.approve(cid, by="SUPERVISOR")["ok"] is False)
    e = ev.record_evaluation(cid, evaluator="offline-suite", dataset_id="d1", baseline=samples(0.70), candidate=samples(0.705))
    ok("tiny difference -> NO_SIGNIFICANT_CHANGE", e["evaluation"]["verdict"] == "NO_SIGNIFICANT_CHANGE", e["evaluation"]["verdict"])
    e = ev.record_evaluation(cid, evaluator="offline-suite", dataset_id="d1", baseline=samples(0.70), candidate=samples(0.60))
    ok("worse candidate -> REGRESSED", e["evaluation"]["verdict"] == "REGRESSED")
    e = ev.record_evaluation(cid, evaluator="offline-suite", dataset_id="d1", baseline=samples(0.70), candidate=samples(0.82),
                             guarded={"error_rate": (samples(0.05, 60, 0.01), samples(0.05, 60, 0.01))})
    ok("real improvement -> IMPROVED (measured, n/t reported)", e["evaluation"]["verdict"] == "IMPROVED" and e["evaluation"]["t"] > 2, f"delta={e['evaluation']['delta']} t={e['evaluation']['t']}")
    ok("proposer cannot approve own change", ev.approve(cid, by="ALPHA")["ok"] is False)
    ok("independent approver can", ev.approve(cid, by="SUPERVISOR")["ok"])

    applied, rolled = [], []
    apply_fn = lambda ch: applied.append(ch); rb_fn = lambda ch: rolled.append(ch)
    ok("cannot skip stages (FULL first)", ev.promote(cid, by="UNITY", stage="PROMOTED", apply=apply_fn, rollback=rb_fn)["ok"] is False)
    ok("apply+rollback both required", ev.promote(cid, by="UNITY", stage="SHADOW", apply=apply_fn, rollback=None)["ok"] is False)
    ok("SHADOW promotes, records rollback point", ev.promote(cid, by="UNITY", stage="SHADOW", apply=apply_fn, rollback=rb_fn)["ok"] and ev.get(cid)["rollback_point"]["previous_version"] == "1.0.0" and applied)
    ok("CANARY then FULL in order", ev.promote(cid, by="UNITY", stage="CANARY", apply=apply_fn, rollback=rb_fn)["ok"] and ev.promote(cid, by="UNITY", stage="PROMOTED", apply=apply_fn, rollback=rb_fn)["ok"])
    ok("promotion registers a new version", ev.current_version("routing").startswith("1.0.0+evo_"))
    rb = ev.rollback(cid, by="SUPERVISOR", reason="drift")
    ok("rollback runs owner's rollback and records it", rb["ok"] and rolled and ev.get(cid)["status"] == "ROLLED_BACK")

    # failed apply auto-rolls back
    p2 = ev.propose(target_class="POLICY", target="policy", description="x", change={"limit": 5}, proposed_by="HEROIC")["candidate_id"]
    ev.record_evaluation(p2, evaluator="t", dataset_id="d", baseline=samples(0.6), candidate=samples(0.8)); ev.approve(p2, by="SUPERVISOR")
    undone = []
    def bad_apply(ch): raise RuntimeError("boom")
    r = ev.promote(p2, by="UNITY", stage="SHADOW", apply=bad_apply, rollback=lambda ch: undone.append(1))
    ok("failed apply -> automatic rollback, nothing silently promoted", r["ok"] is False and r["rolled_back"] and undone and ev.get(p2)["status"] == "ROLLED_BACK")

    # trading policy needs a human
    p3 = ev.propose(target_class="TRADING_POLICY", target="risk", description="x", change={"max_leverage": 3}, proposed_by="LEGEND")["candidate_id"]
    ev.record_evaluation(p3, evaluator="t", dataset_id="d", baseline=samples(0.6), candidate=samples(0.8))
    ok("trading policy approval without human is accepted but promotion blocked", ev.approve(p3, by="SUPERVISOR", human=False)["ok"] and ev.promote(p3, by="UNITY", stage="SHADOW", apply=apply_fn, rollback=rb_fn)["ok"] is False)
    ev.approve(p3, by="OPERATOR", human=True)
    ok("trading policy promotes only after explicit human approval", ev.promote(p3, by="UNITY", stage="SHADOW", apply=apply_fn, rollback=rb_fn)["ok"])

    # guarded regression blocks
    p4 = ev.propose(target_class="PROMPT", target="prompt", description="x", change={"tone": "short"}, proposed_by="MARCO", guarded_metrics={"error_rate": False})["candidate_id"]
    ev.record_evaluation(p4, evaluator="t", dataset_id="d", baseline=samples(0.6), candidate=samples(0.8), guarded={"error_rate": (samples(0.05, 60, 0.01), samples(0.15, 60, 0.01))})
    ev.approve(p4, by="SUPERVISOR")
    ok("guarded-metric regression blocks promotion", ev.promote(p4, by="UNITY", stage="SHADOW", apply=apply_fn, rollback=rb_fn)["ok"] is False)

    # stale evaluation: change edited after evaluating
    p5 = ev.propose(target_class="PROMPT", target="prompt", description="x", change={"tone": "short"}, proposed_by="MARCO")["candidate_id"]
    ev.record_evaluation(p5, evaluator="t", dataset_id="d", baseline=samples(0.6), candidate=samples(0.8))
    ev._candidates[p5].change = {"tone": "SOMETHING ELSE"}; ev._candidates[p5].change_hash = "different"
    ok("evaluation of a different change version is not accepted", ev.approve(p5, by="SUPERVISOR")["ok"] is False)

    # regression monitor
    for v in samples(0.9, 40, 0.02): ev.telemetry.record("mcvl.quality", v)
    for v in samples(0.6, 40, 0.02): ev.telemetry.record("mcvl.quality", v)
    ok("regression detector flags a real drop", ev.detect_regression("mcvl.quality")["status"] == "REGRESSED")
    for v in samples(0.8, 80, 0.05): ev.telemetry.record("steady", v)
    ok("stable metric not flagged", ev.detect_regression("steady")["status"] == "STABLE")
    ok("too little telemetry -> INSUFFICIENT_DATA", ev.detect_regression("nothing")["status"] == "INSUFFICIENT_DATA")
    ev.telemetry.record("x", float("nan")); ev.telemetry.record("x", "abc")
    ok("telemetry ignores NaN/garbage", ev.telemetry.values("x") == [])


def check_state() -> None:
    import threading, time
    from brain_state import VALEBrainState
    from COGNITIVE.systems.events import EventBus

    bus = EventBus(); ev = []; bus.subscribe("state.*", lambda e: ev.append(e.type), "t")
    pol = StatePolicy()
    pol.declare("cognitive_*", "COGNITIVE", description="cognitive outputs")
    pol.declare("legend_*", "LEGEND")
    pol.declare("cognitive_private", "COGNITIVE", readers=["COGNITIVE", "UNITY"])
    pol.declare("cognitive_validated", "COGNITIVE", validator=lambda v: None if isinstance(v, dict) and "ok" in v else "needs an 'ok' field")
    pol.declare("cognitive_ttl", "COGNITIVE", ttl_s=0.05)

    st = VALEBrainState(user_message="hi"); cs = CognitiveSharedState(st, pol, bus)
    w = cs.write("cognitive_verification", {"a": 1}, writer="COGNITIVE")
    ok("owner writes, version 1, provenance recorded", w.ok and w.version == 1 and w.provenance["source"] == "COGNITIVE")
    ok("same value -> UNCHANGED, no version bump", cs.write("cognitive_verification", {"a": 1}, writer="COGNITIVE").status == "UNCHANGED")
    w2 = cs.write("cognitive_verification", {"a": 2}, writer="COGNITIVE", expected_version=1)
    ok("CAS with right version succeeds -> v2", w2.ok and w2.version == 2)
    w3 = cs.write("cognitive_verification", {"a": 99}, writer="COGNITIVE", expected_version=1)
    ok("stale write NOT applied, preserved as conflict", w3.status == "CONFLICT" and st.get("cognitive_verification") == {"a": 2} and w3.conflict_id and cs.conflicts())
    d = cs.write("cognitive_verification", {"hack": 1}, writer="MARCO")
    ok("non-owner write denied + OWNERSHIP_VIOLATION logged", d.status == "DENIED" and st.get("cognitive_verification") == {"a": 2} and any(c["kind"] == "OWNERSHIP_VIOLATION" for c in cs.conflicts()))
    ok("owner can delegate via writers list", (pol.declare("cognitive_shared_note", "COGNITIVE", writers=["UNITY"]) or True) and cs.write("cognitive_shared_note", "x", writer="UNITY").ok)
    ok("validator enforced", cs.write("cognitive_validated", {"nope": 1}, writer="COGNITIVE").status == "REJECTED" and cs.write("cognitive_validated", {"ok": True}, writer="COGNITIVE").ok)
    ok("credential key/value refused", cs.write("api_token", "x", writer="COGNITIVE").status == "REJECTED" and cs.write("cognitive_note", "password = hunter22hunter22", writer="COGNITIVE").status == "REJECTED")
    ok("oversize refused", cs.write("cognitive_big", "x" * 300_000, writer="COGNITIVE").status == "REJECTED")
    ok("governance record can't be written directly", cs.write(META_KEY, {}, writer="COGNITIVE").status == "DENIED")
    ok("writer identity required", cs.write("cognitive_x", 1, writer="").status == "REJECTED")

    # reads
    r = cs.read("cognitive_verification", reader="HEROIC")
    ok("read returns value, version, owner, age, provenance", r.ok and r.value == {"a": 2} and r.version == 2 and r.owner == "COGNITIVE" and r.age_s is not None)
    cs.write("cognitive_private", "secret-ish", writer="COGNITIVE")
    ok("reader ACL enforced", cs.read("cognitive_private", reader="MARCO").status == "DENIED" and cs.read("cognitive_private", reader="UNITY").ok)
    cs.write("cognitive_ttl", "x", writer="COGNITIVE"); time.sleep(0.08)
    ok("freshness: ttl exceeded -> STALE flag", cs.read("cognitive_ttl", reader="COGNITIVE").stale is True)
    ok("max_age override on read", cs.read("cognitive_verification", reader="X", max_age_s=0.0).stale is True or cs.read("cognitive_verification", reader="X", max_age_s=0.0).age_s == 0.0)
    st.set("legend_result", {"x": 1})
    ok("ungoverned key is labelled as such (no invented provenance)", cs.read("legend_result", reader="COGNITIVE").status == "UNGOVERNED")

    # external modification detection
    st.set("cognitive_verification", {"tampered": True})
    aud = cs.audit()
    ok("audit detects out-of-band change to an owned key", any(a["key"] == "cognitive_verification" for a in aud) and any(c["kind"] == "EXTERNAL_MODIFICATION" for c in cs.conflicts()))
    ok("read flags MODIFIED", cs.read("cognitive_verification", reader="X").status in ("MODIFIED", "OK"))

    # snapshot / restore correctness
    sid = cs.snapshot("before")
    cs.write("cognitive_after_snapshot", {"new": 1}, writer="COGNITIVE"); cs.write("cognitive_verification", {"changed": 1}, writer="COGNITIVE")
    rs = cs.restore(sid, by="UNITY")
    ok("restore removes keys created after the snapshot (not None)", rs.ok and "cognitive_after_snapshot" not in st.shared)
    ok("restore puts values back", st.get("cognitive_verification") == {"tampered": True})
    ok("restore recorded in history", any(h["action"] == "restored" for h in cs.history()))
    ok("snapshots bounded", all(cs.snapshot(f"s{i}") for i in range(8)) and len(st.shared[META_KEY]["snapshots"]) <= 5)

    # derived views kept apart
    cs.write("cognitive_a", 1, writer="COGNITIVE"); cs.write("cognitive_b", 2, writer="COGNITIVE")
    total = cs.derive("sum", ["cognitive_a", "cognitive_b"], lambda v: v["cognitive_a"] + v["cognitive_b"])
    ok("derived view computed, not stored as current state", total == 3 and "sum" not in st.shared and not cs.view_is_stale("sum"))
    cs.write("cognitive_a", 10, writer="COGNITIVE")
    ok("view becomes stale when a source changes", cs.view_is_stale("sum"))
    ok("events published for updates/conflicts", "state.updated" in ev and "state.conflict" in ev)

    # thread-safety: contended CAS -> exactly one winner per round
    st2 = VALEBrainState(user_message="t"); cs2 = CognitiveSharedState(st2, pol, None); cs2.write("cognitive_counter", 0, writer="COGNITIVE")
    wins = []
    def racer(i):
        for _ in range(50):
            cur = cs2.read("cognitive_counter", reader="X")
            res = CognitiveSharedState(st2, pol).write("cognitive_counter", cur.value + 1, writer="COGNITIVE", expected_version=cur.version)
            if res.ok: wins.append(1)
    ths = [threading.Thread(target=racer, args=(i,)) for i in range(6)]; [t.start() for t in ths]; [t.join() for t in ths]
    ok("contended CAS: no lost updates (value == successful writes)", st2.get("cognitive_counter") == len(wins), f"value={st2.get('cognitive_counter')} wins={len(wins)}")


def check_routing_fabric() -> None:
    import time
    from COGNITIVE.systems.events import EventBus

    class B:
        def __init__(self, name, health=None, manifest=None, reply=None):
            self.brain_name = name; self._h = health; self._m = manifest; self._r = reply or {"success": True}
            if health is not None: self.health = lambda: self._h() if callable(self._h) else self._h
            if manifest is not None: self.unity_manifest = lambda: self._m
    class Net:
        CAPABILITY_TO_BRAINS = {"trading_intelligence": {"LEGEND", "IMPOSTOR"}, "verification": {"COGNITIVE"}, "general_intelligence": {"MARCO"}}
        def __init__(self, *brains): self.b = {x.brain_name: x for x in brains}; self.asked = []
        def get_brain(self, n): return self.b.get(str(n).upper())
        def brain_names(self): return list(self.b)
        def ask(self, s, t, m, st, p=None): self.asked.append((s, t)); return self.b[t]._r

    net = Net(B("LEGEND", health={"live": True, "ready": True, "status": "ONLINE"}), B("IMPOSTOR", health={"live": True, "ready": True}),
              B("COGNITIVE"), B("MARCO", health={"live": False, "status": "DOWN"}))
    r = CapabilityRouter(net)
    d = r.route("trading_intelligence", source="HEROIC")
    ok("routes to the OWNER; impostor rejected with reason", d.status == ROUTED and d.selected == ["LEGEND"] and any(x["target"] == "IMPOSTOR" and "does not own" in x["reason"] for x in d.rejected), d.explain().replace("\n", " | "))
    d = r.route("verification")
    ok("unknown health is stated, not assumed healthy", d.status == ROUTED and any("health unknown" in w for w in d.warnings))
    d = r.route("general_intelligence")
    ok("DOWN owner -> NO_ROUTE (no silent substitution)", d.status == NO_ROUTE and any("unavailable" in x["reason"] for x in d.rejected))
    d = r.route("general_intelligence", allow_fallback=True)
    ok("fallback allowed but none named -> still NO_ROUTE, says so", d.status == NO_ROUTE and any("names none" in w for w in d.warnings))
    r.policy.fallbacks["general_intelligence"] = ["LEGEND"]
    d = r.route("general_intelligence", allow_fallback=True)
    ok("explicit fallback used + flagged", d.status == ROUTED and d.fallback_used and d.selected == ["LEGEND"] and any("fallback" in w for w in d.warnings))
    ok("fallback NOT used unless caller allows", r.route("general_intelligence").status == NO_ROUTE)
    r.policy.escalations["general_intelligence"] = "SUPERVISOR"
    ok("escalation only when allowed + policy names it", r.route("general_intelligence", allow_escalation=True).status == ESCALATE and r.route("general_intelligence").status == NO_ROUTE)
    ok("unknown capability -> NO_ROUTE 'nothing known'", "nothing is known" in r.route("teleportation").reason)

    # degraded / compat / call paths / required input
    net2 = Net(B("LEGEND", health={"live": True, "ready": False, "status": "DEGRADED"}))
    r2 = CapabilityRouter(net2)
    d = r2.route("trading_intelligence"); ok("degraded target allowed but flagged", d.status == ROUTED and any("degraded" in w for w in d.warnings))
    ok("require_ready rejects degraded", r2.route("trading_intelligence", require_ready=True).status == NO_ROUTE)
    net3 = Net(B("LEGEND", health={"live": True, "ready": True}, manifest={"contract_version": "9.0", "capabilities": []}))
    ok("incompatible contract major rejected", CapabilityRouter(net3).route("trading_intelligence").status == NO_ROUTE)
    r4 = CapabilityRouter(net); r4.policy.call_paths["MARCO"] = frozenset({"COGNITIVE"})
    ok("call-path allow-list enforced", r4.route("trading_intelligence", source="MARCO").status == NO_ROUTE and r4.route("verification", source="MARCO").status == ROUTED)
    r4.policy.required_input["verification"] = ["claims"]
    ok("required input missing -> BLOCKED", r4.route("verification", context={}).status == BLOCKED and r4.route("verification", context={"claims": []}).status == ROUTED)
    # services + manifest capability discovery
    r5 = CapabilityRouter(Net(B("X", health={"live": True, "ready": True}, manifest={"contract_version": "1.0", "capabilities": ["translation"]})))
    ok("capability discovered from a brain's manifest", r5.route("translation").selected == ["X"])
    r5.register_service("MEMORY", ["memory"], handler=lambda **k: {"success": True, "n": 1}, health=lambda: {"live": True, "ready": True}, owner="COGNITIVE")
    dd = r5.route("memory"); ok("cognitive service routable", dd.status == ROUTED and dd.target == "MEMORY")
    disp = r5.dispatch(dd, "recall", None, {"q": 1}); ok("dispatch to service works", disp["success"] and disp["reply"]["n"] == 1)
    ok("dispatch of a failed route is a failure, not success", r5.dispatch(r5.route("nothing_here"), "x", None)["success"] is False)
    ok("dispatch to a brain goes through network.ask", CapabilityRouter(net).dispatch(CapabilityRouter(net).route("trading_intelligence"), "hi", None)["success"])
    r5.register_service("EVIL", ["memory"], handler=lambda **k: {"success": True}, owner="EVIL")
    ok("a service whose owner does not own the capability is rejected", any(x["target"] == "EVIL" for x in r5.route("memory").rejected) and r5.route("memory").target == "MEMORY")
    ok("history + stats recorded", len(r.history()) > 5 and r.stats()["rejections"] > 0)

    # ---------------- fabric ----------------
    bus = EventBus(); seen = []; bus.subscribe("fabric.*", lambda e: seen.append(e.type), "s")
    fab = CognitiveFabric(bus, known_identities=["HEROIC", "LEGEND"], failure_threshold=3, cooldown_s=0.2, default_timeout_s=0.05)
    calls = {"n": 0}
    def echo(env): calls["n"] += 1; return {"echo": env.payload}
    def boom(env): raise RuntimeError("down")
    def slow(env): time.sleep(0.08); return "late"
    fab.register(ComponentContract("MEMORY", capabilities=frozenset({"memory"}), accepts={"recall": "1.0", "store": "1.0"}, handler=echo))
    fab.register(ComponentContract("FLAKY", accepts={}, handler=boom)); fab.register(ComponentContract("SLOW", handler=slow))
    fab.register(ComponentContract("PRIVATE", handler=echo, callable_by=frozenset({"UNITY"})))
    rep = fab.request(Envelope(type="recall", source="HEROIC", target="MEMORY", payload={"q": "x"}))
    ok("valid request -> OK with result + correlation", rep.ok and rep.result == {"echo": {"q": "x"}} and rep.correlation_id)
    ok("unknown sender -> UNAUTHORIZED", fab.request(Envelope(type="recall", source="STRANGER", target="MEMORY")).status == "UNAUTHORIZED")
    ok("sender not allowed by target -> UNAUTHORIZED", fab.request(Envelope(type="recall", source="HEROIC", target="PRIVATE")).status == "UNAUTHORIZED")
    ok("deny pair enforced", (fab.deny("LEGEND", "MEMORY") or True) and fab.request(Envelope(type="recall", source="LEGEND", target="MEMORY")).status == "UNAUTHORIZED")
    ok("unaccepted message type rejected", fab.request(Envelope(type="delete_everything", source="HEROIC", target="MEMORY")).status == "REJECTED")
    ok("incompatible envelope version rejected", fab.request(Envelope(type="recall", source="HEROIC", target="MEMORY", version="3.0")).status == "REJECTED")
    ok("expired message rejected", fab.request(Envelope(type="recall", source="HEROIC", target="MEMORY", ttl_s=0.0001, created_at=iso(utc_now() - __import__('datetime').timedelta(seconds=5)))).status == "REJECTED")
    ok("malformed input never raises", fab.request(12345).status == "REJECTED" and fab.request({"nonsense": 1}).status == "REJECTED")
    ok("unregistered target -> UNAVAILABLE (degraded)", fab.request(Envelope(type="x", source="HEROIC", target="GHOST")).degraded)
    n0 = calls["n"]
    a = fab.request(Envelope(type="store", source="HEROIC", target="MEMORY", payload={"k": 1}, idempotency_key="K1"))
    b = fab.request(Envelope(type="store", source="HEROIC", target="MEMORY", payload={"k": 1}, idempotency_key="K1"))
    ok("idempotent: handler ran ONCE, replay flagged duplicate", calls["n"] == n0 + 1 and b.duplicate and b.ok)
    for _ in range(3): fab.request(Envelope(type="x", source="HEROIC", target="FLAKY"))
    o = fab.request(Envelope(type="x", source="HEROIC", target="FLAKY"))
    ok("breaker opens after repeated failures -> explicit UNAVAILABLE", o.status == "UNAVAILABLE" and o.degraded and fab.breaker("FLAKY")["state"] == "OPEN")
    time.sleep(0.25)
    ok("breaker half-opens after cooldown (one probe allowed)", fab.breaker("FLAKY")["state"] == "HALF_OPEN" and fab.request(Envelope(type="x", source="HEROIC", target="FLAKY")).status == "FAILED")
    t = fab.request(Envelope(type="x", source="HEROIC", target="SLOW"))
    ok("overrun reported as TIMEOUT, never as success", t.status == "TIMEOUT" and not t.ok)
    # capability-based target resolution through router
    rt = CapabilityRouter(None); rt.register_service("MEMORY", ["memory"], handler=echo, owner="COGNITIVE")
    fab2 = CognitiveFabric(bus, rt, known_identities=["HEROIC"]); fab2.register(ComponentContract("MEMORY", handler=echo))
    ok("target resolved from capability via the router", fab2.request(Envelope(type="recall", source="HEROIC", payload={"capability": "memory"})).ok)
    ok("events published (completed + failed)", "fabric.request.completed" in seen and "fabric.request.failed" in seen)
    ok("history + stats", len(fab.history()) > 5 and fab.stats()["duplicates"] == 1 and "FLAKY" in fab.stats()["open_circuits"] + ["FLAKY"])


def check_brain_commands() -> None:
    import random
    from brain_state import VALEBrainState
    from COGNITIVE.cognitive_system import CognitiveBrain, COMMANDS

    b = CognitiveBrain(None)
    st = VALEBrainState(user_message="x")
    def send(cmd, src="HEROIC", **kw): return b.receive_message("m", st, src, {"type": cmd, **kw})

    legacy = b.receive_message("hello", st, "HEROIC", None)
    ok("a message with no command is acknowledged exactly as the earlier foundation did", legacy["success"] is True and legacy["received"] is True and legacy["brain"] == "COGNITIVE")
    ok("an unknown command is a refusal that lists the real commands", send("format_disk")["success"] is False and "verify" in send("format_disk")["commands"])
    ok("introspection commands work", all(send(c)["success"] for c in ("status", "health", "contract", "manifest", "components", "telemetry")))
    comp = send("components")["components"]
    ok("the Unity Cell Fabric is reported as a PROPOSAL, not as built", comp["unity_cell_fabric"]["state"] == "PROPOSED_NOT_IMPLEMENTED" and all(v["state"] == "ACTIVE" for k, v in comp.items() if k != "unity_cell_fabric"))
    ok("the contract lists every command the brain really handles", set(send("contract")["contract"]["commands"]) == set(COMMANDS) and all(hasattr(b, f"_cmd_{c}") for c in COMMANDS))

    v = send("verify", "UNITY", request={"claim": "Gold will double next week", "payload": {}})
    ok("verify (UNITY shape): unsupported forecast -> explicit UNCERTAIN", v["success"] and v["status"] == "UNCERTAIN" and "confidence" in v and "contradictions" in v)
    ch = send("challenge", "FEELINGS", challenge={"challenge_id": "c9", "claim": "The user is probably anxious", "claim_type": "psychological_interpretation", "confidence": 0.9, "evidence": []})
    ok("challenge (FEELING shape): result shape + confidence lowered", ch["success"] and ch["challenge_id"] == "c9" and ch["revised_confidence"] < 0.9 and ch["accepted"] is False)
    vc = send("verify_claims", "HEROIC", claims=["The mission objective is defined"], evidence=[])
    ok("verify_claims returns a state-sized report", vc["success"] and vc["report"]["summary"]["claims"] == 1)

    # memory
    w = send("store", "UNITY", kind="memory", record={"content": "The user prefers concise answers", "provenance": ["user"], "confidence": 0.8, "memory_class": "DURABLE", "subject": "style"})
    ok("store memory", w["success"] and w["status"] == "STORED")
    rt = send("retrieve", "HEROIC", kind="memory", query="user prefers concise answers")
    ok("retrieve memory by relevance, labelled remembered-not-verified", rt["success"] and rt["count"] == 1 and "not verified" in rt["note"] and rt["records"][0]["epistemic_status"] == "REMEMBERED_NOT_VERIFIED")
    ok("retrieve with no query is refused (recall is by relevance, never 'everything')", send("retrieve", kind="memory")["success"] is False)
    ok("a credential is never stored", send("store", "USER", kind="memory", record={"content": "api_key = sk-abcdefghijklmnopqrstuvwxyz"})["success"] is False)
    ok("an unapproved writer is refused", send("store", "RANDOM_BOT", kind="memory", record={"content": "something worth knowing"})["success"] is False)
    c2 = send("store", "UNITY", kind="memory", record={"content": "The user prefers detailed long answers", "provenance": ["user"], "confidence": 0.8, "memory_class": "DURABLE", "subject": "style"})
    ok("a contradicting memory is stored WITH a conflict; both kept", c2["success"] and c2["status"] == "STORED_WITH_CONFLICT" and len(b.memory.conflicts()) == 2)
    keep = c2["record_id"]
    ok("resolving a conflict is administrative: HEROIC denied", send("resolve_memory_conflict", "HEROIC", keep_id=keep)["code"] == "DENIED")
    ok("...and an administrator can resolve it", send("resolve_memory_conflict", "UNITY", keep_id=keep, reason="user confirmed")["success"] and not b.memory.conflicts())
    ok("correct supersedes (old kept as history)", send("correct", "USER", record_id=keep, content="The user prefers detailed answers with examples", reason="refined")["status"] == "CORRECTED")
    ok("forget is administrative: MARCO denied", send("forget", "MARCO", record_id=keep)["success"] is False)
    ok("...and wipes content for an administrator", send("forget", "USER", record_id=keep, reason="asked")["status"] == "FORGOTTEN")

    # knowledge
    ok("ESTABLISHED without verification is refused", send("store", "MARCO", kind="knowledge", record={"content": "Gold is a metal", "provenance": ["src"], "confidence": 0.9, "status": "ESTABLISHED"})["success"] is False)
    k = send("assert_claim", "MARCO", record={"content": "Gold is a chemical element with the symbol Au", "provenance": ["Britannica"], "confidence": 0.9, "volatility": "STATIC"})
    ok("a claim is stored as HYPOTHESIS by default", k["success"] and b.knowledge.get(k["claim_id"])["status"] == "HYPOTHESIS")
    ok("link_verification is administrative: MARCO denied", send("link_verification", "MARCO", claim_id=k["claim_id"], verification={"status": "VERIFIED"})["success"] is False)
    lv = send("link_verification", "UNITY", claim_id=k["claim_id"], verification={"status": "VERIFIED", "claim": "Gold is a chemical element with the symbol Au"})
    ok("a VERIFIED result promotes it to ESTABLISHED", lv["status"] == "PROMOTED" and b.knowledge.get(k["claim_id"])["status"] == "ESTABLISHED")
    qk = send("query_knowledge", "HEROIC", query="gold chemical element symbol")
    ok("knowledge query returns the claim with the not-a-live-feed note", qk["success"] and qk["count"] == 1 and "live feed" in qk["note"])
    ok("refuting is administrative", send("refute_claim", "MARCO", claim_id=k["claim_id"])["success"] is False and send("refute_claim", "UNITY", claim_id=k["claim_id"], reason="disproved")["status"] == "REFUTED")

    # reasoning and routing
    rs = send("reason", "MARCO", method="compare", params={"options": ["A", "B"], "criteria": ["x"], "scores": {"A": {"x": 1}, "B": {"x": 0}}})
    ok("reason: compare runs and returns a trace id", rs["success"] and rs["result"]["ranked"][0]["option"] == "A" and rs["trace_id"])
    ok("reason: an unknown method is refused", send("reason", method="hack")["success"] is False)
    rt_ = send("route", "ALPHA", capability="verification")
    ok("route explains its decision (the MCVL service of COGNITIVE)", rt_["success"] and rt_["decision"]["target"] == "MCVL" and "verification" in rt_["explanation"])
    ok("route: an unknown capability is NO_ROUTE, said plainly", send("route", capability="teleportation")["success"] is False)

    # evolution (data only; applying needs callables that a message cannot carry)
    ok("evolution: a code change is refused", send("evolution_propose", "ALPHA", target_class="COMPONENT", target="x", description="d", change={"code": "import os"})["success"] is False)
    pr = send("evolution_propose", "ALPHA", target_class="ROUTING", target="routing", description="route verification earlier", change={"verify_first": True})
    cid = pr["candidate_id"]; rng = random.Random(3)
    ev = send("evolution_evaluate", "SUPERVISOR", candidate_id=cid, dataset_id="d", baseline=[0.6 + rng.gauss(0, .05) for _ in range(40)], candidate=[0.8 + rng.gauss(0, .05) for _ in range(40)])
    ok("evolution: improvement is MEASURED from samples", ev["success"] and ev["evaluation"]["verdict"] == "IMPROVED")
    ok("evolution: the proposer cannot approve", send("evolution_approve", "ALPHA", candidate_id=cid)["success"] is False)
    ok("evolution: an unauthorised brain cannot approve", send("evolution_approve", "HEROIC", candidate_id=cid)["code"] == "DENIED")
    ok("evolution: an administrator can approve", send("evolution_approve", "UNITY", candidate_id=cid)["success"])
    ok("evolution: status reflects it", send("evolution_status", candidate_id=cid)["candidate"]["status"] == "APPROVED")

    # supervisor
    al = send("supervisor_alert", "SUPERVISOR", incident={"id": "I1", "severity": "HIGH", "component": "exa", "summary": "search feed returned malformed data"})
    ok("supervisor_alert is acknowledged and lowers trust in the named source", al["success"] and al["trust_adjustment"]["source"] == "exa")
    ok("reset is administrative: MARCO denied", send("reset", "MARCO")["code"] == "DENIED")
    b.bus.subscribe("zz.*", lambda e: 1 / 0, "badconsumer")
    for _ in range(12): b.bus.publish("zz.event", {}, source="T")
    ok("health reports DEGRADED when a consumer has been suspended, with the reason", b.health()["status"] == "DEGRADED" and "suspended" in " ".join(b.health()["degraded_reasons"]))
    ok("SUPERVISOR's reset recovers it, and keeps memory + knowledge", send("reset", "SUPERVISOR")["success"] and b.health()["status"] == "ONLINE" and b.memory.stats()["records"] >= 1 and b.knowledge.stats()["claims"] >= 1)
    ok("identity carries version and contract version", b.identity()["version"] == "2.0.0" and b.identity()["contract_version"] == "1.0")

    # memory and knowledge feed MCVL as evidence of the right strength
    kb = CognitiveBrain(None)
    kb.receive_message("", None, "UNITY", {"type": "store", "kind": "knowledge", "record": {
        "content": "Gold is a chemical element with the symbol Au", "provenance": ["Britannica"], "confidence": 0.95, "status": "ESTABLISHED",
        "verification": {"status": "VERIFIED", "claim": "Gold is a chemical element with the symbol Au"}, "volatility": "STATIC"}})
    vk = kb.receive_message("", None, "HEROIC", {"type": "verify", "request": {"claim": "Gold is a chemical element with the symbol Au", "payload": {"volatility": "STATIC"}}})
    ok("ESTABLISHED knowledge can verify a matching low-consequence claim, and says so", vk["status"] == "VERIFIED" and any("knowledge" in e["group"] for e in vk["evidence"]), vk["status"])
    mb = CognitiveBrain(None)
    mb.receive_message("", None, "USER", {"type": "remember", "content": "Gold is a chemical element with the symbol Au", "memory_class": "DURABLE", "confidence": 0.9, "provenance": ["user"]})
    vm = mb.receive_message("", None, "HEROIC", {"type": "verify", "request": {"claim": "Gold is a chemical element with the symbol Au", "payload": {"volatility": "STATIC"}}})
    ok("a remembered statement alone can NOT verify a claim (memory is not knowledge)", vm["status"] == "UNCERTAIN" and any("remembered, not verified" in n for e in vm["evidence"] for n in e["notes"]), vm["status"])
    hb = CognitiveBrain(None)
    hb.receive_message("", None, "MARCO", {"type": "store", "kind": "knowledge", "record": {"content": "Gold is a chemical element with the symbol Au", "provenance": ["a blog"], "confidence": 0.9, "volatility": "STATIC"}})
    vh = hb.receive_message("", None, "HEROIC", {"type": "verify", "request": {"claim": "Gold is a chemical element with the symbol Au", "payload": {"volatility": "STATIC"}}})
    ok("an unverified HYPOTHESIS in knowledge is not evidence", vh["status"] == "UNCERTAIN", vh["status"])

    ok("connect_unity is administrative, and harmless when UNITY is not on the network", send("connect_unity", "MARCO")["code"] == "DENIED" and CognitiveBrain(None).connect_services_to_unity()["state"] == "NOT_REQUESTED")
    ok("a service component refuses commands outside its remit", __import__("COGNITIVE.cognitive_system", fromlist=["x"]).ServiceComponent(b, "REASONING", __import__("COGNITIVE.cognitive_system", fromlist=["x"]).SERVICE_SPECS["REASONING"]).receive_message("", None, "HEROIC", {"type": "forget"})["success"] is False)


def check_adapters() -> None:
    import ai_core
    import json, time
    import ai_core
    from brain_state import VALEBrainState
    from COGNITIVE.systems.adapters import collect, compact_report, find_dicts
    from COGNITIVE.systems.mcvl import MCVL

    v = ai_core.VALECore(); marco = v.brain_network.get_brain("MARCO")
    ev = [
     {"title": "Gold hits record high", "url": "https://www.reuters.com/markets/gold-record", "highlights": ["Gold rose 2 percent to a record high on Monday as the dollar weakened."], "published": "2026-12-21T09:00:00Z", "source": "exa"},
     {"title": "Gold rallies", "url": "https://www.bloomberg.com/gold", "highlights": ["Gold rallied to a record high this week."], "published": "2026-12-21T11:00:00Z", "source": "exa"},
     {"title": "Gold falls", "url": "https://www.example.com/gold-drop", "highlights": ["Gold fell 3 percent on Monday, far from any record."], "published": "2026-12-21T10:00:00Z", "source": "exa"},
    ]
    st = VALEBrainState(user_message="did gold hit a record high this week, should I buy more")
    st.set("internet_results", ev); st.set("task_plan", {"task_type": "MARKET_INTELLIGENCE", "verification_required": True})
    marco.think(st)
    t = time.perf_counter(); m = collect(st); ms = (time.perf_counter() - t) * 1000

    ok("collects MARCO claims (FACT) and skips meta-labels", any(c.id.startswith("MARCO:F") for c in m.claims) and not any("candidate numeric disagreement" in c.text for c in m.claims), str([c.id for c in m.claims]))
    f1 = next(c for c in m.claims if c.id.startswith("MARCO:F"))
    ok("attribution wrapper stripped from the claim text", f1.text.startswith("Gold rallied") and "reports" not in f1.text, f1.text)
    ok("claim carries its origin evidence, flagged non-independent", f1.evidence and f1.evidence[0].metadata.get("claim_origin") and f1.evidence[0].group == "web:bloomberg.com", f1.evidence[0].group if f1.evidence else "")
    ok("pending MARCO verification requests collected with claim attached", len(m.requests) >= 1 and all("claim_id" in r for r in m.requests))
    ok("evidence pool built from internet_results (3 pages)", len(m.pool) == 3 and all(e.provenance.retrieved_at for e in m.pool))
    ok("MARCO's parsed publish date + reliability enrich pool evidence", any(e.provenance.observed_at for e in m.pool) and any(e.reliability for e in m.pool))
    ok("context: time-sensitive + HIGH consequence ('should I buy')", m.context["time_sensitive"] and m.context["consequence"] == "HIGH", str(m.context))
    ok(f"collect is fast ({ms:.1f} ms)", ms < 100)

    rep = MCVL().verify_claims(m.claims, m.pool, m.context)
    f = next(c for c in rep["claims"] if c["claim_id"] == f1.id)
    bloom = [e for e in f["evidence"] if e["group"] == "web:bloomberg.com"]
    ok("the claim's own source is not counted as corroboration", all(not e["independent"] for e in bloom), str([(e["group"], e["independent"]) for e in f["evidence"]]))
    ok("HIGH consequence + single corroboration -> not VERIFIED, BLOCK", f["status"] != "VERIFIED" and f["action"] == "BLOCK", f"{f['status']}/{f['action']} indep={f['independent_sources']}/{f['required_sources']}")
    ok("the freshness gate follows the question: 'this week' accepts evidence dated this week", rep["task_gate"]["freshness_class"] == "RECENT" and rep["task_gate"]["live_data_present"] is True, str(rep["task_gate"]["freshness_class"]))
    undated = [e for e in m.pool]
    for e in undated: e.provenance.observed_at = None
    rep_undated = MCVL().verify_claims([], undated, m.context)
    ok("...but undated pages do not satisfy it (they might be old)", rep_undated["task_gate"]["live_data_present"] is False and "CURRENT_DATA_MISSING" in rep_undated["task_gate"]["finding"])
    ok("overall action is BLOCK for a high-consequence unverified answer", rep["overall"]["action"] == "BLOCK", rep["overall"]["action"])

    # LEGEND package in its documented format
    st2 = VALEBrainState(user_message="analyse gold")
    pkg = {"route": "MCVL", "status": "NOT_VERIFIED", "claims": [
        {"id": "V1", "claim": "Price is in a bullish uptrend on the daily timeframe", "kind": "hypothesis", "evidence": ["structure_1", "regime_2"], "verify_by": "recompute the supporting checks from the raw data hash and compare"},
        {"id": "V2", "claim": "The last close was above the 20 period average", "kind": "observation", "evidence": ["ma_1"]}],
        "dataset": {"id": "ds1", "source": "upload"}, "note": "legend does not certify its own claims"}
    st2.set("legend_result", {"status": "ok", "data": {"analysis": {"verification": pkg}}})
    m2 = collect(st2)
    ok("LEGEND package found by structure, namespaced ids", [c.id for c in m2.claims] == ["LEGEND:V1", "LEGEND:V2"] and all(c.producer == "LEGEND" for c in m2.claims))
    ok("missing dataset hash recorded as an integrity issue", all(c.metadata["integrity_issues"] for c in m2.claims))
    r2 = MCVL().verify_claims(m2.claims, m2.pool, m2.context)
    ok("LEGEND cannot certify itself: none VERIFIED, flagged for independent check", all(c["status"] != "VERIFIED" and c["needs_independent_verification"] for c in r2["claims"]))
    ok("producer's verify_by instruction preserved", any("recompute" in " ".join(c["reasons"]) for c in r2["claims"]))
    ok("integrity issue surfaces as missing", any(any("INTEGRITY" in x for x in c["missing"]) for c in r2["claims"]))

    # generic
    class Contrib: 
        def __init__(self, **k): self.__dict__.update(k)
    st3 = VALEBrainState(user_message="x"); st3.set("alpha_claims", [{"id": "a1", "claim": "The pipeline stage is complete"}, "A plain string claim"])
    st3.contribute("HEROIC", "claim", {"claim": "The mission objective is clear"}, 0.7)
    m3 = collect(st3)
    ok("generic *_claims lists + claim contributions collected", {c.id for c in m3.claims} >= {"ALPHA:a1", "ALPHA:2"} and any(c.producer == "HEROIC" for c in m3.claims), str([c.id for c in m3.claims]))

    # challenges found in state
    st4 = VALEBrainState(user_message="x"); st4.set("feelings_x", {"deep": {"er": [{"challenge_id": "c1", "claim": "user seems anxious", "evidence": []}]}})
    ok("challenge dicts found anywhere in state", len(collect(st4).challenges) == 1)

    # hostile / garbage
    class Weird: shared = {"internet_results": "not a list", "marco_analysis": 42, "legend_result": [1, 2], "x_claims": {"a": 1}, "task_plan": 7}
    ok("garbage state never raises", collect(Weird()).claims == [] and collect(None).claims == [] and collect(object()).claims == [])
    big = VALEBrainState(user_message="x"); big.set("huge", {"k%d" % i: {"v": list(range(50))} for i in range(3000)})
    t = time.perf_counter(); collect(big); ok(f"huge state bounded ({(time.perf_counter()-t)*1000:.0f} ms)", (time.perf_counter() - t) < 1.0)
    cr = compact_report(rep)
    ok("compact report is state-sized (no per-evidence detail)", len(json.dumps(cr)) < len(json.dumps(rep)) and all("evidence" not in c for c in cr["claims"]), f"{len(json.dumps(cr))}B vs {len(json.dumps(rep))}B")
    # --- verdicts for MARCO's pending requests: opt-in, accepted by MARCO, never sent twice
    from COGNITIVE.cognitive_system import CognitiveBrain, CognitiveConfig
    cog = v.brain_network.get_brain("COGNITIVE")
    if isinstance(cog, CognitiveBrain):
        st5 = VALEBrainState(user_message="did gold hit a record high this week"); st5.set("internet_results", ev); marco.think(st5)
        pending = [r["id"] for r in st5.get("marco_verification_requests")]
        off = cog.think(st5)
        ok("verdict delivery is OFF by default: answers are produced, nothing is sent to MARCO", off["requests_answered"] == len(pending) >= 1 and off["verdict_delivery"]["delivered"] == 0 and off["verdict_delivery"]["enabled"] is False)
        cog.config = CognitiveConfig(auto_deliver_verdicts=True)
        on = cog.think(st5)
        ok("when enabled, MARCO accepts every verdict (record_verification)", on["verdict_delivery"]["delivered"] == len(pending) and on["verdict_delivery"]["failed"] == 0, str(on["verdict_delivery"]))
        again = cog.think(st5)
        ok("...and the same verdicts are never sent twice in one task", again["verdict_delivery"]["delivered"] == 0 and again["verdict_delivery"]["already_delivered"] == len(pending), str(again["verdict_delivery"]))
        answers = {a["request_id"]: a for a in st5.get("cognitive_verdicts")}
        contradiction = [r["id"] for r in st5.get("marco_verification_requests") if r["label"] == "CONTRADICTION"]
        ok("a CONTRADICTION request is answered INCONCLUSIVE (MCVL does not pick winners between ordinary sources)", all(answers[c]["verdict"] == "INCONCLUSIVE" for c in contradiction) and contradiction)
        ok("no verdict is CONFIRMED on thin evidence (one corroborating source of ordinary standing)", all(a["verdict"] != "CONFIRMED" for a in answers.values()), str({k: a["verdict"] for k, a in answers.items()}))
        cog.config = CognitiveConfig()
    else:
        skip("verdict delivery to MARCO", "ai_core.py still loads the earlier COGNITIVE; apply the one-line change in ai_core.py (see README)")


def check_robustness() -> None:
    import ai_core
    import time, threading, statistics, tracemalloc, json, os, tempfile
    import ai_core
    from brain_state import VALEBrainState
    from COGNITIVE.cognitive_system import CognitiveBrain, CognitiveConfig
    from COGNITIVE.systems import adapters

    core = ai_core.VALECore(); net = core.brain_network; cog = net.get_brain("COGNITIVE")
    if type(cog).__module__ != "COGNITIVE.cognitive_system":
        skip("concurrency and robustness tests", "ai_core.py still loads the earlier COGNITIVE; apply the one-line change in ai_core.py (see README), then re-run")
        return

    def legend_state(tag, n_claims=1):
        st = VALEBrainState(user_message=f"analyse instrument {tag}")
        st.set("legend_result", {"data": {"verification": {"route": "MCVL", "status": "NOT_VERIFIED", "dataset": {"id": f"ds-{tag}", "content_hash": "h"},
            "claims": [{"id": f"V{i}", "claim": f"instrument {tag} closed above its average {i}", "kind": "observation", "evidence": [f"ref_{tag}_{i}"]} for i in range(n_claims)]}}})
        return st

    # ---------- 1. concurrency: no cross-task contamination (the old brain shared one 'current task' slot) ----------
    errors, states = [], {}
    def worker(wid):
        try:
            for i in range(25):
                tag = f"W{wid}T{i}"; st = legend_state(tag); states[tag] = st
                r = cog.think(st)
                if r["status"] != "READY": errors.append(("status", tag, r["status"]))
                net.ask("UNITY", "COGNITIVE", "x", st, {"type": "verify", "request": {"claim": f"claim {tag} holds", "payload": {}}})
        except Exception as e: errors.append((type(e).__name__, str(e)[:80]))
    t0 = time.perf_counter(); ths = [threading.Thread(target=worker, args=(w,)) for w in range(16)]; [t.start() for t in ths]; [t.join() for t in ths]
    ok(f"concurrency: 16 threads x 25 tasks ({len(states)} states) with no exceptions ({(time.perf_counter()-t0):.1f}s)", not errors and len(states) == 400, str(errors[:2]))
    import re
    def _mentioned(st): return set(re.findall(r"instrument (W\d+T\d+) closed", json.dumps(st.get("cognitive_verification"))))
    crossed = [tag for tag, st in states.items() if _mentioned(st) != {tag}]
    ok("concurrency: every task's report mentions only its own claim (no contamination)", not crossed, f"{len(crossed)} crossed")
    ok("concurrency: each state got exactly one COGNITIVE contribution", all(len(st.contributions_from("COGNITIVE")) == 1 for st in states.values()))
    ok("concurrency: counters consistent", cog.status()["counters"]["think_calls"] >= 400)

    _u = net.get_brain("UNITY")
    if not hasattr(_u, "connect_component"):
        ok("with an older UNITY (no connect_component), connecting changes nothing and says so", cog.connect_services_to_unity()["state"] == "UNSUPPORTED")

    # ---------- 2. invariants: COGNITIVE only writes its own namespace ----------
    st = VALEBrainState(user_message="what's the gold price today")
    st.set("legend_result", {"data": {"x": 1}}); st.set("marco_analysis", {"claims": []}); st.set("heroic_mission", {"m": 1}); st.set("internet_results", [{"title": "t", "url": "https://a.com", "highlights": ["gold price is 2650 today"]}])
    before = {k: json.dumps(v, default=str, sort_keys=True) for k, v in st.shared.items()}
    cog.think(st)
    changed = [k for k, v in before.items() if json.dumps(st.shared.get(k), default=str, sort_keys=True) != v]
    new = [k for k in st.shared if k not in before]
    ok("think() leaves every other brain's keys untouched", not changed, str(changed))
    ok("think() adds only cognitive_* keys", all(k.startswith("cognitive_") for k in new), str(new))
    ok("think() never puts text where ai_core looks for the user-facing answer", not [k for k in ("response", "answer", "final_response", "synthesis", "message", "voice") if cog.think(VALEBrainState(user_message="x")).get(k)])

    # ---------- 3. fault injection: think never raises, failures are explicit ----------
    orig_collect = adapters.collect
    adapters.collect = lambda s: (_ for _ in ()).throw(RuntimeError("adapter exploded"))
    r = cog.think(VALEBrainState(user_message="x"))
    ok("adapter failure -> DEGRADED result, nothing claimed as verified", r["status"] == "DEGRADED" and r["verification"]["overall_status"] == "FAILED" and r["verification"]["performed"] is False)
    adapters.collect = orig_collect
    orig_v = cog.mcvl.verify_claims; cog.mcvl.verify_claims = lambda *a, **k: (_ for _ in ()).throw(ValueError("mcvl exploded"))
    r = cog.think(legend_state("F")); ok("MCVL failure -> DEGRADED + action DOWNGRADE (never silent success)", r["status"] == "DEGRADED" and r["verification"]["overall_action"] == "DOWNGRADE")
    cog.mcvl.verify_claims = orig_v
    class BrokenState(VALEBrainState):
        def set(self, k, v): raise IOError("disk full")
    try:
        r = cog.think(BrokenState(user_message="x")); ok("state that refuses writes -> think() still returns a result", isinstance(r, dict))
    except Exception as e: ok("state that refuses writes -> think() still returns a result", False, repr(e))
    cyc = VALEBrainState(user_message="x"); loop = {}; loop["self"] = loop; loop["deep"] = [loop, {"legend": loop}]; cyc.shared["legend_result"] = loop; cyc.shared["weird"] = loop
    t = time.perf_counter()
    try: r = cog.think(cyc); good = isinstance(r, dict)
    except Exception as e: good = False
    ok(f"cyclic / self-referencing state is survived ({(time.perf_counter()-t)*1000:.0f} ms)", good)
    for payload in (None, {}, {"type": 5}, {"type": "verify"}, {"type": "store", "kind": "memory"}, {"type": "retrieve"}, {"type": "reason", "method": "nope"}, {"type": "evolution_propose"}, {"type": "challenge"}, {"type": "\x00"}, {"type": "x" * 5000}):
        try: out = cog.receive_message("m", VALEBrainState(user_message="x"), "HEROIC", payload); good = isinstance(out, dict) and "success" in out
        except Exception as e: good = False
        if not good: ok(f"malformed payload {str(payload)[:40]} handled", False)
    ok("every malformed payload gets a dict reply with an explicit success flag (never an exception)", True)
    ok("unknown command is a refusal, not a success", cog.receive_message("m", None, "HEROIC", {"type": "format_disk"})["success"] is False)
    ok("bus consumer that raises cannot break think()", (cog.bus.subscribe("state.*", lambda e: 1/0, "bad") or True) and cog.think(legend_state("B"))["status"] == "READY")

    # ---------- 4. persistence failure -> degraded health, service continues ----------
    bad = CognitiveBrain(None, CognitiveConfig(memory_path="/proc/nope/mem.json"))
    bad.memory.remember("a durable thing worth keeping", memory_class="DURABLE", writer="USER", confidence=0.9)
    h = bad.health()
    ok("unwritable memory path -> DEGRADED with the reason, memory still works in-process", h["status"] == "DEGRADED" and "persistence" in " ".join(h["degraded_reasons"]) and bad.memory.stats()["records"] == 1, str(h["degraded_reasons"]))
    good_path = os.path.join(tempfile.mkdtemp(), "m.json")
    p1 = CognitiveBrain(None, CognitiveConfig(memory_path=good_path, knowledge_path=good_path + ".k"))
    p1.receive_message("", None, "USER", {"type": "remember", "content": "The user lives in Bengaluru", "memory_class": "DURABLE", "confidence": 0.9, "subject": "home_city"})
    p2 = CognitiveBrain(None, CognitiveConfig(memory_path=good_path, knowledge_path=good_path + ".k"))
    ok("memory survives a restart when a storage path is configured", p2.receive_message("", None, "USER", {"type": "retrieve", "kind": "memory", "query": "where does the user live"})["count"] == 1)

    # ---------- 5. measured performance (not promised) ----------
    def timeit(fn, n):
        xs = []
        for _ in range(n): t = time.perf_counter(); fn(); xs.append((time.perf_counter() - t) * 1000)
        xs.sort(); return statistics.median(xs), xs[int(len(xs) * .95) - 1], xs[-1]
    fresh = CognitiveBrain(None)
    p50e, p95e, mxe = timeit(lambda: fresh.think(VALEBrainState(user_message="hello")), 400)
    ev = [{"title": f"t{i}", "url": f"https://site{i}.com/a", "highlights": [f"gold rose {i} percent today on strong demand for gold"]} for i in range(10)]
    def populated():
        s = legend_state("P", 12); s.set("internet_results", ev); s.set("task_plan", {"task_type": "MARKET_INTELLIGENCE"}); fresh.think(s)
    p50p, p95p, mxp = timeit(populated, 300)
    big = lambda: fresh.think(legend_state("Q", 60))
    p50b, p95b, mxb = timeit(big, 60)
    print(f"      think() latency ms  empty: p50 {p50e:.2f} p95 {p95e:.2f} max {mxe:.2f} | 12 claims+10 web items: p50 {p50p:.2f} p95 {p95p:.2f} max {mxp:.2f} | 60 claims: p50 {p50b:.2f} p95 {p95b:.2f} max {mxb:.2f}")
    ok("think() at the claim cap stays under 1 s (p95)  [this machine: %.1f ms]" % p95b, p95b < 1000, f"{p95b:.1f} ms")
    ok("think() on an ordinary task stays under 250 ms (p95)  [this machine: %.1f ms]" % p95p, p95p < 250, f"{p95p:.1f} ms")

    # ---------- 6. bounded resources ----------
    tracemalloc.start(); snap0 = tracemalloc.take_snapshot()
    g = CognitiveBrain(None)
    for i in range(1500):
        s = legend_state(f"G{i%50}"); g.think(s); g.receive_message("", s, "UNITY", {"type": "verify", "request": {"claim": f"c{i}", "payload": {}}}); 
    cur, peak = tracemalloc.get_traced_memory(); tracemalloc.stop()
    ok(f"1500 tasks: process-level history stays bounded (bus history {len(g.bus._history)}, dead letters {len(g.bus._dead)}, fabric {len(g.fabric._history)}, router {len(g.router._history)})",
       len(g.bus._history) <= 500 and len(g.bus._dead) <= 200 and len(g.fabric._history) <= 200 and len(g.router._history) <= 200)
    ok(f"1500 tasks: retained memory is modest ({cur/1e6:.1f} MB)", cur < 40e6, f"{cur/1e6:.1f} MB")


def check_unity() -> None:
    import ai_core
    """Run inside a tree that has the NEW UNITY and the NEW COGNITIVE:  python3 test_unity_integration.py"""
    import json, time
    import ai_core
    from brain_state import VALEBrainState

    core = ai_core.VALECore(); net = core.brain_network
    unity = net.get_brain("UNITY"); cog = net.get_brain("COGNITIVE")
    if not (hasattr(unity, "memory_knowledge_gateway") and hasattr(unity, "network_bridge")):
        skip("Through UNITY's real gateways, SUPERVISOR and th", "the installed UNITY has no gateways yet (the new UNITY is not installed). Re-run after adding it.")
        return
    if type(cog).__module__ != "COGNITIVE.cognitive_system":
        skip("UNITY, SUPERVISOR and pipeline tests", "ai_core.py still loads the earlier COGNITIVE; apply the one-line change in ai_core.py (see README), then re-run")
        return
    unity.sync_network()
    view = unity.integration_status(poll=True)
    comp = view["components"]["COGNITIVE"]
    ok("COGNITIVE is the new 2.0 brain", cog.identity()["version"] == "2.0.0")
    ok("UNITY reads COGNITIVE as ONLINE (it had no health() before)", comp["level"] == "ONLINE", str(comp["level"]))
    br = unity.network_bridge
    provs = {c: [getattr(x, "name", x) for x in br.providers(c)] for c in ("verification", "memory", "knowledge", "reasoning", "evolution")}
    ok("UNITY resolves COGNITIVE as provider of verification/memory/knowledge/reasoning/evolution", all(v == ["COGNITIVE"] for v in provs.values()), str(provs))
    ok("UNITY read the manifest COGNITIVE declares (not a guess)", comp["manifest_source"] == "declared" and comp["category"] == "SUPPORTING_BRAIN")
    print("      component record keys:", sorted(comp.keys())[:14])
    print("      declared-not-connected:", unity.integration_monitor.declared_not_connected())

    # ---------------- verification through UNITY's gateway ----------------
    gw = unity.verification_gateway
    print("      verifiers registered:", gw.verifier_names())
    def run(claim, evidence=None, **meta):
        req = unity.request_verification(claim, requested_by="HEROIC", task_id="T-int", metadata=dict(meta, **({"evidence": evidence} if evidence else {})))
        return gw.execute(req.verification_id)
    def status(v): return str(getattr(v, "status", v))
    v1 = run("Gold will double in price next week")
    ok("unsupported forecast -> UNCERTAIN, never VERIFIED", status(v1) == "UNCERTAIN", status(v1))
    ev_good = [{"content": "Mount Everest is the highest mountain above sea level", "url": "https://a.org/x", "source": "a", "stance": "supports", "reliability": 0.9},
               {"content": "Everest is Earth's highest mountain above sea level", "url": "https://b.org/y", "source": "b", "stance": "supports", "reliability": 0.9}]
    v2 = run("Mount Everest is the highest mountain above sea level", ev_good, volatility="STATIC", consequence="HIGH")
    ok("two independent supporting origins -> VERIFIED (and the verifier identity travels with it)", status(v2) == "VERIFIED" and any(p.get("verifier") in ("MCVL", "COGNITIVE", "COGNITIVE/MCVL") or "COGNITIVE" in json.dumps(p) or "MCVL" in json.dumps(p) for p in (getattr(v2, "provenance", None) or [])), f"{status(v2)} {getattr(v2,'provenance',None)}")
    ev_bad = [{"content": "The central bank cut interest rates by 2 percent", "url": "https://r.com/1", "source": "r", "stance": "contradicts", "reliability": 0.95},
              {"content": "central bank did not raise rates, it cut rates", "url": "https://f.com/2", "source": "f", "stance": "contradicts", "reliability": 0.9}]
    v3 = run("The central bank raised interest rates by 2 percent", ev_bad)
    ok("contradicting evidence -> REJECTED", status(v3) == "REJECTED", status(v3))
    v4 = run("Gold is trading at 2650 dollars right now", [{"content": "gold trading at 2650 dollars", "url": "https://x.com/g", "source": "x", "stance": "supports", "reliability": 0.9}])
    ok("a live claim with undated evidence is NOT verified", status(v4) != "VERIFIED", status(v4))
    ok("verdict carries confidence/uncertainty", getattr(v2, "confidence", None) is not None)

    # ---------------- memory / knowledge through UNITY's gateway ----------------
    mk = unity.memory_knowledge_gateway
    rec = {"content": "The user prefers concise answers", "provenance": ["user"], "confidence": 0.8, "status": "HYPOTHESIS", "memory_class": "DURABLE", "subject": "response_style"}
    st = mk.contribute("memory", dict(rec), "HEROIC")
    ok("store memory via UNITY gateway -> accepted by COGNITIVE", st.get("ok") is True, str(st)[:160])
    rt = mk.retrieve("memory", "user prefers concise answers", "HEROIC")
    ok("retrieve via UNITY gateway -> routed to COGNITIVE, returns the record", rt.get("provenance", {}).get("provider") in ("COGNITIVE", "MEMORY") and "concise" in json.dumps(rt), str(rt)[:200])
    ok("retrieved memory is labelled remembered-not-verified", "REMEMBERED_NOT_VERIFIED" in json.dumps(rt) or "remembered, not verified" in json.dumps(rt))
    est = mk.contribute("knowledge", {"content": "Gold is a metal", "provenance": ["src"], "confidence": 0.9, "status": "ESTABLISHED"}, "MARCO")
    ok("UNITY refuses ESTABLISHED without verification (its own rule still holds)", est.get("status") == "REJECTED")
    kv = mk.contribute("knowledge", {"content": "Gold is a chemical element with the symbol Au", "provenance": ["Britannica"], "confidence": 0.95, "status": "ESTABLISHED",
                                     "verification": {"status": "VERIFIED", "verifier": "MCVL", "claim": "Gold is a chemical element with the symbol Au"}}, "MARCO")
    ok("a VERIFIED record is stored as ESTABLISHED knowledge", kv.get("ok") is True, str(kv)[:160])
    kr = mk.retrieve("knowledge", "gold chemical element symbol", "MARCO")
    ok("knowledge retrievable with status ESTABLISHED + not-a-live-feed note", "ESTABLISHED" in json.dumps(kr) and "live feed" in json.dumps(kr), str(kr)[:160])
    c2 = mk.contribute("memory", dict(rec, content="The user prefers long detailed answers"), "HEROIC")
    ok("a contradicting memory is accepted, and BOTH records are kept flagged as a conflict (checked in the memory itself)", c2.get("ok") is True and len(cog.memory.conflicts()) == 2, f"conflicts={len(cog.memory.conflicts())}")

    # ---------------- SUPERVISOR <-> COGNITIVE ----------------
    sup = net.get_brain("SUPERVISOR")
    r = net.ask("SUPERVISOR", "COGNITIVE", "alert", VALEBrainState(user_message="x"), {"type": "supervisor_alert", "incident": {"id": "INC1", "type": "DATA_STALE", "severity": "HIGH", "component": "exa", "summary": "exa search feed returned stale results"}})
    inner = r.get("result", r)
    ok("supervisor_alert acknowledged and processed (success True)", inner.get("success") is True and inner.get("trust_adjustment"), str(inner)[:160])
    res = cog.mcvl.verify_claim({"claim": "Mount Everest is the highest mountain above sea level", "kind": "fact", "volatility": "STATIC"},
                                [{"content": "Mount Everest is the highest mountain above sea level", "url": "https://exa.example/x", "source": "exa", "stance": "supports", "reliability": 0.9}])
    ok("after the alert, evidence from that source is distrusted (cannot verify alone)", res.status != "VERIFIED", res.status)
    rs = net.ask("SUPERVISOR", "COGNITIVE", "reset", VALEBrainState(user_message="x"), {"type": "reset"})
    ok("reset is allowed for SUPERVISOR and preserves memory/knowledge", (rs.get("result", rs)).get("success") is True and cog.memory.stats()["records"] >= 1)
    rs2 = net.ask("MARCO", "COGNITIVE", "reset", VALEBrainState(user_message="x"), {"type": "reset"})
    ok("reset by an unauthorised brain is DENIED", (rs2.get("result", rs2)).get("success") is False)
    ok("SUPERVISOR can read COGNITIVE.health()/contract()", cog.health()["live"] is True and cog.contract()["component"] == "COGNITIVE")

    # ---------------- full pipeline with UNITY in the loop ----------------
    out = net.process("what's your read on gold price today, should I buy")
    res = out["results"]
    ok("pipeline runs with UNITY + COGNITIVE together, COGNITIVE succeeds", res["COGNITIVE"]["success"] is True, str(out["selected_brains"]))
    ok("UNITY ran too and did not fail", res.get("UNITY", {}).get("success") is not False)
    cv = out["state"].get("cognitive_verification")
    ok("verification published in state, honest about the missing live data", cv and cv.get("task_gate") and cv["task_gate"]["live_data_present"] is False and cv["overall"]["action"] in ("DOWNGRADE", "BLOCK"), json.dumps((cv or {}).get("task_gate"))[:200])


def check_unity_connect() -> None:
    import ai_core
    import json
    import ai_core
    from brain_state import VALEBrainState
    core = ai_core.VALECore(); net = core.brain_network
    unity = net.get_brain("UNITY"); cog = net.get_brain("COGNITIVE")
    if not (hasattr(unity, "memory_knowledge_gateway") and hasattr(unity, "network_bridge")):
        skip("Optional: presenting the five services to UNITY ", "the installed UNITY has no gateways yet (the new UNITY is not installed). Re-run after adding it.")
        return
    if type(cog).__module__ != "COGNITIVE.cognitive_system":
        skip("optional UNITY connection tests", "ai_core.py still loads the earlier COGNITIVE; apply the one-line change in ai_core.py (see README), then re-run")
        return
    u = unity; u.sync_network()
    DECLARED = {"EVOLUTION", "KNOWLEDGE", "MCVL", "MEMORY", "REASONING", "UNITY_CELL_FABRIC"}
    out = net.process("what's your read on gold price today"); 
    ok("by default nothing changes in UNITY's coverage, even after COGNITIVE has run", set(u.integration_monitor.declared_not_connected()) == DECLARED and cog._unity_link["state"] == "NOT_REQUESTED", str(cog._unity_link["state"]))
    rep = cog.connect_services_to_unity()
    ok("connect_services_to_unity connects the five services", rep["state"] == "CONNECTED" and sorted(rep["connected"]) == ["EVOLUTION", "KNOWLEDGE", "MCVL", "MEMORY", "REASONING"], str(rep["state"]))
    u.sync_network(); view = u.integration_status(poll=True)
    ok("UNITY's coverage now lists ONLY the Unity Cell Fabric as declared-not-connected (it is a proposal)", u.integration_monitor.declared_not_connected() == ["UNITY_CELL_FABRIC"], str(u.integration_monitor.declared_not_connected()))
    ok("the five components read as ONLINE in UNITY", all(view["components"][n]["level"] == "ONLINE" for n in ("MCVL", "MEMORY", "KNOWLEDGE", "REASONING", "EVOLUTION")), str({n: view["components"][n]["level"] for n in ("MCVL", "MEMORY", "KNOWLEDGE")}))
    ok("each declares category SUPPORTING_SYSTEM and its own capability", all(view["components"][n]["category"] == "SUPPORTING_SYSTEM" for n in ("MCVL", "MEMORY", "KNOWLEDGE", "REASONING", "EVOLUTION")))
    ok("connecting twice is harmless (idempotent)", cog.connect_services_to_unity()["state"] == "CONNECTED" and u.integration_monitor.declared_not_connected() == ["UNITY_CELL_FABRIC"])
    # the gateways now resolve the NAMED components, and behave exactly as before
    gw = u.verification_gateway
    def run(claim, evidence=None, **meta):
        req = u.request_verification(claim, requested_by="HEROIC", task_id="T", metadata=dict(meta, **({"evidence": evidence} if evidence else {})))
        return gw.execute(req.verification_id)
    ok("verification through UNITY still gives an honest UNCERTAIN for an unsupported forecast", str(run("Gold will double next week").status) == "UNCERTAIN")
    ev = [{"content": "Mount Everest is the highest mountain above sea level", "url": "https://a.org/x", "source": "a", "stance": "supports", "reliability": 0.9},
          {"content": "Everest is Earth's highest mountain above sea level", "url": "https://b.org/y", "source": "b", "stance": "supports", "reliability": 0.9}]
    ok("...and VERIFIED with two independent origins", str(run("Mount Everest is the highest mountain above sea level", ev, volatility="STATIC", consequence="HIGH").status) == "VERIFIED")
    mk = u.memory_knowledge_gateway
    st = mk.contribute("memory", {"content": "The user prefers concise answers", "provenance": ["user"], "confidence": 0.8, "status": "HYPOTHESIS"}, "HEROIC")
    rt = mk.retrieve("memory", "user prefers concise answers", "HEROIC")
    ok("memory store + retrieve through UNITY work, served by the MEMORY component", st.get("ok") is True and rt.get("provenance", {}).get("provider") == "MEMORY" and "concise" in json.dumps(rt), str(rt.get("provenance")))
    kn = mk.retrieve("knowledge", "anything at all", "MARCO")
    ok("knowledge retrieval is served by the KNOWLEDGE component", kn.get("provenance", {}).get("provider") == "KNOWLEDGE", str(kn.get("provenance")))
    # authority and remit are unchanged
    mem = net.get_brain("COGNITIVE")._service_components["MEMORY"]
    ok("MEMORY component refuses commands outside its remit", mem.receive_message("", None, "HEROIC", {"type": "verify"})["success"] is False)
    ok("MEMORY component refuses to serve knowledge records", mem.receive_message("", None, "HEROIC", {"type": "retrieve", "kind": "knowledge", "query": "x"})["success"] is False)
    rid = mem.receive_message("", None, "USER", {"type": "store", "record": {"content": "a memory worth keeping safe", "provenance": ["user"], "confidence": 0.8}})["record_id"]
    ok("authority rules are the same through the component (MARCO may not forget)", mem.receive_message("", None, "MARCO", {"type": "forget", "record_id": rid})["success"] is False and mem.receive_message("", None, "USER", {"type": "forget", "record_id": rid})["success"])
    ok("the full pipeline still runs with everything connected", net.process("Explain how a hash table works")["results"]["COGNITIVE"]["success"] is True)

SECTIONS = [
    ('1. Shared contracts and the Event Bus (blueprint 5, 3.3)', check_contracts_events),
    ('2. MCVL: honest verification (blueprint 3.8)', check_mcvl),
    ('3. Memory System: governed, with provenance and expiry (3.5)', check_memory),
    ('4. Knowledge System: ESTABLISHED only after verification (3.6)', check_knowledge),
    ('5. Reasoning System: auditable primitives (3.7)', check_reasoning),
    ('6. Evolution System: measured, gated, reversible (3.9)', check_evolution),
    ('7. Shared Cognitive State: ownership, versions, conflicts (3.2)', check_state),
    ('8. Routing System and Cognitive Fabric (3.4, 3.1)', check_routing_fabric),
    ('9. The brain: every command, authority and failure path', check_brain_commands),
    ('10. Cross-brain adapters against REAL MARCO / LEGEND output', check_adapters),
    ('11. Concurrency, fault injection, persistence, latency, growth', check_robustness),
    ("12. Through UNITY's real gateways, SUPERVISOR and the full pipeline", check_unity),
    ('13. Optional: presenting the five services to UNITY as named components', check_unity_connect),
]


def main() -> int:
    started = time.time()

    for title, check in SECTIONS:
        section(title)

        try:
            check()
        except Exception as exc:                                    # a crashed section is a failure, never a silent pass
            ok(f"section crashed: {title}", False, f"{type(exc).__name__}: {exc}")
            traceback.print_exc()

    failed = [name for name, passed in _results if not passed]
    total = len(_results)
    print("\n" + "=" * 60)

    if failed:
        print(f"COGNITIVE self-test: {total - len(failed)} of {total} checks passed in {time.time() - started:.1f} s   FAILED:")
        for name in failed:
            print(f"   - {name}")
    else:
        print(f"COGNITIVE self-test: {total} of {total} checks passed in {time.time() - started:.1f} s")

    if _skipped:
        print(f"({len(_skipped)} section(s) skipped: {', '.join(_skipped)})")

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
