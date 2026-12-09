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
| `app/api.py`, `app/main.py` | FastAPI routes, SSE, wiring | P2 | everything |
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
