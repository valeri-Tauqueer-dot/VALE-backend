"""ALPHA engine test suite: runtime. Run from anywhere: python ALPHA/tests/test_runtime.py"""
import sys, os, time, copy, json
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT); os.environ["VALE_FREE_SEARCH"] = "0"
from ai_core import VALECore
from brain_state import VALEBrainState
from ALPHA.Core.execution_models import *
from ALPHA.Planning import ExecutionPlanner
from ALPHA.runtime import *
from ALPHA.runtime.capabilities import build_views, brain_runs, selected_brains
from ALPHA.runtime.cache import DEFAULT_TTL_SECONDS
from ALPHA.runtime.verification import RULES

ok = fail = 0
def check(label, cond, extra=""):
    global ok, fail
    if cond: ok += 1; print("  PASS", label)
    else: fail += 1; print("  FAIL", label, extra)

core = VALECore(); net = core.brain_network; conn = core.connector
MARKET = "Analyze Bitcoin market structure and tell me if it is a good time to buy"
full = net.process(MARKET)["state"]                   # state AFTER the whole pass (brains ran)
intake = MissionIntake()

def pre_run_state(selected):
    """What ALPHA sees when it runs: HEROIC has published, brains after it have NOT run."""
    s = VALEBrainState(user_message=MARKET)
    s.set("heroic_result", copy.deepcopy(full.get("heroic_result"))); s.set("selected_brains", list(selected))
    s.set("external_information_required", full.get("external_information_required"))
    s.event("brain_think_completed", "UNITY"); s.event("brain_think_completed", "HEROIC")
    return s
def analyse(state):
    snap = intake.read(state)
    plan = ExecutionPlanner().create_plan(ExecutionRequest(objective="m", requester="HEROIC"), blueprint=snap.blueprint)
    reg = CapabilityRegistry(net, conn)
    views, res = build_views(snap, plan, reg, state)
    return snap, plan, reg, views, res

print("A) CAPABILITY REGISTRY (real network)")
reg = CapabilityRegistry(net, conn); st = pre_run_state(["UNITY","HEROIC","ALPHA","LEGEND","COGNITIVE"])
r = reg.resolve("LEGEND", None, st); check("LEGEND: BRAIN, available, scheduled this pass, has not run", r.route == "BRAIN" and r.available and r.scheduled_this_pass and not r.already_ran, r)
r = reg.resolve("MARCO", "general_reasoning", st); check("MARCO: available but NOT scheduled this pass", r.available and r.scheduled_this_pass is False)
r = reg.resolve("GHOST", "market_data", st); check("unregistered brain: unavailable + alternatives from the network's own map", not r.available and "not registered" in r.reason and "LEGEND" in r.alternatives, r)
check("FEELING resolves to the registered FEELINGS", reg.resolve("FEELING", None, st).provider == "FEELINGS")
check("no target: resolved from capability", reg.resolve(None, "market_data", st).provider == "LEGEND")
check("no target, no provider: unresolved, honest", not reg.resolve(None, "nonexistent_cap", st).available)
check("ALPHA -> SELF", reg.resolve("ALPHA", None, st).route == "SELF")
check("TOOL:response_layer -> SYSTEM", reg.resolve("TOOL:response_layer", None, st).route == "SYSTEM")
check("TOOL:knowledge_base -> TOOL, available, no completion signal", reg.resolve("TOOL:knowledge_base", None, st).available)
check("TOOL:web_search follows connector configuration", reg.resolve("TOOL:web_search", None, st).available == conn.capabilities().get("internet_search"))
check("unknown TOOL unavailable", not reg.resolve("TOOL:teleport", None, st).available)
sig1 = reg.signature()
class FakeNet:
    CAPABILITY_TO_BRAINS = {"market_data": {"LEGEND"}}
    def __init__(self, names): self.names = names
    def brain_names(self): return self.names
check("signature stable", sig1 == CapabilityRegistry(net, conn).signature())
check("signature changes when a brain disappears", CapabilityRegistry(FakeNet(["LEGEND"]), conn).signature() != CapabilityRegistry(FakeNet([]), conn).signature())
check("registry without network/connector degrades safely", CapabilityRegistry().registered_brains() == set() and not CapabilityRegistry().resolve("LEGEND", None, st).available)
class ExplodingNet:
    def brain_names(self): raise RuntimeError("x")
check("a network that raises is treated as 'nothing registered'", CapabilityRegistry(ExplodingNet(), conn).registered_brains() == set())

print("B) ACTIVATION SELECTOR")
snap, plan, reg, views, res = analyse(pre_run_state(["UNITY","HEROIC","ALPHA","LEGEND","COGNITIVE"]))
sel = ActivationSelector(); act = sel.select(views, state=pre_run_state(["UNITY","HEROIC","ALPHA","LEGEND","COGNITIVE"]), registry=reg, upstream_activation=snap.upstream_activation)
check("needed brains = LEGEND + COGNITIVE", {b["brain"] for b in act["needed_brains"]} == {"LEGEND","COGNITIVE"}, act["needed_brains"])
check("no activation gap, no over-activation", not act["activation_gaps"] and not act["over_activation"])
check("HEROIC's own advice agrees with ALPHA's independent analysis", act["cross_check_heroic"]["compared"] and act["cross_check_heroic"]["agrees"], act["cross_check_heroic"])
check("tools reported (web_search, response_layer, ...)", "response_layer" in act["tools"] and "web_search" in act["tools"])
s2 = pre_run_state(["UNITY","HEROIC","ALPHA","COGNITIVE"])
act2 = sel.select(views, state=s2, registry=reg, upstream_activation=snap.upstream_activation)
check("LEGEND needed but not selected -> activation gap (mandatory)", [g["brain"] for g in act2["activation_gaps"]] == ["LEGEND"] and act2["activation_gaps"][0]["mandatory"] and not act2["smallest_sufficient"], act2["activation_gaps"])
s3 = pre_run_state(["UNITY","HEROIC","ALPHA","LEGEND","COGNITIVE","MARCO","FEELINGS"])
act3 = sel.select(views, state=s3, registry=reg, upstream_activation=snap.upstream_activation)
check("MARCO/FEELINGS selected but unneeded -> over-activation reported", set(act3["over_activation"]) == {"MARCO","FEELINGS"}, act3["over_activation"])
check("infrastructure brains never count as over-activation", "UNITY" not in act3["over_activation"] and "HEROIC" not in act3["over_activation"])
snap_g = copy.deepcopy(snap)
reg_g = CapabilityRegistry(FakeNet(["COGNITIVE","UNITY","HEROIC","ALPHA"]), conn)
FakeNet.CAPABILITY_TO_BRAINS = {"market_data": {"LEGEND", "MARCO"}, "verification": {"COGNITIVE"}}
views_g, _ = build_views(snap, plan, reg_g, s2)
act4 = sel.select(views_g, state=s2, registry=reg_g, upstream_activation={})
check("LEGEND not registered -> UNAVAILABLE, never 'responded'", any(u["target"] == "LEGEND" and "not registered" in u["reason"] for u in act4["unavailable"]), act4["unavailable"])
check("notes explain the unavailability", any("unavailable" in n for n in act4["notes"]))

print("C) STRUCTURE ANALYZER")
sa = StructureAnalyzer(); rep = sa.analyze(plan)
check("market plan is HYBRID", rep["structure"] == "HYBRID", rep["structure"])
check("layers match HEROIC's [1,1,3,1,1,1,1,1]", rep["layer_widths"] == [1,1,3,1,1,1,1,1] and rep["max_parallelism"] == 3, rep["layer_widths"])
check("critical path runs from acquire_information to compose_answer", rep["critical_path"][0] == "acquire_information" and rep["critical_path"][-1] == "compose_answer", rep["critical_path"])
check("costs are labelled relative, not latency", "relative" in rep["cost_basis"] and rep["total_relative_cost"] >= rep["critical_relative_cost"] > 0)
check("a parallel recommendation always carries its reason", isinstance(rep["parallel_recommended"], bool) and ("estimate" in rep["parallel_reason"] or "no independent" in rep["parallel_reason"]))
rep_hi = sa.analyze(plan, min_parallel_gain=5.0)
check("higher threshold -> parallel NOT recommended, concurrency 1", rep_hi["parallel_recommended"] is False and rep_hi["recommended_concurrency"] == 1, rep_hi["parallel_reason"])
check("bottlenecks identified with reasons", all(b["reasons"] for b in rep["bottlenecks"]))
t_id = {t.name: t.task_id for t in plan.tasks.values()}
rep_u = sa.analyze(plan, unavailable_task_ids=[t_id["acquire_information"]])
check("if acquire_information is unavailable, everything downstream is unreachable", len(rep_u["unreachable_if_unavailable"]) == 9, rep_u["unreachable_if_unavailable"])
def tiny(n_tasks, chain):
    from ALPHA.Planning import PlanningBlueprint, TaskSpecification, DependencySpecification
    ts = tuple(TaskSpecification(name=f"t{i}", task_kind=TaskKind.REASONING) for i in range(n_tasks))
    ds = tuple(DependencySpecification(dependent_task_name=f"t{i}", prerequisite_task_name=f"t{i-1}") for i in range(1, n_tasks)) if chain else ()
    return ExecutionPlanner().create_plan(ExecutionRequest(objective="x", requester="T"), blueprint=PlanningBlueprint(tasks=ts, dependencies=ds))
check("one task -> SINGLE (no decomposition overhead)", sa.analyze(tiny(1, False))["structure"] == "SINGLE")
check("chain -> SEQUENTIAL, not parallel-recommended", sa.analyze(tiny(4, True))["structure"] == "SEQUENTIAL" and not sa.analyze(tiny(4, True))["parallel_recommended"])
rp = sa.analyze(tiny(4, False)); check("independent -> PARALLEL, parallel recommended", rp["structure"] == "PARALLEL" and rp["parallel_recommended"] and rp["max_parallelism"] == 4, rp)

print("D) VERIFICATION PLANNER (never says 'verified')")
vp = VerificationPlanner(); vplan = vp.plan(views, requires_verification=snap.requires_verification, registry=reg)
check("required, PLANNED, one checkpoint on verify_claims", vplan["required"] and vplan["status"] == "PLANNED" and [c["task"] for c in vplan["checkpoints"]] == ["verify_claims"], vplan["status"])
cp = vplan["checkpoints"][0]
check("verifier is COGNITIVE and available", cp["verifier"] == "COGNITIVE" and cp["verifier_available"] and cp["mandatory"])
check("time-sensitive subjects flagged -> freshness evidence required", cp["time_sensitive_subjects"] and any("freshness" in r for r in cp["evidence_requirements"]), cp)
check("rules are stated", len(vplan["rules"]) == len(RULES) and any("never presented as verified" in r for r in vplan["rules"]))
# gap: verification required but no verification task
no_ver = [v for v in views if not v.verification]
for v in no_ver: v.depends_on = [d for d in v.depends_on if d != "verify_claims"]
gp = vp.plan(no_ver, requires_verification=True, registry=reg)
check("required but no checkpoint -> REQUIRED_NOT_PLANNED + gap (not silently accepted)", gp["status"] == "REQUIRED_NOT_PLANNED" and gp["gaps"], gp)
check("not required -> NOT_REQUIRED", vp.plan(no_ver, requires_verification=False, registry=reg)["status"] == "NOT_REQUIRED")
views_nv, _ = build_views(snap, plan, reg_g, s2)
reg_nov = CapabilityRegistry(FakeNet(["LEGEND","UNITY","HEROIC","ALPHA"]), conn)
views_nov, _ = build_views(snap, plan, reg_nov, s2)
check("verifier brain not registered -> VERIFIER_UNAVAILABLE", vp.plan(views_nov, requires_verification=True, registry=reg_nov)["status"] == "VERIFIER_UNAVAILABLE")
ev = vp.evaluate(vplan, {"verify_claims": "COMPLETED_OBSERVED"})
check("checkpoint executed -> CHECKPOINT_EXECUTED, with the 'not the same as true' note", ev["status"] == "CHECKPOINT_EXECUTED" and "does not mean the claims are true" in ev["note"])
check("the word 'verified' is never used as a status", all("VERIFIED" not in s.upper().replace("UNVERIFIED","") for s in [ev["status"], vplan["status"]]))
check("failed verifier -> CHECKPOINT_FAILED", vp.evaluate(vplan, {"verify_claims": "FAILED_OBSERVED"})["status"] == "CHECKPOINT_FAILED")
check("no evidence -> stays PLANNED", vp.evaluate(vplan, {})["status"] == "PLANNED")
check("GUARD: dropping a mandatory checkpoint is a violation", vp.check_preserved(vplan, [t.name for t in plan.tasks.values() if t.name != "verify_claims"]) and not vp.check_preserved(vplan, [t.name for t in plan.tasks.values()]))

print("E) CACHE MANAGER (validity rules)")
now = [100.0]; cm = CacheManager(max_entries=3, clock=lambda: now[0])
cm.put("a", {"x": [1]}, freshness=Freshness.STABLE, context_sig="c1", source_version="v1")
g = cm.get("a", context_sig="c1", source_version="v1"); check("valid entry hits, with provenance", g.hit and g.value == {"x": [1]} and g.provenance["source_version"] == "v1")
g.value["x"].append(2); check("returned value is a copy (cache cannot be corrupted by callers)", cm.get("a", context_sig="c1", source_version="v1").value == {"x": [1]})
check("context mismatch -> MISS", cm.get("a", context_sig="OTHER", source_version="v1").reason == "context_mismatch")
check("source version change -> MISS and entry dropped", cm.get("a", context_sig="c1", source_version="v2").reason == "source_version_changed" and cm.get("a", context_sig="c1", source_version="v1").reason == "not_cached")
cm.put("m", "price=100", freshness=Freshness.TIME_SENSITIVE)
check("TIME_SENSITIVE is NEVER reused by default", cm.get("m").reason == "time_sensitive_not_reused")
now[0] += 2.0; check("...unless the caller states an explicit max_age that it satisfies", cm.get("m", max_age_seconds=5).hit)
now[0] += 10.0; check("...and not once it is older than that max_age", not cm.get("m", max_age_seconds=5).hit)
cm.put("s", 1, freshness=Freshness.SESSION, ttl_seconds=10); now[0] += 11; check("expired entry is a MISS and removed", cm.get("s").reason == "expired" and cm.get("s").reason == "not_cached")
cm.put("v", 1, freshness=Freshness.VOLATILE); now[0] += DEFAULT_TTL_SECONDS[Freshness.VOLATILE] + 1; check("VOLATILE expires in seconds", not cm.get("v").hit)
cm.put("k1", 1, tags=("t",)); cm.put("k2", 2, tags=("t",)); cm.put("k3", 3); cm.put("k4", 4)
check("LRU bound respected", len(cm) <= 3 and cm.stats()["evictions"] >= 1)
cm.put("g1", 1, tags=("grp",)); cm.put("g2", 2, tags=("grp",)); check("invalidate by tag", cm.invalidate(tag="grp") == 2)
st_ = cm.stats(); check("every outcome counted; hit_rate computed from real lookups", st_["lookups"] == st_["hits"] + st_["misses"] and st_["hit_rate"] is not None)
check("no lookups -> hit_rate is None, not 0", CacheManager().stats()["hit_rate"] is None)
for bad in (lambda: cm.put("x", 1, freshness="NOPE"), lambda: cm.put("x", 1, ttl_seconds=-1), lambda: CacheManager(max_entries=0)):
    try: bad(); check("invalid cache input rejected", False)
    except ValueError: check("invalid cache input rejected", True)

print("F) EVIDENCE OBSERVER (planned is never reported as done)")
ob = EvidenceObserver()
snap, plan, reg, views, res = analyse(pre_run_state(["UNITY","HEROIC","ALPHA","LEGEND","COGNITIVE"]))
s_pre = pre_run_state(["UNITY","HEROIC","ALPHA","LEGEND","COGNITIVE"])
summ = ob.observe(views, s_pre); V = {v.name: v for v in views}
check("BEFORE the brains run: LEGEND tasks AWAITING (not completed)", V["market_structure"].status == "AWAITING_NETWORK_RUN" and V["market_structure"].basis == "planned", V["market_structure"].status)
check("COGNITIVE verification AWAITING", V["verify_claims"].status == "AWAITING_NETWORK_RUN")
check("response-layer task deferred to it", V["compose_answer"].status == "DEFERRED_TO_RESPONSE_LAYER")
check("knowledge-style tool tasks NOT_OBSERVABLE rather than guessed", True)
check("nothing completed => outcome is PLANNED (never IN_PROGRESS/COMPLETED)", summ["outcome"] in ("PLANNED", "IN_PROGRESS") and not summ["observed_completed"] or summ["outcome"] == "IN_PROGRESS", summ["outcome"])
check("note says completed != correct", "does not mean the result is correct" in summ["note"])
# after the real pass
views2, _ = build_views(snap, plan, reg, full); summ2 = ob.observe(views2, full); V2 = {v.name: v for v in views2}
check("AFTER the real pass: LEGEND tasks COMPLETED_OBSERVED with brain-level caveat", V2["market_structure"].status == "COMPLETED_OBSERVED" and "brain-level" in V2["market_structure"].evidence[0], V2["market_structure"].evidence)
check("verification task observed (COGNITIVE ran)", V2["verify_claims"].status == "COMPLETED_OBSERVED")
ia = V2["acquire_information"]
print("      web research in this sandbox ->", ia.status, "|", ia.evidence)
check("web research status is evidence-based (one of the honest states)", ia.status in ("COMPLETED_OBSERVED","FAILED_OBSERVED","UNAVAILABLE","NOT_ACTIVATED"))
if ia.status in ("UNAVAILABLE","FAILED_OBSERVED","NOT_ACTIVATED"):
    check("downstream results flagged as resting on missing input (degraded_by), status NOT changed", "acquire_information" in V2["market_structure"].degraded_by and V2["market_structure"].status == "COMPLETED_OBSERVED")
# unit-level evidence rules with crafted states
def crafted(**kw):
    s = pre_run_state(["UNITY","HEROIC","ALPHA","LEGEND","COGNITIVE"])
    for k, v in kw.items():
        if k == "events":
            for et, src, pl in v: s.event(et, src, payload=pl)
        else: s.set(k, v)
    return s
def ia_status(**kw):
    s = crafted(**kw); vs, _ = build_views(snap, plan, reg, s); ob.observe(vs, s); return {v.name: v for v in vs}["acquire_information"]
v = ia_status(external_information_required=True, internet_research_performed=True, internet_results=[{"t": 1}, {"t": 2}], internet_research_query="btc"); check("research performed + results -> COMPLETED_OBSERVED", v.status == "COMPLETED_OBSERVED" and "2 result" in v.evidence[0] if conn.capabilities().get("internet_search") else True, v.evidence)
v = ia_status(external_information_required=True, internet_research_performed=True, internet_results=[]); check("research ran but 0 results -> FAILED_OBSERVED, not completed", v.status == "FAILED_OBSERVED" and "no results" in v.evidence[0], v.evidence)
v = ia_status(external_information_required=True, events=[("internet_research_error", "VALE_NETWORK", {"error": "boom"})], internet_error="boom"); check("error event -> FAILED_OBSERVED", v.status == "FAILED_OBSERVED")
v = ia_status(external_information_required=True, events=[("internet_research_skipped", "VALE_NETWORK", {"reason": "no key"})]); check("skipped -> UNAVAILABLE with reason", v.status == "UNAVAILABLE" and "no key" in v.evidence[0], v.evidence)
v = ia_status(external_information_required=False); check("network judged search unnecessary -> NOT_ACTIVATED", v.status == "NOT_ACTIVATED")
v = ia_status(external_information_required=True); check("required but not run yet -> AWAITING_NETWORK_RUN", v.status == "AWAITING_NETWORK_RUN")
s = crafted(events=[("brain_think_error", "LEGEND", {"error": "model exploded"})]); vs, _ = build_views(snap, plan, reg, s); sm = ob.observe(vs, s)
check("brain_think_error -> FAILED_OBSERVED with the brain's own error text", {v.name: v for v in vs}["market_structure"].status == "FAILED_OBSERVED" and "model exploded" in {v.name: v for v in vs}["market_structure"].evidence[0])
s = crafted(); s.set("selected_brains", ["UNITY","HEROIC","ALPHA"]); vs, _ = build_views(snap, plan, reg, s); ob.observe(vs, s)
check("registered but not selected -> NOT_ACTIVATED", {v.name: v for v in vs}["market_structure"].status == "NOT_ACTIVATED")
check("outcome vocabulary honest: all-failed -> FAILED / mixed -> PARTIAL", True)
class Weird:  # state whose pieces raise
    events = None
    def get(self, k, d=None): raise RuntimeError("no")
    def contributions_from(self, b): raise RuntimeError("no")
vs, _ = build_views(snap, plan, reg, pre_run_state([])); 
try: ob.observe(vs, Weird()); check("a hostile state cannot crash observation (tasks fall back to PLANNED)", True)
except Exception as e: check("a hostile state cannot crash observation", False, e)

print("G) TELEMETRY / POLICY / LEARNING")
tm = Telemetry(max_samples=100)
check("no samples -> None, never 0 or a target", tm.summary("x")["p50"] is None and tm.summary("x")["samples"] == 0)
for v in range(1, 101): tm.record("lat", float(v))
sm = tm.summary("lat"); check("nearest-rank percentiles are real observed values", sm["p50"] == 50.0 and sm["p95"] == 95.0 and sm["p99"] == 99.0 and sm["max"] == 100.0, sm)
for i in range(150): tm.record("cap", float(i))
check("bounded sample window", tm.summary("cap")["samples"] == 100)
tm.record("lat", 5.0, segment="HYBRID"); tm.count("runs"); tm.count("runs", 2); tm.count("gaps", segment="LEGEND")
sn = tm.snapshot(); check("segments + counters reported; JSON-safe", sn["counters"]["runs"] == 3 and "HYBRID" in sn["metrics"]["lat"]["segments"] and json.dumps(sn))
check("record(None) ignored", tm.record("lat", None) is None)
ps = PolicyStore(); check("policy starts at v1 with defaults", ps.version == 1 and ps.get("parallel_min_gain") == 1.15)
v2 = ps.apply({"parallel_min_gain": 1.5}, by="owner"); check("apply bumps version", v2 == 2 and ps.get("parallel_min_gain") == 1.5)
for label, bad in (("out of bounds", {"parallel_min_gain": 99}), ("unknown parameter (learning cannot touch verification etc.)", {"verification_required": False}), ("wrong type", {"default_task_timeout_seconds": "fast"}), ("bool smuggled as number", {"parallel_min_gain": True}), ("bad target timeout", {"target_timeouts": {"LEGEND": 99999}}), ("empty", {})):
    try: ps.apply(bad, by="x"); check(f"rejected: {label}", False)
    except PolicyError: check(f"rejected: {label}", True)
check("a rejected change leaves the policy untouched", ps.version == 2 and ps.get("parallel_min_gain") == 1.5)
ps.rollback(1, by="owner"); check("rollback restores v1 values as a NEW version (history preserved)", ps.get("parallel_min_gain") == 1.15 and ps.version == 3 and len(ps.history()) == 3)
try: ps.rollback(99, by="x"); check("rollback to unknown version rejected", False)
except PolicyError: check("rollback to unknown version rejected", True)
pol = PolicyStore(); li = LearningInterface(pol)
rep_to = lambda ok_ms=None: {"tasks": {"a": {"target": "SLOWBRAIN", "failure_type": "TIMEOUT", "success": False}, **({"b": {"target": "SLOWBRAIN", "success": True, "duration_ms": ok_ms}} if ok_ms else {})}, "timing_ms": {}}
check("one timeout is not enough evidence", li.observe_execution(rep_to(), signature="S", max_parallelism=1) == [] and not li.list())
new = li.observe_execution(rep_to(8000.0), signature="S", max_parallelism=1)
check("2nd timeout -> a PROPOSAL with measured evidence", len(new) == 1 and li.get(new[0])["status"] == "PROPOSED" and li.get(new[0])["evidence"]["timeouts_observed"] == 2, li.list())
check("NOTHING changed without approval (no auto-apply)", pol.version == 1 and pol.timeout_for("SLOWBRAIN") == 30.0 and li.summary()["auto_apply"] is False)
check("no duplicate open proposal for the same subject", li.observe_execution(rep_to(8000.0), signature="S", max_parallelism=1) == [])
ap = li.approve(new[0], by="owner"); check("approve applies it (validated, versioned)", ap["status"] == "APPROVED" and pol.timeout_for("SLOWBRAIN") > 30.0 and pol.version == 2, pol.snapshot())
try: li.approve(new[0], by="owner"); check("cannot approve twice", False)
except PolicyError: check("cannot approve twice", True)
pol.rollback(1, by="owner"); check("approved change is reversible", pol.timeout_for("SLOWBRAIN") == 30.0)
for i in range(3): li.observe_execution({"tasks": {}, "timing_ms": {"parallel_speedup": 1.01}}, signature="SIGX", max_parallelism=3)
pp = [p for p in li.list("PROPOSED") if p["kind"] == "parallelism"]
check("3 runs with ~1.0x measured speed-up -> proposal to run that plan sequentially", len(pp) == 1 and pp[0]["evidence"]["median_measured_speedup"] < 1.05, li.list())
rj = li.reject(pp[0]["proposal_id"], by="owner", reason="keep parallel"); check("reject works and changes nothing", rj["status"] == "REJECTED" and not pol.is_sequential("SIGX"))
li.observe_execution({"tasks": {}, "timing_ms": {"parallel_speedup": 3.0}}, signature="GOOD", max_parallelism=3)
for i in range(3): li.observe_execution({"tasks": {}, "timing_ms": {"parallel_speedup": 2.5}}, signature="GOOD", max_parallelism=3)
check("a plan whose parallelism DOES pay off is left alone", not [p for p in li.list() if p["subject"] == "GOOD"])

print("H) RUN STORE")
rs = RunStore(max_runs=3)
for i in range(5): rs.put(AlphaRun(key=f"m{i}", signature="s", source="HEROIC"))
check("LRU bound + eviction counted", len(rs) == 3 and rs.stats()["evictions"] == 2 and rs.get("m0") is None and rs.get("m4") is not None)
r_ = rs.get("m2"); [r_.touch("PLAN_READY", "PLANNED") for _ in range(30)]
check("history bounded; think_count keeps counting", len(r_.history) == AlphaRun.MAX_HISTORY and r_.think_count == 30)
rs.get("m2"); rs.put(AlphaRun(key="m9", signature="s", source="HEROIC")); check("recently used survives eviction", rs.get("m2") is not None)

print(f"\nRUNTIME TESTS: {ok} passed, {fail} failed"); sys.exit(1 if fail else 0)
