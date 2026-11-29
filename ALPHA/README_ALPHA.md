# ALPHA brain — handover

ALPHA is VALE's **execution-orchestration and performance brain**.
HEROIC decides *what* must be accomplished; ALPHA decides *how* it is executed — and reports honestly what was and was not done.

This folder is **self-contained**. Nothing outside `ALPHA/` was changed.

---

## 1. Install and test

1. Replace your repo's `ALPHA/` folder with this one (same folder names, nothing was deleted).
2. Run the tests from anywhere:

```
python ALPHA/selftest.py          # brain-level suite (152 checks)
python ALPHA/selftest.py --all    # + every engine suite in ALPHA/tests/ (471 checks in total)
```

No new dependencies. No network access needed. Python 3.12 was used for testing (see §9).

---

## 2. The connection (unchanged — this is what ai_core and the network rely on)

| What | Value |
|---|---|
| Module path | `ALPHA.alpha_brain` |
| Class | `AlphaBrain(VALEBrainInterface)` |
| Constructor | `AlphaBrain(connector)` (an optional `config` argument was added) |
| Brain name | `"ALPHA"` |
| Called by the network | `think(state)` and `receive_message(message=, state=, source_brain=, payload=)` |

`ai_core.py`, `brain_network.py`, `vale_connector.py`, `vale_brain_interface.py`, `brain_state.py` and every other brain are **untouched** (verified by a full diff against the original repo).
The end-user's final answers were compared with the original repo on 8 different prompts: **8/8 byte-identical** — ALPHA's internals cannot reach the user.

---

## 3. What ALPHA does

**In the shared pass (`think`)** — the brain network stays the runtime, so nothing is executed twice:

- reads HEROIC's handoff (`heroic_result.execution_plan.alpha_blueprint`) and **obeys HEROIC's own status** (it will not schedule a mission that needs information, is blocked, a draft, escalated or finished);
- plans: dependency graph, structure (SINGLE / SEQUENTIAL / PARALLEL / HYBRID), layers, critical path, bottlenecks, and whether parallelism is actually worth its overhead;
- resolves every task's owner against the **live** network: unavailable capabilities, **activation gaps**, **over-activation**, fallbacks, and a cross-check of HEROIC's own activation advice;
- plans verification checkpoints (it never says anything is "verified" — that belongs to MCVL / the verifier);
- **observes** what really happened from the network's events. *Planned work is never reported as done.*
- publishes only `alpha_*` shared-state keys; measures itself.

**On explicit request (`execute(...)` or the `execute` command)** — the real engine:

streaming parallel execution (a task starts the moment its prerequisites finish), bounded timeouts, bounded retries with backoff, rerouting to an alternative capability, skipping genuinely optional tasks, escalation to Supervisor, cancellation, and honest outcomes: `COMPLETED / PARTIAL / FAILED / BLOCKED / CANCELLED / TIMED_OUT`.
`dispatch=True` routes tasks to the live brains through `BrainNetwork.run_brain` — a brain runs **once** per execution however many tasks target it, and a brain the network already ran is **not** run again.

**Commands** (`receive_message`, `payload["type"]`): `plan, observe, execute, status, explain, contract, health, telemetry, learning, approve_proposal, reject_proposal, rollback_policy, report_to_heroic, cancel, reset`. `execute`/`cancel`/`report_to_heroic` are limited to HEROIC, UNITY, SUPERVISOR, OWNER, USER; policy changes and `reset` to UNITY, SUPERVISOR, OWNER, USER.

---

## 4. What every package under `ALPHA/` is now

| Folder / file | Status |
|---|---|
| `alpha_brain.py` | **Rewritten** (was an 11-line stub). Same class, same constructor. Has an import guard: if the engine ever fails to import, ALPHA degrades to an honest `ERROR` and VALE keeps running. |
| `runtime/` | **New.** Intake, capability registry + activation selector, structure analyzer, verification planner, cache manager, evidence observer, dispatcher, telemetry/policy/learning, run store. |
| `Scheduling/scheduler_engine.py` | **Rewritten.** The old engine disagreed with its own models (24 attribute and ~40 keyword mismatches) and crashed on first use. Models untouched; public names kept. |
| `Parallel/parallel_executor.py` | **Rewritten.** Real timeouts, thread-safe, streaming, honest failures. Public names kept. |
| `execution/execution_coordinator.py` | **Rewritten.** Multi-cycle loop with recovery and honest outcomes. Public names kept. |
| `Core/`, `Planning/`, `Recovery/`, `Resources/`, `Routing/`, `monitoring/`, `activation/` | **Kept.** Import-case fix (§5); small bug fixes listed in §5. |
| `Resources/` (ResourceManager), `Routing/` (ContextRouter), `Recovery/timeout_manager.py`, `activation/` | Healthy and importable, but **not used** by the v1 execution path (the executor enforces timeouts directly; the scheduler handles concurrency). Available for later. |
| `tests/` | **New.** Six engine suites (319 checks), runnable from any directory. |
| `selftest.py` | **New.** Brain-level suite (152 checks) + `--all`. |

---

## 5. Changes to your existing files (all inside `ALPHA/`)

**Import-path case fix — 11 files.** The folders are `Core`, `Planning`, `Scheduling`, `Parallel`, `Resources` but the code imported them in lowercase (`ALPHA.core…`). That works on Windows/macOS and **crashes on Linux** (Render). Only the `import` lines were changed, to match the folder names GitHub already has. Nothing was renamed.

**Real bugs fixed in existing code**

- Enum members that do not exist: `ExecutionStatus.PLANNED / EXECUTING`, `TaskStatus.PENDING`, `FailureType.EXECUTION_ERROR`, `AdmissionDecision.ADMIT` (10 references, 5 files).
- `execution_monitor.py`: read `result.completed_at`, which the model does not have.
- `brain_activation_manager.py`: called `resource_manager.admit(...)`, which does not exist.
- `recovery_manager.py`: connection failures (`COMMUNICATION`) were classed as "unknown cause, do not retry". Added the missing branch so they are retried with backoff. Deterministic bugs are still **not** retried.

None of these affected VALE before, only because the ALPHA stub imported none of this code.

---

## 6. Switches and defaults

| Setting | Default | Why |
|---|---|---|
| `AlphaConfig(report_to_heroic=...)` | **OFF** | HEROIC caches missions. Writing task results into a mission HEROIC may reuse for a later identical request could surface stale results. The protocol is implemented and tested; turn it on only after coordinating with whoever owns HEROIC. To turn on later: `AlphaBrain(self.connector, AlphaConfig(report_to_heroic=True))` in `ai_core`, or send the `report_to_heroic` command. |
| Learning | **proposals only** | A learned change takes effect only after explicit approval, within hard bounds, versioned and reversible. It can only touch timeouts and the parallelism threshold — never verification or authorisation. |
| Execution inside the shared pass | **never** | Only an explicit `execute()` runs anything. |

---

## 7. Measured numbers (build sandbox, Python 3.12 — not production)

| Measurement | Result |
|---|---|
| `think()` on HEROIC's 10-task market plan, 300 runs | p50 1.16 ms · p95 1.30 ms · p99 1.41 ms |
| 200 simultaneous passes from 8 threads | 467 ms total, no errors |
| 320-task / 624-dependency plan analysed | 142 ms |
| Parallel speed-up, 3 independent 150 ms analyses | measured > 1.3× (wall-clock, in the test) |

The 10–50 / 50–200 / 200–500 ms figures in the ALPHA document are **design targets**; the table above is what was actually measured. Cost classes and "parallel gain" in plans are **relative estimates**, labelled as such — real durations are measured only after a real execution.

---

## 8. For the other brains / the other Claude

- **HEROIC** → ALPHA is the existing handoff contract (`alpha_blueprint`). ALPHA reads HEROIC's *published state only* and imports no HEROIC code. An unknown value from a future HEROIC degrades with a warning, never an error.
- **UNITY (next integration)**: after the brains have run, call `alpha.observe(state)` (or send `{"type": "observe"}`) to get the evidence-based picture of what actually happened. ALPHA's keys: `alpha_status`, `alpha_result`, `alpha_plan`, `alpha_activation`, `alpha_observation`, `alpha_verification`, `alpha_execution`.
- **Do not edit `ALPHA/`** from the other session; run `python ALPHA/selftest.py --all` after any change near it.

---

## 9. Open decisions and honest limits

1. **ALPHA only runs for market tasks.** `brain_network.py` (≈ lines 897 and 917) lists `HEROIC + FEELINGS` for human-context and `HEROIC + MARCO` for general-reasoning tasks — ALPHA is not in them. HEROIC itself reports ALPHA as *needed but not selected* there. This was **not changed** (shared file). If you want ALPHA on every multi-task mission, it is a one-word addition in those lists, made by whoever owns that file.
2. **Python 3.13 was not available** where this was built (3.12 was). The code uses no feature removed or deprecated in 3.13 (checked statically; ran clean with deprecation warnings as errors).
3. **Never run against production, a live internet connection or the real LLM/voice layer.** The suite uses the real network, real HEROIC and the real brains, with the internet unreachable.
4. `COMPLETED_OBSERVED` means *evidence shows the work ran* (a brain's `think()` completed). It does not mean the answer is correct or verified; ALPHA never judges result quality.
5. The knowledge-base tool (`TOOL:knowledge_base`) has no executor and no completion signal. ALPHA reports it as `NOT_OBSERVABLE` and refuses to invent one.
