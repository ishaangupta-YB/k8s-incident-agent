# Architecture

One process, one SQLite file, one event log. Spec: `docs/SCOPE.md` section 5. Decisions:
`docs/decisions.md`.

## Module map and ownership

| Path | Responsibility | Built in | Depends on |
|---|---|---|---|
| `app/contracts/` | Frozen interfaces: Pydantic models, enums, Protocols, typed errors | P0 | pydantic, stdlib |
| `app/config.py` | Settings from env (stdlib), chain spec parsing | P0 | — |
| `app/ids.py`, `app/clock.py` | ULIDs, tool call and idem key formats, UTC ISO timestamps | P0 | — |
| `app/store.py` | SQLite WAL: events, runs, snapshots, leases, locks, blobs | P1 lane A | contracts, fold |
| `app/fold.py` | Pure reducer `fold(state, event) -> state` | P1 lane A | contracts |
| `app/agent/` | Loop step, context builder, prompts, budgets, loop detector | P1 lane A (P4 E, F finish) | contracts |
| `app/runtime.py` | `RunExecutor`: drive, leases, recovery, reconcile, approvals | P1 lane A | store, agent, contracts |
| `app/tools/` | Tool defs, registry (boundary: validate, guards, redact, truncate, wrap), backends | P1 lane B (kind: P3) | contracts, redact |
| `app/policy.py` | Pure `evaluate(...) -> PolicyDecision` | P1 lane B | contracts, tools/defs |
| `app/verify.py` | Criterion polling against a backend | P1 lane B | contracts |
| `app/redact.py` | Secret redaction regexes | P1 lane B | — |
| `app/llm/` | Translation, Mercury and Bedrock adapters, chain, scripted replay, pricing | P1 lane C | contracts, httpx, anthropic |
| `app/judge/` | Mercury Decide client, Bedrock judge, judge chain | P1 lane C | contracts, httpx, anthropic |
| `app/services.py` | `build_services(settings)`: store, backend, registry, planner and judge chains (live, record or replay), annotator, executor. Built once per process | P2 | everything below `api` |
| `app/agent/judging.py` | `Annotator`: triage at run start, `log_spans` and injection checks after untrusted results | P2 | contracts |
| `app/tools/backends/sim_persist.py` | `PersistentSim`: the SimCluster pickled after every call, so it survives `kill -9` | P2 | sim |
| `app/llm/demo_script.py`, `app/judge/offline.py` | Replay mode without keys: history-driven demo planner, rule-based judge | P2 | contracts |
| `app/api.py`, `app/main.py` | FastAPI routes (SCOPE §9), SSE (`EventHub` fed by store listeners), dedupe, debounce, cooldown, app lifespan, maintenance task, `web/dist` | P2 | everything |
| `web/` | Operator console (Vite, React, TS, Tailwind, shadcn) | P1 lane D | the HTTP API and event JSON |

Lanes import only `app.contracts` plus their own modules. Where one lane needs another lane's
piece, it builds a fake that implements the contract Protocol (`LLMProvider`, `Judge`,
`ClusterBackend`, `ToolRegistry`, `Verifier`, `PolicyEvaluator`, `BlobStore`). P2 swaps the
fakes for the real pieces.

## Contract import graph

```
common  <-  llm  <-  tools  <-  events  <-  api
```

`tests/test_contracts.py` enforces that contracts import only pydantic, stdlib and each other.

## Data flow of one step

```
RunExecutor.drive(run_id)  (holds the lease)
  load(run_id) -> RunState              store: snapshot + fold of later events
  reconcile_inflight(state)             tool.started without terminal -> snapshot_target -> completed(reconciled) or retry with same idem key
  control check                         cancel / pause at the boundary
  budgets, loop detector
  loop.step(state):
    append step.started
    context.build(state) -> LLMRequest  system + tools (byte-stable) + brief + history
                                         + queued steer + new recitation (history is append-only)
    planner chain.complete(req)          -> LLMResponse (+ failovers)
    append llm.failover*, llm.called(text, tool_calls)
    append tool.requested* (all calls of the turn)
    for each call:
      registry.validate / check_guards   -> tool.failed(invalid_args | guard)
      [mutation] judge evidence_supports -> llm.called(judge)
      policy.evaluate(...)               -> policy.decided
        deny    -> tool.failed(policy)
        approve -> approval.requested, run.status_changed(waiting_approval); return (no task held)
        allow   -> tool.started (write-ahead) -> registry.execute -> tool.completed | tool.failed
      [untrusted output] judge log_spans + injection -> evidence.extracted*, injection.flagged
      [mutation applied] run.phase_changed(verify), verify.started, verifier.verify, verify.result
  repeat until terminal or suspended

decide_approval(run_id, approval_id, decision)   (API, P2)
  append approval.decided (unique idem key -> second decision is 409)
  [edit] re-validate and re-run policy -> policy.decided(edited=true)
  run.status_changed(running) and re-drive
```

## Storage

The SQL schema is in SCOPE section 7. Event append and snapshot update share one transaction.
Fold semantics, meaning what each event does to `RunState`, are in `reference/events.md`. Both
`app/fold.py` and `web/src/lib/fold.ts` implement them.

## Process (P2)

`app.main.create_app()` builds `Services` in the lifespan, then:

1. Registers `EventHub.publish` as a store listener. `Store.append` calls listeners after commit,
   so SSE never sends an event that could roll back.
2. Runs `executor.recover_on_startup()`, which re-drives non-terminal runs that are not waiting
   for an operator.
3. Starts `maintenance()`. Every `APPROVAL_CHECK_S` (5 s) it expires overdue approvals (E4,
   reject with a reason). Every second tick it runs recovery again, which picks up runs whose
   lease had not yet expired at startup.

Starting a run: `POST /api/runs` (manual) and `POST /api/sim/faults` skip debounce. Webhook alerts
(`POST /api/incidents`) go through the cooldown (`COOLDOWN_S`, 300 s after the last run for the
fingerprint ended) and then the debounce (`DEBOUNCE_S`, 30 s). All three dedupe on the
fingerprint: an active run is returned as `existing`.

SSE: `GET /api/runs/{id}/stream` replays from `Last-Event-ID` (or `?last_event_id=`; the header
wins), then tails the hub. The SSE `id` is the event `seq`, `event` is the event type, and a
heartbeat comment goes out every `SSE_HEARTBEAT_S`.

Settings added in P2 (env): `SIM_STATE_PATH` (`data/sim.pkl`), `REPLAY_PATH`
(`tests/fixtures/replay/bad_deploy.jsonl`), `DEBOUNCE_S` (30), `COOLDOWN_S` (300),
`APPROVAL_CHECK_S` (5). `API_KEY` is read as a fallback for `INCEPTION_API_KEY`. `.env.example`
does not list them yet: this session's permission rule blocked reading it.
