"""ALPHA engine test suite: executor streaming. Run from anywhere: python ALPHA/tests/test_executor_streaming.py"""
import sys, os, time, threading
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from ALPHA.Core.execution_models import *
from ALPHA.Core.execution_context import ExecutionContext
from ALPHA.Planning import ExecutionPlanner, PlanningBlueprint, TaskSpecification, DependencySpecification
from ALPHA.Scheduling import AlphaScheduler, SchedulerCapacity
from ALPHA.Parallel import *

ok = fail = 0
def check(label, cond, extra=""):
    global ok, fail
    if cond: ok += 1; print("  PASS", label)
    else: fail += 1; print("  FAIL", label, extra)
T = lambda n, **k: TaskSpecification(name=n, task_kind=TaskKind.REASONING, **k)
D = lambda a, b, **k: DependencySpecification(dependent_task_name=a, prerequisite_task_name=b, **k)
def make(tasks, deps=()):
    plan = ExecutionPlanner().create_plan(ExecutionRequest(objective="t", requester="TEST"), blueprint=PlanningBlueprint(tasks=tuple(tasks), dependencies=tuple(deps)))
    ctx = ExecutionContext(request=ExecutionRequest(objective="t", requester="TEST", request_id=plan.request_id)); ctx.attach_plan(plan); ctx.start()
    return plan, ctx, {t.name: t.task_id for t in plan.tasks.values()}

def streaming_run(plan, ctx, ex, sched):
    """Drive scheduler+executor the way the coordinator does."""
    def cb(task_id, result):
        (sched.mark_completed if result.success else sched.mark_failed)(task_id)
        return sched.schedule().dispatch_task_ids
    first = sched.schedule().dispatch_task_ids
    return ex.execute_tasks(task_ids=first, context=ctx, on_task_finished=cb)

print("1) STREAMING: dependent starts as soon as ITS prerequisite finishes, not after the slow sibling")
plan, ctx, ids = make([T("fast"), T("fast2"), T("slow")], [D("fast2","fast")])
ex = ParallelExecutor(config=ParallelExecutionConfig(max_workers=4)); stamps = {}
def mk(name, dur):
    def h(inp):
        stamps[name+"_start"] = time.monotonic(); time.sleep(dur); stamps[name+"_end"] = time.monotonic(); return name
    return h
ex.register_handler("fast", mk("fast", 0.05)); ex.register_handler("fast2", mk("fast2", 0.05)); ex.register_handler("slow", mk("slow", 0.40))
sch = AlphaScheduler(); sch.load_plan(plan)
t0 = time.monotonic(); rep = streaming_run(plan, ctx, ex, sch); el = time.monotonic() - t0
check("all 3 completed", len(rep.completed_task_ids) == 3 and rep.success)
check("fast2 STARTED before slow ENDED (no wave barrier)", stamps["fast2_start"] < stamps["slow_end"])
check(f"total {el:.2f}s ~= slowest branch (0.40s), not 0.45s+ barrier time", el < 0.46)
check("report lists dynamically added task in dispatch order", rep.task_ids[-1] == ids["fast2"] and len(rep.task_ids) == 3)
check("dependent saw its prerequisite's real output", rep.results[ids["fast2"]].output == "fast2")

print("2) strict single worker chain via streaming (no deadlock, correct order)")
plan, ctx, ids = make([T("a"), T("b"), T("c"), T("d")], [D("b","a"), D("c","b"), D("d","c")])
ex = ParallelExecutor(config=ParallelExecutionConfig(max_workers=1)); order = []
for n in ids: ex.register_handler(n, lambda i: order.append(i.task.name) or 1)
sch = AlphaScheduler(); sch.load_plan(plan)
rep = streaming_run(plan, ctx, ex, sch)
check("ran a,b,c,d in order", order == ["a","b","c","d"], order)
check("scheduler finished", sch.is_finished())

print("3) a crashing callback cannot hang or corrupt the batch")
plan, ctx, ids = make([T("a"), T("b")], [D("b","a")]); ex = ParallelExecutor()
ex.register_handler("a", lambda i: 1); ex.register_handler("b", lambda i: 2)
def bad_cb(task_id, result): raise RuntimeError("coordinator bug")
t0 = time.monotonic(); rep = ex.execute_tasks(task_ids=[ids["a"]], context=ctx, on_task_finished=bad_cb)
check("returned promptly", time.monotonic() - t0 < 2)
check("error surfaced in report, not swallowed", "coordinator bug" in rep.errors.get("__on_task_finished__", ""))
check("a still recorded as completed", rep.completed_task_ids == [ids["a"]])

print("4) callback returning an UNSAFE task (unmet prerequisite) is rejected safely")
plan, ctx, ids = make([T("a"), T("b"), T("c")], [D("c","b")]); ex = ParallelExecutor()
for n in ids: ex.register_handler(n, lambda i: 1)
rep = ex.execute_tasks(task_ids=[ids["a"]], context=ctx, on_task_finished=lambda t, r: [ids["c"]])
check("c (needs b) was NOT run", ids["c"] not in rep.results)
check("rejection recorded", "__on_task_finished__" in rep.errors and "prerequisites" in rep.errors["__on_task_finished__"])

print("5) a TIMEOUT also triggers the callback (so recovery can react)")
plan, ctx, ids = make([T("hang", constraints=ExecutionConstraints(timeout_ms=100))]); ex = ParallelExecutor()
ex.register_handler("hang", lambda i: i.cancel_event.wait(2.0)); seen = []
rep = ex.execute_tasks(task_ids=list(ids.values()), context=ctx, on_task_finished=lambda t, r: seen.append((t, r.status)) or [])
check("callback received TIMED_OUT result", seen == [(ids["hang"], TaskStatus.TIMED_OUT)], seen)

print("6) hung worker is replaced; streamed successors still run (max_workers=1)")
plan, ctx, ids = make([T("hang", constraints=ExecutionConstraints(timeout_ms=100)), T("next")], [D("next","hang", dependency_type=DependencyType.ORDER, required=False)])
ex = ParallelExecutor(config=ParallelExecutionConfig(max_workers=1))
ex.register_handler("hang", lambda i: time.sleep(1.5)); ex.register_handler("next", lambda i: "ran")
sch = AlphaScheduler(); sch.load_plan(plan)
def cb(task_id, result):
    (sch.mark_completed if result.success else sch.mark_failed)(task_id); return sch.schedule().dispatch_task_ids
t0 = time.monotonic(); rep = ex.execute_tasks(task_ids=sch.schedule().dispatch_task_ids, context=ctx, on_task_finished=cb); el = time.monotonic() - t0
check(f"no deadlock ({el:.2f}s)", el < 1.2)
check("hang timed out, soft-dependent 'next' still ran", rep.timed_out_task_ids == [ids["hang"]] and ids["next"] in rep.completed_task_ids)

print("7) fail_fast suppresses streaming")
plan, ctx, ids = make([T("boom"), T("later")], [D("later","boom", dependency_type=DependencyType.ORDER, required=False)])
ex = ParallelExecutor(config=ParallelExecutionConfig(fail_fast=True)); ex.register_handler("boom", lambda i: 1/0); ex.register_handler("later", lambda i: 1)
sch = AlphaScheduler(); sch.load_plan(plan)
rep = ex.execute_tasks(task_ids=sch.schedule().dispatch_task_ids, context=ctx, on_task_finished=cb if False else (lambda t, r: [ids["later"]]))
check("later never started after a fail_fast failure", ids["later"] not in rep.results)

print("8) RE-ADOPTION (retry): a stale late result from the abandoned attempt can NEVER overwrite the new attempt")
plan, ctx, ids = make([T("t", constraints=ExecutionConstraints(timeout_ms=100))]); tid = ids["t"]
ex = ParallelExecutor(config=ParallelExecutionConfig(max_workers=2)); attempts = []
def twofaced(inp):
    attempts.append(1)
    if len(attempts) == 1:
        time.sleep(0.45); return "STALE-from-attempt-1"      # ignores cancel; finishes while attempt 2 is still running
    time.sleep(0.70); return "FRESH-from-attempt-2"
ex.register_handler("t", twofaced)
def cb(task_id, result):
    if result.status == TaskStatus.TIMED_OUT and len(attempts) == 1:
        task = plan.tasks[task_id]
        ctx.timed_out_task_ids.discard(task_id); ctx.failed_task_ids.discard(task_id); ctx.active_task_ids.discard(task_id)
        task.status = TaskStatus.READY; task.constraints = ExecutionConstraints(timeout_ms=5000)
        return [task_id]                                       # retry immediately, same batch
    return []
t0 = time.monotonic(); rep = ex.execute_tasks(task_ids=[tid], context=ctx, on_task_finished=cb)
check("final result is the FRESH attempt's", rep.results[tid].output == "FRESH-from-attempt-2", rep.results[tid].output)
check("task counted once as completed, not also failed/timed-out", rep.completed_task_ids == [tid] and not rep.failed_task_ids and not rep.timed_out_task_ids, (rep.completed_task_ids, rep.failed_task_ids, rep.timed_out_task_ids))
check("context agrees: completed, not timed out", tid in ctx.completed_task_ids and tid not in ctx.timed_out_task_ids)
check("both attempts really ran", len(attempts) == 2)
check("task id listed once in dispatch order", rep.task_ids == [tid], rep.task_ids)

print("9) exception types are classified from the REAL exception, nothing invented")
from ALPHA.Parallel.parallel_executor import classify_exception
class ReadTimeout(Exception): pass          # same NAME as requests' exception, no import needed
class RequestsLikeConnectionError(Exception): pass
ConnectionError_ = type("ConnectionError", (Exception,), {})   # named like requests.exceptions.ConnectionError
cases = [(TimeoutError("x"), FailureType.TIMEOUT), (ReadTimeout("x"), FailureType.TIMEOUT), (ConnectionResetError("x"), FailureType.COMMUNICATION),
         (ConnectionError_("x"), FailureType.COMMUNICATION), (BrokenPipeError("x"), FailureType.COMMUNICATION), (MemoryError(), FailureType.RESOURCE),
         (ZeroDivisionError("x"), FailureType.EXECUTION), (ValueError("x"), FailureType.EXECUTION), (FileNotFoundError("x"), FailureType.EXECUTION), (RuntimeError("x"), FailureType.EXECUTION)]
for exc, want in cases:
    check(f"{type(exc).__name__} -> {want.value}", classify_exception(exc) == want, classify_exception(exc))

print(f"\nSTREAMING TESTS: {ok} passed, {fail} failed"); sys.exit(1 if fail else 0)
