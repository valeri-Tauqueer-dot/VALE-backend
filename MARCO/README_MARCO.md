# MARCO brain — handover

MARCO is VALE's **general and cross-domain intelligence brain**.
Its job is to *understand* a question: what is being asked, what evidence exists,
what could explain it, and — most important — **what is and is not established**.

MARCO is a **contributor, not a commander**. It never tells another brain what to do.
It never says anything is "verified" (that is MCVL's job). It never gives trade advice
(that is LEGEND's job). It never diagnoses people (that is FEELING's job).

This folder is **self-contained**. Nothing outside `MARCO/` was changed.

---

## 1. Install and test

1. Replace your repo's `MARCO/` folder with this one.
2. Run the tests from any folder:

```
python MARCO/selftest.py            # brain-level suite (141 checks)
python MARCO/selftest.py --all      # + every engine suite in MARCO/tests/ (1,116 checks in total)
```

No new packages. No internet needed. Standard library only. Python 3.12 was used for testing (see §9).

---

## 2. The connection (unchanged — this is what `ai_core` and the network use)

| What | Value |
|---|---|
| Module | `MARCO.marco_brain` |
| Class | `MarcoBrain(VALEBrainInterface)` |
| Constructor | `MarcoBrain(connector)` (an optional `config` was added) |
| Brain name | `"MARCO"` |
| Called by the network | `think(state)` and `receive_message(message=, state=, source_brain=, payload=)` |

`ai_core.py`, `brain_network.py`, `vale_connector.py`, `vale_brain_interface.py`, `brain_state.py`
and every other brain are **untouched** (checked with a full diff against your original repo:
only `MARCO/` and the finished `ALPHA/` differ).

**The user's final answers did not change.** The 8 test prompts give answers that are
**byte-identical** to the original repo (8/8). MARCO is silent by default (see §4).

---

## 3. What MARCO does

**In the shared pass (`think`)** — read-only. MARCO reads what is already in the shared state:
the user's question, HEROIC's tasks for MARCO, and any search results the network already fetched.
Then it runs ten steps: understand → scope → gather → model → explore → test → synthesize →
critique → share → learn.

It produces **one honest conclusion**. There are only four possible levels:

| Level | Meaning |
|---|---|
| `BLOCKED` | A material gap exists (for example: "compare two theories" but no theories named). MARCO says what it needs. |
| `INSUFFICIENT_EVIDENCE` | No usable evidence (none given, off-topic, or too old for a "current" question). |
| `PARTIALLY_SUPPORTED` | Some evidence exists. The limits are listed. Contradictions are shown, never hidden. |
| `SUPPORTED` | Two or more **independent**, relevant, fresh-enough sources agree, and nothing material is contradicted. Even then the statement is a **quotation from the sources**, not MARCO's own claim. |

Causal, forecast, "what if", comparison, how-to, pattern, explanation, problem and
decision questions **can never be SUPPORTED** just because sources agree (my decision — see §8).
`SUPPORTED` is possible only for fact, definition and history look-ups.

Every statement MARCO makes is stored in an **epistemic ledger** under one of eight labels:
`EVIDENCE, FACT, INFERENCE, HYPOTHESIS, SCENARIO, UNCERTAINTY, CONTRADICTION, UNKNOWN`.
The ledger **refuses** to let a statement move up without proof. For example: a FACT needs
evidence and a context; a HYPOTHESIS carries no confidence; a SCENARIO carries no probability;
and **only a verifier that is not MARCO can turn a hypothesis into a fact**.

**What MARCO builds from a question** (all in `think()`, all from the supplied evidence only):

- question analysis (intent, domain, time-sensitivity, the relation asked, gaps);
- source assessment (site type, publication date, relevance, **independence**);
- contradiction candidates and agreement between sources;
- a list of **competing explanations** (direct, reverse, common cause, mediated, coincidence,
  measurement) with the observations that would decide between them;
- scenario, comparison, problem and analogy **frames** (when the question asks for them);
- statistics on a series you supply (trend, anomalies, change point, correlation, lead-lag),
  always labelled "association only, not causation";
- a **self-critique** (15 rules). A HIGH issue lowers the conclusion by one level. A failed
  consistency check makes MARCO **withhold** the conclusion (fail closed).

**On request (`receive_message`)** — 18 commands, listed in §5.

---

## 4. What is OFF by default

| Setting | Default | Why |
|---|---|---|
| **MARCO's voice** | **OFF** | The user's answers must not change. To turn it on: set `VALE_MARCO_SPEAK=1` (or `MarcoConfig(speak=True)`). Then MARCO adds **one short sentence, only when it cannot support an answer** — for example *"I can't give an evidence-backed answer to this yet. To analyse it properly I would need to know which two theories you want compared. I won't invent the missing details without that."* It never speaks when the conclusion is SUPPORTED, and never gives advice. |
| Searching | **never in `think()`** | Only the `research` command searches, and only for an authorised caller. |
| Monitoring | **on demand only** | There is no background service. `status()` always says `continuous_monitoring: False`. |
| Knowledge | **candidates only** | MARCO proposes knowledge candidates. Nothing is ever accepted automatically. |
| Saving to disk | **off** | Everything is in memory. Set `VALE_MARCO_STORE_DIR` to save the knowledge candidates to a file. |

---

## 5. Commands (`payload["type"]`) and who may use them

| Command | What it does | Who may use it |
|---|---|---|
| `analyze` | Analyse a question (+ optional evidence, series, drivers) | anyone |
| `research` | Search the web, then analyse what came back | HEROIC, UNITY, SUPERVISOR, OWNER, USER |
| `patterns`, `scenario`, `compare` | Run one framework on supplied input | anyone |
| `critique`, `explain` | Re-review / explain a stored analysis in plain words | anyone |
| `knowledge` | `list / search / get / stats` | anyone |
| | `accept / reject / revise / supersede / rollback / link_contradiction` | HEROIC, UNITY, SUPERVISOR, OWNER, USER |
| | `attach_verification` | the above + COGNITIVE, MCVL |
| `record_verification` | Return a verifier's verdict (the only way a claim can be promoted) | HEROIC, UNITY, SUPERVISOR, OWNER, USER, COGNITIVE, MCVL — and **never MARCO** |
| `watch`, `unwatch`, `ingest` | On-demand change detection | HEROIC, UNITY, SUPERVISOR, OWNER, USER |
| `monitor_status`, `status`, `contract`, `health`, `telemetry` | Read-only | anyone |
| `reset` | Clear working memory and telemetry. **Keeps the knowledge store.** | UNITY, SUPERVISOR, OWNER, USER |

---

## 6. What every file is

| File | What it is |
|---|---|
| `marco_brain.py` | **Rewritten** (was a stub). Same class and constructor. Has an **import guard**: if the engine ever fails to import, MARCO becomes an honest `ERROR` and VALE keeps running. |
| `engine/question.py`, `temporal.py`, `lexicon.py`, `models.py` | From the earlier session (small fixes, see §7). |
| `engine/sources.py` | Site type, publication date, relevance, independence groups. |
| `engine/evidence.py` | Numbers, sentences, contradiction candidates, agreement. |
| `engine/ledger.py` | The epistemic ledger and its rules. |
| `engine/patterns.py` | Statistics (checked against numpy/scipy; no dependency on them). |
| `engine/causal.py`, `scenarios.py` | Competing explanations; scenario/problem/comparison/analogy frames. |
| `engine/world.py` | Light picture of entities. Co-occurrence is **never** called "causes". |
| `engine/critic.py` | The self-critic (15 rules). |
| `engine/verification.py` | Verification requests out, verdicts in. |
| `engine/knowledge.py` | Controlled knowledge store (versions, review, rollback, expiry). |
| `engine/monitor.py` | On-demand change detection. |
| `engine/telemetry.py`, `store.py` | Measured counters; bounded analysis store. |
| `engine/synthesis.py` | Runs the ten steps and builds the contract. |
| `tests/` | 14 engine suites (975 checks). |
| `selftest.py` | Brain-level suite (141 checks) + `--all`. |

---

## 7. Changes to files from the earlier session (all inside `MARCO/engine/`)

Found by testing, fixed, and covered by tests:

- `temporal.py`: a date given only as a **year or month** was read in its most favourable way, so a
  source dated just "2026" could look FRESH. Now the **oldest** reading is used. A publication date in
  the **future** is reported `FUTURE_DATED` and not trusted.
- `question.py`: "lessons from 2008 **for today**" is no longer treated as a request for live data;
  plural words ("recessions") now match; "what was / when did / how many" are recognised as fact look-ups.
- `lexicon.py`: four unambiguous finance words added.

---

## 8. Decisions I took without asking (change them if you disagree)

1. **SUPPORTED is rare on purpose** (see §3). Only fact/definition/history look-ups can reach it.
2. **ECB and Eurostat count as two independent sources** (EU institutions are separate); two pages on the same site count as one.
3. **Lead-lag on two trending series is computed on the changes**, not the levels (two trending series correlate at every lag, which would look like a "lead").
4. **If MARCO's own checks fail** it withholds the conclusion and offers only a fixed holding sentence (or nothing).
5. **Knowledge candidates are proposed automatically** (memory only, never accepted). Turn off with `MarcoConfig(propose_knowledge=False)`.
6. **The contribution has `confidence=0.0`** on purpose: MARCO gives no probability. Read `conclusion.status` and the limits instead.

---

## 9. Measured numbers (build sandbox, Python 3.12.3 — **not production**)

| What | Result |
|---|---|
| `think()` on the real network state, 60 passes | p50 **6.8 ms** · p95 **7.4 ms** · max 21.9 ms |
| One analysis, 2 sources (engine only) | p50 **1.9 ms** · p95 **2.1 ms** |
| One analysis, **60 sources × 3–4 highlights** | **69–92 ms** |
| 8 threads × 15 rounds of passes + commands | 936 ms, no errors |
| Statistics (trend, correlation, t-values) | match numpy/scipy |

MARCO's design sets **no latency target**, so none is claimed.

---

## 10. For UNITY and the other brains

**What UNITY should read** (all published by MARCO in the shared state):

| Key | Contains |
|---|---|
| `marco_status` | tiny summary: status, conclusion level, analysis id |
| `marco_result` | the compact result of the pass (conclusion, limits, gaps, tasks, counts) |
| `marco_analysis` | the full contract (claims, sources, alternatives, critique…), shortened for the state |
| `marco_verification_requests` | **route these to COGNITIVE / MCVL**. Send verdicts back with `record_verification`. |
| `marco_knowledge_candidates` | proposals only |

Events: `marco_analysis_ready`, `marco_analysis_blocked`, `marco_observation_updated`, `marco_error`.
After the other brains have run, call `marco.observe(state)` for an up-to-date picture.

**Do not:**
- show `conclusion.statement` to the user as a fact (it is "what the sources report, not verified");
- treat `proposed_voice` as truth (it is only a sentence about what is missing);
- skip verification because MARCO's self-critic was clean (self-critique is **not** proof);
- edit `MARCO/` from another session. Run `python MARCO/selftest.py --all` after any change near it.

---

## 11. Open decisions and honest limits

1. **MARCO only runs when the network selects it** (general-reasoning tasks). `brain_network.py` does not
   list it for market or human-context tasks. This was **not changed** (shared file).
2. **MARCO has no language model and no built-in world knowledge.** It cannot answer "why does inflation
   affect currency values" by itself. With no evidence it returns `INSUFFICIENT_EVIDENCE` plus a clear frame.
   The user's real answer still comes from the other layers.
3. Question analysis is **lexical** (word lists). It can miss meaning, and it supports **English only**.
4. "Independent" means *different site and not copied text*. It cannot prove a story did not come from one origin.
5. Nothing calls `record_verification` yet. **Wiring the verdicts back is a job for the UNITY integration.**
6. The `research` command uses the connector's search. It was tested with a stand-in (no internet here).
7. Memory is in the process only: a restart forgets analyses and watches (knowledge only if `VALE_MARCO_STORE_DIR` is set).
8. **Python 3.13 was not available** here. A static scan found no removed modules or APIs, and the whole
   suite passes with `-X dev` and deprecation warnings as errors.
9. Never run against production, the real internet, or the real language-model/voice layer.
