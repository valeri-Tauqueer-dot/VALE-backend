"""UNITY self-test.

Run from the repository root:      python -m UNITY.selftest

Every check below actually runs. Most run against the REAL VALE network with all of its real brains (HEROIC, SUPERVISOR,
ALPHA, LEGEND, MARCO, FEELINGS, COGNITIVE, DRIVER); the rest use small stand-in brains whose behaviour is known, so a pass
means UNITY did the right thing and not merely that nothing crashed. Nothing is assumed to pass.

The checks are grouped by the acceptance criteria of the UNITY blueprint (section 14), plus the requirement that a brain
added later must not disturb anything.
"""
from __future__ import annotations

import sys
import threading
import time
from typing import Any, Callable, Dict, List, Tuple

from brain_network import BrainNetwork
from brain_state import VALEBrainState
from vale_brain_interface import VALEBrainInterface
from vale_connector import VALEConnector

from .cognitive_fabric import CognitiveFabric
from .communication.message_router import MessageRouter
from .contracts import ContractManager, ManifestResolver
from .evolution import VersionRollbackManager
from .state import SharedStateCoordinator
from .unity_brain import ARCHITECTURE_STAGE, VERSION, UnityBrain

_results: List[Tuple[str, bool, str]] = []


def ok(name: str, cond: Any, detail: str = "") -> None:
    _results.append((name, bool(cond), detail))
    print(("  PASS  " if cond else "  FAIL  ") + name + (f"   [{detail}]" if detail else ""))


def section(title: str) -> None:
    print(f"\n== {title}")


# ---------------------------------------------------------------- stand-in brains with known behaviour

class Fake(VALEBrainInterface):
    """A minimal brain. No health(), no unity_manifest(): UNITY must cope."""

    def __init__(self, name: str, connector: Any = None, reply: Any = None) -> None:
        super().__init__(name, connector)
        self.thinks = 0
        self.received: List[Dict[str, Any]] = []
        self._reply = reply

    def think(self, state: Any) -> Dict[str, Any]:
        self.thinks += 1
        return {"brain": self.brain_name}

    def receive_message(self, message: Any, state: Any, source_brain: str, payload: Any = None) -> Dict[str, Any]:
        self.received.append({"message": message, "source": source_brain, "payload": payload})
        return self._reply(message, state, source_brain, payload) if self._reply else {"ok": True}


class Healthy(Fake):
    def health(self) -> Dict[str, Any]:
        return {"live": True, "ready": True, "status": "ONLINE"}


class Declared(Healthy):
    def unity_manifest(self) -> Dict[str, Any]:
        return {"role": "Forecasting", "capabilities": ["forecasting", "Scenario_Models"], "version": "0.1"}


class Crashing(Fake):
    def receive_message(self, message: Any, state: Any, source_brain: str, payload: Any = None) -> Dict[str, Any]:
        raise RuntimeError("boom")


class InnerTypeError(Fake):
    """Raises TypeError INSIDE receive_message. The old fabric retried such a call, delivering twice."""

    def receive_message(self, message: Any, state: Any, source_brain: str, payload: Any = None) -> Dict[str, Any]:
        self.received.append({"message": message})
        raise TypeError("a bug inside the recipient")


class BrokenHealth(Fake):
    def health(self) -> Dict[str, Any]:
        raise ValueError("health exploded")


class Unreachable:
    brain_name = "UNREACHABLE"

    def attach_network(self, network: Any) -> None:
        pass


class FutureContract(Fake):
    def unity_manifest(self) -> Dict[str, Any]:
        return {"contract_version": "2.0", "capabilities": ["time_travel"]}


class Verifier(Fake):
    def __init__(self, name: str, connector: Any, verdict: Dict[str, Any]) -> None:
        super().__init__(name, connector)
        self._verdict = verdict

    def unity_manifest(self) -> Dict[str, Any]:
        return {"role": "verification provider", "capabilities": ["verification"], "version": "t"}

    def receive_message(self, message: Any, state: Any, source_brain: str, payload: Any = None) -> Dict[str, Any]:
        return dict(self._verdict)


def standalone() -> Tuple[VALEConnector, BrainNetwork, UnityBrain]:
    connector = VALEConnector()
    network = BrainNetwork(connector)
    unity = UnityBrain(connector)
    network.register(unity)
    return connector, network, unity


# ---------------------------------------------------------------- the checks

def check_foundation(core: Any) -> None:
    section("1. Foundation: UNITY boots, validates itself and every public method works")

    network = core.brain_network
    unity = network.get_brain("UNITY")

    ok("UNITY is registered in the real VALECore and booted without initialization errors",
       unity is not None and unity._init_errors == [], str(unity._init_errors))
    ok("UNITY's own validate() reports no errors (it used to fail on itself at boot)",
       unity.validate()["errors"] == [], str(unity.validate()["errors"][:2]))
    ok("validate() is VALID or VALID_WITH_WARNINGS, never INVALID",
       unity.validate()["status"] in ("VALID", "VALID_WITH_WARNINGS"), unity.validate()["status"])
    ok("version and stage are declared", VERSION and ARCHITECTURE_STAGE, f"{VERSION} / {ARCHITECTURE_STAGE}")

    standalone_unity = UnityBrain()
    ok("UnityBrain() still constructs with no connector and no network (compatible constructor)",
       standalone_unity._initialized and standalone_unity.health()["ready"])

    # every public method the original UnityBrain offered, run for real
    u = UnityBrain(VALEConnector())
    outcomes: Dict[str, Any] = {}

    def attempt(label: str, fn: Callable[[], Any]) -> None:
        try:
            fn()
            outcomes[label] = None
        except Exception as exc:  # recorded, not hidden
            outcomes[label] = f"{type(exc).__name__}: {exc}"

    task = u.create_task("hello", objective="test")
    attempt("create_task", lambda: u.create_task("hello"))
    attempt("create_execution", lambda: u.create_execution(task.task_id))
    attempt("register_brain", lambda: u.register_brain("NEWBRAIN", "SPECIALIZED_BRAIN", "x", capabilities=["brand_new_capability"]))
    attempt("activate_brain", lambda: u.activate_brain("NEWBRAIN", reason="t"))
    attempt("require_capabilities", lambda: u.require_capabilities(["market_intelligence"]))
    attempt("collect_contribution", lambda: u.collect_contribution("LEGEND", "assessment", "x", 0.5, 0.5))
    attempt("register_contradiction", lambda: u.register_contradiction("DIFFERENT_CONCLUSIONS", sources=["LEGEND", "MARCO"], claims=["a", "b"]))
    attempt("request_verification", lambda: u.request_verification("claim", task_id=task.task_id))
    attempt("create_route", lambda: u.create_route("UNITY", "LEGEND", "market_intelligence", task_id=task.task_id))
    attempt("send_message", lambda: u.send_message("UNITY", "HEROIC", "COGNITIVE_MESSAGE", {"a": 1}))
    attempt("broadcast_message", lambda: u.broadcast_message("UNITY", "SYSTEM_EVENT", {"a": 1}))
    attempt("synthesize", lambda: u.synthesize(task_id=task.task_id, user_message="hello"))
    attempt("snapshot", lambda: u.snapshot())
    attempt("diagnostics", lambda: u.diagnostics())
    attempt("run_diagnostics", lambda: u.run_diagnostics())
    attempt("receive_message", lambda: u.receive_message("hi", None, "SUPERVISOR", {"type": "supervisor_alert"}))
    failed = {k: v for k, v in outcomes.items() if v}
    ok("all 16 public UnityBrain methods run (5 of the original 15 used to crash)", not failed, str(failed))
    ok("a capability no one had registered before can be connected (the old registry refused it)",
       u.capability_registry.has("brand_new_capability"))
    ok("task context carries a caller-supplied id", u.create_task("x", task_id="NET-TASK-1").task_id == "NET-TASK-1")


def check_discovery(core: Any) -> None:
    section("2. Plug-and-play: UNITY discovers the real brains with no hard-coded list")

    network = core.brain_network
    unity = network.get_brain("UNITY")
    live = set(network.brain_names())
    connected = set(unity.connected_components())

    ok("every brain registered on the real network is connected to UNITY", live == connected, f"{sorted(live ^ connected)}")
    ok("DRIVER and COGNITIVE (absent from the old static registry) are connected",
       {"DRIVER", "COGNITIVE"} <= connected)
    ok("the live name FEELINGS is used, and the blueprint's FEELING resolves to it",
       "FEELINGS" in connected and unity.network_bridge.resolve_name("FEELING") == "FEELINGS"
       and unity.network_bridge.resolve_name("feel") == "FEELINGS")
    ok("capabilities agree with the network's own capability map",
       "LEGEND" in unity.providers("market_intelligence") and "HEROIC" in unity.providers("objective_intelligence"),
       str(unity.providers("market_intelligence")))
    ok("brains on the network are classified from the blueprint (HEROIC core, LEGEND specialized, DRIVER supporting)",
       unity.component("HEROIC")["manifest"]["category"] == "CORE_BRAIN"
       and unity.component("LEGEND")["manifest"]["category"] == "SPECIALIZED_BRAIN"
       and unity.component("DRIVER")["manifest"]["category"] == "SUPPORTING_BRAIN")
    ok("every connected brain went through REGISTER, VALIDATE and CONNECT",
       all(unity.lifecycle.component(n)["stage"] in ("CONNECT", "OBSERVE") and unity.lifecycle.component(n)["status"] in ("OK", "DEGRADED")
           for n in connected))
    declared_only = set(unity.integration_monitor.declared_not_connected())
    ok("architecture the blueprint declares but that is not built yet is listed as NOT connected, never as live",
       {"MEMORY", "KNOWLEDGE", "MCVL", "REASONING", "EVOLUTION", "UNITY_CELL_FABRIC"} <= declared_only
       and not (declared_only & connected), str(sorted(declared_only)))
    ok("a declared-but-absent system is unavailable in the registry and cannot be activated",
       unity.brain_registry.get("MEMORY").available is False)
    try:
        unity.activate_brain("MEMORY")
        refused = False
    except Exception:
        refused = True
    ok("activating a system that is not connected is refused, not silently accepted", refused)

    rep = unity.sync_network()
    ok("a repeat sync with no change reports no change", rep["changed"] is False)


def check_adding_a_brain() -> None:
    section("3. A brain added later disturbs nothing")

    connector, network, unity = standalone()
    heroic, alpha = Healthy("HEROIC", connector), Healthy("ALPHA", connector)
    network.register(heroic)
    network.register(alpha)
    unity.sync_network()

    originals = {n: id(network.get_brain(n)) for n in network.brain_names()}
    before = {n: (network.get_brain(n).thinks if hasattr(network.get_brain(n), "thinks") else None)
              for n in ("HEROIC", "ALPHA")}

    oracle = Declared("ORACLE", connector)          # a brand-new brain: UNITY has never heard of it
    network.register(oracle)

    result = unity.send_message("UNITY", "ORACLE", "REQUEST", {"message": "forecast?"})
    ok("a brand-new brain is reachable immediately, with no change to UNITY",
       result["status"] == "DELIVERED" and result["processed"], str(result["status"]))
    ok("it is classified as an EXTENSION_BRAIN and keeps what it declared about itself",
       unity.component("ORACLE")["manifest"]["category"] == "EXTENSION_BRAIN"
       and unity.component("ORACLE")["manifest"]["role"] == "Forecasting"
       and unity.component("ORACLE")["manifest"]["source"] == "declared")
    ok("its capabilities became routable (including one UNITY had never seen)",
       unity.providers("forecasting") == ["ORACLE"] and unity.providers("scenario_models") == ["ORACLE"])
    ok("existing brains are the very same objects and were not thought for, called or modified",
       {n: id(network.get_brain(n)) for n in originals} == originals
       and heroic.thinks == 0 and alpha.thinks == 0)
    ok("existing brains received nothing from UNITY merely because a brain joined",
       heroic.received == [] and alpha.received == [])

    plain = Fake("PLAIN", connector)                  # no unity_manifest(), no health(): fully inferred
    network.register(plain)
    ok("a brain that describes nothing about itself is still integrated (inferred manifest, honest warnings)",
       unity.send_message("UNITY", "PLAIN", "REQUEST", {"message": "x"})["delivered"]
       and unity.component("PLAIN")["manifest"]["source"] == "inferred")

    network.unregister("ORACLE")
    gone = unity.send_message("UNITY", "ORACLE", "REQUEST", {"message": "still there?"})
    ok("a removed brain is reported unavailable and is never shown as a responder",
       gone["status"] == "FAILED" and not gone["delivered"] and "unavailable" in str(gone["error"]), str(gone["error"]))
    ok("its capabilities stop being offered", unity.providers("forecasting") == [])
    ok("the registry keeps its record, marked unavailable, and the lifecycle says DISCONNECTED",
       unity.brain_registry.get("ORACLE").available is False and unity.lifecycle.component("ORACLE")["status"] == "DISCONNECTED")

    replacement = Declared("ORACLE", connector)
    network.register(replacement)
    unity.sync_network()
    ok("a brain that comes back (a new object under the same name) is reconnected",
       unity.send_message("UNITY", "ORACLE", "REQUEST", {"message": "back?"})["delivered"]
       and len(replacement.received) == 1)

    nodes_before = len(unity.cognitive_fabric.registered_nodes())
    registry_before = len(unity.brain_registry.names())
    for i in range(300):
        temp = Fake("TEMP", connector)
        network.register(temp)
        unity.sync_network()
        network.unregister("TEMP")
        unity.sync_network()
    ok("300 add/remove cycles leave the registry and fabric the same size (no leak)",
       len(unity.cognitive_fabric.registered_nodes()) == nodes_before + 1
       and len(unity.brain_registry.names()) == registry_before + 1)


def check_isolation() -> None:
    section("4. One bad brain cannot hurt UNITY or any other brain")

    connector, network, unity = standalone()
    good = Healthy("GOOD", connector)
    network.register(good)
    for bad in (Crashing("CRASHY", connector), BrokenHealth("BROKENHEALTH", connector),
                Unreachable(), FutureContract("FUTURE", connector)):
        network.register(bad)

    unity.sync_network()
    inc = unity.network_bridge.incompatible()
    ok("a component with no way to be reached is recorded as incompatible, visibly", "UNREACHABLE" in inc, str(inc.get("UNREACHABLE")))
    ok("a component on an unsupported contract major version is rejected with the versions shown",
       "FUTURE" in inc and "2.0" in inc["FUTURE"][0] and "supported" in inc["FUTURE"][0], str(inc.get("FUTURE")))
    ok("rejected components land in the quarantine record",
       any(q["subject"] == "FUTURE" for q in unity.contract_manager.quarantine()))
    ok("an incompatible component is never reachable (fails, instead of pretending)",
       unity.send_message("UNITY", "FUTURE", "REQUEST", {"message": "x"})["status"] == "FAILED")

    for _ in range(3):
        crashed = unity.send_message("UNITY", "CRASHY", "REQUEST", {"message": "x"})
    ok("a recipient that raises is recorded as a FAILED delivery, with its error", crashed["status"] == "FAILED" and "boom" in crashed["error"])
    ok("repeated delivery failures mark communication DEGRADED", unity.network_bridge.adapter("CRASHY").communication_degraded)
    ok("a healthy brain is unaffected by its neighbours' failures",
       unity.send_message("UNITY", "GOOD", "REQUEST", {"message": "x"})["processed"])

    view = unity.integration_status(poll=True)
    ok("a brain whose health() raises is DOWN/ERROR in the picture, not healthy",
       view["components"]["BROKENHEALTH"]["level"] == "ERROR", view["components"]["BROKENHEALTH"]["level"])
    ok("overall integration is DEGRADED, with the reasons stated", view["overall"] == "DEGRADED" and view["reasons"])

    state = VALEBrainState(user_message="hi")
    result = network.run_brain("UNITY", state)
    ok("UNITY.think() still succeeds and says INTEGRATION_DEGRADED (a degraded brain is not a failed request)",
       result["success"] and result["result"]["status"] == "INTEGRATION_DEGRADED")

    inner = InnerTypeError("INNERTYPE", connector)
    network.register(inner)
    unity.send_message("UNITY", "INNERTYPE", "REQUEST", {"message": "once"})
    ok("a TypeError raised INSIDE a recipient does not cause the same message to be delivered twice",
       len(inner.received) == 1, f"received {len(inner.received)} times")

    sabotaged = UnityBrain(VALEConnector())
    sabotaged.coordination_engine.create_task = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("engine down"))
    outcome = sabotaged.think(VALEBrainState(user_message="x"))
    ok("even if an UNITY subsystem breaks, think() returns a degraded result instead of raising",
       outcome["status"] == "INTEGRATION_DEGRADED" and "engine down" in outcome["error"])
    ok("the failure is recorded, not swallowed", sabotaged._internal_error_count >= 1)


def check_communication() -> None:
    section("5. Honest communication: delivered is not accepted is not processed")

    fabric = CognitiveFabric()
    fabric.register_node("SILENT")
    fabric.register_node("ANSWERS", handler=lambda m: {"ok": True})
    fabric.register_node("RECEIVES", handler=lambda m: {"received": True})
    fabric.register_node("REFUSES", handler=lambda m: {"ok": False, "error": "no"})
    fabric.register_node("BROKEN", handler=lambda m: 1 / 0)
    fabric.register_node("GONE", handler=lambda m: {"ok": True})
    fabric.set_node_active("GONE", False, "test")

    status = lambda t: fabric.send_message("X", t, "PING", {"a": 1}).status  # noqa: E731
    ok("a registered node with nobody listening is ACCEPTED_NO_HANDLER, never DELIVERED (it used to say DELIVERED)",
       status("SILENT") == "ACCEPTED_NO_HANDLER")
    record = fabric.send_message("X", "ANSWERS", "PING")
    ok("a recipient that reports success is DELIVERED and processed", record.status == "DELIVERED" and record.processed)
    record = fabric.send_message("X", "RECEIVES", "PING")
    ok("a recipient that only acknowledges receipt is DELIVERED but not marked processed",
       record.status == "DELIVERED" and not record.processed)
    ok("a recipient that refuses is REJECTED", status("REFUSES") == "REJECTED")
    ok("a recipient that raises is FAILED, and the fabric survives it", status("BROKEN") == "FAILED" and status("ANSWERS") == "DELIVERED")
    ok("an unavailable node fails instead of answering", status("GONE") == "FAILED")
    ok("an unknown target fails", status("NOBODY") == "FAILED")

    expired = fabric.create_message("X", "ANSWERS", "PING", expires_at="2000-01-01T00:00:00+00:00")
    ok("an expired message is EXPIRED and never delivered", fabric.send(expired).status == "EXPIRED")

    for _ in range(1500):
        fabric.create_message("X", "ANSWERS", "PING")
    for _ in range(1500):
        fabric.send_message("X", "ANSWERS", "PING")
    diag = fabric.diagnostics()
    ok("fabric history is bounded (1500+1500 messages kept to 1000 each)",
       diag["message_count"] <= 1000 and diag["delivery_count"] <= 1000, f"{diag['message_count']}/{diag['delivery_count']}")

    router = MessageRouter(fabric=fabric)
    router.register_node("VIA_ROUTER", lambda m: {"ok": True})
    sent = router.send("UNITY", "VIA_ROUTER", {"q": 1})
    ok("the message router now works against the fabric (it called the fabric with the wrong arguments before)",
       sent["delivered"] and sent["processed"])
    ok("the router reports a broadcast per target, honestly",
       router.broadcast("UNITY", {"x": 1}, ["ANSWERS", "SILENT", "NOBODY"])["delivered_count"] == 1)

    connector, network, unity = standalone()
    network.register(Healthy("TARGET", connector))
    result = unity.send_message("UNITY", "TARGET", "REQUEST", {"message": "hi"}, task_id="T-1", correlation_id="C-1")
    envelope = result["envelope"]
    ok("the envelope carries sender, recipient, correlation id, task id, schema version and a message id",
       envelope["source"] == "UNITY" and envelope["destination"] == "TARGET" and envelope["correlation_id"] == "C-1"
       and envelope["task_id"] == "T-1" and envelope["schema_version"] == "1.0" and envelope["message_id"])
    ok("the envelope status follows the real outcome (PROCESSED)", envelope["status"] == "PROCESSED", envelope["status"])
    rejected = unity.contract_manager.validate_envelope({"sender": "A", "recipient": "B", "message_type": "REQUEST",
                                                          "schema_version": "2.0", "payload": {}})
    ok("an envelope on an incompatible schema version is rejected with the version detail",
       not rejected["valid"] and "2.0" in rejected["errors"][0])
    ok("an unknown message TYPE is only a warning, so future brains can add types",
       unity.contract_manager.validate_envelope({"sender": "A", "recipient": "B", "message_type": "BRAND_NEW",
                                                 "schema_version": "1.0", "payload": {}})["valid"])
    broadcast = unity.broadcast_message("UNITY", "SYSTEM_EVENT", {"x": 1}, targets=["TARGET", "NOBODY"])
    ok("a broadcast reports per-target outcomes and does not hide the failure",
       broadcast["delivered_count"] == 1 and broadcast["not_delivered_count"] == 1)


def check_shared_state() -> None:
    section("6. Shared state: ownership, versions, freshness, provenance, conflicts, privacy")

    state = SharedStateCoordinator()
    state.declare_owner("heroic.", "HEROIC", writers=["ALPHA"])

    ok("the owner can write", state.write("heroic.mission", {"goal": "A"}, "HEROIC")["status"] == "WRITTEN")
    ok("a non-owner is denied", state.write("heroic.mission", {"goal": "X"}, "LEGEND")["status"] == "DENIED")
    ok("even a permitted writer must prove it saw the current version",
       state.write("heroic.mission", {"goal": "B"}, "ALPHA")["status"] == "DENIED")
    ok("a permitted writer with the right version succeeds and the version advances",
       state.write("heroic.mission", {"goal": "B"}, "ALPHA", expected_version=1)["version"] == 2)
    stale = state.write("heroic.mission", {"goal": "FROM-STALE-VIEW"}, "ALPHA", expected_version=1)
    ok("an update based on an out-of-date version is a CONFLICT, not an overwrite",
       stale["status"] == "CONFLICT" and state.read("heroic.mission", "MARCO")["value"] == {"goal": "B"})
    conflict = state.conflicts()[0]
    ok("BOTH the current and the proposed value are preserved in the conflict record",
       conflict["current_value"] == {"goal": "B"} and conflict["proposed_value"] == {"goal": "FROM-STALE-VIEW"})
    ok("only the owner may resolve a conflict", state.resolve_conflict(conflict["conflict_id"], "LEGEND")["status"] == "DENIED"
       and state.resolve_conflict(conflict["conflict_id"], "HEROIC")["status"] == "RESOLVED")
    ok("a brain's private state is unreadable and unwritable by others",
       state.write(state.private_key("MARCO", "notes"), "thoughts", "MARCO")["status"] == "WRITTEN"
       and state.read("private/MARCO/notes", "HEROIC")["status"] == "DENIED"
       and state.write("private/MARCO/notes", "x", "HEROIC")["status"] == "DENIED")
    ok("credential-like keys are refused", state.write("api_key", "x", "MARCO")["status"] == "REJECTED"
       and state.write("db_password", "x", "MARCO")["status"] == "REJECTED")
    state.write("tick", 1, "UNITY", ttl_s=0.05)
    time.sleep(0.08)
    ok("stale data is flagged, and withheld when the reader requires fresh data",
       state.read("tick", "LEGEND")["status"] == "STALE" and "value" not in state.read("tick", "LEGEND", require_fresh=True))
    ok("provenance records who wrote the value", state.read("heroic.mission", "MARCO")["provenance"][-1]["writer"] == "ALPHA")
    ok("the first writer of an undeclared key is recorded as its owner",
       state.write("loose.key", 1, "LEGEND")["owner"] == "LEGEND" and state.write("loose.key", 2, "MARCO")["status"] == "DENIED")
    ok("every operation is audited", len(state.audit()) >= 10)

    connector, network, unity = standalone()
    network.register(Healthy("LEGEND", connector))
    network.register(Healthy("HEROIC", connector))
    unity.sync_network()
    unity.shared_state.declare_owner("heroic.", "HEROIC")
    spoof = unity.receive_message("write", None, "LEGEND", {"type": "state_write", "key": "heroic.mission", "value": 1, "writer": "HEROIC"})
    ok("a writer cannot claim another identity in the payload: the transport's source_brain is used",
       spoof["ok"] is False and spoof["status"] == "DENIED", str(spoof.get("status")))
    legit = unity.receive_message("write", None, "HEROIC", {"type": "state_write", "key": "heroic.mission", "value": 1})
    ok("the owner can write through UNITY's message interface", legit["ok"] and legit["version"] == 1)
    ok("anonymous writes are refused", unity.receive_message("w", None, None, {"type": "state_write", "key": "k", "value": 1})["ok"] is False)


def check_monitor(core: Any) -> None:
    section("7. Integration visibility is honest")

    network = core.brain_network
    unity = network.get_brain("UNITY")
    view = unity.integration_status(poll=True)

    ok("brains that report live+ready are ONLINE", all(view["components"][n]["level"] == "ONLINE"
                                                       for n in ("HEROIC", "SUPERVISOR", "ALPHA", "LEGEND", "MARCO")))
    ok("brains with no usable health() are REACHABLE (unverified), not healthy",
       all(view["components"][n]["level"] == "REACHABLE" for n in ("FEELINGS", "COGNITIVE")),
       str({n: view["components"][n]["level"] for n in ("FEELINGS", "COGNITIVE", "DRIVER")}))
    ok("so the overall status is PARTIAL, not HEALTHY ('do not report system-wide health from partial checks')",
       view["overall"] == "PARTIAL", view["overall"])
    ok("each health reading carries its age", all(c["health"]["age_s"] >= 0 for c in view["components"].values()))
    ok("declared-but-missing systems are reported as coverage, separately from health",
       "MEMORY" in view["coverage"]["declared_not_connected"] and view["overall"] != "DEGRADED")

    connector, net, u = standalone()
    net.register(Healthy("A", connector))
    net.register(Healthy("B", connector))
    u.sync_network()
    healthy_view = u.integration_status(poll=True)
    ok("UNITY's own reading is ONLINE", healthy_view["components"]["UNITY"]["level"] == "ONLINE")
    ok("when EVERY connected component (UNITY included) reports ONLINE, and only then, the picture is HEALTHY",
       healthy_view["overall"] == "HEALTHY" and all(c["level"] == "ONLINE" for c in healthy_view["components"].values()),
       healthy_view["overall"])

    net.register(Fake("NOHEALTH", connector))
    u.sync_network()
    mixed = u.integration_status(poll=True)
    ok("add ONE component whose health cannot be verified and HEALTHY becomes PARTIAL",
       mixed["overall"] == "PARTIAL" and mixed["components"]["NOHEALTH"]["level"] == "REACHABLE", mixed["overall"])

    ok("with nothing polled yet the picture says UNKNOWN, not healthy",
       UnityBrain(VALEConnector()).integration_monitor.view()["overall"] == "UNKNOWN"
       and UnityBrain(VALEConnector(), auto_initialize=False).integration_monitor.view()["overall"] == "UNKNOWN")

    rate = unity.integration_monitor
    ok("health polling is rate-limited", rate.poll()["polled"] is False)

    slow_conn, slow_net, slow_unity = standalone()

    class Sluggish(Fake):
        def health(self) -> Dict[str, Any]:
            time.sleep(0.3)
            return {"live": True, "ready": True, "status": "ONLINE"}

    slow_net.register(Sluggish("SLOW", slow_conn))
    slow_unity.sync_network()
    slow_unity.integration_monitor.poll(force=True)
    first = slow_unity.network_bridge.adapter("SLOW").last_health
    t = time.perf_counter()
    slow_unity.integration_monitor.poll(force=True)
    ok("a component whose health() is slow is not asked again for a while (it cannot keep slowing requests)",
       time.perf_counter() - t < 0.2 and "not asked again" in first.note)


def check_authority(core: Any) -> None:
    section("8. Authority boundaries: UNITY integrates, it does not take over")

    connector, network, unity = standalone()
    heroic, alpha = Healthy("HEROIC", connector), Healthy("ALPHA", connector)
    network.register(heroic)
    network.register(alpha)

    state = VALEBrainState(user_message="outlook for gold?")
    for _ in range(5):
        unity.think(state)
    ok("UNITY never runs another brain's think() (execution belongs to ALPHA / the network)",
       heroic.thinks == 0 and alpha.thinks == 0)
    written = set(state.shared)
    ok("UNITY writes into the shared brain state, and ONLY into its own unity_* namespace",
       len(written) >= 3 and all(key.startswith("unity_") for key in written), str(sorted(written)))
    ok("UNITY carries the network's task id", unity.think(state)["task_id"] == state.task_id)
    state.contribute("HEROIC", "assessment", "a real contribution", 0.5, 0.5)
    unity.think(state)
    ok("UNITY adds no contribution of its own to the answer, and leaves other brains' contributions alone",
       [c.brain for c in state.contributions] == ["HEROIC"], str([c.brain for c in state.contributions]))

    reply = unity.receive_message("escalation", VALEBrainState(user_message=""), "SUPERVISOR",
                                  {"type": "supervisor_alert", "incident": {"id": "INC-9"}, "reason": "integration"})
    ok("UNITY handles SUPERVISOR's real escalation message (recorded, picture refreshed, no repair attempted)",
       reply["ok"] and reply["recorded"] and reply["refreshed"] and heroic.thinks == 0)
    ok("an unknown command is refused and the allowed ones are listed",
       unity.receive_message("x", None, "HEROIC", {"type": "format_disk"})["error"] == "UNKNOWN_COMMAND")
    ok("the contract states what UNITY owns and what it does not",
       "SUPERVISOR" in unity.contract()["authority"]["does_not_own"])

    live_unity = core.brain_network.get_brain("UNITY")
    live_unity.integration_monitor._escalated_at.clear()
    ctx_conn, ctx_net, ctx_unity = standalone()

    class FakeSupervisor(Fake):
        def receive_message(self, message: Any, state: Any, source_brain: str, payload: Any = None) -> Dict[str, Any]:
            self.received.append({"source": source_brain, "payload": payload})
            return {"ok": True}

    supervisor = FakeSupervisor("SUPERVISOR", ctx_conn)
    ctx_net.register(supervisor)
    ctx_net.register(BrokenHealth("BADBRAIN", ctx_conn))
    ctx_unity.sync_network()
    ctx_unity.integration_monitor.poll(force=True)
    handover = ctx_unity.integration_monitor.escalate()
    signal = supervisor.received[-1]["payload"] if supervisor.received else {}
    ok("an operational problem is handed to SUPERVISOR with its documented `signal` command",
       handover["escalated"] and signal.get("type") == "signal" and signal.get("component") == "BADBRAIN"
       and supervisor.received[-1]["source"] == "UNITY", str(signal.get("type")))
    ok("the hand-over is rate-limited so it cannot flood SUPERVISOR",
       ctx_unity.integration_monitor.escalate()["escalated"] == [])

    lone_conn, lone_net, lone_unity = standalone()
    lone_net.register(BrokenHealth("BADBRAIN", lone_conn))
    lone_unity.sync_network()
    lone_unity.integration_monitor.poll(force=True)
    note = lone_unity.integration_monitor.escalate()
    ok("with no SUPERVISOR connected UNITY says the incident was NOT handed over (it does not pretend)",
       note["escalated"] == [] and "NOT handed over" in note["note"])


def check_gateways() -> None:
    section("9. Memory, knowledge and MCVL: contract-enforcing and honest when absent")

    connector, network, unity = standalone()
    gw = unity.memory_knowledge_gateway

    ok("with no MEMORY connected, retrieval is UNAVAILABLE (nothing is invented)",
       gw.retrieve("memory", "q", "HEROIC")["status"] == "UNAVAILABLE")
    record = {"content": "gold rallies after cuts", "provenance": ["src"], "confidence": 0.6, "status": "ESTABLISHED"}
    ok("an unverified claim cannot be stored as ESTABLISHED knowledge",
       gw.contribute("knowledge", dict(record), "MARCO")["status"] == "REJECTED")
    ok("a record without provenance or confidence is rejected",
       gw.contribute("knowledge", {"content": "x"}, "MARCO")["status"] == "REJECTED")

    store = Fake("MEMORY", connector, reply=lambda m, s, src, p: {"ok": True, "stored": True})
    network.register(store)
    hyp = dict(record, status="HYPOTHESIS")
    ok("once a MEMORY component is connected, the same gateway reaches it with no change to UNITY",
       gw.retrieve("memory", "q", "HEROIC")["provenance"]["provider"] == "MEMORY"
       and gw.contribute("memory", hyp, "MARCO")["ok"])
    verified = dict(record, verification={"status": "VERIFIED", "verifier": "MCVL"})
    ok("a VERIFIED record may be stored as ESTABLISHED", gw.contribute("memory", verified, "MARCO")["ok"])
    ok("MEMORY is shown as no longer declared-only", "MEMORY" not in unity.integration_monitor.declared_not_connected())

    cn, nw, un = standalone()
    nw.register(Verifier("MCVL", cn, {"ok": True, "status": "VERIFIED", "confidence": 0.9, "uncertainty": 0.1}))
    un.sync_network()
    request = un.request_verification("claim A", task_id="T")
    verdict = un.verification_gateway.execute(request.verification_id)
    ok("a verification provider that returns VERIFIED is trusted, and the verifier's identity travels with the result",
       str(getattr(verdict, "status", verdict)) == "VERIFIED"
       and any(p.get("verifier") == "MCVL" for p in (getattr(verdict, "provenance", None) or [])),
       str(getattr(verdict, "status", verdict)))

    cn2, nw2, un2 = standalone()
    nw2.register(Verifier("MCVL", cn2, {"received": True}))
    un2.sync_network()
    request = un2.request_verification("claim B", task_id="T")
    verdict = un2.verification_gateway.execute(request.verification_id)
    ok("a provider that merely acknowledges is treated as UNCERTAIN, never VERIFIED",
       str(getattr(verdict, "status", verdict)) == "UNCERTAIN", str(getattr(verdict, "status", verdict)))
    ok("with no provider, no verifier is registered (nothing pretends to verify)",
       "MCVL" not in standalone()[2].verification_gateway.verifier_names())


def check_evolution() -> None:
    section("10. Controlled evolution: authorized, tested, reversible")

    manager = VersionRollbackManager()
    box = {"v": 1}
    change = manager.propose("raise threshold", lambda: box.update(v=2), lambda: box.update(v=1),
                             proposed_by="UNITY", check_fn=lambda: box["v"] in (1, 2))
    ok("a critical change cannot be applied before it is authorized", manager.apply(change)["status"] == "NOT_AUTHORIZED" and box["v"] == 1)
    ok("a component cannot authorize its own change", manager.authorize(change, "unity")["status"] == "DENIED")
    manager.authorize(change, "USER")
    ok("an authorized change applies", manager.apply(change)["status"] == "APPLIED" and box["v"] == 2)
    ok("an applied change can be rolled back", manager.rollback(change)["status"] == "ROLLED_BACK" and box["v"] == 1)
    bad = manager.propose("bad", lambda: box.update(v=99), lambda: box.update(v=1), check_fn=lambda: box["v"] != 99)
    manager.authorize(bad, "USER")
    outcome = manager.apply(bad)
    ok("a change that fails its post-check is rolled back automatically", outcome["rolled_back"] and box["v"] == 1)
    ok("a change without a rollback action cannot even be proposed",
       _raises(lambda: manager.propose("x", lambda: None, None)))  # type: ignore[arg-type]
    ok("every step stays in the change history", len(manager.history()) == 2 and manager.history()[0]["log"])


def _raises(fn: Callable[[], Any]) -> bool:
    try:
        fn()
        return False
    except Exception:
        return True


def check_resources(core: Any) -> None:
    section("11. The request path: fast, bounded, and safe under load")

    network = core.brain_network
    unity = network.get_brain("UNITY")
    unity.think(VALEBrainState(user_message="warm up"))

    rounds = 300
    started = time.perf_counter()
    for _ in range(rounds):
        unity.think(VALEBrainState(user_message="hello"))
    per_call_ms = (time.perf_counter() - started) / rounds * 1000.0
    ok("think() adds well under 5 ms to a request", per_call_ms < 5.0, f"{per_call_ms:.3f} ms per call")

    for _ in range(1500):
        unity.think(VALEBrainState(user_message="hello"))
    ok("memory stays bounded after 1800+ requests: task store capped",
       unity.coordination_engine.to_dict()["task_count"] <= unity.coordination_engine.MAX_TASKS)
    ok("memory stays bounded: private event log capped", len(unity.state.state.events) <= unity.state.MAX_EVENTS + 5,
       str(len(unity.state.state.events)))
    ok("memory stays bounded: fabric / router / dispatcher / protocol history capped",
       unity.cognitive_fabric.diagnostics()["message_count"] <= 1000
       and len(unity.message_router._history) <= 1000
       and len(unity.event_dispatcher._history) <= 1000
       and len(unity.communication_protocol._history) <= 1000)
    ok("only the last few task states are remembered", len(unity._recent_states) <= 8)

    connector, net, u = standalone()
    errors: List[str] = []

    def worker() -> None:
        for _ in range(100):
            try:
                assert "status" in u.think(VALEBrainState(user_message="load"))
            except Exception as exc:
                errors.append(repr(exc))

    def churn() -> None:
        for i in range(30):
            name = f"TEMP{i % 3}"
            try:
                net.register(Fake(name, connector))
                time.sleep(0.002)
                net.unregister(name)
            except Exception as exc:
                errors.append("churn " + repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(8)] + [threading.Thread(target=churn)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    ok("8 threads x 100 requests while brains join and leave: no errors", not errors, str(errors[:2]))
    ok("UNITY recorded no internal errors under that load", u._internal_error_count == 0, str(list(u._internal_errors)[:1]))


def check_lifecycle() -> None:
    section("12. Lifecycle and recovery hooks")

    connector, network, unity = standalone()
    network.register(Healthy("A", connector))
    unity.sync_network()
    ok("UNITY reports a RUNNING system state when everything is connected", unity.lifecycle.system_state() == "RUNNING")
    network.register(Unreachable())
    unity.sync_network()
    ok("an integration failure moves BOTH the lifecycle state and the integration picture to DEGRADED",
       unity.lifecycle.system_state() == "DEGRADED" and unity.integration_status()["overall"] == "DEGRADED",
       f"{unity.lifecycle.system_state()} / {unity.integration_status()['overall']}")
    ok("UNITY's OWN health stays ONLINE: another component's problem is integration status, not UNITY's health",
       unity.health()["status"] == "ONLINE" and unity.health()["live"] and unity.health()["ready"])
    ok("reset() forgets volatile history, keeps registrations and re-reads the network",
       unity.reset()["ok"] and "A" in unity.connected_components())
    ok("shutdown() stops reporting RUNNING", unity.shutdown()["system_state"] == "STOPPED")
    ok("the component record keeps its lifecycle history", len(unity.lifecycle.component("A", with_history=True)["history"]) >= 3)


def run_all() -> bool:
    started = time.time()

    print("Booting the real VALE core (all brains)...")
    from ai_core import VALECore

    core = VALECore()

    check_foundation(core)
    check_discovery(core)
    check_adding_a_brain()
    check_isolation()
    check_communication()
    check_shared_state()
    check_monitor(core)
    check_authority(core)
    check_gateways()
    check_evolution()
    check_resources(core)
    check_lifecycle()

    failed = [name for name, passed, _ in _results if not passed]

    print(f"\n{'=' * 60}\nUNITY self-test: {len(_results) - len(failed)} of {len(_results)} checks passed in {time.time() - started:.1f} s")

    if failed:
        print("FAILED:")
        for name in failed:
            print("  -", name)

    return not failed


if __name__ == "__main__":
    sys.exit(0 if run_all() else 1)
