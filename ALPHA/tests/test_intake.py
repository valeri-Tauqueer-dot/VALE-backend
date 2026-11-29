"""ALPHA engine test suite: intake. Run from anywhere: python ALPHA/tests/test_intake.py"""
import sys, os, copy
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT); os.environ["VALE_FREE_SEARCH"] = "0"
from ai_core import VALECore
from brain_state import VALEBrainState
from ALPHA.runtime.intake import MissionIntake
from ALPHA.runtime.models import jsonable
from ALPHA.Planning import ExecutionPlanner
from ALPHA.Core.execution_models import ExecutionRequest

ok = fail = 0
def check(label, cond, extra=""):
    global ok, fail
    if cond: ok += 1; print("  PASS", label)
    else: fail += 1; print("  FAIL", label, extra)

intake = MissionIntake()
core = VALECore(); net = core.brain_network

print("1) real HEROIC market handoff")
st = net.process("Analyze Bitcoin market structure and tell me if it is a good time to buy")["state"]
snap = intake.read(st)
check("source HEROIC, executable, upstream PLAN_READY", snap.source == "HEROIC" and snap.executable and snap.upstream_status == "PLAN_READY", snap.brief())
check("10 tasks, mission id carried", len(snap.tasks) == 10 and snap.mission_id == st.get("heroic_result")["mission_id"])
names = {t["name"] for t in snap.tasks}
check("HEROIC task names preserved exactly", {"acquire_information", "verify_claims", "compose_answer"} <= names, names)
check("no warnings on a clean handoff", not snap.warnings, snap.warnings)
plan = ExecutionPlanner().create_plan(ExecutionRequest(objective="m", requester="HEROIC"), blueprint=snap.blueprint)
check("blueprint is accepted by ALPHA's real planner", len(plan.tasks) == 10)
by = {t.name: t for t in plan.tasks.values()}
check("mandatory -> metadata.optional False; hero id carried", by["acquire_information"].metadata["optional"] is False and by["acquire_information"].metadata["hero_id"] == "t1")
check("relative cost carried from HEROIC", by["market_structure"].metadata.get("relative_cost") is not None)
check("verification flag detected + requires_verification", snap.requires_verification and any(t["verification"] for t in snap.tasks))
check("hard/soft dependency strength preserved", any(d["required"] for d in snap.dependencies))
check("signature is stable & independent of mission id", snap.signature == intake.read(net.process("Analyze Bitcoin market structure and tell me if it is a good time to buy")["state"]).signature)
check("upstream activation advice kept (JSON-safe)", "required_brains" in snap.upstream_activation)
import json; json.dumps(snap.brief()); check("brief() is JSON-serialisable", True)

print("2) real HEROIC general-reasoning handoff (soft dependencies, KNOWLEDGE kind, TOOL:knowledge_base)")
st2 = net.process("Explain why inflation affects currency values and compare two economic theories")["state"]
snap2 = intake.read(st2)
check("executable, tasks parsed", snap2.executable and len(snap2.tasks) >= 2 and not snap2.warnings, (snap2.brief(), snap2.warnings))
check("soft dependency kept soft", any(not d["required"] for d in snap2.dependencies), snap2.dependencies)
check("KNOWLEDGE kind + TOOL:knowledge_base target preserved", any(t["kind"] == "KNOWLEDGE" and t["target"] == "TOOL:knowledge_base" for t in snap2.tasks))

print("3) trivial request: one response-layer task")
st3 = net.process("hi")["state"]; snap3 = intake.read(st3)
check("single task targeting the response layer", len(snap3.tasks) == 1 and snap3.tasks[0]["target"] == "TOOL:response_layer", snap3.tasks)

print("4) upstream status GATING (ALPHA must not schedule these)")
def with_status(base_state, status, plan_state=None):
    s = VALEBrainState(user_message="x"); hr = copy.deepcopy(base_state.get("heroic_result")); hr["status"] = status
    if plan_state: hr["execution_plan"]["state"] = plan_state
    s.set("heroic_result", hr); return s
for status in ("NEEDS_INFORMATION", "PLAN_BLOCKED", "PLAN_DRAFT", "ESCALATED", "PLANNING_ERROR"):
    sn = intake.read(with_status(st, status))
    check(f"{status} -> not executable, reason given", not sn.executable and sn.blocked_reason, sn.brief())
check("NEEDS_INFORMATION flagged as clarification-needed", intake.read(with_status(st, "NEEDS_INFORMATION")).needs_information)
for status in ("COMPLETED", "FAILED", "CANCELLED"):
    sn = intake.read(with_status(st, status)); check(f"{status} -> terminal", sn.terminal and not sn.executable)
sn = intake.read(with_status(st, "PLAN_READY", "BLOCKED"))
check("PLAN_READY but plan state BLOCKED -> disagreement caught, not executable", not sn.executable and any("disagree" in w for w in sn.warnings), sn.brief())
sn = intake.read(with_status(st, "SOMETHING_NEW"))
check("unknown upstream status -> conservative (not scheduled)", not sn.executable and "unrecognised" in sn.blocked_reason)
s = with_status(st, "PLAN_READY"); s.get("heroic_result")["execution_plan"]["authorization_required"] = True
check("authorization_required carried", intake.read(s).authorization_required)

print("5) malformed handoff never raises; degrades with warnings")
s = VALEBrainState(user_message="x"); hr = copy.deepcopy(st.get("heroic_result")); bp = hr["execution_plan"]["alpha_blueprint"]
bp["tasks"][0]["task_kind"] = "WEIRD_KIND"; bp["tasks"][1]["priority"] = "URGENTISH"; bp["tasks"].append({"name": ""}); bp["tasks"].append("not a dict")
bp["tasks"].append(copy.deepcopy(bp["tasks"][2])); bp["dependencies"].append({"dependent_task_name": "ghost", "prerequisite_task_name": "acquire_information"})
bp["dependencies"].append({"dependent_task_name": "verify_claims", "prerequisite_task_name": "verify_claims"})
s.set("heroic_result", hr); sn = intake.read(s)
check("still executable with 10 usable tasks", sn.executable and len(sn.tasks) == 10, sn.brief())
for needle in ("WEIRD_KIND", "URGENTISH", "no name", "not an object", "duplicate", "unknown task", "self-dependency"):
    check(f"warned about: {needle}", any(needle in w for w in sn.warnings), sn.warnings)
check("the blueprint is still plannable after cleaning", len(ExecutionPlanner().create_plan(ExecutionRequest(objective="m", requester="H"), blueprint=sn.blueprint).tasks) == 10)
for junk in (None, 42, "str", [], {"execution_plan": "nope"}, {"execution_plan": {"alpha_blueprint": {"tasks": "x"}}}, {"status": "PLAN_READY"}):
    s = VALEBrainState(user_message="x"); s.set("heroic_result", junk)
    try: sn = intake.read(s); check(f"junk heroic_result {str(junk)[:30]!r} handled", not sn.executable or sn.source in ("NONE", "HEROIC"))
    except Exception as e: check(f"junk heroic_result {junk!r} handled", False, e)
class Broken:
    task_id = "t"; user_message = ""
    def get(self, *a, **k): raise RuntimeError("state exploded")
sn = intake.read(Broken()); check("a state that raises is reported, not propagated", not sn.executable and "intake failed" in sn.blocked_reason)

print("6) network-plan fallback when HEROIC did not run")
s = VALEBrainState(user_message="x"); s.set("task_plan", {"required_brains": ["UNITY", "HEROIC", "ALPHA", "LEGEND", "COGNITIVE"], "verification_required": True, "objective": "btc"})
sn = intake.read(s)
check("source NETWORK_PLAN with reduced-fidelity warning", sn.source == "NETWORK_PLAN" and sn.executable and any("reduced fidelity" in w for w in sn.warnings))
check("LEGEND task + COGNITIVE verification depending on it", [t["name"] for t in sn.tasks] == ["run_legend", "verify_results"] and sn.tasks[1]["deps"] == ["run_legend"], sn.tasks)
s = VALEBrainState(user_message="x"); s.set("task_plan", {"required_brains": ["UNITY", "HEROIC"]})
sn = intake.read(s); check("only infrastructure brains -> nothing to orchestrate", not sn.executable and "no specialist work" in sn.blocked_reason)
check("empty state -> NONE, not an error", intake.read(VALEBrainState(user_message="x")).source == "NONE")

print(f"\nINTAKE TESTS: {ok} passed, {fail} failed"); sys.exit(1 if fail else 0)
