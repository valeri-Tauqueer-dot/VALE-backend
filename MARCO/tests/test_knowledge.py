"""MARCO engine suite: knowledge store. Run from anywhere: python MARCO/tests/test_knowledge.py"""
import json
import os
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _harness import Harness  # noqa: E402

from MARCO.engine.knowledge import KnowledgeError, KnowledgeStore, MAX_HISTORY  # noqa: E402

H = Harness("knowledge")
check = H.check
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now = self.now + timedelta(**kw)


def refuses(label, fn, *a, **k):
    try:
        fn(*a, **k)
    except KnowledgeError:
        H.check(label, True)
        return
    except Exception as exc:  # noqa: BLE001
        H.check(label, False, f"raised {type(exc).__name__}: {exc}")
        return
    H.check(label, False, "was accepted")


SRC = [{"id": "S1", "domain": "ecb.europa.eu", "url": "https://www.ecb.europa.eu/x", "published": "2026-11-29", "reliability": "OFFICIAL"}]


def fact(statement="Source S1 reports euro area inflation of 2.1% for March.", **kw):
    base = {"label": "FACT", "statement": statement, "context": "as reported by S1", "claim_id": "F1", "evidence_refs": ["E1"], "sources": SRC,
            "domains": ["economics"], "question": "euro inflation?", "time_sensitive": False}
    base.update(kw)
    return base


def hyp(statement="Changes in inflation contribute to changes in currency values.", **kw):
    base = {"label": "HYPOTHESIS", "statement": statement, "claim_id": "H1", "domains": ["economics"]}
    base.update(kw)
    return base


def store(**kw):
    clock = kw.pop("clock", Clock())
    return KnowledgeStore(clock=clock, **kw), clock


H.section("1) a proposal is only ever a CANDIDATE, with provenance")
S, clock = store()
e = S.propose(fact(), analysis_id="A1")
check("starts as CANDIDATE, version 1, id KN1", e["status"] == "CANDIDATE" and e["version"] == 1 and e["id"] == "KN1")
check("it is never auto-accepted and says what it needs", e["review"] is None and "after review by someone who is not MARCO" in e["note"])
check("provenance is kept: analysis, claim, evidence, sources, domains", e["analysis_ids"] == ["A1"] and e["claim_id"] == "F1" and e["evidence_refs"] == ["E1"] and e["sources"][0]["domain"] == "ecb.europa.eu" and e["domains"] == ["economics"])
check("a stable fact is DURABLE_IF_ACCEPTED, with no expiry", e["durability"] == "DURABLE_IF_ACCEPTED" and e["expires_at"] is None)
t = S.propose(fact("Source S2 reports the price of oil today.", time_sensitive=True, as_of=T0.isoformat()), analysis_id="A1")
check("a time-sensitive item is TEMPORARY and expires after 7 days", t["durability"] == "TEMPORARY" and t["expires_at"] == (T0 + timedelta(days=7)).isoformat())
refuses("only FACT / INFERENCE / HYPOTHESIS / SCENARIO are eligible (an UNKNOWN is not knowledge)", S.propose, {"label": "UNKNOWN", "statement": "x"}, analysis_id="A1")
refuses("EVIDENCE alone is not proposed", S.propose, {"label": "EVIDENCE", "statement": "x"}, analysis_id="A1")
refuses("a fact without a source is refused", S.propose, fact(sources=[]), analysis_id="A1")
refuses("a fact without a context is refused", S.propose, fact(context=""), analysis_id="A1")
refuses("a candidate without a statement is refused", S.propose, fact(" "), analysis_id="A1")
refuses("a candidate without an analysis id is refused", S.propose, fact(), analysis_id="")
refuses("a non-dict candidate is refused", S.propose, "text", analysis_id="A1")
h = S.propose(hyp(), analysis_id="A1")
check("a hypothesis needs no source but keeps its analysis id", h["label"] == "HYPOTHESIS" and h["sources"] == [] and h["analysis_ids"] == ["A1"])
refuses("a candidate that already carries a MARCO verification is refused", S.propose, fact("another statement here", verification={"verifier": "MARCO", "verdict": "CONFIRMED"}), analysis_id="A1")
refuses("a bad verification verdict is refused", S.propose, fact("yet another statement", verification={"verifier": "MCVL", "verdict": "PROBABLY"}), analysis_id="A1")
dup = S.propose(fact(), analysis_id="A2")
check("the same statement again is NOT duplicated: occurrences and analysis ids are updated", dup["id"] == "KN1" and dup["occurrences"] == 2 and dup["analysis_ids"] == ["A1", "A2"] and len(S.list_entries()) == 3)
check("a very long statement is bounded", len(S.propose(fact("w " * 1000), analysis_id="A1")["statement"]) <= 600)

H.section("2) review: ACCEPT needs someone who is not MARCO")
S, clock = store()
f = S.propose(fact(), analysis_id="A1")["id"]
for who in ("MARCO", "marco_brain", "self", "", None):
    refuses(f"reviewer {who!r} is refused", S.review, f, "ACCEPT", who)
refuses("an unknown decision is refused", S.review, f, "MAYBE", "OWNER")
refuses("an unknown entry is refused", S.review, "KN99", "ACCEPT", "OWNER")
r = S.review(f, "ACCEPT", "OWNER", "checked the release")
check("a fact accepted by the owner -> ACCEPTED with who, what, when", r["status"] == "ACCEPTED" and r["review"]["by"] == "OWNER" and r["review"]["at"] == T0.isoformat() and S.get(f)["active"] is True)
refuses("an ACCEPTED entry cannot be reviewed again", S.review, f, "REJECT", "OWNER")
g = S.propose(fact("Source S3 reports a different figure for March."), analysis_id="A1")["id"]
check("REJECT works and is recorded", S.review(g, "REJECT", "OWNER", "not credible")["status"] == "REJECTED")

H.section("3) a hypothesis or scenario is NEVER accepted without a verifier's CONFIRMED record")
S, clock = store()
h = S.propose(hyp(), analysis_id="A1")["id"]
sc = S.propose({"label": "SCENARIO", "statement": "If rates rise, loans fall.", "claim_id": "S1"}, analysis_id="A1")["id"]
refuses("a hypothesis cannot be accepted on a reviewer's word alone", S.review, h, "ACCEPT", "OWNER")
refuses("a scenario cannot be accepted either", S.review, sc, "ACCEPT", "OWNER")
S.attach_verification(h, "MCVL", "INCONCLUSIVE", "sparse data")
refuses("an INCONCLUSIVE verdict is not enough", S.review, h, "ACCEPT", "OWNER")
S.attach_verification(h, "MCVL", "CONFIRMED", "replicated in an independent sample")
check("after a CONFIRMED verdict from MCVL the reviewer may accept it", S.review(h, "ACCEPT", "OWNER")["status"] == "ACCEPTED")
check("the entry shows it is verified", [x for x in S.list_entries() if x["id"] == h][0]["verified"] is True)
refuses("MARCO cannot be the verifier", S.attach_verification, sc, "MARCO", "CONFIRMED", "x")
refuses("a bad verdict is refused", S.attach_verification, sc, "MCVL", "PROBABLY", "x")
refuses("a verdict on an unknown entry is refused", S.attach_verification, "KN99", "MCVL", "CONFIRMED", "x")
c = S.propose(hyp("Another hypothesis about tariffs and prices here."), analysis_id="A1")["id"]
r = S.attach_verification(c, "COGNITIVE", "REFUTED", "contradicted by primary data")
check("REFUTED rejects a candidate automatically, naming the verifier", r["status"] == "REJECTED" and r["review"]["by"] == "COGNITIVE")

H.section("4) time-sensitive knowledge expires")
S, clock = store()
t = S.propose(fact("Source S2 reports the price of oil today.", time_sensitive=True, as_of=T0.isoformat()), analysis_id="A1")["id"]
S.review(t, "ACCEPT", "OWNER", "ok")
check("fresh: accepted and active", S.get(t)["active"] is True and S.get(t)["expired"] is False)
clock.advance(days=8)
check("after 8 days it is expired and no longer active (still ACCEPTED in history)", S.get(t)["expired"] is True and S.get(t)["active"] is False and S.get(t)["status"] == "ACCEPTED")
check("search hides expired entries by default, and shows them on request", S.search(["oil price"]) == [] and len(S.search(["oil price"], include_expired=True)) == 1)
check("list can exclude expired entries", S.list_entries(include_expired=False) == [] and len(S.list_entries()) == 1)
t2 = S.propose(fact("Source S4 reports a stale figure for oil.", time_sensitive=True, as_of=(T0 - timedelta(days=30)).isoformat()), analysis_id="A1")["id"]
refuses("an expired candidate cannot be accepted", S.review, t2, "ACCEPT", "OWNER")
check("stats count the expired", S.stats()["expired"] == 2)

H.section("5) revisions are versions; rollback never destroys history")
S, clock = store()
f = S.propose(fact(), analysis_id="A1")["id"]
S.review(f, "ACCEPT", "OWNER")
refuses("a revision needs a reason", S.revise, f, by="MARCO", reason=" ", statement="new")
refuses("a revision must change something", S.revise, f, by="MARCO", reason="r")
refuses("a revision cannot be empty", S.revise, f, by="MARCO", reason="r", statement=" ")
r = S.revise(f, by="MARCO", reason="a newer release changed the figure", statement="Source S1 reports euro area inflation of 2.3% for March.")
check("a revision is version 2, back to CANDIDATE, and needs review again", r["version"] == 2 and r["status"] == "CANDIDATE" and r["review"] is None)
check("the old wording is kept in history", r["history"][0]["version"] == 1 and "2.1%" in r["history"][0]["statement"] and r["history"][0]["status"] == "ACCEPTED")
check("a verdict about the old wording does not carry over", r["verification"] is None)
check("a REFUSED revision leaves no trace (no history entry, same version)", len(S.get(f)["history"]) == 1 and S.get(f)["version"] == 2)
S.review(f, "ACCEPT", "OWNER", "ok v2")
refuses("rollback needs a reason", S.rollback, f, "OWNER", " ")
refuses("rollback to a missing version is refused", S.rollback, f, "OWNER", "r", to_version=7)
refuses("MARCO cannot roll back", S.rollback, f, "MARCO", "r", to_version=1)
r = S.rollback(f, "OWNER", "v2 was based on a preliminary release", to_version=1)
check("rollback to v1: content restored as version 3, status ROLLED_BACK, history intact", r["status"] == "ROLLED_BACK" and "2.1%" in r["statement"] and r["version"] == 3 and len(r["history"]) == 2)
check("a rolled-back entry is not active", S.get(f)["active"] is False)
check("a rolled-back entry can be reviewed and accepted again", S.review(f, "ACCEPT", "OWNER", "confirmed v1")["status"] == "ACCEPTED")
r = S.rollback(f, "OWNER", "withdrawn: source retracted")
check("rollback without a version withdraws the entry, content unchanged", r["status"] == "ROLLED_BACK" and "2.1%" in r["statement"] and r["review"]["to_version"] is None)
g = S.propose(fact("Source S5 reports a figure about wages."), analysis_id="A1")["id"]
for i in range(MAX_HISTORY + 5):
    S.revise(g, by="MARCO", reason=f"edit {i}", statement=f"Source S5 reports wage figure number {i}.")
check("history is bounded", len(S.get(g)["history"]) == MAX_HISTORY and S.get(g)["version"] == MAX_HISTORY + 6)

H.section("6) supersession and contradictions are linked, not overwritten")
S, clock = store()
a = S.propose(fact("Source S1 reports inflation of 2.1% for March."), analysis_id="A1")["id"]
b = S.propose(fact("Source S2 reports inflation of 3.4% for March."), analysis_id="A1")["id"]
S.link_contradiction(a, b, "different figures for the same month")
check("both entries point at each other", S.get(a)["links"]["contradicts"] == [b] and S.get(b)["links"]["contradicts"] == [a])
check("the brief view flags 'contradicted'", all(x["contradicted"] for x in S.list_entries()))
S.link_contradiction(a, b)
check("linking twice does not duplicate", S.get(a)["links"]["contradicts"] == [b])
refuses("an entry cannot contradict itself", S.link_contradiction, a, a)
refuses("an entry cannot supersede itself", S.supersede, a, a, "OWNER")
refuses("MARCO cannot supersede", S.supersede, a, b, "MARCO")
r = S.supersede(a, b, "OWNER", "S2 is the final release")
check("supersede: old is SUPERSEDED and linked both ways", r["status"] == "SUPERSEDED" and S.get(a)["links"]["superseded_by"] == b and S.get(b)["links"]["supersedes"] == a)
refuses("a superseded entry cannot be revised", S.revise, a, by="OWNER", reason="r", statement="x")
refuses("it cannot be superseded twice", S.supersede, a, b, "OWNER")
check("a superseded entry is hidden from search unless asked", all(x["id"] != a for x in S.search(["inflation March"])) and any(x["id"] == a for x in S.search(["inflation March"], include_inactive=True)))

H.section("7) search and listing")
S, clock = store()
S.propose(fact("Source S1 reports euro area inflation of 2.1% for March."), analysis_id="A1")
S.propose(fact("Source S2 reports oil production rose in the northern fields."), analysis_id="A1")
res = S.search(["euro inflation"])
check("search ranks by overlap", res and "inflation" in res[0]["statement"] and len(res) == 1, res)
check("no terms -> nothing", S.search([]) == [] and S.search([""]) == [])
check("list filters by status and label", len(S.list_entries(status="CANDIDATE")) == 2 and S.list_entries(status="ACCEPTED") == [] and len(S.list_entries(label="FACT")) == 2 and S.list_entries(label="SCENARIO") == [])
check("list respects a limit", len(S.list_entries(limit=1)) == 1)
check("the returned entry is a copy: changing it does not change the store", (lambda e: (e["statement"].__class__, e.__setitem__("status", "ACCEPTED"), S.get(e["id"])["status"])[2])(S.get("KN1")) == "CANDIDATE")

H.section("8) bounds: ACCEPTED entries are never evicted automatically")
S, clock = store(max_entries=5)
ids = [S.propose(fact(f"Source S{i} reports figure number {i} for the region."), analysis_id="A1")["id"] for i in range(1, 6)]
S.review(ids[0], "ACCEPT", "OWNER"); S.review(ids[1], "REJECT", "OWNER")
S.propose(fact("Source S9 reports a sixth figure for the region."), analysis_id="A1")
check("when full, a REJECTED entry is evicted first; ACCEPTED stays", len(S.list_entries()) == 5 and S.get(ids[1]) is None and S.get(ids[0]) is not None)
S2, _ = store(max_entries=2)
a1 = S2.propose(fact("Source S1 reports alpha figure for region one."), analysis_id="A")["id"]
a2 = S2.propose(fact("Source S2 reports beta figure for region two."), analysis_id="A")["id"]
S2.review(a1, "ACCEPT", "OWNER"); S2.review(a2, "ACCEPT", "OWNER")
refuses("a store full of ACCEPTED entries refuses new proposals", S2.propose, fact("Source S3 reports gamma figure for region three."), analysis_id="A")

H.section("9) persistence is optional and never raises")
with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, "sub", "knowledge.json")
    P, clk = store(path=path)
    k = P.propose(fact(), analysis_id="A1")["id"]
    P.review(k, "ACCEPT", "OWNER", "ok")
    check("the file is written (directories are created)", os.path.exists(path) and P.stats()["persistence"] == "on")
    Q = KnowledgeStore(clock=clk, path=path)
    check("a new store loads the entries and keeps counting ids", Q.get(k)["status"] == "ACCEPTED" and Q.propose(fact("Source S8 reports another figure entirely."), analysis_id="A2")["id"] == "KN2")
    bad = os.path.join(d, "bad.json")
    open(bad, "w").write("{ not json")
    B = KnowledgeStore(clock=clk, path=bad)
    check("a corrupt file loads nothing, does not raise, and records the error", B.list_entries() == [] and B.last_io_error is not None)
    check("the store still works after a failed load", B.propose(fact(), analysis_id="A1")["id"] == "KN1")
    ro = KnowledgeStore(clock=clk, path="/proc/definitely/not/writable/k.json")
    ro.propose(fact(), analysis_id="A1")
    check("a write failure is recorded, not raised", ro.last_io_error is not None and len(ro.list_entries()) == 1)
check("without a path nothing is written and the stats say 'memory only'", store()[0].stats()["persistence"].startswith("off"))
check("to_dict is JSON-serialisable", bool(json.dumps(P.to_dict())))

H.section("10) thread safety")
S, clock = store(max_entries=400)
errors = []


def worker(n):
    try:
        for i in range(25):
            S.propose(fact(f"Source S{n} reports figure {n}-{i} for the thread test region."), analysis_id=f"A{n}")
            S.search(["figure thread region"])
            S.list_entries(limit=5)
    except Exception as exc:  # noqa: BLE001
        errors.append(exc)


threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
for th in threads:
    th.start()
for th in threads:
    th.join()
ids = [e["id"] for e in S.list_entries(limit=400)]
check("8 threads x 25 proposals: no errors, no lost or duplicated ids", not errors and len(ids) == 200 and len(set(ids)) == 200, (errors[:1], len(ids)))

raise SystemExit(H.finish())
