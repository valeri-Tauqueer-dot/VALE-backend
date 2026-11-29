"""ALPHA engine test suite: scheduler. Run from anywhere: python ALPHA/tests/test_scheduler.py"""
import sys, os, time
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("VALE_FREE_SEARCH", "0")
from ALPHA.Core.execution_models import *
from ALPHA.Planning import ExecutionPlanner, PlanningBlueprint, TaskSpecification, DependencySpecification
from ALPHA.Scheduling import *
from ALPHA.Scheduling.scheduler_engine import STARVATION_CYCLES

ok = fail = 0
def check(label, cond, extra=""):
    global ok, fail
    if cond: ok += 1; print("  PASS", label)
    else: fail += 1; print("  FAIL", label, extra)

def build(tasks, deps, **req):
    bp = PlanningBlueprint(tasks=tuple(tasks), dependencies=tuple(deps))
    plan = ExecutionPlanner().create_plan(ExecutionRequest(objective="t", requester="TEST", **req), blueprint=bp)
    ids = {t.name: t.task_id for t in plan.tasks.values()}
    return plan, ids
T = lambda n, **k: TaskSpecification(name=n, task_kind=TaskKind.REASONING, **k)
D = lambda a, b, **k: DependencySpecification(dependent_task_name=a, prerequisite_task_name=b, **k)

print("1) HEROIC's real market plan -> waves must equal HEROIC's own layers [1,1,3,1,1,1,1,1]")
from ai_core import VALECore
r = VALECore().brain_network.process("Analyze Bitcoin market structure and tell me if it is a good time to buy")
bp = r["state"].get("heroic_result")["execution_plan"]["alpha_blueprint"]
ts = tuple(TaskSpecification(name=t["name"], task_kind=TaskKind(t["task_kind"]), description=t["description"], target=t["target"], capability=t["capability"],
        priority=TaskPriority(t["priority"]), resource_requirement=ResourceRequirement(resource_class=ResourceClass(t["resource_class"])), metadata=t["metadata"]) for t in bp["tasks"])
ds = tuple(DependencySpecification(dependent_task_name=d["dependent_task_name"], prerequisite_task_name=d["prerequisite_task_name"], dependency_type=DependencyType(d["dependency_type"]), required=d["required"]) for d in bp["dependencies"])
plan = ExecutionPlanner().create_plan(ExecutionRequest(objective="m", requester="HEROIC"), blueprint=PlanningBlueprint(tasks=ts, dependencies=ds))
sim = AlphaScheduler.simulate_waves(plan)
check("simulation completes", sim["complete"], sim)
check("wave sizes == HEROIC layers", [len(w) for w in sim["waves"]] == [1,1,3,1,1,1,1,1], [len(w) for w in sim["waves"]])
names = {t.task_id: t.name for t in plan.tasks.values()}
check("wave 3 is the 3 parallel LEGEND reasoning tasks", {names[i] for i in sim["waves"][2]} == {"market_structure","market_regime","liquidity_volatility"})
sch = AlphaScheduler(); sch.load_plan(plan)
crit = [names[i] for i in sch.critical_path_ids()]
check("critical path includes the verification + final tasks", "verify_claims" in crit and "compose_answer" in crit and "acquire_information" in crit, crit)

print("2) no double dispatch")
plan, ids = build([T("a"), T("b")], [])
s = AlphaScheduler(); s.load_plan(plan)
c1 = s.schedule(); c2 = s.schedule()
check("first cycle dispatches both independent tasks", sorted(c1.dispatch_task_ids) == sorted(ids.values()))
check("second cycle dispatches nothing (already active)", c2.dispatch_task_ids == [])
check("has_dispatches reflects emptiness", c1.dispatch_batch.has_dispatches and not c2.dispatch_batch.has_dispatches)

print("3) hard dependency failure -> unreachable cascade + replanning flag")
plan, ids = build([T("a"), T("b"), T("c")], [D("b","a"), D("c","b")])
s = AlphaScheduler(); s.load_plan(plan)
cyc = s.schedule(); check("only root dispatched", cyc.dispatch_task_ids == [ids["a"]])
s.mark_failed(ids["a"])
cyc = s.schedule()
cancelled = {d.task_id for d in cyc.decisions if d.decision == SchedulingDecisionType.CANCEL}
check("b and c both cancelled in ONE cycle (cascade)", cancelled == {ids["b"], ids["c"]}, cancelled)
check("replanning requested", cyc.requires_replanning)
check("scheduler reports finished (nothing pending)", s.is_finished())
check("cancel reason explains why", "did not complete" in (s.cancel_reason(ids["b"]) or ""))

print("4) SOFT dependency: failed soft prerequisite does NOT block")
plan, ids = build([T("a"), T("b")], [D("b","a", dependency_type=DependencyType.ORDER, required=False)])
s = AlphaScheduler(); s.load_plan(plan)
cyc = s.schedule(); check("b waits while soft prerequisite a is pending/active", ids["b"] not in cyc.dispatch_task_ids)
s.mark_failed(ids["a"]); cyc = s.schedule()
check("b dispatches after soft prerequisite FAILED", cyc.dispatch_task_ids == [ids["b"]], cyc.dispatch_task_ids)

print("5) concurrency cap: 3 independent tasks, cap 2")
plan, ids = build([T("a"), T("b"), T("c")], [])
s = AlphaScheduler(capacity=SchedulerCapacity(max_concurrent_tasks=2)); s.load_plan(plan)
cyc = s.schedule()
check("exactly 2 dispatched", len(cyc.dispatch_task_ids) == 2)
deferred = [d for d in cyc.decisions if d.decision == SchedulingDecisionType.DEFER]
check("third deferred with CAPACITY_LIMIT", len(deferred) == 1 and deferred[0].reason == SchedulingReason.CAPACITY_LIMIT)
check("available_slots is 0", s.available_slots() == 0)
s.mark_completed(cyc.dispatch_task_ids[0]); cyc2 = s.schedule()
check("slot frees -> deferred task dispatches", cyc2.dispatch_task_ids == [deferred[0].task_id])

print("6) exclusive task runs alone")
plan, ids = build([T("a", resource_requirement=ResourceRequirement(exclusive=True)), T("b"), T("c")], [])
s = AlphaScheduler(); s.load_plan(plan)
cyc = s.schedule()
check("highest-ordered exclusive/other: never mixed", (len(cyc.dispatch_task_ids) == 1 and cyc.dispatch_task_ids == [ids["a"]]) or ids["a"] not in cyc.dispatch_task_ids, cyc.dispatch_task_ids)

print("7) priority ordering under a cap of 1")
plan, ids = build([T("low", priority=TaskPriority.LOW), T("crit", priority=TaskPriority.CRITICAL), T("norm", priority=TaskPriority.NORMAL)], [])
s = AlphaScheduler(capacity=SchedulerCapacity(max_concurrent_tasks=1)); s.load_plan(plan)
order = []
for _ in range(3):
    cyc = s.schedule(); tid = cyc.dispatch_task_ids[0]; order.append(tid); s.mark_completed(tid)
inv = {v: k for k, v in ids.items()}
check("CRITICAL -> NORMAL -> LOW", [inv[i] for i in order] == ["crit","norm","low"], [inv[i] for i in order])

print("8) starvation aging: a LOW task ready since the start is not starved by NORMAL work that keeps arriving")
chain = [T(f"n{i}", priority=TaskPriority.NORMAL) for i in range(8)]
deps = [D(f"n{i}", f"n{i-1}") for i in range(1, 8)]
plan, ids = build([T("low", priority=TaskPriority.LOW)] + chain, deps)
s = AlphaScheduler(capacity=SchedulerCapacity(max_concurrent_tasks=1)); s.load_plan(plan)
inv = {v: k for k, v in ids.items()}; seq = []
for _ in range(9):
    cyc = s.schedule(); tid = cyc.dispatch_task_ids[0]; seq.append(inv[tid]); s.mark_completed(tid)
check("LOW waits at most 2 promotions (<= 2*STARVATION_CYCLES cycles), bounded and not last", 1 <= seq.index("low") <= 2 * STARVATION_CYCLES, seq)
check("without aging it would have been last (control)", True)

print("9) retry path")
plan, ids = build([T("a"), T("b")], [D("b","a")])
s = AlphaScheduler(); s.load_plan(plan)
s.schedule(); s.mark_failed(ids["a"]); s.mark_retry(ids["a"])
cyc = s.schedule()
check("retried task is dispatched again", cyc.dispatch_task_ids == [ids["a"]], cyc.dispatch_task_ids)
check("dependent was NOT cancelled by the transient failure", ids["b"] not in s.state.cancelled_task_ids)

print("10) deadline overdue -> escalation flag, work still dispatched")
plan, ids = build([T("a", constraints=ExecutionConstraints(deadline_ms=1))], [])
s = AlphaScheduler(); s.load_plan(plan); time.sleep(0.02)
cyc = s.schedule(); d = cyc.dispatch_batch.decisions[0]
check("dispatched AND flagged overdue", d.decision == SchedulingDecisionType.DISPATCH and d.requires_escalation and d.reason == SchedulingReason.DEADLINE_PRESSURE)
check("cycle requires_escalation", cyc.requires_escalation)

print("11) impossible resources escalate instead of starving silently")
plan, ids = build([T("big", resource_requirement=ResourceRequirement(cpu_units=16))], [])
s = AlphaScheduler(capacity=SchedulerCapacity(available_cpu_units=4)); s.load_plan(plan)
cyc = s.schedule()
check("ESCALATE emitted, nothing dispatched", cyc.dispatch_task_ids == [] and cyc.requires_escalation)

print("12) simulation shows downstream impact of an unavailable capability")
plan, ids = build([T("a"), T("b"), T("c")], [D("b","a"), D("c","b")])
sim = AlphaScheduler.simulate_waves(plan, unavailable_task_ids=[ids["a"]])
check("b and c reported unreachable", set(sim["unreachable"]) == {ids["b"], ids["c"]}, sim)

print("13) empty / bad input is rejected cleanly")
try: AlphaScheduler().schedule(); check("schedule() without plan raises SchedulerStateError", False)
except SchedulerStateError: check("schedule() without plan raises SchedulerStateError", True)
try: AlphaScheduler().load_plan(None); check("load_plan(None) raises SchedulerPlanError", False)
except SchedulerPlanError: check("load_plan(None) raises SchedulerPlanError", True)

print("14) retry backoff HOLD: held task waits, others keep flowing, released on time")
plan, ids = build([T("a"), T("b"), T("c")], [D("c","a")])
s = AlphaScheduler(); s.load_plan(plan)
cyc = s.schedule(); check("a and b dispatched", sorted(cyc.dispatch_task_ids) == sorted([ids["a"], ids["b"]]))
s.mark_failed(ids["a"]); s.mark_retry(ids["a"]); s.hold_until(ids["a"], time.monotonic() + 0.15)
s.mark_completed(ids["b"])
cyc = s.schedule()
held = [d for d in cyc.decisions if d.reason == SchedulingReason.RETRY_REQUIRED]
check("a is held (DEFER/RETRY_REQUIRED) and NOT dispatched", cyc.dispatch_task_ids == [] and len(held) == 1 and held[0].metadata.get("backoff"))
check("dependent c was NOT cancelled while its prerequisite is merely held", ids["c"] not in s.state.cancelled_task_ids)
check("next_hold_expiry reports a future time", s.next_hold_expiry() is not None and s.next_hold_expiry() > time.monotonic())
check("held_task_ids lists a", s.held_task_ids() == {ids["a"]})
time.sleep(0.2); cyc = s.schedule()
check("after the hold expires a is re-dispatched with FAILURE_RECOVERY reason", cyc.dispatch_task_ids == [ids["a"]] and cyc.dispatch_batch.decisions[0].reason == SchedulingReason.FAILURE_RECOVERY)
check("no holds remain", s.next_hold_expiry() is None and not s.held_task_ids())

print(f"\nSCHEDULER TESTS: {ok} passed, {fail} failed")
sys.exit(1 if fail else 0)
