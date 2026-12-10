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
| `app/agent/judging.py` | `Annotator`: triage at run start, `log_spans` and injection checks after untrusted results; a code instruction pattern flags injection when the judge does not (ADR-029) | P2, P4 lane G | contracts |
| `app/agent/loop_detector.py`, `app/agent/budgets.py` | Loop detector (`repeat`, `denied_repeat`, `no_new_evidence` on output digests from `tool.completed` events, ADR-024); budgets with 80% warnings and terminal `budget_exceeded`, wall clock net of operator wait | P1 lane A, P4 lane E | contracts |
| `app/agent/quarantine.py` | Code-built log summary (`error_signatures`, counts, `first_seen`) at the start of every `get_logs` result; quarantined view that replaces a judge-flagged output in the planner's history (ADR-023) | P4 lane E | contracts |
| `app/agent/compaction.py`, `app/agent/context.py` | Context builder with per-layer token estimates (`context_layers`); compaction over the history soft cap: restorable stubs, then a summary by the summarizer chain or by code (ADR-025) | P1 lane A, P4 lane F | contracts, store blobs |
| `app/agent/tokens.py` | Deterministic token estimates (about 4 chars per token) for context budgets and the context bar | P4 lane E | contracts |
| `app/memory.py` | Long-term episodic memory: `MemoryStore` (SQLite table plus FTS5), `Memory` (recall before step 1, propose before `run.finished`, promote by operator or verified resolution), TTL and staleness (ADR-026) | P4 lane H | store, redact, agent |
| `app/otel.py`, `app/otel_proto.py`, `scripts/otel_export.py` | OTel GenAI trace per finished run, built from the event log; OTLP/HTTP protobuf encoded with the stdlib; re-export script (ADR-027) | P4 lane H | store, httpx |
| `app/tools/backends/sim_persist.py` | `PersistentSim`: the SimCluster pickled after every call, so it survives `kill -9` | P2 | sim |
| `app/llm/demo_script.py`, `app/judge/offline.py` | Replay mode without keys: history-driven demo planner, rule-based judge | P2 | contracts |
| `app/api.py`, `app/main.py` | FastAPI routes (SCOPE §9), SSE (`EventHub` fed by store listeners), dedupe, debounce, cooldown, app lifespan, maintenance task, `web/dist` | P2 | everything |
| `app/api_memory.py` | `GET /api/memory` (live memories, staleness checked once per target) and `POST /api/runs/{id}/memory/promote` | P4 lane H | memory, store |
| `evals/` | Scenario evals: TOML scenarios, in-process trial harness with a scripted operator, code graders, judge J, pass^k report, `make eval` (ADR-028, `docs/reference/evals.md`) | P4 lane G | services, sim |
| `app/tools/backends/kubectl.py` | `Kubectl`: argv-only `kubectl` runner (agent kubeconfig, request timeout, no inherited `KUBECONFIG`), stderr to `ToolErrorClass` | P3 | contracts |
| `app/tools/backends/kind*.py` | `KindBackend` (`kind.py`), kubectl JSON to sim-shaped text (`kind_render.py`), atomic JSON patches (`kind_patch.py`), `error_rate` from access logs and `memory_usage_mb` from metrics-server (`kind_metrics.py`) | P3 | kubectl, sim_render |
| `kind/`, `chaos/`, `scripts/kind-*.sh`, `scripts/verify-rbac.sh` | Kind cluster, demo app, manifests, RBAC, fault scripts, `make up`/`down`/`verify-rbac` | P3 | docker, kind, kubectl |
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
    compactor.maybe_compact(run)          over the history cap: context.compacted (stubs, summary)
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
`APPROVAL_CHECK_S` (5). `API_KEY` is read as a fallback for `INCEPTION_API_KEY`. All of them are
documented in `.env.example` (P3).

## Kind tier (P3)

`BACKEND=kind` swaps `PersistentSim` for `KindBackend(AGENT_KUBECONFIG)`; `build_services`
refuses to start if the kubeconfig file is missing. Everything above the backend (registry,
policy, verify, runtime, API, console) is unchanged. Decisions: ADR-021, ADR-022.

```
make up ─► kind create cluster (kind/cluster.yaml) ─► docker build demo-api 1.4.2, 1.4.3, 2.0.0
        ─► kind load (single-platform archives) ─► apply kind/app.yaml, kind/rbac.yaml
        ─► metrics-server (kind/metrics-server, two stages: workload, then the APIService)
        ─► .kube/admin.kubeconfig (setup, chaos) + .kube/agent.kubeconfig (bound SA token)

agent ─► Registry ─► KindBackend ─► Kubectl ─► kubectl --kubeconfig=.kube/agent.kubeconfig ...
                                              (argv list, -o json, --request-timeout=10s)
```

Cluster: namespace `demo` with `api` (3 replicas, 128Mi limit, readiness on `/healthz`, which
checks redis), `redis` and `loadgen` (one request a second to `api`, so the access log carries
traffic). metrics-server v0.9.1 runs in `kube-system`. The agent ServiceAccount
`incident-agent/incident-agent` may read pods, logs, events, deployments, ReplicaSets and pod
metrics in `demo` and patch deployments there, nothing else (`make verify-rbac`).

| Tool | kubectl calls | Notes |
|---|---|---|
| `list_pods` | `get pods`, `get replicasets` | revision from the owning ReplicaSet; last termination reason and exit code |
| `get_deployment`, `rollout_history` | `get deployment`, `get replicasets`, `get pods` (by selector) | describe-style text; last-applied annotation hidden |
| `get_events` | `get events` | events of the object and its children, last hour |
| `get_logs` | `logs --tail --previous --container` | NotFound says the pod was replaced (retryable) |
| `get_metrics` | as above plus `logs --since`; memory: `get --raw=/apis/metrics.k8s.io/v1beta1/namespaces/<ns>/pods?labelSelector=...` | `error_rate` from access logs (per minute); `memory_usage_mb` is the mean over sampled pods, with each pod's MiB or `no sample`; restarts and ready replicas point-in-time; no metrics API or RBAC refusal reads "not available" |
| mutations | `get` then one `patch --type=json` | generation test + change + idem annotation (atomic); repeated idem key is a no-op |
| `dry_run` | the same patch with `--dry-run=server` | diff of live versus server answer; `resolved_args` fills `to_revision` |
| `snapshot_target`, `check` | `get deployment`, `get replicasets`, `get pods` | `check` needs `observedGeneration == generation` |

Errors: `(NotFound)` is `not_found`; `(Forbidden)` and `(Unauthorized)` are `permanent`
("refused by RBAC"); timeouts, connection errors, `(Conflict)`, 5xx and "waiting to start:
ContainerCreating" are `transient` (retryable); `(Invalid)` and selector parse errors are
`invalid_args`; a failed generation test is `stale`; anything else is `permanent`.

Faults (`make chaos-*`, as the admin): `bad-deploy` (2.0.0 with `ALLOC_MB=256`, OOMKilled),
`bad-config` (1.4.3, then `REDIS_URL` dropped, exit 1), `redis-zero`, `injection` (a planted
log line; no alert by itself), `reset` (apply, then `replace` each Deployment, so env the faults
added is removed). After the symptoms develop each posts the Alertmanager
webhook to `AGENT_URL/api/incidents`, re-posting while the agent answers `debouncing`.
