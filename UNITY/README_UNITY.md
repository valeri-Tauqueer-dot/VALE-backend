# UNITY — Integration Brain (v0.3.0)

UNITY makes VALE operate as **one coherent system**. It connects the brains, keeps shared state honest, and makes
disconnections and contract mismatches visible. It does **not** do any other brain's thinking.

> One coherent VALE system. Distinct specialist responsibilities. Shared cognitive infrastructure.
> Traceable and controlled integration.  — UNITY blueprint

Run its tests from the repository root:

    python -m UNITY.selftest        # 124 checks, ~2 s, runs against the real network with all real brains

---

## 1. How to add a new brain (nothing else changes)

**Step 1 — write the brain the way the others are written.** Subclass `VALEBrainInterface`, give it a `brain_name`, a
`think(state)` and (to be messageable) a `receive_message(message, state, source_brain, payload)`.

**Step 2 — register it on the network** (the same line `ai_core.py` already uses for every brain):

    network.register(MyNewBrain(connector))

**That is all.** UNITY discovers it on its own, on the very next call, with no change to UNITY and no change to any other
brain. It will be described, validated against the contract, connected to the registry / capability map / fabric,
reachable through `unity.send_message("UNITY", "MYNEWBRAIN", ...)`, health-observed, and shown in diagnostics. If it is
later removed, UNITY marks it **unavailable** and sends to it fail honestly — it is never shown as "still there".

Three optional methods make UNITY's picture of your brain richer. None is required:

| Optional method | If you add it | If you don't |
|---|---|---|
| `unity_manifest()` returning `{"category", "role", "version", "capabilities", "contract_version"}` | UNITY uses your declared role and capabilities (any capability name is accepted) | UNITY infers a minimal manifest, marks it `inferred`, and warns that capabilities are unknown |
| `health()` returning `{"live": bool, "ready": bool, "status": "ONLINE"}` | Your brain can be reported ONLINE | Health is shown as **REACHABLE (unverified)** — never "healthy" |
| `receive_message(...)` | Other brains can message yours | UNITY connects it but marks the connection degraded: "cannot be messaged" |

A brain that implements neither `think()` nor `receive_message()`, or declares an unsupported contract major version, is
recorded as **incompatible** and quarantined with the reason — visibly, without affecting anyone else.

**One thing UNITY deliberately does not do:** decide which brain handles a *user request*. That is the network's planner
(`BrainNetwork.build_task_plan` / `CAPABILITY_TO_BRAINS` in `brain_network.py`) and ALPHA's job, and that file was not
changed. So a new brain is integrated and reachable immediately, but to have the planner *choose* it for user questions,
add its capability to the planner's mapping when you decide its routing. Adding a brain never requires touching UNITY.

**Adding a supporting system (MEMORY, KNOWLEDGE, MCVL, ...)** works the same way: register it on the network (or call
`unity.connect_component("MEMORY", instance)` if it is not a brain). The Memory/Knowledge gateway and the verification
gateway start using it automatically; until then they answer `UNAVAILABLE` rather than inventing anything.

---

## 2. What UNITY does for every request

`UnityBrain.think(state)` runs on every request (about **0.15 ms**) and:

1. **Discovers** any brain that joined, left or was replaced on the network.
2. Opens a task context that carries the **network's own task id** (traceability across hand-offs).
3. Publishes the integration picture into the shared brain state under its **own namespace only**:
   `unity_status`, `unity_integration`, `unity_connected_brains`.
4. Returns that picture (`INTEGRATION_READY`, or `INTEGRATION_DEGRADED` when something is wrong).

It never runs another brain's `think()`, never adds a contribution to the answer, and never raises: a failure inside
UNITY becomes a degraded result, not a failed request.

**Working with SUPERVISOR.** UNITY owns integration visibility; SUPERVISOR owns operational incidents and recovery.
UNITY hands operational problems to SUPERVISOR with SUPERVISOR's documented `signal` command (rate-limited so it cannot
flood it), and answers SUPERVISOR's `supervisor_alert` escalation by recording it and refreshing its own picture. UNITY
never restarts, resets or repairs a brain. If SUPERVISOR is not connected, UNITY says the incident was **not** handed over.

**Messages UNITY understands** (`receive_message`, `payload["type"]`): `status`, `health`, `sync`, `components`,
`contract`, `supervisor_alert`, `state_write`, `state_read`, `resolve_conflict`. The sender is the identity the transport
supplies, never one claimed inside the payload.

---

## 3. Honesty rules (the behaviour the blueprint asks for)

* **Delivered is not accepted is not processed.** `DELIVERED` only when a live handler received it; a node nobody listens
  on is `ACCEPTED_NO_HANDLER`; a refusal is `REJECTED`; unknown/unavailable is `FAILED`; old is `EXPIRED`. `processed` is
  true only when the recipient itself reported success.
* **No healthy-by-silence.** Overall health is `HEALTHY` only when every connected component reports ONLINE. A component
  with no usable `health()` makes it `PARTIAL`. Right now FEELINGS, COGNITIVE and DRIVER expose no `health()`, so the real
  system reads `PARTIAL` — that is the truth, not a fault.
* **Declared is not connected.** MEMORY, KNOWLEDGE, REASONING, EVOLUTION, MCVL and UNITY_CELL_FABRIC are declared by the
  blueprint but not built. They are listed as *declared, not connected*, unavailable, and cannot be activated.
* **Shared state:** one owner per key; versions with compare-and-set; stale updates become **preserved conflicts** (both
  values kept), never silent overwrites; private namespaces; credential-like keys refused; freshness limits; audit trail.
* **Controlled evolution:** a change needs an apply *and* a rollback action, must be authorized by someone other than its
  proposer, is checked before and after, and rolls itself back if the check fails. UNITY never rewrites code.

---

## 4. What the audit of the original UNITY found (and fixed)

| Found in the original code | Now |
|---|---|
| `validate()` reported **INVALID at boot** (it called a method that needs an argument) | Valid; each component gets a no-argument `self_check()` |
| **5 of 15 public methods crashed** (`create_execution`, `send_message`, `broadcast_message`, `synthesize`, `snapshot`) — wrong arguments between `UnityBrain` and its own subsystems | All 16 run, and are tested |
| `MessageRouter` called the fabric with the wrong arguments (so **no message could be sent**) and lost handlers on registration | Fixed end to end |
| The fabric reported **DELIVERED to nodes with no handler** (every node was a placeholder) | Honest statuses (above) |
| A `TypeError` raised *inside* a recipient made the fabric **deliver the same message twice** | Signature-based delivery: exactly once |
| Brain lists were **hard-coded** (and named `FEELING`, omitted `COGNITIVE` and `DRIVER`), so a new brain meant editing UNITY | Live discovery; aliases resolve (`FEELING`→`FEELINGS`) |
| Unknown capability names were rejected (silently) | Created on demand |
| Errors swallowed with `except: pass` | Recorded; UNITY reports DEGRADED |
| **No bounded buffers anywhere** while UNITY runs on every request → slow memory growth (SUPERVISOR watches memory) | Every history is capped |
| `receive_message` only logged SUPERVISOR's escalation; reply shape differed from other brains | `supervisor_alert` handled; standard reply shape |
| No self-test | `python -m UNITY.selftest` |

Nothing outside `UNITY/` was modified (verified by diffing against the original zip). The other brains' own self-tests
give identical results before and after.

## 5. Where each blueprint module lives

| Blueprint module | Location |
|---|---|
| UNITY entry point | `unity_brain.py` |
| Contract / Schema Manager | `contracts/` |
| Integration Registry | `integration/brain_registry.py`, `capability_registry.py`, `brain_activation.py` |
| Brain Adapter + discovery | `integration/brain_adapter.py`, `integration/network_bridge.py` |
| Cognitive Fabric / Event Bus / Routing | `cognitive_fabric.py`, `communication/`, `routing/` |
| Shared State Coordinator | `state/shared_state.py` |
| Lifecycle Coordinator | `lifecycle/` |
| Integration Monitor | `monitor/` |
| Memory / Knowledge Gateway, MCVL adapter | `gateways/` |
| Version / Rollback Manager | `evolution/` |

## 6. Known limits (stated plainly)

* **Final user-facing synthesis and routing policy are postponed**, as the blueprint decided. `synthesize()` exists and
  works structurally, but `think()` does not call it and the network does not route through it.
* **No preemptive timeouts.** Everything runs in one process; a brain whose `receive_message()` hangs would block that
  call (SUPERVISOR documents the same limit). For `health()`, a slow answer makes UNITY stop asking for 5 minutes.
* `register_brain()` records a brain structurally; to integrate a *live* object use the network or `connect_component()`.
* UNITY_CELL_FABRIC remains declared only: the blueprint says its design still needs approval.
