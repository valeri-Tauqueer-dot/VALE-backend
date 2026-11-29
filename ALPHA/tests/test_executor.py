"""ALPHA engine test suite: executor. Run from anywhere: python ALPHA/tests/test_executor.py"""
import sys, os, time, threading
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from ALPHA.Core.execution_models import *
from ALPHA.Core.execution_context import ExecutionContext
from ALPHA.Planning import ExecutionPlanner, PlanningBlueprint, TaskSpecification, DependencySpecification
from ALPHA.Scheduling import AlphaScheduler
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
    ctx = ExecutionContext(request=ExecutionRequest(objective="t", requester="TEST", request_id=plan.request_id))
    ctx.attach_plan(plan); ctx.start()
    return plan, ctx, {t.name: t.task_id for t in plan.tasks.values()}

print("1) real concurrency: 3 tasks x 0.30s should take ~0.3s, not 0.9s")
plan, ctx, ids = make([T("a"), T("b"), T("c")])
ex = ParallelExecutor(config=ParallelExecutionConfig(max_workers=4))
def slow(inp): time.sleep(0.30); return f"done-{inp.task.name}"
for n in ids: ex.register_handler(n, slow)
t0 = time.monotonic(); rep = ex.execute_tasks(task_ids=list(ids.values()), context=ctx); el = time.monotonic() - t0
check("all 3 completed", sorted(rep.completed_task_ids) == sorted(ids.values()) and rep.success)
check(f"ran concurrently (elapsed {el:.2f}s < 0.7s)", el < 0.7)
check("outputs captured", {r.output for r in rep.results.values()} == {"done-a","done-b","done-c"})
check("context marks completed + no failures", set(ctx.completed_task_ids) == set(ids.values()) and not ctx.failures)
check("results are real ExecutionResults with COMPLETED + measured duration", all(r.status == TaskStatus.COMPLETED and r.duration_ms and r.duration_ms >= 250 for r in rep.results.values()))
check("worker threads named", all((r.worker_id or "").startswith("vale-alpha") for r in rep.results.values()))

print("2) handler exception -> honest FAILED; siblings unaffected")
plan, ctx, ids = make([T("good"), T("bad")])
ex = ParallelExecutor()
ex.register_handler("good", lambda i: "fine"); ex.register_handler("bad", lambda i: 1/0)
rep = ex.execute_tasks(task_ids=list(ids.values()), context=ctx)
check("good completed, bad failed", rep.completed_task_ids == [ids["good"]] and rep.failed_task_ids == [ids["bad"]])
check("failure recorded in context with EXECUTION type", len(ctx.failures) == 1 and ctx.failures[0].failure_type == FailureType.EXECUTION)
check("error text preserved", "ZeroDivisionError" in rep.errors[ids["bad"]])
check("report.success False", not rep.success and rep.partial_success)

print("3) NO handler -> explicit failure, never fabricated")
plan, ctx, ids = make([T("orphan", target="GHOST")])
rep = ExecutionResult  # noqa
ex = ParallelExecutor(); rep = ex.execute_tasks(task_ids=list(ids.values()), context=ctx)
r = rep.results[ids["orphan"]]
check("failed with VALIDATION + 'NOT executed'", (not r.success) and r.failure_type == FailureType.VALIDATION and "NOT executed" in r.error)
check("flagged unavailable", r.metadata.get("unavailable") is True)

print("4) result for the WRONG task is rejected")
plan, ctx, ids = make([T("a"), T("b")])
ex = ParallelExecutor()
ex.register_handler("a", lambda i: ExecutionResult(task_id=ids["b"], success=True, status=TaskStatus.COMPLETED, output="spoof"))
ex.register_handler("b", lambda i: "ok")
rep = ex.execute_tasks(task_ids=list(ids.values()), context=ctx)
check("spoofed result rejected as failure", ids["a"] in rep.failed_task_ids and "different task" in rep.errors[ids["a"]])
check("b unaffected", ids["b"] in rep.completed_task_ids)

print("5) TIMEOUT: hung handler abandoned promptly, batch returns")
plan, ctx, ids = make([T("hang", constraints=ExecutionConstraints(timeout_ms=150)), T("quick")])
ex = ParallelExecutor(); seen = {}
def hang(inp):
    seen["cancel_seen"] = inp.cancel_event.wait(3.0)   # cooperative: stops when told
    return "late"
ex.register_handler("hang", hang); ex.register_handler("quick", lambda i: "q")
t0 = time.monotonic(); rep = ex.execute_tasks(task_ids=list(ids.values()), context=ctx); el = time.monotonic() - t0
check(f"returned in {el:.2f}s (well under the 3s the handler wanted)", el < 1.5)
check("hang -> TIMED_OUT, quick -> completed", rep.timed_out_task_ids == [ids["hang"]] and rep.completed_task_ids == [ids["quick"]])
check("TIMED_OUT result carries TIMEOUT type + abandoned flag", rep.results[ids["hang"]].failure_type == FailureType.TIMEOUT and rep.results[ids["hang"]].metadata.get("abandoned"))
check("context: timed_out set, failure recorded", ids["hang"] in ctx.timed_out_task_ids and any(f.failure_type == FailureType.TIMEOUT and f.retryable for f in ctx.failures))
time.sleep(0.1); check("handler was cooperatively told to stop", seen.get("cancel_seen") is True)
check("report.success False because of timeout", not rep.success)

print("6) pool starvation: max_workers=1, first task hangs -> second STILL runs")
plan, ctx, ids = make([T("hang", constraints=ExecutionConstraints(timeout_ms=100)), T("after")])
ex = ParallelExecutor(config=ParallelExecutionConfig(max_workers=1))
ex.register_handler("hang", lambda i: time.sleep(2.0)); ex.register_handler("after", lambda i: "ran")
t0 = time.monotonic(); rep = ex.execute_tasks(task_ids=list(ids.values()), context=ctx); el = time.monotonic() - t0
check(f"no deadlock ({el:.2f}s)", el < 1.5)
check("queued task still executed", ids["after"] in rep.completed_task_ids)

print("7) fail_fast cancels not-yet-started tasks")
plan, ctx, ids = make([T("boom"), T("b"), T("c")])
ex = ParallelExecutor(config=ParallelExecutionConfig(max_workers=1, fail_fast=True))
ex.register_handler("boom", lambda i: 1/0); ex.register_handler("b", lambda i: "x"); ex.register_handler("c", lambda i: "x")
order = list(ids.values())  # boom first
rep = ex.execute_tasks(task_ids=order, context=ctx)
check("first failed, rest CANCELLED (never started)", rep.failed_task_ids == [ids["boom"]] and sorted(rep.cancelled_task_ids) == sorted([ids["b"], ids["c"]]))
check("context shows cancelled", set(ctx.cancelled_task_ids) == {ids["b"], ids["c"]})

print("8) TaskExecutionOutput(success=False) is a failure")
plan, ctx, ids = make([T("a")]); ex = ParallelExecutor()
ex.register_handler("a", lambda i: TaskExecutionOutput(task_id=i.task.task_id, success=False, error="downstream said no"))
rep = ex.execute_tasks(task_ids=list(ids.values()), context=ctx)
check("recorded as failed with message", rep.failed_task_ids and "downstream said no" in rep.errors[ids["a"]])

print("9) handler raising SystemExit cannot hang the batch")
plan, ctx, ids = make([T("a"), T("b")]); ex = ParallelExecutor()
def die(i): raise SystemExit(3)
ex.register_handler("a", die); ex.register_handler("b", lambda i: 1)
t0 = time.monotonic(); rep = ex.execute_tasks(task_ids=list(ids.values()), context=ctx)
check("batch returned; a failed (INTERNAL), b ok", time.monotonic() - t0 < 2 and rep.failed_task_ids == [ids["a"]] and rep.results[ids["a"]].failure_type == FailureType.INTERNAL and ids["b"] in rep.completed_task_ids)

print("10) handler resolution order + explicit-only mode")
plan, ctx, ids = make([T("n1", target="TGT", capability="CAP")]); tid = ids["n1"]
ex = ParallelExecutor(config=ParallelExecutionConfig(require_explicit_handlers=False))
calls = []
ex.set_default_handler(lambda i: calls.append("default") or "d")
ex.register_handler("CAP", lambda i: calls.append("capability") or "c")
ex.register_handler("TGT", lambda i: calls.append("target") or "t")
ex.register_handler("n1", lambda i: calls.append("name") or "n")
ex.register_handler(tid, lambda i: calls.append("id") or "i")
ex.execute_tasks(task_ids=[tid], context=ctx)
check("task_id handler wins", calls == ["id"], calls)
for key, expected in ((tid, "name"), ("n1", "target"), ("TGT", "capability"), ("CAP", "default")):
    ex.unregister_handler(key)
    plan, ctx, ids = make([T("n1", target="TGT", capability="CAP")]); calls.clear()
    ex.execute_tasks(task_ids=list(ids.values()), context=ctx)
    check(f"then {expected}", calls == [expected], calls)
ex2 = ParallelExecutor(config=ParallelExecutionConfig(require_explicit_handlers=True)); ex2.set_default_handler(lambda i: "should not run")
plan, ctx, ids = make([T("x")]); rep = ex2.execute_tasks(task_ids=list(ids.values()), context=ctx)
check("explicit-only mode refuses the default handler", rep.failed_task_ids == list(ids.values()))

print("11) dependency results are passed to dependents")
plan, ctx, ids = make([T("a"), T("b")], [D("b","a")]); ex = ParallelExecutor()
ex.register_handler("a", lambda i: 41); got = {}
ex.register_handler("b", lambda i: got.update(dep={k: v.output for k, v in i.dependency_results.items()}) or "b")
ex.execute_tasks(task_ids=[ids["a"]], context=ctx); ex.execute_tasks(task_ids=[ids["b"]], context=ctx)
check("b saw a's real output", got.get("dep") == {ids["a"]: 41}, got)

print("12) safety validation")
plan, ctx, ids = make([T("a"), T("b")], [D("b","a")]); ex = ParallelExecutor(); ex.register_handler("b", lambda i: 1)
for label, tids in (("unmet hard prerequisite", [ids["b"]]), ("duplicate ids", [ids["a"], ids["a"]]), ("unknown task", ["nope"])):
    try: ex.execute_tasks(task_ids=tids, context=ctx); check(f"{label} rejected", False)
    except UnsafeParallelExecutionError: check(f"{label} rejected", True)

print("13) async handler is refused, not silently ignored")
plan, ctx, ids = make([T("a")]); ex = ParallelExecutor()
async def co(i): return 1
ex.register_handler("a", co); rep = ex.execute_tasks(task_ids=list(ids.values()), context=ctx)
check("failed with explanation", rep.failed_task_ids and "async" in rep.errors[ids["a"]].lower())

print("14) worker cap honoured (max_workers=2, 6 tasks, never >2 concurrent)")
plan, ctx, ids = make([T(f"t{i}") for i in range(6)]); ex = ParallelExecutor(config=ParallelExecutionConfig(max_workers=2))
live = [0]; peak = [0]; lk = threading.Lock()
def tracked(i):
    with lk: live[0] += 1; peak[0] = max(peak[0], live[0])
    time.sleep(0.05)
    with lk: live[0] -= 1
    return 1
for n in ids: ex.register_handler(n, tracked)
rep = ex.execute_tasks(task_ids=list(ids.values()), context=ctx)
check(f"peak concurrency {peak[0]} <= 2 and all done", peak[0] <= 2 and len(rep.completed_task_ids) == 6)

print("15) scheduler + executor end-to-end on a diamond, wave by wave")
plan, ctx, ids = make([T("src"), T("l"), T("r"), T("sink")], [D("l","src"), D("r","src"), D("sink","l"), D("sink","r")])
sch = AlphaScheduler(); sch.load_plan(plan); ex = ParallelExecutor()
for n in ids: ex.register_handler(n, lambda i: i.task.name.upper())
waves = []
while not sch.is_finished():
    cyc = sch.schedule(); wave = cyc.dispatch_task_ids
    if not wave: break
    waves.append(sorted(plan.tasks[t].name for t in wave))
    rep = ex.execute(dispatch_batch=cyc.dispatch_batch, context=ctx)
    for t in rep.completed_task_ids: sch.mark_completed(t)
    for t in rep.failed_task_ids: sch.mark_failed(t)
check("waves == [src],[l,r],[sink]", waves == [["src"], ["l","r"], ["sink"]], waves)
check("all four completed in context", len(ctx.completed_task_ids) == 4)

print(f"\nEXECUTOR TESTS: {ok} passed, {fail} failed")
sys.exit(1 if fail else 0)
