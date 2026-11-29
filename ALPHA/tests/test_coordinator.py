"""ALPHA engine test suite: coordinator. Run from anywhere: python ALPHA/tests/test_coordinator.py"""
import sys, os, time, threading
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from ALPHA.Core.execution_models import *
from ALPHA.Planning import PlanningBlueprint, TaskSpecification, DependencySpecification
from ALPHA.Scheduling import SchedulerCapacity
from ALPHA.Parallel import ParallelExecutionConfig
from ALPHA.Recovery.recovery_manager import RecoveryManagerConfig
from ALPHA.execution import *
from ALPHA.execution.execution_coordinator import *

ok = fail = 0
def check(label, cond, extra=""):
    global ok, fail
    if cond: ok += 1; print("  PASS", label)
    else: fail += 1; print("  FAIL", label, extra)

T = lambda n, **k: TaskSpecification(name=n, task_kind=TaskKind.REASONING, target=k.pop("target", n), **k)
D = lambda a, b, **k: DependencySpecification(dependent_task_name=a, prerequisite_task_name=b, **k)
SOFT = dict(dependency_type=DependencyType.ORDER, required=False)
def bp(tasks, deps=()): return PlanningBlueprint(tasks=tuple(tasks), dependencies=tuple(deps))
REQ = lambda: ExecutionRequest(objective="t", requester="TEST")
def coord(**over):
    rc = over.pop("recovery", RecoveryManagerConfig(max_retries=2, retry_backoff_seconds=0.02, backoff_multiplier=1.0))
    cfg = ExecutionCoordinatorConfig(recovery_config=rc, **over)
    return AlphaExecutionCoordinator(config=cfg)
def byname(rep): return {v["name"]: v for v in rep.task_outcomes.values()}

print("1) happy path: diamond, real parallelism, measured timing")
c = coord(); 
for n in ("src","l","r","sink"): c.register_handler(n, (lambda nm: (lambda i: (time.sleep(0.15 if nm in ("l","r") else 0.02), nm)[1]))(n))
rep = c.execute(REQ(), bp([T("src"),T("l"),T("r"),T("sink")], [D("l","src"),D("r","src"),D("sink","l"),D("sink","r")]))
check("outcome COMPLETED / status COMPLETED", rep.outcome == "COMPLETED" and rep.status == ExecutionStatus.COMPLETED and rep.successful, rep.reason)
check("4 completed, nothing failed/blocked", len(rep.completed_task_ids) == 4 and not (rep.failed_task_ids or rep.blocked_task_ids or rep.unreachable_task_ids))
t = rep.timing_ms
check("timing is measured: has overhead, wall, critical path", all(k in t for k in ("alpha_overhead_ms","execution_wall_ms","observed_critical_path_ms","task_runtime_sum_ms","total_ms")))
check(f"l and r ran in parallel (speedup {t['parallel_speedup']} > 1.2)", t["parallel_speedup"] and t["parallel_speedup"] > 1.2)
check("observed critical path = src -> (l|r) -> sink", t["observed_critical_path"][0] == "src" and t["observed_critical_path"][-1] == "sink" and len(t["observed_critical_path"]) == 3, t["observed_critical_path"])
check("ALPHA's own overhead is small vs execution", t["alpha_overhead_ms"] < 50, t["alpha_overhead_ms"])
check("summary counts match", rep.summary.total_tasks == 4 and rep.summary.completed_tasks == 4)
check("context status/ trace recorded", c.get_context(rep.execution_id).status == ExecutionStatus.COMPLETED and any(e.event_type == "EXECUTION_FINISHED" for e in c.get_context(rep.execution_id).trace))

print("2) STREAMING through the coordinator (no wave barrier)")
c = coord(); st = {}
def mk(n, d):
    def h(i): st[n+"_s"] = time.monotonic(); time.sleep(d); st[n+"_e"] = time.monotonic(); return n
    return h
c.register_handler("fast", mk("fast", 0.05)); c.register_handler("fast2", mk("fast2", 0.05)); c.register_handler("slow", mk("slow", 0.40))
t0 = time.monotonic(); rep = c.execute(REQ(), bp([T("fast"),T("fast2"),T("slow")], [D("fast2","fast")])); el = time.monotonic() - t0
check("fast2 started before slow finished", st["fast2_s"] < st["slow_e"])
check(f"wall {el:.2f}s ~ slowest branch", el < 0.52 and rep.outcome == "COMPLETED")

print("3) NO handlers -> honest FAILED, dependents unreachable, nothing fabricated")
c = coord(); rep = c.execute(REQ(), bp([T("a"),T("b"),T("c")], [D("b","a"),D("c","b")]))
o = byname(rep)
check("outcome FAILED", rep.outcome == "FAILED" and rep.status == ExecutionStatus.FAILED, (rep.outcome, rep.reason))
check("a failed with 'NOT executed'", "NOT executed" in o["a"]["error"])
check("b and c never ran (unreachable)", set(rep.unreachable_task_ids) == {k for k,v in rep.task_outcomes.items() if v["name"] in ("b","c")} and o["b"]["attempts"] == 0 and o["c"]["attempts"] == 0)
check("no task claims COMPLETED", not rep.completed_task_ids)

print("4) transient failures: retried with backoff, then RECOVERED")
c = coord(); calls = {"n": 0}
def flaky(i):
    calls["n"] += 1
    if calls["n"] < 3: raise ConnectionError("upstream hiccup")
    return "finally"
c.register_handler("flaky", flaky); c.register_handler("after", lambda i: "ok")
rep = c.execute(REQ(), bp([T("flaky"),T("after")], [D("after","flaky")]))
o = byname(rep)
check("succeeded on attempt 3", rep.outcome == "COMPLETED" and o["flaky"]["attempts"] == 3, (rep.outcome, o["flaky"], rep.reason))
check("recovery log shows retries then 'recovered'", [e["action"] for e in rep.recovery_log if e["task"] == "flaky"][-1] == "recovered" and sum(1 for e in rep.recovery_log if e["action"].startswith("retry")) == 2, rep.recovery_log)
check("backoff recorded", any(e.get("backoff_seconds", 0) > 0 for e in rep.recovery_log))
ctx = c.get_context(rep.execution_id)
check("failure history preserved in context", len([f for f in ctx.failures if f.task_id == [k for k,v in rep.task_outcomes.items() if v['name']=='flaky'][0]]) == 2 and "attempt_history" in ctx.runtime_metadata)

print("5) TIMEOUT then retry succeeds")
c = coord(default_task_timeout_seconds=0.15); n = {"c": 0}
def sometimes_hang(i):
    n["c"] += 1
    if n["c"] == 1: i.cancel_event.wait(2.0); return "late"
    return "quick"
c.register_handler("t", sometimes_hang)
t0 = time.monotonic(); rep = c.execute(REQ(), bp([T("t")])); el = time.monotonic() - t0
check("recovered after a timeout, fast", rep.outcome == "COMPLETED" and el < 1.2, (rep.outcome, rep.reason, el))
check("first attempt logged as TIMEOUT retry", any(e.get("failure_type") == "TIMEOUT" for e in rep.recovery_log), rep.recovery_log)

print("6) hard dependency failure -> PARTIAL (independent branch still completes)")
c = coord(recovery=RecoveryManagerConfig(max_retries=0, retry_backoff_seconds=0.0))
c.register_handler("bad", lambda i: 1/0); c.register_handler("ok", lambda i: "fine"); c.register_handler("child", lambda i: "never")
rep = c.execute(REQ(), bp([T("bad"),T("child"),T("ok")], [D("child","bad")]))
o = byname(rep)
check("outcome PARTIAL; ok completed, bad failed, child unreachable", rep.outcome == "PARTIAL" and o["ok"]["status"] == "COMPLETED" and o["bad"]["status"] == "FAILED" and o["child"]["attempts"] == 0 and rep.status == ExecutionStatus.PARTIAL, (rep.outcome, o))
check("reason names the failures", "bad" in rep.reason and "prerequisite" in rep.reason, rep.reason)

print("7) SOFT dependency failure does not block the dependent")
c = coord(recovery=RecoveryManagerConfig(max_retries=0, retry_backoff_seconds=0.0))
c.register_handler("a", lambda i: 1/0); c.register_handler("b", lambda i: "ran anyway")
rep = c.execute(REQ(), bp([T("a"),T("b")], [D("b","a",**SOFT)]))
o = byname(rep)
check("b completed despite soft prerequisite failure", o["b"]["status"] == "COMPLETED" and o["a"]["status"] == "FAILED" and rep.outcome == "PARTIAL", (rep.outcome, o))

print("8) OPTIONAL task failing is skipped; mission still COMPLETED (and says so)")
c = coord(recovery=RecoveryManagerConfig(max_retries=1, retry_backoff_seconds=0.01, backoff_multiplier=1.0))
c.register_handler("core", lambda i: "c"); c.register_handler("nice", lambda i: 1/0); c.register_handler("end", lambda i: "e")
rep = c.execute(REQ(), bp([T("core"), T("nice", metadata={"optional": True}), T("end")], [D("end","core"), D("end","nice",**SOFT)]))
o = byname(rep)
check("optional skipped, others completed", o["nice"]["status"] == "SKIPPED" and o["end"]["status"] == "COMPLETED" and o["core"]["status"] == "COMPLETED", o)
check("outcome COMPLETED with an explicit 'skipped' note", rep.outcome == "COMPLETED" and "skipped" in rep.reason and len(rep.skipped_task_ids) == 1, (rep.outcome, rep.reason))

print("9) REROUTE to an alternative capability (replan)")
alt_calls = []
c = AlphaExecutionCoordinator(
    config=ExecutionCoordinatorConfig(recovery_config=RecoveryManagerConfig(max_retries=2, retry_backoff_seconds=0.01, backoff_multiplier=1.0)),
    fallback_resolver=lambda task, failure: "BRAIN_B" if task.target == "BRAIN_A" else None)
c.register_handler("BRAIN_B", lambda i: alt_calls.append(i.task.target) or "answered by B")
rep = c.execute(REQ(), bp([T("work", target="BRAIN_A")]))
o = byname(rep)
check("completed via BRAIN_B", rep.outcome == "COMPLETED" and alt_calls == ["BRAIN_B"], (rep.outcome, rep.reason, rep.recovery_log))
check("reroute recorded honestly (from/to)", o["work"].get("rerouted_from") == "BRAIN_A" and any(e["action"] == "reroute" and e["to"] == "BRAIN_B" for e in rep.recovery_log))

print("10) persistent TRANSIENT failure: retry budget exhausted -> permanent failure + ESCALATION to SUPERVISOR")
c = coord(recovery=RecoveryManagerConfig(max_retries=1, retry_backoff_seconds=0.01, backoff_multiplier=1.0))
def down(i): raise ConnectionError("service down")
c.register_handler("always", down)
rep = c.execute(REQ(), bp([T("always")]))
check("FAILED after exactly 2 attempts (1 retry)", rep.outcome == "FAILED" and byname(rep)["always"]["attempts"] == 2, (rep.outcome, byname(rep)))
check("failure typed COMMUNICATION from the real exception", byname(rep)["always"].get("failure_type") == "COMMUNICATION", byname(rep))
check("escalation recorded with owner SUPERVISOR", rep.escalations and rep.escalations[0]["owner"] == "SUPERVISOR", rep.escalations)

print("10b) a deterministic bug is NOT blindly retried")
c = coord(recovery=RecoveryManagerConfig(max_retries=3, retry_backoff_seconds=0.01, backoff_multiplier=1.0))
c.register_handler("bug", lambda i: 1/0)
rep = c.execute(REQ(), bp([T("bug")]))
check("exactly 1 attempt (ZeroDivisionError stays a bug)", rep.outcome == "FAILED" and byname(rep)["bug"]["attempts"] == 1 and byname(rep)["bug"].get("failure_type") == "EXECUTION", byname(rep))
check("no retry entries in the recovery log", not any(e["action"].startswith("retry") for e in rep.recovery_log), rep.recovery_log)

print("11) CANCEL mid-run (from another thread)")
c = coord(); seen = {}
def long_task(i): seen["stopped"] = i.cancel_event.wait(5.0); return "x"
c.register_handler("long", long_task); c.register_handler("next", lambda i: "should not run")
eid = c.prepare(REQ(), bp([T("long"), T("next")], [D("next","long")]))
threading.Timer(0.15, lambda: c.cancel(eid, "user changed their mind")).start()
t0 = time.monotonic(); rep = c.run(eid); el = time.monotonic() - t0
check(f"returned promptly ({el:.2f}s), outcome CANCELLED", el < 1.5 and rep.outcome == "CANCELLED" and rep.status == ExecutionStatus.CANCELLED, (el, rep.outcome))
check("running task was cooperatively signalled", seen.get("stopped") is True)
check("'next' never ran and is cancelled, reason kept", byname(rep)["next"]["attempts"] == 0 and "user changed their mind" in rep.reason)
check("cancel after finish returns False", c.cancel(eid) is False)

print("12) execution DEADLINE -> TIMED_OUT, later work cancelled")
c = coord(execution_timeout_seconds=0.35)
for n in ("s1","s2","s3","s4"): c.register_handler(n, lambda i: time.sleep(0.2) or "x")
t0 = time.monotonic(); rep = c.execute(REQ(), bp([T("s1"),T("s2"),T("s3"),T("s4")], [D("s2","s1"),D("s3","s2"),D("s4","s3")])); el = time.monotonic() - t0
check(f"stopped near the deadline ({el:.2f}s), outcome TIMED_OUT", el < 0.9 and rep.outcome == "TIMED_OUT" and rep.status == ExecutionStatus.TIMED_OUT, (el, rep.outcome, rep.reason))
check("not everything was reported complete", len(rep.completed_task_ids) < 4)

print("13) monitor integration is live and never breaks execution")
c = coord(); c.register_handler("m", lambda i: "x"); rep = c.execute(REQ(), bp([T("m")]))
snap = c.snapshot(rep.execution_id)
check("monitor snapshot available", snap["monitor"] is not None, snap.get("monitor_errors"))
check("no monitor errors", not snap["monitor_errors"], snap["monitor_errors"])

print("14) manual stepping with run_cycle (wave-synchronous)")
c = coord(); order = []
for n in ("a","b","c"): c.register_handler(n, (lambda nm: lambda i: order.append(nm) or nm)(n))
eid = c.prepare(REQ(), bp([T("a"),T("b"),T("c")], [D("b","a"),D("c","b")]))
steps = 0
while c.get_report(eid) is None and steps < 10:
    r = c.run_cycle(eid); steps += 1
check("completed by stepping", order == ["a","b","c"] and c.get_report(eid).outcome == "COMPLETED", (order, steps))
check("run() after finish returns the SAME final report (idempotent)", c.run(eid) is c.get_report(eid))

print("15) concurrency cap respected by the whole stack")
c = AlphaExecutionCoordinator(config=ExecutionCoordinatorConfig(scheduler_capacity=SchedulerCapacity(max_concurrent_tasks=2)))
live = [0]; peak = [0]; lk = threading.Lock()
def tracked(i):
    with lk: live[0] += 1; peak[0] = max(peak[0], live[0])
    time.sleep(0.06)
    with lk: live[0] -= 1
    return 1
for n in range(5): c.register_handler(f"t{n}", tracked)
rep = c.execute(REQ(), bp([T(f"t{n}") for n in range(5)]))
check(f"peak concurrency {peak[0]} <= 2, all 5 completed", peak[0] <= 2 and len(rep.completed_task_ids) == 5, peak)

print("16) default handler path (dispatcher style) when explicit handlers are not required")
c = coord(require_registered_handlers=False); c.set_default_handler(lambda i: f"default:{i.task.target}")
rep = c.execute(REQ(), bp([T("x", target="ANY_BRAIN")]))
check("default handler ran the task", rep.outcome == "COMPLETED" and rep.summary.results[rep.completed_task_ids[0]].output == "default:ANY_BRAIN")
c2 = coord(require_registered_handlers=True); c2.set_default_handler(lambda i: "nope")
check("explicit-only config refuses the default handler", c2.execute(REQ(), bp([T("x")])).outcome == "FAILED")

print("17) wrong-task result is rejected end to end")
c = coord(recovery=RecoveryManagerConfig(max_retries=0, retry_backoff_seconds=0.0)); ids = {}
c.register_handler("a", lambda i: ExecutionResult(task_id="someone-else", success=True, status=TaskStatus.COMPLETED, output="spoof"))
rep = c.execute(REQ(), bp([T("a")]))
check("not accepted as success", rep.outcome == "FAILED" and "different task" in byname(rep)["a"]["error"])

print("18) bad input fails cleanly; unknown ids are reported")
c = coord()
try: c.prepare(None); check("prepare(None) raises", False)
except ExecutionCoordinatorError: check("prepare(None) raises ExecutionCoordinatorError", True)
try: c.run("nope"); check("unknown execution raises", False)
except ExecutionCycleError: check("unknown execution raises ExecutionCycleError", True)
try: ExecutionCoordinatorConfig(default_task_timeout_seconds=0); check("bad config rejected", False)
except ExecutionCoordinatorConfigurationError: check("bad config rejected", True)

print("19) retention evicts old finished executions")
c = coord(retain_executions=2); c.register_handler("z", lambda i: 1)
ids = [c.execute(REQ(), bp([T("z")])).execution_id for _ in range(4)]
check("at most 2 kept", len(c.execution_ids()) <= 2, c.execution_ids())

print(f"\nCOORDINATOR TESTS: {ok} passed, {fail} failed"); sys.exit(1 if fail else 0)
