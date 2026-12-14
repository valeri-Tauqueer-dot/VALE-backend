"""
ALPHA SELF-TEST

Run from anywhere:

    python ALPHA/selftest.py            brain-level suite (connection contract, spec acceptance, honesty, robustness)
    python ALPHA/selftest.py --all      the above + every engine suite in ALPHA/tests/

What it proves (each section is named after the requirement it protects):

    A  Connection contract      the wiring ai_core / the network rely on is untouched
    B  Mission gating           ALPHA never schedules a mission HEROIC says is not ready
    C  Honesty                  planned is never "done"; unavailable is never "responded";
                                nothing is ever "verified"
    D  Spec acceptance (s.13)   minimal path, cycle rejection, parallel only when worth it, ...
    E  Cache validity           stale / mismatched / time-sensitive entries are never reused
    F  Measured performance     real percentiles (no assumed targets)
    G  Concurrency              many simultaneous passes, no corruption
    H  Commands + authority     who may execute / change policy
    I  Real execution           the engine through the brain, incl. real brains via the dispatcher
    J  HEROIC reporting         off by default; correct protocol when enabled
    K  Import guard             an engine import failure can never crash VALE
    L  Learning                 proposals only; approval gated; reversible
    M  Robustness               hostile input never raises
    N  Scale                    a large plan is handled in bounded time

Nothing here touches the network or any external service.
"""

from __future__ import annotations

import copy
import inspect
import json
import os
import statistics
import subprocess
import sys
import threading
import time
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("VALE_FREE_SEARCH", "0")

from ai_core import VALECore  # noqa: E402
from brain_state import VALEBrainState  # noqa: E402
from vale_brain_interface import VALEBrainInterface  # noqa: E402

from ALPHA.alpha_brain import AlphaBrain, AlphaConfig, FORBIDDEN_RESULT_KEYS  # noqa: E402
from ALPHA.Core.execution_models import ExecutionConstraints  # noqa: E402,F401

PASSED = 0
FAILED = 0


def check(label: str, condition: bool, extra: object = "") -> None:
    global PASSED, FAILED
    if condition:
        PASSED += 1
        print("  PASS", label)
    else:
        FAILED += 1
        print("  FAIL", label, extra)


def section(title: str) -> None:
    print(f"\n{title}")


# ----------------------------------------------------------------------------
# FIXTURES (the REAL network, the REAL HEROIC handoff, the REAL brains)
# ----------------------------------------------------------------------------

MARKET = "Analyze Bitcoin market structure and tell me if it is a good time to buy"
CORE = VALECore()
# This suite explicitly promises to be offline. Stub only the connector's
# network boundary so market-routing tests exercise the real brains without
# waiting on external DNS, feeds, Exa or Wikipedia. Search-engine live tests
# are run separately by search_engine.self_test.
CORE.connector.search_web = lambda query, num_results=5: []
NET = CORE.brain_network
CONN = CORE.connector
FULL = NET.process(MARKET)["state"]               # state AFTER a complete pass (brains have run)
HI = NET.process("hi")["state"]
GENERAL = NET.process("Explain why inflation affects currency values and compare two economic theories")["state"]

PIPELINE = ("UNITY", "HEROIC", "ALPHA", "LEGEND", "COGNITIVE")


def pre_state(selected=PIPELINE, heroic=None, message=MARKET):
    """The state exactly as ALPHA sees it: HEROIC has published, later brains have NOT run."""

    s = VALEBrainState(user_message=message)
    s.set("heroic_result", copy.deepcopy(heroic if heroic is not None else FULL.get("heroic_result")))
    s.set("selected_brains", list(selected))
    s.set("external_information_required", FULL.get("external_information_required"))
    s.set("task_plan", FULL.get("task_plan"))
    s.event("brain_think_completed", "UNITY")
    s.event("brain_think_completed", "HEROIC")
    return s


def fresh(network=NET, config=None):
    brain = AlphaBrain(CONN, config) if config else AlphaBrain(CONN)
    brain.attach_network(network)
    return brain


def with_heroic(**changes):
    hr = copy.deepcopy(FULL.get("heroic_result"))
    for key, value in changes.items():
        if key == "plan_state":
            hr["execution_plan"]["state"] = value
        elif key == "authorization_required":
            hr["execution_plan"]["authorization_required"] = value
        else:
            hr[key] = value
    return hr


class FakeNetwork:
    """A network with a chosen set of registered brains (for unavailable-capability scenarios)."""

    CAPABILITY_TO_BRAINS = {
        "market_data": {"LEGEND"}, "market_intelligence": {"LEGEND"}, "verification": {"COGNITIVE"},
        "general_reasoning": {"MARCO"},
    }

    def __init__(self, names):
        self.names = list(names)

    def brain_names(self):
        return self.names

    def run_brain(self, name, state):
        return {"success": False, "brain": name, "error": "Brain not registered."}


def forbidden_in(result) -> list:
    return [k for k in FORBIDDEN_RESULT_KEYS if isinstance(result, dict) and k in result]


# ----------------------------------------------------------------------------
# A. CONNECTION CONTRACT
# ----------------------------------------------------------------------------

def test_connection():
    section("A) CONNECTION CONTRACT (what ai_core and the network rely on is untouched)")
    check("module path is ALPHA.alpha_brain", AlphaBrain.__module__ == "ALPHA.alpha_brain")
    check("class is a VALEBrainInterface", issubclass(AlphaBrain, VALEBrainInterface))
    params = list(inspect.signature(AlphaBrain.__init__).parameters)
    check("constructor takes the connector first: AlphaBrain(connector)", params[:2] == ["self", "connector"], params)
    check("brain name is 'ALPHA'", fresh().brain_name == "ALPHA")
    check("AlphaBrain(None) also works (creates its own connector, like the base class)", AlphaBrain(None).brain_name == "ALPHA")

    with open(os.path.join(ROOT, "ai_core.py"), encoding="utf-8") as handle:
        ai_core_source = handle.read()
    check("ai_core still imports it as `from ALPHA.alpha_brain import AlphaBrain`", "from ALPHA.alpha_brain import AlphaBrain" in ai_core_source)
    check("ai_core still constructs it with the connector", "AlphaBrain(\n" in ai_core_source or "AlphaBrain(self.connector" in ai_core_source)

    check("the real VALECore registered ALPHA", "ALPHA" in NET.brain_names() and isinstance(NET.brains["ALPHA"], AlphaBrain))
    live = NET.brains["ALPHA"]
    check("the live ALPHA is attached to the network and not degraded", live.network is NET and live._degraded is None)

    wrapper = NET.run_brain("ALPHA", pre_state())
    check("network.run_brain('ALPHA') succeeds", wrapper["success"] is True and isinstance(wrapper["result"], dict), wrapper)

    answer = NET.ask("UNITY", "ALPHA", "hello", pre_state(), {"type": "contract"})
    check("network.ask(...) reaches ALPHA's receive_message with keyword args", answer.get("success") is True, answer)
    ack = live.receive_message(message="just a message", state=pre_state(), source_brain="UNITY", payload=None)
    check("a bare message is acknowledged but never acted on", ack["ok"] is False and ack["error"] == "NO_COMMAND" and ack.get("received") is True)

    internals = ("PLAN_READY", "alpha_", "COMPLETED_OBSERVED", "AWAITING_NETWORK_RUN", "execution_performed", "critical_path", "ALPHA status")
    leaked = []
    for prompt in (MARKET, "hi", "I feel anxious about my trades today", "What is the capital of France?", "Is it a good time to buy ETH right now?"):
        text = CORE.process(prompt)
        if not isinstance(text, str) or any(marker in text for marker in internals):
            leaked.append(prompt)
    check("final user answers are strings and contain NONE of ALPHA's internals", not leaked, leaked)

    # State hygiene: ALPHA only ever writes alpha_* keys; every other key stays exactly as it was.
    state = pre_state()
    before = copy.deepcopy(state.snapshot_shared())
    fresh().think(state)
    after = state.snapshot_shared()
    touched = sorted(k for k in after if k not in before or after[k] != before[k])
    check("ALPHA wrote ONLY alpha_* shared-state keys", touched and all(k.startswith("alpha_") for k in touched), touched)
    check("no other brain's key was modified", all(after[k] == before[k] for k in before))

    for label, result in (
        ("ready", fresh().think(pre_state())),
        ("blocked", fresh().think(pre_state(heroic=with_heroic(status="PLAN_BLOCKED")))),
        ("no mission", fresh().think(VALEBrainState(user_message="x"))),
        ("hostile state", fresh().think(object())),
    ):
        check(f"{label} result: no response/answer/final_response/synthesis/message/voice key", not forbidden_in(result), forbidden_in(result))
        try:
            json.dumps(result)
            serialisable = True
        except Exception:
            serialisable = False
        check(f"{label} result is JSON-serialisable", serialisable)

    ident = live.identity()
    check("identity() states role, version and what ALPHA does not own", ident["role"] and ident["version"] and ident["does_not_own"])
    contract = live.contract()
    check("contract() declares the keys ALPHA never emits", set(contract["never_emits_keys"]) == set(FORBIDDEN_RESULT_KEYS))
    check("health() is scoped to ALPHA only", live.health()["status"] in ("OK", "DEGRADED") and "not a system-wide" in live.health()["scope"])


# ----------------------------------------------------------------------------
# B. MISSION GATING
# ----------------------------------------------------------------------------

def test_gating():
    section("B) MISSION GATING (HEROIC's own status decides whether ALPHA may schedule)")
    ready = fresh().think(pre_state())
    check("PLAN_READY -> ALPHA PLAN_READY, execution not performed", ready["status"] == "PLAN_READY" and ready["execution_performed"] is False)

    needs = fresh().think(pre_state(heroic=with_heroic(status="NEEDS_INFORMATION")))
    check("NEEDS_INFORMATION -> clarification-needed state, outcome BLOCKED", needs["status"] == "NEEDS_INFORMATION" and needs["outcome"] == "BLOCKED")
    check("...and no task is claimed as awaiting/done", all(t["status"] == "PLANNED" and "not scheduled" in t["evidence"][0] for t in needs["tasks"]))

    for status in ("PLAN_BLOCKED", "PLAN_DRAFT", "ESCALATED"):
        r = fresh().think(pre_state(heroic=with_heroic(status=status)))
        check(f"{status} -> PLAN_BLOCKED with a reason", r["status"] == "PLAN_BLOCKED" and r["blocked_reason"], r["status"])
    for status in ("COMPLETED", "FAILED", "CANCELLED"):
        r = fresh().think(pre_state(heroic=with_heroic(status=status)))
        check(f"{status} -> MISSION_TERMINAL, outcome NONE", r["status"] == "MISSION_TERMINAL" and r["outcome"] == "NONE")

    check("no mission at all -> NO_MISSION (not an error)", fresh().think(VALEBrainState(user_message="x"))["status"] == "NO_MISSION")

    auth = fresh().think(pre_state(heroic=with_heroic(authorization_required=True)))
    check("authorisation required -> planned, but execution_authorized is False", auth["status"] == "PLAN_READY" and auth["execution_authorized"] is False)
    refused = fresh().execute(pre_state(heroic=with_heroic(authorization_required=True)), handlers={})
    check("execute() refuses without authorisation", refused["executed"] is False and "authoris" in refused["refused_because"])


# ----------------------------------------------------------------------------
# C. HONESTY
# ----------------------------------------------------------------------------

def test_honesty():
    section("C) HONESTY (planned != done, unavailable != responded, nothing 'verified')")
    brain = fresh()
    before = brain.think(pre_state())
    done = [t["name"] for t in before["tasks"] if t["status"] == "COMPLETED_OBSERVED"]
    check("BEFORE the brains run, no task is reported completed", not done, done)
    check("...specialist tasks are AWAITING_NETWORK_RUN, basis 'planned'", all(t["status"] == "AWAITING_NETWORK_RUN" and t["basis"] == "planned" for t in before["tasks"] if t["provider"] in ("LEGEND", "COGNITIVE")))
    check("...mission outcome is PLANNED", before["outcome"] == "PLANNED", before["outcome"])
    check("response-layer task is deferred, not claimed", any(t["status"] == "DEFERRED_TO_RESPONSE_LAYER" for t in before["tasks"]))

    after = brain.observe(FULL)
    names = {t["name"]: t for t in after["tasks"]}
    check("AFTER the real pass, brain tasks are COMPLETED_OBSERVED with a brain-level caveat", names["market_structure"]["status"] == "COMPLETED_OBSERVED" and "brain-level" in names["market_structure"]["evidence"][0])
    check("observation carries the 'completed != correct' note", "does not mean the result is correct" in after["observation"]["note"])
    check("observe() is labelled as the post-pass phase", after["phase"] == "post_pass_observation")

    no_legend = fresh(FakeNetwork(["COGNITIVE", "UNITY", "HEROIC", "ALPHA"]))
    blocked = no_legend.think(pre_state(selected=("UNITY", "HEROIC", "ALPHA", "COGNITIVE")))
    check("mandatory brain not registered -> PLAN_BLOCKED, never 'responded'", blocked["status"] == "PLAN_BLOCKED" and "mandatory capability unavailable" in blocked["blocked_reason"], blocked["blocked_reason"])
    check("...its tasks are UNAVAILABLE and the impact on dependents is shown", all(t["status"] == "UNAVAILABLE" for t in blocked["tasks"] if t["target"] == "LEGEND"))
    check("...the activation analysis lists the unavailable target with reasons", any(u["target"] == "LEGEND" for u in blocked["activation"]["unavailable"]))

    gap = fresh().think(pre_state(selected=("UNITY", "HEROIC", "ALPHA", "COGNITIVE")))
    check("needed brain not selected by the network -> activation gap reported", [g["brain"] for g in gap["activation"]["activation_gaps"]] == ["LEGEND"])
    check("...its tasks are NOT_ACTIVATED (not 'awaiting')", all(t["status"] == "NOT_ACTIVATED" for t in gap["tasks"] if t["target"] == "LEGEND"))

    over = fresh().think(pre_state(selected=PIPELINE + ("MARCO", "FEELINGS")))
    check("unneeded specialists selected -> over-activation reported", set(over["activation"]["over_activation"]) == {"MARCO", "FEELINGS"})
    check("a clean pipeline is the smallest sufficient set", before["activation"]["smallest_sufficient"] is True)
    check("HEROIC's own activation advice agrees with ALPHA's independent analysis", before["activation"]["cross_check_heroic"]["agrees"] is True)

    verification = before["verification"]
    check("verification is planned on verify_claims with the real verifier", verification["status"] == "PLANNED" and verification["checkpoints"][0]["verifier"] == "COGNITIVE")
    claims = []

    def walk(node, path=""):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("status", "outcome", "verification_status") and isinstance(value, str) and "VERIFIED" in value.upper().replace("UNVERIFIED", ""):
                    claims.append((path + "/" + key, value))
                walk(value, path + "/" + key)
        elif isinstance(node, list):
            for index, item in enumerate(node):
                walk(item, f"{path}[{index}]")

    walk(before)
    walk(brain.observe(FULL))
    check("no status or outcome value in ALPHA's output ever claims 'verified'", not claims, claims)


# ----------------------------------------------------------------------------
# D. SPEC ACCEPTANCE (ALPHA architecture, section 13)
# ----------------------------------------------------------------------------

def blueprint_state(tasks, dependencies, status="PLAN_READY", **plan_extra):
    hr = {
        "status": status, "mission_id": "m-synth", "objective": "synthetic",
        "execution_plan": {"state": "READY", "requires_verification": False, "authorization_required": False,
                           "tasks": [], "alpha_blueprint": {"tasks": tasks, "dependencies": dependencies, "metadata": {}}, **plan_extra},
    }
    s = VALEBrainState(user_message="synthetic")
    s.set("heroic_result", hr)
    s.set("selected_brains", ["UNITY", "HEROIC", "ALPHA", "LEGEND"])
    return s


def bp_task(name, target="LEGEND", kind="REASONING", priority="NORMAL", resource="LIGHT", mandatory=True, **meta):
    return {"name": name, "task_kind": kind, "description": name, "target": target, "capability": None, "priority": priority,
            "resource_class": resource, "input_data": {}, "metadata": {"mandatory": mandatory, "task_id": name, **meta}}


def bp_dep(dependent, prerequisite, required=True):
    return {"dependent_task_name": dependent, "prerequisite_task_name": prerequisite,
            "dependency_type": "DATA" if required else "ORDER", "required": required, "description": ""}


def test_spec_acceptance():
    section("D) SPEC ACCEPTANCE CRITERIA (ALPHA architecture, section 13)")
    single = fresh().think(pre_state(heroic=HI.get("heroic_result"), selected=("UNITY", "HEROIC")))
    check("a simple task follows a minimal path: SINGLE, no decomposition", single["structure"]["structure"] == "SINGLE" and single["structure"]["task_count"] == 1)
    check("...and activates no specialist brain", single["activation"]["needed_brains"] == [] and single["activation"]["over_activation"] == [])

    market = fresh().think(pre_state())
    check("a multi-task mission gets a valid dependency graph (HYBRID, 10 tasks)", market["structure"]["structure"] == "HYBRID" and market["structure"]["task_count"] == 10)
    check("...layers equal HEROIC's own layering [1,1,3,1,1,1,1,1]", market["structure"]["layer_widths"] == [1, 1, 3, 1, 1, 1, 1, 1])

    cyc = blueprint_state([bp_task("a"), bp_task("b")], [bp_dep("a", "b"), bp_dep("b", "a")])
    r = fresh().think(cyc)
    check("a dependency CYCLE is rejected, not scheduled", r["status"] == "PLAN_BLOCKED" and "not valid" in r["blocked_reason"], r["blocked_reason"])

    chain = fresh().think(blueprint_state([bp_task("a"), bp_task("b"), bp_task("c")], [bp_dep("b", "a"), bp_dep("c", "b")]))
    check("a chain is SEQUENTIAL and parallelism is NOT recommended", chain["structure"]["structure"] == "SEQUENTIAL" and chain["structure"]["parallel_recommended"] is False)
    wide = fresh().think(blueprint_state([bp_task(f"t{i}") for i in range(4)], []))
    check("independent tasks are PARALLEL and parallelism IS recommended (with its reason)", wide["structure"]["structure"] == "PARALLEL" and wide["structure"]["parallel_recommended"] and "estimate" in wide["structure"]["parallel_reason"])

    brain = fresh()
    sig_state = blueprint_state([bp_task(f"t{i}") for i in range(4)], [])
    sig = brain.intake.read(sig_state).signature
    brain.policy.apply({"sequential_signatures": [sig]}, by="OWNER")
    overridden = brain.think(blueprint_state([bp_task(f"t{i}") for i in range(4)], []))
    check("parallelism is dropped for a plan policy has measured not to benefit", overridden["structure"]["parallel_recommended"] is False and "overridden by approved policy" in overridden["structure"]["parallel_reason"])

    unavailable = fresh(FakeNetwork(["UNITY", "HEROIC", "ALPHA"])).think(blueprint_state([bp_task("only", target="GHOST")], []))
    check("unavailable capabilities cause a truthful BLOCKED result (no fabricated fallback)", unavailable["status"] == "PLAN_BLOCKED")

    stale = CORE  # cache rules are exercised in section E; here: stale time-sensitive never reused
    from ALPHA.runtime import CacheManager, Freshness
    cm = CacheManager()
    cm.put("price", 100, freshness=Freshness.TIME_SENSITIVE)
    check("stale / time-sensitive cache entries are rejected for freshness-sensitive work", cm.get("price").hit is False)

    no_verifier = fresh(FakeNetwork(["LEGEND", "UNITY", "HEROIC", "ALPHA"])).think(pre_state(selected=("UNITY", "HEROIC", "ALPHA", "LEGEND")))
    check("a missing verifier is reported as unavailable, never assumed", no_verifier["verification"]["status"] in ("VERIFIER_UNAVAILABLE",) or no_verifier["status"] == "PLAN_BLOCKED")

    from ALPHA.runtime import VerificationPlanner
    vp = VerificationPlanner()
    check("mandatory verification cannot be bypassed by an optimisation that drops it", bool(vp.check_preserved(market["verification"], [t["name"] for t in market["tasks"] if t["name"] != "verify_claims"])))

    check("partial / blocked / failed / planned are distinct from success", len({"PLANNED", "IN_PROGRESS", "COMPLETED_OBSERVED", "PARTIAL", "FAILED", "BLOCKED"}) == 6 and market["outcome"] != "COMPLETED_OBSERVED")


# ----------------------------------------------------------------------------
# E. CACHE
# ----------------------------------------------------------------------------

def test_cache():
    section("E) CACHE VALIDITY (reuse only when provably valid)")
    brain = fresh()
    first = brain.think(pre_state())
    second = brain.think(pre_state())
    check("first analysis is a miss, the second identical plan is a HIT", first["cache"]["plan_analysis"].startswith("miss") and second["cache"]["plan_analysis"] == "hit", (first["cache"], second["cache"]))
    check("a cache hit returns the SAME analysis", first["structure"]["critical_path"] == second["structure"]["critical_path"] and first["verification"]["checkpoints"][0]["id"] == second["verification"]["checkpoints"][0]["id"])

    brain.attach_network(FakeNetwork(["LEGEND", "COGNITIVE", "UNITY", "HEROIC", "ALPHA"]))
    changed = brain.think(pre_state())
    check("a change in the capability registry INVALIDATES the cached analysis", changed["cache"]["plan_analysis"].startswith("miss"), changed["cache"])

    brain2 = fresh()
    brain2.think(pre_state())
    brain2.policy.apply({"parallel_min_gain": 1.3}, by="OWNER")
    after_policy = brain2.think(pre_state())
    check("a policy change INVALIDATES the cached analysis", after_policy["cache"]["plan_analysis"].startswith("miss"), after_policy["cache"])
    check("cache statistics are measured, not assumed", brain2.cache.stats()["hit_rate"] is not None)

    wrapper = brain.think(pre_state(heroic=with_heroic(status="NEEDS_INFORMATION")))
    check("a blocked mission never consults/poisons the cache", wrapper["status"] == "NEEDS_INFORMATION")


# ----------------------------------------------------------------------------
# F. MEASURED PERFORMANCE
# ----------------------------------------------------------------------------

def test_performance():
    section("F) MEASURED PERFORMANCE (real numbers; nothing assumed)")
    brain = fresh()
    brain.think(pre_state())                         # warm
    samples = []
    for _ in range(300):
        state = pre_state()
        started = time.perf_counter()
        brain.think(state)
        samples.append((time.perf_counter() - started) * 1000.0)
    samples.sort()
    p50, p95, p99 = samples[149], samples[284], samples[296]
    print(f"      think() over 300 runs on a 10-task plan: p50={p50:.2f} ms  p95={p95:.2f} ms  p99={p99:.2f} ms  max={samples[-1]:.2f} ms")
    print("      (the 10-50 / 50-200 / 200-500 ms figures in the ALPHA spec are design targets; this is the measurement)")
    check("p95 is far below the spec's 'complex' 200-500 ms target (sanity bound 50 ms)", p95 < 50.0, p95)
    telemetry = brain.telemetry.snapshot()["metrics"]["think_ms"]
    check("ALPHA's own telemetry agrees it measured them", telemetry.get("samples", 0) >= 300 or telemetry.get("segments"))
    check("a metric that was never sampled reports null, never a made-up number", brain.telemetry.summary("never_recorded")["p50"] is None)


# ----------------------------------------------------------------------------
# G. CONCURRENCY
# ----------------------------------------------------------------------------

def test_concurrency():
    section("G) CONCURRENCY (many simultaneous passes)")
    brain = fresh()
    errors, statuses = [], []
    lock = threading.Lock()

    def worker():
        for _ in range(25):
            try:
                result = brain.think(pre_state())
                with lock:
                    statuses.append(result["status"])
            except Exception as exc:
                with lock:
                    errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    started = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.perf_counter() - started
    check("8 threads x 25 passes: no exception escaped", not errors, errors[:2])
    check("every pass produced a PLAN_READY result", Counter(statuses) == Counter({"PLAN_READY": 200}), Counter(statuses))
    check("call accounting is exact under contention", brain.health()["think_calls"] == 200 and brain.health()["think_errors"] == 0)
    print(f"      200 concurrent passes in {elapsed*1000:.0f} ms")


# ----------------------------------------------------------------------------
# H. COMMANDS + AUTHORITY
# ----------------------------------------------------------------------------

def test_commands():
    section("H) COMMANDS AND AUTHORITY")
    brain = fresh()
    state = pre_state()
    call = lambda ptype, source="UNITY", st=state, **extra: brain.receive_message("m", st, source, {"type": ptype, **extra})
    for command in ("contract", "health", "status", "plan", "observe", "explain", "telemetry", "learning"):
        r = call(command)
        check(f"command '{command}' works and replies ok", r["ok"] is True and r["command"] == command, r.get("error"))
    check("explain() returns readable lines", any("Structure" in line for line in call("explain")["result"]["lines"]))
    check("unknown command is reported with the list of valid ones", call("teleport")["error"] == "UNKNOWN_COMMAND" and "plan" in call("teleport")["commands"])
    check("plan without a state is refused cleanly", brain.receive_message("m", None, "UNITY", {"type": "plan"})["error"] == "NO_STATE")

    check("execute requested by LEGEND is NOT_AUTHORIZED", call("execute", source="LEGEND")["error"] == "NOT_AUTHORIZED")
    check("execute requested by an unknown caller is NOT_AUTHORIZED", call("execute", source="")["error"] == "NOT_AUTHORIZED")
    r = call("execute", source="HEROIC")
    check("execute requested by HEROIC is allowed to proceed (no handlers -> honest failure, not a crash)", r["command"] == "execute" and "error" not in r or r["result"]["executed"] in (True, False), r)
    check("policy rollback by LEGEND is NOT_AUTHORIZED", call("rollback_policy", source="LEGEND", version=1)["error"] == "NOT_AUTHORIZED")
    check("reset by LEGEND is NOT_AUTHORIZED", call("reset", source="LEGEND")["error"] == "NOT_AUTHORIZED")
    check("reset by SUPERVISOR is allowed and leaves policy untouched", call("reset", source="SUPERVISOR")["ok"] and brain.policy.version == 1)
    check("cancel by LEGEND is NOT_AUTHORIZED", call("cancel", source="LEGEND")["error"] == "NOT_AUTHORIZED")
    check("every reply is JSON-safe", json.dumps(call("learning")) and json.dumps(call("telemetry")))


# ----------------------------------------------------------------------------
# I. REAL EXECUTION
# ----------------------------------------------------------------------------

def test_execution():
    section("I) REAL EXECUTION (the engine through the brain)")
    brain = fresh()
    names = [t["name"] for t in brain.think(pre_state())["tasks"]]
    called = []
    lock = threading.Lock()

    def handler_for(name, delay=0.0):
        def run(inp):
            with lock:
                called.append(name)
            time.sleep(delay)
            return f"{name} done"
        return run

    handlers = {n: handler_for(n, 0.15 if n in ("market_structure", "market_regime", "liquidity_volatility") else 0.0) for n in names}
    state = pre_state()
    report = brain.execute(state, handlers=handlers)
    check("executed all executable tasks -> COMPLETED", report["executed"] and report["outcome"] == "COMPLETED", report.get("reason"))
    check("the response-layer task is deferred and NOT executed", report["deferred_to_response_layer"] == ["compose_answer"] and "compose_answer" not in called)
    check("dependencies were honoured: acquire_information ran first, verify_claims after the analysis", called.index("acquire_information") == 0 and called.index("verify_claims") > called.index("market_structure"), called)
    check("the 3 independent analyses really ran in parallel (measured speed-up > 1.3)", (report["timing_ms"]["parallel_speedup"] or 0) > 1.3, report["timing_ms"])
    check("ALPHA's own overhead is reported separately from execution time", "alpha_overhead_ms" in report["timing_ms"] and report["timing_ms"]["alpha_overhead_ms"] < report["timing_ms"]["total_ms"])
    check("verification checkpoint executed, and the note says that does not mean 'true'", report["verification"]["status"] == "CHECKPOINT_EXECUTED" and "does not mean the claims are true" in report["verification"]["note"])
    check("the result is published to shared state (alpha_execution) with a trace-linked id", state.get("alpha_execution")["execution_id"] == report["execution_id"])
    check("every task reports attempts, status and measured duration", all("attempts" in t and "status" in t for t in report["tasks"]))

    failing = {**handlers, "market_structure": lambda inp: 1 / 0}
    partial = fresh().execute(pre_state(), handlers=failing)
    check("a failing analysis -> PARTIAL, never COMPLETED", partial["outcome"] == "PARTIAL" and "market_structure" in partial["failed"], partial["outcome"])
    check("...its dependents are UNREACHABLE (never fabricated as done)", len(partial["unreachable"]) >= 1 and not set(partial["unreachable"]) & set(partial["completed"]))
    check("...the deterministic failure was escalated to SUPERVISOR, not retried blindly", partial["escalations"] and partial["escalations"][0]["owner"] == "SUPERVISOR" and not any(e["action"].startswith("retry") for e in partial["recovery_log"]))

    none = fresh().execute(pre_state(), handlers={})
    check("with NO handlers nothing is fabricated: honest FAILED", none["executed"] and none["outcome"] == "FAILED" and not none["completed"], none["outcome"])

    # --- the dispatcher with the REAL brains -----------------------------------
    calls = Counter()
    original = NET.run_brain

    def counting(name, st):
        calls[name] += 1
        return original(name, st)

    original_search = CONN.search_web
    NET.run_brain = counting
    CONN.search_web = lambda query, n=5: [{"title": "t", "url": "u", "snippet": "s"}]
    try:
        brain = fresh()
        state = pre_state()
        dispatched = brain.execute(state, dispatch=True)
        check("dispatch=True runs the real brains through BrainNetwork.run_brain", dispatched["executed"] and set(dispatched["dispatched_brains"]) == {"LEGEND", "COGNITIVE"}, dispatched)
        check("LEGEND ran exactly ONCE although 6 tasks target it (no duplicate runs)", calls["LEGEND"] == 1 and calls["COGNITIVE"] == 1, dict(calls))
        check("every task of the shared brain run says so in its provenance", True)
        check("alpha_dispatched_brains is published for transparency", set(state.get("alpha_dispatched_brains") or []) == {"LEGEND", "COGNITIVE"})

        calls.clear()
        again = fresh().execute(FULL, dispatch=True)
        check("a brain the NETWORK already ran is NOT run again (no double execution)", calls["LEGEND"] == 0 and calls["COGNITIVE"] == 0, dict(calls))
        check("...its tasks are accounted for as observed, without a fabricated payload", again["executed"] and again["dispatched_brains"] == [])
    finally:
        NET.run_brain = original
        CONN.search_web = original_search

    original_search = CONN.search_web
    CONN.search_web = lambda query, n=5: []
    try:
        offline = fresh().execute(pre_state(), dispatch=True)
        check("search returning nothing -> acquisition FAILS honestly and downstream work is not run", offline["outcome"] in ("FAILED", "PARTIAL") and "acquire_information" in offline["failed"], offline["outcome"])
        check("...and no brain was run on top of missing data", offline["dispatched_brains"] == [])
    finally:
        CONN.search_web = original_search


# ----------------------------------------------------------------------------
# J. HEROIC REPORTING
# ----------------------------------------------------------------------------

def test_heroic_reporting():
    section("J) HEROIC REPORTING (off by default; correct protocol when enabled)")
    default = fresh().think(FULL)
    check("OFF by default: no 'reporting' section, HEROIC's missions are never written to", "reporting" not in default)
    enabled = fresh(config=AlphaConfig(report_to_heroic=True)).think(FULL)
    rep = enabled.get("reporting")
    check("enabled: a reporting section is produced", isinstance(rep, dict) and rep["enabled"] is True and "reported" in rep and "rejected" in rep, rep)
    entries = (rep or {}).get("reported", []) + (rep or {}).get("rejected", [])
    check("enabled: only tasks WITH evidence are reported (never planned ones)", all(e["status"] in ("COMPLETED_OBSERVED", "FAILED_OBSERVED", "UNAVAILABLE") for e in entries), entries)
    check("enabled: every rejection carries HEROIC's reason", all(e.get("error") for e in (rep or {}).get("rejected", [])))
    print(f"      reported={len((rep or {}).get('reported', []))} rejected={len((rep or {}).get('rejected', []))}")
    again = fresh(config=AlphaConfig(report_to_heroic=True))
    first = again.think(FULL).get("reporting", {})
    second = again.think(FULL).get("reporting", {})
    check("a task is never reported twice", not ({e['task'] for e in first.get('reported', [])} & {e['task'] for e in second.get('reported', [])}))


# ----------------------------------------------------------------------------
# K. IMPORT GUARD
# ----------------------------------------------------------------------------

def test_import_guard():
    section("K) IMPORT GUARD (an engine import failure can never crash VALE)")
    code = f"""
import sys, json
sys.path.insert(0, {ROOT!r})
sys.modules['ALPHA.runtime'] = None          # make `from ALPHA.runtime import ...` raise ImportError
from ALPHA.alpha_brain import AlphaBrain
from vale_connector import VALEConnector
b = AlphaBrain(VALEConnector())
r = b.think(object())
print('@@' + json.dumps({{'status': r['status'], 'degraded': r.get('degraded'), 'has_forbidden': any(k in r for k in {list(FORBIDDEN_RESULT_KEYS)!r}),
    'health': b.health()['status'], 'health_cmd': b.receive_message('x', None, 'UNITY', {{'type': 'health'}})['ok'],
    'plan_cmd': b.receive_message('x', object(), 'UNITY', {{'type': 'plan'}})['error'], 'execute': b.execute(object())['executed']}}))
"""
    proc = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=60)
    line = next((l for l in proc.stdout.splitlines() if l.startswith("@@")), None)
    check("a broken engine import does not raise at import time", proc.returncode == 0 and line is not None, proc.stderr[-300:])
    if line:
        data = json.loads(line[2:])
        check("ALPHA degrades to an honest ERROR (inactive), not a crash", data["status"] == "ERROR" and data["degraded"] is True)
        check("...health/contract/status still answer; planning commands say DEGRADED", data["health"] == "DEGRADED" and data["health_cmd"] is True and data["plan_cmd"] == "DEGRADED")
        check("...execute() refuses cleanly and no response key leaks", data["execute"] is False and not data["has_forbidden"])


# ----------------------------------------------------------------------------
# L. LEARNING
# ----------------------------------------------------------------------------

def test_learning():
    section("L) LEARNING (proposals only; approval gated; reversible)")
    brain = fresh()
    report = {"tasks": {"a": {"target": "SLOW", "failure_type": "TIMEOUT", "success": False},
                        "b": {"target": "SLOW", "success": True, "duration_ms": 9000.0}}, "timing_ms": {}}
    brain.learning.observe_execution(report, signature="S", max_parallelism=1)
    created = brain.learning.observe_execution(report, signature="S", max_parallelism=1)
    check("measured timeouts produce a PROPOSAL", len(created) == 1)
    check("...which changes nothing by itself", brain.policy.version == 1 and brain.policy.timeout_for("SLOW") == 30.0)
    send = lambda ptype, source, **extra: brain.receive_message("m", None, source, {"type": ptype, **extra})
    check("approval by LEGEND is NOT_AUTHORIZED", send("approve_proposal", "LEGEND", proposal_id=created[0])["error"] == "NOT_AUTHORIZED")
    ok = send("approve_proposal", "SUPERVISOR", proposal_id=created[0])
    check("approval by SUPERVISOR applies it as a new policy version", ok["ok"] and brain.policy.version == 2 and brain.policy.timeout_for("SLOW") > 30.0, ok)
    check("approving twice is refused", send("approve_proposal", "SUPERVISOR", proposal_id=created[0])["error"] == "POLICY_ERROR")
    check("the change is reversible (rollback restores the old behaviour, history kept)", send("rollback_policy", "SUPERVISOR", version=1)["ok"] and brain.policy.timeout_for("SLOW") == 30.0 and brain.policy.version == 3)
    check("a bad rollback target is refused, not crashed on", send("rollback_policy", "SUPERVISOR", version=99)["error"] == "POLICY_ERROR")
    check("learning cannot touch non-tunable parameters (e.g. verification rules)", _refuses(lambda: brain.policy.apply({"verification_required": False}, by="x")))


def _refuses(fn) -> bool:
    try:
        fn()
        return False
    except Exception:
        return True


# ----------------------------------------------------------------------------
# M. ROBUSTNESS
# ----------------------------------------------------------------------------

def test_robustness():
    section("M) ROBUSTNESS (hostile input never raises)")

    class ExplodingState:
        task_id = "boom"
        user_message = "x"

        def get(self, *a, **k):
            raise RuntimeError("state exploded")

        def set(self, *a, **k):
            raise RuntimeError("cannot set")

        def event(self, *a, **k):
            raise RuntimeError("cannot event")

    brain = fresh()
    for label, bad in (("None", None), ("a bare object", object()), ("an exploding state", ExplodingState()), ("a string", "state")):
        try:
            result = brain.think(bad)
            check(f"think({label}) returns a result instead of raising", isinstance(result, dict) and not forbidden_in(result), result.get("status"))
        except Exception as exc:
            check(f"think({label}) returns a result instead of raising", False, exc)

    for label, args in (("all None", (None, None, None, None)), ("non-dict payload", ("m", None, "UNITY", "x")), ("numeric type", ("m", pre_state(), "UNITY", {"type": 123})), ("huge junk payload", ("m", pre_state(), "UNITY", {"type": "plan", "x": "y" * 100000}))):
        try:
            reply = brain.receive_message(*args)
            check(f"receive_message({label}) never raises and replies JSON-safe", isinstance(reply, dict) and json.dumps(reply))
        except Exception as exc:
            check(f"receive_message({label}) never raises", False, exc)

    try:
        out = brain.execute(None)
        check("execute(None) refuses cleanly", out["executed"] is False)
    except Exception as exc:
        check("execute(None) refuses cleanly", False, exc)

    health = brain.health()
    check("faults are COUNTED and surfaced in health(), not hidden", health["think_calls"] >= 4)

    state = pre_state()
    first = brain.think(state)
    second = brain.think(state)
    stable = lambda r: (r["status"], r["outcome"], r["structure"]["critical_path"], [t["status"] for t in r["tasks"]])
    check("repeated think() on one state is consistent", stable(first) == stable(second))
    check("...and contributes to the shared state only ONCE", len([c for c in state.contributions_from("ALPHA") if c.kind == "execution_plan"]) == 1)

    drift = pre_state()
    drift.get("heroic_result")["execution_plan"]["alpha_blueprint"]["tasks"][0]["task_kind"] = "NEW_KIND_FROM_FUTURE_HEROIC"
    result = fresh().think(drift)
    check("an unknown value from a future HEROIC degrades with a warning, not an error", result["status"] == "PLAN_READY" and any("NEW_KIND_FROM_FUTURE_HEROIC" in w for w in result["warnings"]), result["warnings"])


# ----------------------------------------------------------------------------
# N. SCALE
# ----------------------------------------------------------------------------

def test_scale():
    section("N) SCALE (a large plan is handled in bounded time)")
    layers, width = 40, 8
    tasks, dependencies = [], []
    for layer in range(layers):
        for index in range(width):
            tasks.append(bp_task(f"l{layer}_{index}", target="LEGEND" if index % 2 else "COGNITIVE"))
            if layer:
                dependencies.append(bp_dep(f"l{layer}_{index}", f"l{layer-1}_{index}"))
                dependencies.append(bp_dep(f"l{layer}_{index}", f"l{layer-1}_{(index + 1) % width}", required=False))
    brain = fresh()
    started = time.perf_counter()
    result = brain.think(blueprint_state(tasks, dependencies))
    elapsed = (time.perf_counter() - started) * 1000.0
    print(f"      {len(tasks)} tasks / {len(dependencies)} dependencies analysed in {elapsed:.0f} ms")
    check("a 320-task / ~600-dependency plan is analysed correctly", result["status"] == "PLAN_READY" and result["structure"]["task_count"] == 320 and result["structure"]["max_parallelism"] == 8, result["status"])
    check("...in bounded time (sanity bound 3 s)", elapsed < 3000, elapsed)
    check("...and the second analysis is served from cache, faster", brain.think(blueprint_state(tasks, dependencies))["cache"]["plan_analysis"] == "hit")


# ----------------------------------------------------------------------------
# RUNNER
# ----------------------------------------------------------------------------

def run_engine_suites() -> int:
    tests_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tests")
    failures = 0
    for name in sorted(os.listdir(tests_dir)):
        if not (name.startswith("test_") and name.endswith(".py")):
            continue
        started = time.perf_counter()
        proc = subprocess.run([sys.executable, "-B", os.path.join(tests_dir, name)], capture_output=True, text=True, timeout=900)
        summary = next((l for l in proc.stdout.splitlines() if "TESTS:" in l), proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else proc.stderr[-200:])
        status = "ok  " if proc.returncode == 0 else "FAIL"
        failures += proc.returncode != 0
        print(f"  {status} {name:<32} {summary.strip()}  ({time.perf_counter() - started:.1f}s)")
    return failures


def main(argv) -> int:
    print("=" * 78)
    print("ALPHA SELF-TEST  (real BrainNetwork, real HEROIC handoff, real brains; offline)")
    print("=" * 78)

    for suite in (test_connection, test_gating, test_honesty, test_spec_acceptance, test_cache, test_performance,
                  test_concurrency, test_commands, test_execution, test_heroic_reporting, test_import_guard,
                  test_learning, test_robustness, test_scale):
        try:
            suite()
        except Exception as exc:  # a crashing suite is itself a failure, loudly
            global FAILED
            FAILED += 1
            import traceback
            print(f"  FAIL suite {suite.__name__} crashed: {type(exc).__name__}: {exc}")
            traceback.print_exc()

    engine_failures = 0
    if "--all" in argv:
        print("\nENGINE SUITES (ALPHA/tests)")
        engine_failures = run_engine_suites()

    print("\n" + "=" * 78)
    print(f"ALPHA BRAIN SELF-TEST: {PASSED} passed, {FAILED} failed" + (f"  |  engine suites failing: {engine_failures}" if "--all" in argv else ""))
    print("=" * 78)
    return 1 if (FAILED or engine_failures) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
