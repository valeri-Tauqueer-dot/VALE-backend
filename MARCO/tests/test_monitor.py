"""MARCO engine suite: monitor, telemetry and analysis store. Run from anywhere: python MARCO/tests/test_monitor.py"""
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _harness import Harness  # noqa: E402

from MARCO.engine.monitor import MAX_FINGERPRINTS, MAX_WATCHES, ExternalIntelligenceMonitor, MonitorError  # noqa: E402
from MARCO.engine.store import AnalysisStore  # noqa: E402
from MARCO.engine.telemetry import Telemetry, percentile  # noqa: E402

H = Harness("monitor")
check = H.check
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def refuses(label, fn, *a, **k):
    try:
        fn(*a, **k)
    except (MonitorError, ValueError):
        H.check(label, True)
        return
    except Exception as exc:  # noqa: BLE001
        H.check(label, False, f"raised {type(exc).__name__}: {exc}")
        return
    H.check(label, False, "was accepted")


def mon():
    return ExternalIntelligenceMonitor(clock=lambda: T0)


R1 = {"title": "Euro area inflation", "url": "https://www.ecb.europa.eu/s", "published": "2026-11-29", "highlights": ["Euro area inflation was 2.1% in March."]}
R2 = {"title": "Football results", "url": "https://sports.example.org/x", "highlights": ["The match ended in a draw after extra time."]}
R3 = {"title": "Euro area inflation jumps", "url": "https://example.com/n", "published": "2026-11-30", "highlights": ["Euro area inflation was 3.4% in March."]}

H.section("1) watches")
M = mon()
w = M.watch("euro inflation", ["euro area inflation"], domains=["economics"])
check("a watch keeps its topic terms, domains and creation time", w["terms"] == ["euro", "area", "inflation"] and w["domains"] == ["economics"] and w["created"] == T0.isoformat(), w)
refuses("a watch needs a name", M.watch, " ", ["inflation"])
refuses("a watch needs at least one topic term", M.watch, "x", [])
refuses("instruction words alone are not a topic", M.watch, "x", ["explain compare"])
check("re-registering a watch keeps what it remembered", (lambda: (M.ingest([R1], watch="euro inflation"), M.watch("euro inflation", ["euro area inflation prices"]), M.watches()[0]["remembered_items"])[2])() == 1)
check("matching: two shared terms match", M.match(["euro area inflation figures"]) == ["euro inflation"] and M.match(["football"]) == [])
M2 = mon(); M2.watch("oil", ["oil"])
check("a one-term watch matches on that one term", M2.match(["oil prices"]) == ["oil"])
check("unwatch removes it", M2.unwatch("oil") is True and M2.unwatch("oil") is False and M2.watches() == [])
M3 = mon()
for i in range(MAX_WATCHES):
    M3.watch(f"w{i}", [f"topic{i} subject"])
refuses(f"at most {MAX_WATCHES} watches", M3.watch, "one more", ["extra subject"])
check("an existing watch can still be updated when full", M3.watch("w0", ["topic0 subject changed"])["name"] == "w0")

H.section("2) it never claims to be continuous")
st = mon().status()
check("continuous_monitoring is False and no service is running", st["continuous_monitoring"] is False and st["service_running"] is False and st["mode"] == "on_demand")
check("the status says there is no background service", "No background service" in st["statement"])
check("limits say watches are lost on restart and routing is only a suggestion", any("lost on restart" in l for l in st["limits"]) and any("suggestion" in l for l in st["limits"]))
out = M.ingest([R1], watch="euro inflation")
check("every ingest result says it is not continuous either", out["continuous_monitoring"] is False and out["mode"] == "on_demand" and len(out["limits"]) >= 4)

H.section("3) events: what the evidence says, kept apart from what it means")
M = mon(); M.watch("euro inflation", ["euro area inflation"], domains=["economics"])
out = M.ingest([R1, R2])
ev = out["events"]
check("one NEW_ITEM from the on-topic source; the football item is skipped as off-topic", len(ev) == 1 and ev[0]["kind"] == "NEW_ITEM" and out["summary"]["new_items"] == 1 and out["summary"]["off_topic"] == 1, out["summary"])
e = ev[0]
check("the event records text, source, publication time and observation time", e["text"].startswith("Euro area inflation") and e["source"]["domain"] == "ecb.europa.eu" and e["published"].startswith("2026-11-29") and e["observed_at"] == T0.isoformat())
check("event time is NOT guessed: it is None", e["event_time"] is None)
check("an official source makes it material, with the reason", e["material"] is True and "official" in e["material_reason"])
check("the event itself carries no verdict about significance", not any(k in e for k in ("interpretation", "significance", "meaning", "impact")))
check("interpretation is separate, NOT_ASSESSED, and holds only open questions", out["interpretation"] and all(i["status"] == "NOT_ASSESSED" and i["open_questions"] for i in out["interpretation"]) and out["interpretation"][0]["event_id"] == e["id"])
check("routing is a suggestion: UNITY plus LEGEND for an economics watch", out["route_to"] == ["UNITY", "LEGEND"] and "suggestion" in out["routing_note"], out["route_to"])
out2 = M.ingest([R1, R2])
check("the same items again: nothing new, nothing material, nothing routed", out2["events"] == [] and out2["summary"]["already_seen"] == 1 and out2["material"] == [] and out2["route_to"] == [] and out2["routing_note"] is None)

H.section("4) changed figures")
out = M.ingest([R3])
kinds = [x["kind"] for x in out["events"]]
cf = next(x for x in out["events"] if x["kind"] == "CHANGED_FIGURE")
check("2.1% -> 3.4% in the same context is a CHANGED_FIGURE (plus the new item)", "CHANGED_FIGURE" in kinds and "NEW_ITEM" in kinds and out["summary"]["changed_figures"] == 1, kinds)
check("it carries both figures, the size of the change and the ordering", cf["old"]["value"] == 2.1 and cf["new"]["value"] == 3.4 and 0.3 < cf["relative_difference"] < 0.4 and cf["ordering"] == "new_is_later")
check("it says the change may be a revision or a different period", "revision" in cf["note"] and "different period" in cf["note"])
check("a change of 10% or more is material", cf["material"] is True and "10%" in cf["material_reason"])
R4 = {"title": "Euro area inflation", "url": "https://other.example.net/p", "published": "2026-12-01", "highlights": ["Euro area inflation was 3.45% in March."]}
out = M.ingest([R4])
check("a change of 5% or less is not flagged (still a new item)", [x["kind"] for x in out["events"]] == ["NEW_ITEM"] and out["summary"]["changed_figures"] == 0)
R5 = {"title": "Euro area inflation archive", "url": "https://archive.example.io/p", "published": "2026-01-15", "highlights": ["Euro area inflation was 1.2% in March."]}
out = M.ingest([R5])
cf = next(x for x in out["events"] if x["kind"] == "CHANGED_FIGURE")
check("an OLDER publication with a different figure is flagged new_is_earlier", cf["ordering"] == "new_is_earlier")
R6 = {"title": "Euro area inflation again", "url": "https://third.example.com/p", "published": "2026-12-01", "highlights": ["Euro area inflation was 3.5% in March."]}
out = M.ingest([R6])
check("...and the older figure did not overwrite the stored one (3.5 vs the stored 3.45 is no change)", out["summary"]["changed_figures"] == 0, out["summary"])
check("'over 5%' style figures are never compared", not any(x["kind"] == "CHANGED_FIGURE" for x in M.ingest([{"title": "Euro area inflation", "url": "https://z.example.com/p", "highlights": ["Euro area inflation was over 9% in March."]}])["events"]))

H.section("5) bursts and routing")
Mb = mon(); Mb.watch("energy", ["energy supply shock"], domains=["energy_environment", "society"])
texts = ["Energy supply shock deepens as pipeline outages halted deliveries across the region.",
         "A refinery fire cut output and worsened the energy supply shock for importers.",
         "Export bans tightened supply further, analysts said of the energy shock."]
items = [{"title": f"Energy supply shock {i}", "url": f"https://news{i}.example{i}.org/p", "highlights": [t]} for i, t in enumerate(texts)]
out = Mb.ingest(items)
check("three new items from different sites in one check are all marked material", out["summary"]["new_items"] == 3 and len(out["material"]) == 3 and all("several new items" in e["material_reason"] for e in out["events"]), out["summary"])
check("routes are suggestions by domain: LEGEND for energy, FEELING for society, UNITY always", out["route_to"] == ["UNITY", "LEGEND", "FEELING"], out["route_to"])
Mc = mon(); Mc.watch("energy", ["energy supply shock"])
out = Mc.ingest(items[:2])
check("two items are not a burst and nothing official: nothing is material", out["material"] == [] and out["route_to"] == [])

H.section("6) input handling")
check("no watches registered -> no events, no error", mon().ingest([R1])["events"] == [] and mon().ingest([R1])["watches_checked"] == [])
refuses("an unknown watch name is refused", M.ingest, [R1], watch="nope")
for junk in (None, "text", 5, [None, 5, "x"], [{}], [{"title": ""}]):
    H.raises_nothing(f"junk items do not raise: {junk!r}", M.ingest, junk)
H.raises_nothing("a naive as_of time is accepted (read as UTC)", M.ingest, [R1], as_of=datetime(2026, 12, 1, 12, 0))
many = [{"title": f"Euro area inflation report {i}", "url": f"https://s{i}.example.com/p", "highlights": [f"Euro area inflation commentary variant {i} " + " ".join(f"word{i}x{j}" for j in range(8))]} for i in range(60)]
Mf = mon(); Mf.watch("euro inflation", ["euro area inflation"])
for _ in range(6):
    Mf.ingest(many)
    many = [{**m, "highlights": [m["highlights"][0] + " extra"]} for m in many]
check("remembered items per watch are bounded", Mf.watches()[0]["remembered_items"] <= MAX_FINGERPRINTS)
check("JSON-serialisable", bool(json.dumps(M.ingest([R1, R2, R3]))) and bool(json.dumps(M.status())))
errs = []
Mt = mon(); Mt.watch("euro inflation", ["euro area inflation"])


def worker(n):
    try:
        for i in range(10):
            Mt.ingest([{"title": "Euro area inflation", "url": f"https://t{n}.example.com/p", "highlights": [f"Euro area inflation was {2 + i}.0% in month {n}."]}])
    except Exception as exc:  # noqa: BLE001
        errs.append(exc)


ts = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
[t.start() for t in ts]
[t.join() for t in ts]
check("4 threads ingesting concurrently: no errors", not errs, errs[:1])

H.section("7) telemetry: measured, bounded, never invented")
T = Telemetry(window=500)
check("an unmeasured statistic is None, not zero", T.stat("never") == {"count": 0, "p50": None, "p95": None, "p99": None, "max": None, "mean": None})
for v in range(1, 101):
    T.observe("lat", v)
s = T.stat("lat")
check("percentiles of 1..100 are exact (p50 50.5, p95 95.05, p99 99.01)", s["p50"] == 50.5 and s["p95"] == 95.05 and s["p99"] == 99.01 and s["max"] == 100 and s["mean"] == 50.5, s)
check("percentile(): empty -> None; one value; bounds", percentile([], 50) is None and percentile([7], 99) == 7 and percentile([1, 2, 3], 0) == 1 and percentile([1, 2, 3], 100) == 3 and percentile([1, 2, 3], 150) == 3)
T.incr("analyses"); T.incr("analyses", 2); T.incr("errors.think"); T.incr("errors_x")
check("counters add up; errors_total sums the error counters", T.counter("analyses") == 3 and T.snapshot()["errors_total"] == 2)
T.incr("Bad Name!!"); T.incr("x" * 100); T.incr("")
check("unsafe or empty names fold into 'other' (user text cannot grow the store)", T.counter("other") == 3)
for i in range(300):
    T.incr(f"name{i}")
check("the number of distinct counters is capped", len(T.snapshot()["counters"]) <= 201)
for bad in ("x", None, float("nan"), float("inf"), [1], {}):
    T.observe("lat2", bad)
check("non-numbers, NaN and inf are ignored", T.stat("lat2")["count"] == 0)
Tw = Telemetry(window=50)
for v in range(1000):
    Tw.observe("w", v)
sw = Tw.stat("w")
check("the sample window is bounded while the count and max cover everything", sw["window"] == 50 and sw["count"] == 1000 and sw["max"] == 999, sw)
with T.timer("timed"):
    time.sleep(0.03)
check("timer() measures milliseconds", 20 <= T.stat("timed")["p50"] < 500, T.stat("timed"))
snap = T.snapshot()
check("the snapshot is JSON-serialisable and says nothing is a target", bool(json.dumps(snap)) and "no latency target" in snap["note"])
T.reset()
check("reset clears counters and samples", T.counter("analyses") == 0 and T.stat("lat")["p50"] is None)
Tt = Telemetry()
ths = [threading.Thread(target=lambda: [Tt.incr("c") for _ in range(500)]) for _ in range(8)]
[t.start() for t in ths]
[t.join() for t in ths]
check("8 threads x 500 increments = 4000, none lost", Tt.counter("c") == 4000)

H.section("8) analysis store: bounded, copy-safe, trims what can be re-derived")
S = AnalysisStore(capacity=3)
S.put("A1", {"contract": {"question": "q1"}, "ledger": {"claims": []}})
rec = S.get("A1")
rec["contract"]["question"] = "changed"
check("get() returns a copy: changing it does not change the store", S.get("A1")["contract"]["question"] == "q1")
for i in (2, 3, 4):
    S.put(f"A{i}", {"contract": {"question": f"q{i}"}})
check("capacity is enforced: the least recently used is dropped", len(S) == 3 and S.get("A1") is None and S.stats()["evicted"] == 1)
S.get("A2")
S.put("A5", {"contract": {}})
check("reading an analysis refreshes it (A2 survives, A3 is dropped)", S.get("A2") is not None and S.get("A3") is None)
check("latest() is the most recently used or stored", S.latest() is not None)
check("update() merges fields into a stored record", S.update("A2", status="done") is True and S.get("A2")["status"] == "done" and S.update("NOPE", x=1) is False)
refuses("an empty id is refused", S.put, " ", {})
big = {"contract": {"question": "q", "evidence": ["e" * 1000] * 600, "world": {"x": "w" * 1000}, "sources": [{"id": "S1"}]}, "ledger": {"claims": [{"id": "E1"}]}}
S2 = AnalysisStore(capacity=5, max_record_bytes=20000)
info = S2.put("BIG", big)
got = S2.get("BIG")
check("an oversize record is trimmed, bulky sections first, and says what was trimmed", got["trimmed"][0] == "evidence" and "evidence" not in got["contract"] and info["trimmed"], got.get("trimmed"))
check("the ledger is kept when it still fits (verification needs it)", got["ledger"]["claims"][0]["id"] == "E1" and got.get("ledger_available") is not False)
huge_ledger = {"contract": {"question": "q"}, "ledger": {"claims": [{"id": f"E{i}", "statement": "s" * 700} for i in range(300)]}}
S3 = AnalysisStore(capacity=5, max_record_bytes=20000)
S3.put("L", huge_ledger)
check("if even the ledger cannot fit it is dropped and that is stated", S3.get("L")["ledger_available"] is False and "ledger" in S3.get("L")["trimmed"] and "ledger" not in S3.get("L"))
check("clear() empties the store; stats are reported", S.clear() == 3 and len(S) == 0 and S.stats()["persistence"].startswith("off"))
Sx = AnalysisStore(capacity=20)
errs2 = []


def put_many(n):
    try:
        for i in range(50):
            Sx.put(f"T{n}-{i}", {"contract": {"question": "q"}})
            Sx.get(f"T{n}-{i // 2}")
    except Exception as exc:  # noqa: BLE001
        errs2.append(exc)


ts = [threading.Thread(target=put_many, args=(n,)) for n in range(6)]
[t.start() for t in ts]
[t.join() for t in ts]
check("6 threads storing and reading: no errors and the bound holds", not errs2 and len(Sx) <= 20, (errs2[:1], len(Sx)))

raise SystemExit(H.finish())
