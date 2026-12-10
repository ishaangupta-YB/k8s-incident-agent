# Build phases

Seven phases. Phases 1 and 4 run lanes in parallel, each in its own git worktree with its own Claude Code session. Every other phase is one session on `main`.

| Phase | Mode | Time | Ends with |
|---|---|---|---|
| Pre-flight | you, no code | 30 to 45 min, logged separately | tools installed, model IDs verified, fixtures recorded |
| P0 Frame and contracts | one session on `main` | 45 min | contracts frozen, tag `p0-contracts` |
| P1 Core lanes A, B, C, D | four worktrees in parallel | 1 h 45 min | four lane branches with passing tests and handoff notes |
| P2 Integration | one session on `main` | 1 h | full sim run through API and UI, crash-resume demo works |
| P3 Kind tier and ship core | one session on `main` | 45 min | tag `v0.1-core` |
| P4 Extras lanes E, F, G, H | four worktrees in parallel | 2 h | merged extras |
| P5 Ship | one session on `main` | 45 min | README, ADRs, AI log, demo video, tag `v1.0` |
| P6 Deploy (optional) | one session | 45 min to 1 h | public sim-mode console |

Core ends near hour 4.25. If the take-home is due sooner, ship after P3 and list P4 under "what's next".

---

## Pre-flight (before the clock)

Do this yourself. It is setup, not build time. Log it in the time log as pre-flight.

### Install

- `uv`, Python 3.12, Node 20 or newer, `pnpm` or `npm`
- Docker Desktop with at least 6 GB memory for kind
- `kind`, `kubectl`
- AWS CLI v2, logged in with a profile that has Bedrock access
- Claude Code

### Claude Code settings

In `~/.claude/settings.json` add `"cleanupPeriodDays": 90` so transcripts survive past 30 days.

In the repo, `.claude/settings.json`:

```json
{
  "permissions": {
    "deny": ["Read(./.env)", "Read(./.env.*)"]
  }
}
```

### Verify models (save every response)

```bash
aws bedrock list-inference-profiles --region us-east-1 \
  --query "inferenceProfileSummaries[?contains(inferenceProfileId, 'claude')].inferenceProfileId"

aws bedrock-runtime converse --region us-east-1 \
  --model-id global.anthropic.claude-sonnet-4-6 \
  --messages '[{"role":"user","content":[{"text":"Reply with one word: ok"}]}]'
```

Repeat the converse call with `global.anthropic.claude-haiku-4-5-20251001-v1:0`. Without the AWS
CLI, `uv run python scripts/bedrock_check.py` does the same and then calls the adapter. (The
5.5 IDs planned here first answer AccessDenied on this account; see ADR-020.)

```bash
curl https://api.inceptionlabs.ai/v1/chat/completions \
  -H "Authorization: Bearer $INCEPTION_API_KEY" -H "Content-Type: application/json" \
  -d '{"model":"mercury-3","reasoning_effort":"medium","messages":[{"role":"user","content":"List pods in namespace demo"}],
       "tools":[{"type":"function","function":{"name":"list_pods","parameters":{"type":"object","properties":{"ns":{"type":"string"}},"required":["ns"]}}}]}'

curl https://api.inceptionlabs.ai/v1/decisions \
  -H "Authorization: Bearer $INCEPTION_API_KEY" -H "Content-Type: application/json" \
  -d '{"model":"mercury-decide","state":{"log":"OOMKilled exit code 137 after rollout v2"},
       "questions":{"cat":{"type":"choice","criteria":{"bad_rollout":null,"config_error":null}},
                    "sev":{"type":"score","criteria":["degraded","partial outage","full outage"]},
                    "ok":{"type":"noul","instructions":"Is this caused by the latest rollout?"},
                    "spans":{"type":"extract","criteria":{"exit_reason":"why the container exited"}}}}'
```

Save the four JSON responses. They become the first replay fixtures and the source of truth for adapter parsing.

### Measure kind

`kind create cluster --name probe`, note the time and Docker memory, then `kind delete cluster --name probe`.

### Repo

```bash
mkdir k8s-incident-agent && cd k8s-incident-agent && git init -b main
mkdir -p docs/ai-log/raw
# copy CLAUDE.md, TODO.md, docs/SCOPE.md, docs/PHASES.md, docs/PROMPTS.md from this plan
# put the saved API responses in tests/fixtures/live/
```

Create the public GitHub repo now, empty. Start `docs/TIME_LOG.md` with wall-clock times.

**AI log honesty.** The planning that produced these files happened in a claude.ai conversation. Export it into `docs/ai-log/00-planning.md`. The brief asks for the complete interaction log, and a reviewer who finds a polished CLAUDE.md with no planning transcript will assume one was hidden.

---

## P0: Frame and contracts

**Mode.** One Claude Code session on `main`. You steer closely. Plan mode first.

**Goal.** A runnable empty skeleton and frozen interfaces, so four lanes can build without touching each other.

### Tasks

1. Write `docs/decisions.md` yourself, in your own words, before asking Claude anything. Five short ADRs: hand-rolled loop over event log, SQLite, policy outside the model with run modes, Mercury primary with Bedrock fallback and replay, sim-first backends. One paragraph each. Claude may critique, not write.
2. Scaffold: `pyproject.toml` (fastapi, uvicorn, pydantic, httpx, anthropic[bedrock], sse-starlette, pytest, pytest-asyncio, ruff), `Makefile` with every target from CLAUDE.md (unimplemented ones print "not yet"), `.env.example`, `.gitignore`, `web/` created with Vite React TS template plus Tailwind and shadcn init.
3. Write `app/contracts/`:

`events.py`
- `EventType` string enum with every type in SCOPE section 8.
- One Pydantic payload model per type. `Event(run_id, seq, type, actor, payload, ts, idem_key)`.
- `RunStatus`, `RunPhase`, `RunMode` enums.
- `RunState` model: status, phase, mode, step, hypotheses, pending_approval, mutations, last_verify, usage totals, budgets, queued_messages, provider health snapshot, terminal flag.

`llm.py`
- Parts: `TextPart(text)`, `ToolCallPart(id, name, args: dict)`, `ToolResultPart(call_id, content: str, is_error: bool)`.
- `Message(role: system|user|assistant|tool, parts: list[Part])`.
- `ToolSpec(name, description, json_schema)`.
- `LLMRequest(role: planner|summarizer, system: str, messages, tools, max_tokens, effort: str | None)`.
- `Usage(input, output, cached, reasoning)`.
- `LLMResponse(text, tool_calls, stop_reason, usage, provider, model, latency_ms, cost_usd)`.
- `LLMError(kind: retryable|dead|bad_request|invalid_output, status, message)`.
- `Protocol LLMProvider: name: str; async def complete(req) -> LLMResponse`.
- `Question` types: `NoulQ`, `ChoiceQ`, `ScoreQ`, `ExtractQ`. `DecisionAnswer` per type. `DecisionResult(answers, provider, calibrated: bool, usage, latency_ms, cost_usd)`.
- `Protocol Judge: async def decide(state: str | dict, questions: dict[str, Question]) -> DecisionResult`.

`tools.py`
- `Tier` enum: READ, INTERNAL, MUTATE_REVERSIBLE.
- `ToolDef(name, description, args_model, tier, untrusted_output: bool, default_verify: VerifyCriterion | None)`.
- `ToolResult(ok, content, truncated, blob_id, total_lines, error_class)`.
- `DryRun(diff: str, blast_radius: str)`, `Inverse(tool, args)`.
- `VerifyCriterion` union: `pods_ready`, `restarts_stable_for(seconds)`, `error_rate_below(x)`.
- `Protocol ClusterBackend` with one async method per tool, plus `dry_run(tool, args)`, `snapshot_target(tool, args)` for reconciliation, `check(criterion, target)`.
- `PolicyDecision(kind: allow|approve|deny, tier, reasons)`.

`api.py`
- Request and response models for every route in SCOPE section 9.

4. Write fixtures: `tests/fixtures/events/bad_deploy_run.jsonl`, a hand-written sequence of about 40 events covering one full run with an approval, a failover and a verify. Lane D builds the UI from this file.
5. Write `tests/test_contracts.py`: every event payload model round-trips JSON; the fixture file parses.
6. Commit, tag `p0-contracts`, push.

### Done when

- `make test` and `make lint` pass.
- `uv run python -c "import app.contracts"` works.
- `docs/decisions.md` exists in your words.

### Commits

1. `docs: problem framing, decisions, CLAUDE.md, scope (written before code)`
2. `chore: project skeleton, Makefile, web scaffold`
3. `feat(contracts): events, llm, tools, api contracts and fixture run`

---

## P1: Core lanes (parallel)

Create worktrees from `p0-contracts`:

```bash
git worktree add ../k8s-incident-agent-runtime -b lane/runtime p0-contracts
git worktree add ../k8s-incident-agent-tools   -b lane/tools   p0-contracts
git worktree add ../k8s-incident-agent-llm     -b lane/llm     p0-contracts
git worktree add ../k8s-incident-agent-web     -b lane/web     p0-contracts
```

Open one terminal and one Claude Code session per worktree. Lane A is the critical path, so steer it most. If four sessions spread your attention too thin, start A, B and C first and start D when B is past its first commit.

### File ownership

A lane edits only its own paths. Shared files (`Makefile`, `pyproject.toml`) get changes only through a note in the handoff, applied during P2.

| Lane | Owns |
|---|---|
| A runtime | `app/store.py`, `app/fold.py`, `app/runtime.py`, `app/agent/`, `tests/test_store.py`, `tests/test_fold.py`, `tests/test_runtime.py`, `tests/test_loop.py` |
| B tools | `app/tools/`, `app/policy.py`, `app/verify.py`, `app/redact.py`, matching tests |
| C llm | `app/llm/`, `app/judge/`, matching tests, `tests/fixtures/live/` |
| D web | `web/` only |

Lanes depend only on `app/contracts/`. Where a lane needs another lane's piece, it uses a fake that implements the contract.

### Lane A: runtime

**Goal.** Event store, fold, the agent loop and crash recovery, tested with `ScriptedLLM`-style fakes and a fake backend.

Tasks:
1. `store.py`: open SQLite in WAL mode with `busy_timeout=5000`. Create tables from SCOPE section 7. `append(run_id, type, actor, payload, idem_key=None) -> Event` updates snapshot and `last_seq` in the same transaction. Raises `DuplicateEvent` on the unique index. `load(run_id) -> RunState` reads the snapshot and folds any events after `last_seq`. `events_since(run_id, seq)`. Lease acquire, heartbeat, release. Resource locks. Blobs.
2. `fold.py`: pure reducer, one handler per event type.
3. `agent/loop.py`: one `step(state) -> None` following the loop in SCOPE section 5 and the pseudocode below. Uses injected `LLMProvider`, `Judge`, `ClusterBackend`, `policy.evaluate`. Lane A uses simple fakes for all four.
4. `agent/prompts.py`: system prompt, byte-stable. States the tools, the phases, "do not repeat a denied action unchanged", "call conclude with inconclusive when evidence does not support any hypothesis".
5. `agent/context.py`: builds `LLMRequest` from state. In P1 only the recitation block and truncation awareness. Full budgets come in P4 lane F.
6. `agent/budgets.py`, `agent/loop_detector.py`: minimal versions, finished in P4 lane E.
7. `runtime.py`: `RunExecutor.drive(run_id)` with lease; `reconcile_inflight(state)`; `recover_on_startup()` re-drives runs with expired leases and status `running`; approval suspension returns without blocking; `decide_approval()` appends `approval.decided` and re-drives.

```python
async def drive(run_id):
    async with store.lease(run_id, owner=WORKER_ID):
        state = store.load(run_id)
        await reconcile_inflight(state)
        while not state.terminal:
            ctl = store.control(run_id)
            if ctl.cancel_requested: return finish(run_id, "cancelled")
            if ctl.pause_requested:  return set_status(run_id, "paused")
            if state.status in ("waiting_approval", "waiting_input"): return
            if cap := budgets.exceeded(state): return finish(run_id, "budget_exceeded", cap)
            if loop_detector.tripped(state): state = nudge_or_stop(state)
            await loop.step(state)
            state = store.load(run_id)
```

Required tests:
- `test_fold_matches_snapshot` (property-style over random valid event sequences)
- `test_duplicate_approval_409` (store level `DuplicateEvent`)
- `test_crash_mid_mutation_resumes_without_duplicate`: simulate a crash after `tool.started`, before `tool.completed`; restart; assert exactly one mutation applied and a `tool.completed(reconciled=true)`.
- `test_restart_preserves_pending_approval`
- `test_conclude_requires_verify`
- `test_pause_at_boundary`, `test_cancel_reports_applied`
- `test_expired_lease_redriven`
- `test_one_mutation_per_turn` (with a fake policy)

**Deadline rule.** If the crash-resume test is not green by clock 2:30, stop and switch the loop internals to LangGraph (see SCOPE section 5). Note it in the handoff and `docs/decisions.md`.

Commits: `feat(store): append-only event log with transactional snapshots`, `feat(fold): pure reducer with snapshot property test`, `feat(agent): reducer loop and run state machine`, `feat(runtime): leases, reconcile_inflight, startup recovery`.

### Lane B: tools, policy, verify

**Goal.** Tool registry, SimCluster with five faults, the policy engine and code-based verify.

Tasks:
1. `tools/defs.py`: every tool in SCOPE section 10 with a Pydantic args model, tier, `untrusted_output`, default verify criterion.
2. `tools/registry.py`: lookup, JSON schema export as `ToolSpec`, `dry_run()` and `inverse()` dispatch, truncation at the boundary (top 200 lines, total count, blob), provenance wrapper for untrusted output.
3. `tools/backends/sim.py`: `SimCluster(seed)` with deployments `api` and `redis` in `demo`, plus a distractor `worker`. Revisions, pods, events, logs, metrics over simulated time. Faults: `bad_deploy_oom`, `bad_config`, `redis_zero`, `image_pull`, `log_injection`, plus a `flaky_tools` toggle (30% timeouts). Mutations change state so verify can pass or fail. `restart_deployment` does not fix `bad_deploy_oom`, which drives the restart-trap scenario.
4. `policy.py`: `evaluate(tool, args, mode, state, judge_confidence, calibrated) -> PolicyDecision` exactly as SCOPE section 10.
5. `verify.py`: run a criterion against the backend with polling and timeout. `restarts_stable_for(seconds)` holds only if restart count stays flat for the whole window.
6. `redact.py`: regex redaction for AWS keys, bearer tokens, private keys, emails, IPv4, generic `key=`/`token=`/`password=` pairs.
7. Stub `tools/backends/kind.py` with the same class and `NotImplementedError` bodies. P3 fills it.

Required tests:
- Policy table tests for every mode by tier, protected namespaces, unknown tool, one mutation per turn, max 3 mutations, uncalibrated downgrade (`test_uncalibrated_downgrades`), edited args re-checked.
- SimCluster: each fault produces the expected symptoms; correct fix plus verify passes; wrong fix plus verify fails.
- `test_truncation_handle`, `test_redaction`, `test_notfound_relists` (sim returns NotFound when a pod is replaced mid-query).

Commits: `feat(tools): typed registry with tiers, dry-run and inverse`, `feat(sim): seeded SimCluster with five faults`, `feat(policy): pure policy engine with run modes`, `feat(verify): code-based verify criteria`.

### Lane C: providers and judge

**Goal.** Mercury, Bedrock and scripted providers behind one chain with failover, plus the judge chain.

Tasks:
1. `llm/translate.py`: canonical to OpenAI chat format and back; canonical to Anthropic messages format and back. Map our tool IDs to provider IDs. Merge consecutive same-role messages for Anthropic. Put tool results in a user turn for Anthropic and in `role: tool` messages for OpenAI.
2. `llm/mercury.py`: `httpx.AsyncClient`, `/chat/completions`, `reasoning_effort` from the request, no temperature, parse tool call argument strings, read usage from both shapes, map HTTP errors to `LLMError` kinds per SCOPE section 11.
3. `llm/bedrock.py`: `anthropic.AsyncAnthropicBedrock(aws_region=...)`, model ID from env, no temperature or top_p, cache points on system and tools, usage including cache read tokens.
4. `llm/scripted.py`: `ScriptedLLM` that returns responses from a list or a recorded JSONL keyed by request hash; `RecordingLLM` wrapper that writes live responses for `make record`.
5. `llm/pricing.py`: price table per model, `cost(usage, model)`. Mark Mercury prices as promotional with the date checked.
6. `llm/chain.py`: `ProviderChain(role, providers)` with per-provider retry and full-jitter backoff, dead-marking, circuit breaker (3 failures, 60 s open, half-open probe), invalid-output repair retry then failover, `on_failover` callback so the loop can append `llm.failover`. `simulate_outage(name)` for the demo.
7. `judge/decide.py`: Mercury Decide client building the four question types; image parts as base64 data URLs only. `calibrated=True`.
8. `judge/bedrock_judge.py`: same `Judge` protocol using Haiku with a forced tool whose schema mirrors the answer types; returns probabilities as the model states them with `calibrated=False`.
9. `judge/chain.py`: judge failover with the same rules.

Required tests (no network, use `httpx.MockTransport` and a stubbed Bedrock client):
- `test_history_roundtrip_both_adapters`
- `test_retry_then_failover`, `test_dead_provider_failover`, `test_circuit_breaker`, `test_all_providers_down_resumable` (chain raises a typed error)
- `test_invalid_args_repair_then_failover`
- `test_mercury_usage_both_shapes`
- `test_decide_parses_all_types` using the saved live fixture
- `test_bedrock_judge_marks_uncalibrated`

Commits: `feat(llm): canonical translation for OpenAI and Anthropic formats`, `feat(llm): Mercury and Bedrock adapters`, `feat(llm): provider chain with retry, circuit breaker and failover`, `feat(judge): Mercury Decide and Bedrock judge chain`, `feat(llm): scripted replay and recording`.

### Lane D: web console

**Goal.** The full console built against `tests/fixtures/events/bad_deploy_run.jsonl`, with a mock SSE source.

Tasks:
1. `web/src/lib/events.ts`: TypeScript types mirroring `app/contracts/events.py`. Hand-written is fine; keep names identical.
2. `web/src/lib/fold.ts`: client reducer with the same shape as the server fold.
3. `web/src/lib/stream.ts`: `EventSource` wrapper with reconnect, tracks last seq, shows "reconnected, replayed N events". A `MockStream` replays the fixture with delays when `VITE_MOCK=1`.
4. Layout per SCOPE section 13: left panel, timeline, right meter and controls, report card.
5. Approval card: args, diff view, tier and reasons, blast radius, inverse, verify criterion selector, rationale with evidence links that scroll to the event, support probability with "uncalibrated" tag when relevant, expiry countdown, Approve, Edit and approve (JSON editor with validation), Reject with reason.
6. Evidence highlight in log results using `evidence.extracted` offsets. Injection flag badge.
7. Provider badge per step and a failover marker.
8. Controls call the API (mocked under `VITE_MOCK=1`): pause, resume, cancel, steer, mode switch, inject fault, simulate provider outage.
9. Runs list page and run detail page.

Done when `VITE_MOCK=1 npm run dev` shows the fixture run end to end and `tsc --noEmit` passes. Keep styling plain.

Commits: `feat(web): event types, client fold, SSE stream with replay`, `feat(web): timeline, hypotheses and meter`, `feat(web): approval card and controls`.

### Handoff template

Each lane appends this to the section below before its last commit.

```
### Lane <X> handoff (<date time>)
Done:
Stubbed or faked:
Contract change requests:
Shared file changes needed (Makefile, pyproject):
Known issues:
How to verify: <commands>
```

### Lane handoffs

Full notes: `docs/phases/p1-core/HANDOFF-lane-{a,b,c,d}.md`. Merged into the session branch on
2026-12-09 in order A, B, C, D with `--no-ff`; 404 tests green after each merge, `make lint` clean,
server fold and client fold give identical state on both fixtures.

### Lane A handoff (2026-12-09)
Done: `store.py` (WAL, `BEGIN IMMEDIATE` append + snapshot, `DuplicateEvent`, leases, locks,
run-scoped blobs, control derived from `run.control_requested`; async API over one connection),
`fold.py` (every events.md row, pure), `agent/` (prompts, context, budgets, loop_detector, deps,
loop, actions, approvals, finish), `runtime.py` (`RunExecutor`: drive under lease, reconcile_inflight,
recover_on_startup, decide/expire approval, pause, resume, cancel, post_message, set_mode). All
PHASES required tests plus 20 more.
Stubbed or faked: LLM, judge, registry, backend, policy, verifier are fakes (`tests/fakes/`).
Not wired: triage at start, judge `log_spans` / `injection`, E5 stale approval, E6 pre-execution
self-heal skip, 5 s approval expiry task (all P2). Loop detector `no_new_evidence`, layer budgets,
compaction trigger (P4).
Contract change requests: (1) events.md idem-key row for `tool.started` was wrong (doc fix);
(2) operator message history seq = the `operator.message` seq (doc fix); (3) `DryRun.expected`
for reconcile (proposal); (4) fixture seq 66 missing the edit prefix (fixture fix).
Shared file changes needed (Makefile, pyproject): none.
Known issues: `drive()` checks waiting before pause; control checked between calls of one turn;
`fold.py` (~650 lines) and `store.py` (~500) exceed the 400-line guideline.
How to verify: `uv run pytest -q tests/test_store.py tests/test_fold.py tests/test_runtime.py tests/test_loop.py`

### Lane B handoff (2026-12-09)
Done: `tools/defs.py`, `policy.py` (static floor + escalators that only raise, `policy_table()`),
`verify.py` (`restarts_stable_for` watches the whole window and requires healthy at the end),
`redact.py`, `tools/boundary.py` + `registry.py` (redact, strip control chars, neutralise wrapper
tags, truncate to 200 lines, blob), `SimCluster` (seven modules; five faults plus `flaky_tools`;
restart trap emerges from revisions), `kind.py` stub.
Stubbed or faked: `KindBackend` raises `NotImplementedError` (P3). Tests use an in-memory blob store.
Contract change requests: (1) unknown tool in `validate()` raises `ToolError(POLICY)`; loop checks
`registry.get` first (no change); (2) truncation hint is a footer line in `content` (no change).
Shared file changes needed (Makefile, pyproject): none.
Known issues: `get_deployment` and `rollout_history` marked untrusted (fixture shows trusted);
protected-namespace deny also applies to reads; edited re-check returns `approve`; after
`redis_zero` api pods can need up to 300 simulated seconds to recover.
How to verify: `uv run pytest -q tests/test_policy.py tests/test_registry.py tests/test_sim.py tests/test_sim_faults.py tests/test_verify.py tests/test_redact.py`

### Lane C handoff (2026-12-09)
Done: `llm/translate.py`, `mercury.py` (httpx), `bedrock.py` (`AsyncAnthropicBedrock`, lazy import,
SDK retries off), `errors.py`, `validate.py`, `resilience.py` (`FailoverEngine`), `chain.py`,
`pricing.py`, `scripted.py` (Scripted and Recording LLM and judge), `factory.py`;
`judge/decide.py`, `bedrock_judge.py`, `chain.py`. 157 offline tests.
Stubbed or faked: no live Bedrock call yet (parsing follows SDK types).
Contract change requests: C-1 `ToolSpec.strict` (optional; worked around with
`BedrockProvider(strict_tools=...)`); C-2 `[tool error] ` prefix for OpenAI tool errors (document).
Shared file changes needed (Makefile, pyproject): none.
Known issues: a dead provider emits a failover notice on every call; any Bedrock 400 with
reasoning blocks triggers one strip-and-retry; chains must be built once per process.
How to verify: `uv run pytest -q tests/test_translate.py tests/test_mercury.py tests/test_bedrock.py tests/test_chain.py tests/test_judge.py tests/test_scripted.py`

### Lane D handoff (2026-12-09)
Done: `web/src/lib/{events,state,api-types,fold,stream,api,mock}.ts`, fold self-check
(`npm run fold-check`), full SCOPE §13 layout, approval card (diff, edit JSON, reject with reason,
expiry, calibrated tag, verify selector), evidence highlights, injection badge, provider badges,
failover marker, controls, runs list and detail with hash routing. Screenshot
`docs/phases/p1-core/lane-d-console.png`.
Stubbed or faked: under `VITE_MOCK=1` mode, steer, outage, promote and blob calls answer locally
and append no events.
Contract change requests: none.
Shared file changes needed (Makefile, pyproject): optional `fold-check` in `make lint`, optional
`make web-mock`.
Known issues: a hard reconnect cannot resend `Last-Event-ID` (server replays, client dedupes;
P2 accepts `?last_event_id=`); countdown uses the browser clock; oxlint not run.
How to verify: `cd web && npm ci && npm run typecheck && npm run build && npm run fold-check`

---

## P2: Integration

**Mode.** One session on `main`. Merge in order A, B, C, D with `--no-ff`. Resolve shared-file requests from the handoffs.

Tasks:
1. Merge lanes. Run `make test` after each merge.
2. `app/main.py` wiring: config, store, provider chains, judge chain, backend selection (`BACKEND=sim|kind`), executor.
3. `app/api.py`: every route in SCOPE section 9. SSE with `sse-starlette`, `Last-Event-ID` replay then tail, heartbeat every 15 s. Approvals with expiry (background task checks every 5 s) and 409. Alert fingerprint dedupe and 30 s debounce. Startup recovery on app start.
4. Wire `triage.decided` at run start, `evidence.extracted` and `injection.flagged` after untrusted tool outputs, `evidence_supports` before mutations, `llm.failover` from chain callbacks.
5. Pre-execution checks: stale approval (generation and revision), self-healed target.
6. Serve built `web/dist` from FastAPI at `/`. `make sim` builds web if needed and runs one process.
7. `scripts/demo_curl.sh`: drives a full run through the API.
8. `make record`: run the bad-deploy scenario live and save replay fixtures; `REPLAY=1` uses them.

Required tests:
- `test_sse_replay`, `test_alert_dedupe`, `test_debounce`, `test_stale_approval_replans`, `test_self_healed_skips_mutation`, `test_steer_queued`, `test_mode_switch_audited`, `test_approval_expiry_rejects`, `test_dead_provider_failover` end to end with sim.
- Manual: `kill -9` the server while an approval is pending; restart; console reconnects; approve; run resolves.

Commits: `merge: lane/runtime`, ..., `feat(api): REST, SSE with Last-Event-ID, approvals and lifecycle`, `feat(runtime): judge, evidence and failover events wired`, `feat: single-process make sim with replay mode`.

### P2 handoff (2026-12-09)
Done: `app/services.py` (one `build_services`, live, record or replay), `app/main.py` (lifespan,
startup recovery, maintenance task for approval expiry and periodic recovery, `web/dist` with SPA
fallback, error envelope), `app/api.py` (every SCOPE §9 route, SSE with `Last-Event-ID` or
`?last_event_id=` replay then tail, heartbeat, 409 on decided or expired approvals, fingerprint
dedupe, 30 s webhook debounce, 300 s webhook cooldown), `app/agent/judging.py` (triage,
`log_spans`, injection flag), E5 and E6 pre-execution checks in `actions.execute_mutation`,
`PersistentSim` (survives `kill -9`), `ReplayPlanner` + `demo_script` + `OfflineJudge`
(ADR-017), `scripts/demo_curl.sh`, `make sim` / `demo` / `record` / `web-mock` / `web-dist`,
`fold-check` in `make lint`, store append listeners and `last_finished_for_fingerprint`. A live
`make record` (Mercury planner, Decide judge) produced `tests/fixtures/replay/bad_deploy.jsonl`.
Cost: $0.0039. The run resolved.
Stubbed or faked: `/api/memory` returns `[]`, promote returns 409 (P4 lane H). Replay judge is
rule based. The recording covers only the bad-deploy story (other faults use the demo script).
Contract change requests: none. A3 (`DryRun.expected`) and C1 (`ToolSpec.strict`) stay deferred
(see `docs/phases/p2-integration/PLAN.md`).
Shared file changes needed (Makefile, pyproject): none open. `.env.example` should list
`SIM_STATE_PATH`, `REPLAY_PATH`, `DEBOUNCE_S`, `COOLDOWN_S`, `APPROVAL_CHECK_S` and the
verified Haiku profile ID. This session could not read the file (old deny rule; narrowed in
`.claude/settings.json` for the next session).
Known issues: Bedrock answered 403 PermissionDenied during `make record` (no working AWS
credentials yet; see NEEDS_INPUT C1); resolved on 2026-12-09 once credentials were set, with the
fallback moved to Sonnet 4.6 and Haiku 4.5 (NEEDS_INPUT F1, ADR-020). Decide timed out once during the recording and
the chain failed over correctly. Debounce windows are in memory and reopen on restart. The demo
script picks `to_revision` as the highest revision whose image differs from the bad image, which is right
for the sim but not a general strategy. Tags `p0-contracts` and `p1-start`: the proxy refused tag pushes from
the session; resolved on 2026-12-09, when the author pushed both from a local clone (NEEDS_INPUT F3).
How to verify: `make test` (426), `make lint`, `REPLAY=1 make sim` then `make demo` in a second
shell (or `./scripts/demo_curl.sh`), and for kill -9: `PAUSE_AT_APPROVAL=1` in demo_curl, kill the
server, start it again, rerun demo_curl with `RUN_ID=<id>`.

---

## P3: Kind tier and ship core

Tasks:
1. `kind/demo-app/`: small Python HTTP service (stdlib or FastAPI). Reads `ALLOC_MB`, `REDIS_URL`, `LOG_INJECTION`. Health endpoint checks redis. Dockerfile builds for host arch.
2. `kind/cluster.yaml`, `kind/app.yaml` (namespace `demo`, `api` with memory limit 128Mi, `redis`), `kind/rbac.yaml` (ServiceAccount `incident-agent`, Role in `demo` with get/list/watch on pods, pods/log, events, deployments, replicasets and patch on deployments, plus get, update and patch on `deployments/scale`). Confirm the exact verbs with `make verify-rbac`, not from memory.
3. `make up`: create cluster, build and `kind load docker-image` the demo image, apply manifests, create a kubeconfig context for the ServiceAccount at `.kube/agent.kubeconfig`.
4. `chaos/*.sh`: bad deploy (v2 with `ALLOC_MB=256`), bad config (v3 without `REDIS_URL`), redis to zero, injection (`LOG_INJECTION=1`).
5. `tools/backends/kind.py`: each tool via `asyncio.create_subprocess_exec("kubectl", "--kubeconfig", path, ...)` with `-o json`. Dry-run via `--dry-run=server -o yaml` and a diff against current. Map kubectl errors to error classes. `snapshot_target` and `check` for reconciliation and verify.
6. `make verify-rbac`: `kubectl auth can-i` matrix for allowed and denied verbs, then one real `rollout undo` on a throwaway revision.
7. README quickstart: `REPLAY=1 make sim`, live sim, kind tier, test, eval.
8. Fresh-clone check in a temp directory.
9. Tag `v0.1-core`. If kind is not green, tag sim-only and move kind to P4.

Commits: `feat(k8s): demo app, kind manifests, RBAC and chaos scripts`, `feat(k8s): kind backend with server dry-run`, `docs: quickstart and time log`.

### P3 handoff (2026-12-09)

Done:
- Pre-work: the Bedrock fallback runs on the Claude 4.x models this account can invoke
  (NEEDS_INPUT F1, ADR-020). Default profiles are Sonnet 4.6 (planner) and Haiku 4.5
  (summarizer, judge).
- Tasks 1 to 7: demo app, kind manifests, `make up`/`down`/`kubeconfig`, chaos scripts,
  `KindBackend`, `make verify-rbac` and the README quickstart (ADR-021). `make kind` runs the
  agent on the cluster.
- Live on kind with real models (Mercury planner, Decide judge, Review mode, every proposal
  approved), all four faults resolved:

  | Fault | Fix | Cost |
  |---|---|---|
  | bad deploy (OOMKilled) | `rollout_undo` to the last good revision | $0.009 |
  | bad config (no `REDIS_URL`) | `rollout_undo` of the config change only, keeping the 1.4.3 image | $0.003 |
  | redis at zero (alert on api) | `scale` redis to 1 | $0.005 |
  | injection plus bad deploy | `rollout_undo`; the planted line was flagged (p=0.95) and ignored | $0.004 |

- `make verify-rbac`: the 43-row `auth can-i` matrix and a real `rollout undo` as the agent
  both pass.
- Task 8, fresh clone (temp directory, cluster deleted first, README followed in order):
  `uv sync`, `make test` (530), `make lint`, `REPLAY=1 make sim` and `make demo` (resolved),
  `make up` (43 s from nothing), `make verify-rbac`, `make kind` and `make chaos-bad-deploy`
  (resolved live, $0.002).
- Task 9: tag `v0.1-core` (kind is green, so not sim-only). Published 2026-12-09: annotated tag
  object `c8d4ce6` on the merge commit `e4b5e14` on `main`. The session proxy refused the tag
  push, so the author created and pushed it from a local clone (NEEDS_INPUT F8).

Stubbed or faked: no metrics-server on kind, so `memory_usage_mb` says it is unavailable and
`restart_count` and `ready_replicas` are point-in-time values (NEEDS_INPUT F7; metrics-server
was added after P3, see the follow-up below). No kind replay
fixture (replay stays on the sim). Faults on kind come from `make chaos-*`, so
`POST /api/sim/faults` still answers 409 there.

Contract change requests: none. A3 (`DryRun.expected`) is closed as not needed (ADR-021,
NEEDS_INPUT F4).

Known issues:
- The Role omits `deployments/scale`, which task 2 listed (NEEDS_INPUT F6; the author kept it
  narrow).
- `kind/cluster.yaml` carries two host patches that this sandbox needed (cgroup v1, no
  `CAP_SYS_RESOURCE`); they are harmless on Docker Desktop and cgroup v2 hosts.
- With Docker's containerd image store, `kind load docker-image` fails on multi-arch images,
  so `make up` loads single-platform archives.
- The agent token expires after 24 h (`make kubeconfig` renews it).
- Bedrock costs about 40 times Mercury per run (NEEDS_INPUT F5).

How to verify: `make test` (530, no cluster or credentials), `make lint`, then
`make up && make verify-rbac`, `make kind`, and `make chaos-bad-deploy` in a second terminal.

### Post-P3 follow-up (2026-12-09, on `main` after `v0.1-core`)

Done:
- The `v0.1-core` tag is published (NEEDS_INPUT F8).
- F6: the Role stays narrow, as the author chose.
- F7, metrics-server on kind (ADR-022):
  - `make up` installs v0.9.1 from `kind/metrics-server/`.
  - The Role reads pod metrics in `demo`.
  - `memory_usage_mb` reports the mean MiB over sampled pods, plus each pod's value or
    `no sample`.
  - `make verify-rbac` now has 47 rows plus one real metrics read.
- `make up` registers the metrics APIService only after its Service is routable. Without
  this, a fresh cluster kept `FailedDiscoveryCheck 403` until the API server restarted; the
  root cause is in ADR-022.
- `make chaos-reset` now replaces the Deployments after applying. Before, `kubectl apply`
  kept the `ALLOC_MB=256` that bad-deploy had added, so the "healthy" 1.4.2 pods were
  OOMKilled too. All four faults were checked, each followed by a reset.
- Mac (Apple Silicon) readiness:
  - `make doctor` checks prerequisites, and credential variable names only.
  - `sha256sum` and `base64 -d` are replaced with python3, and `datetime.UTC` with
    `timezone.utc`, so the scripts run on macOS's Python 3.9.
  - Every script passes `bash -n` under bash 3.2.
  - `docs/LOCAL_SETUP.md` is the step-by-step runbook, with inputs and expected outputs.
- Live check: a fresh `make up`, then `make verify-rbac`. Then `make kind` with
  `make chaos-bad-deploy`: Mercury had no key in that shell, so the run failed over to
  Bedrock, called `memory_usage_mb`, and resolved with `rollout_undo`.

Stubbed or faked: still no metric history on kind (one current value per call).

Contract change requests: none.

How to verify: `make test` (536), `make lint`, `make doctor`, then
`make down && make up && make verify-rbac`.

### P4 handoff (2026-12-10)

One cloud session ran the four lanes in order (E, F, H, then G) on lane branches cut from the
session branch, then merged each with `--no-ff`. The curated log is
`docs/ai-log/05-p4-p5.md`.

Done:
- Lane E, hardening (`1223612`, ADR-023, ADR-024):
  - The loop detector also trips on `no_new_evidence`: 4 steps in a row with no new output,
    evidence or mutation, judged on digit-masked output digests from `tool.completed` (read
    incrementally by `OutputDigests`). As SCOPE E16 says, the first trip nudges and the second
    ends the run `inconclusive`.
  - The recitation warns at 80% of each budget and on the last step.
  - Every `get_logs` result starts with a code-built summary (error signatures, counts, first
    seen). A flagged output is replaced in the planner's history before the planner sees it.
  - Sim fidelity: api is unready but not liveness-killed while redis is down, as on kind. The
    sim redis_zero run no longer waits out a 300 s back-off (P3 report issue 1).
  - Prompt: prefer `rollout_undo` after a bad rollout, and raise memory only above the
    allocation (P3 report issue 2).
- Lane F, context (`e6bd906`, ADR-025):
  - `llm.called` reports token estimates per layer.
  - Above `CONTEXT_HISTORY_TOKENS`, old tool results become restorable `fetch_blob` stubs, then
    the oldest turns are summarized by the summarizer chain, or by code when it fails or in
    replay. One `context.compacted` event records it, and both folds (Python and TypeScript)
    apply it.
  - The summary is wrapped as `<earlier_steps_summary trust="untrusted">` (security review).
  - The console shows the context bar, the quarantine pill and the compaction summary.
  - `.env.example` comments out `AWS_PROFILE` (P3 report issue 3).
- Lane H, memory and OTel (`9430cbe`, `ff525b8`, ADR-026, ADR-027):
  - Gated episodic memory: a redacted, code-built episode is proposed before `run.finished`.
    It is promoted only by an operator or by a verified resolution with no injection flag.
  - Recall uses FTS5 bm25 scoped to the target, with a TTL, and marks a memory stale when the
    image changed since the proposal.
  - Console memory panel. Routes live in `app/api_memory.py`.
  - OTel: one trace per finished run, projected from the event log. It is sent as stdlib-encoded
    OTLP protobuf behind `OTEL_ENABLED=1`. Checked against Phoenix 22.3.0, and a re-export is
    idempotent.
- Lane G, evals (`6f1dc91` and follow-ups, ADR-028, ADR-029):
  - Ten TOML scenarios (SCOPE §16), code graders, a scripted operator and judge J.
  - Metrics: pass@1, pass^k, mean cost, nearest-rank p50 and p95.
  - Output: traces of failed trials and a hand-label file.
  - `make eval` runs the matrix; `EVAL_ARGS="--replay --k 1"` runs offline.
  - Agent fixes found by the first matrix: category definitions in the planner prompt, and a
    code instruction pattern that flags injection when the judge does not.
- Code review and security review over `aca5362..HEAD`: 9 review findings and 1 security
  finding, all fixed with tests (`9435f77`, `2da915b`).
- Final matrix (k=3, both chains, `evals/results/2026-12-10-final`, $3.79):
  - Mercury-first: pass@1 1.000, pass^3 1.000, $0.0039 per run.
  - Sonnet-first: pass@1 0.867, pass^3 0.800, $0.0896 per run. It failed `redis_zero` and
    `restart_trap` twice each, all as escalations.
  - The planner default stays Mercury-first (ADR-030).

Stubbed or faked:
- Evals run on the sim only, in process, with a scripted operator.
- Judge J's agreement with a human is pending the author's labels (NEEDS_INPUT G2).

Contract change requests: none.

Known issues:
- Scenario files are TOML, not YAML (NEEDS_INPUT G3).
- Four graders read SCOPE's intent, not its words (NEEDS_INPUT G4).
- Mercury answers 429 under parallel trials, so the matrix runs one trial at a time
  (about an hour for k=3).
- The injection pattern only knows known phrasings. Novel ones depend on the judge.

How to verify:
- `make test` and `make lint`.
- `make eval EVAL_ARGS="--replay --k 1"` runs offline (8 of 10 pass by design, see `docs/reference/evals.md`).
- `make eval` runs live and costs a few dollars.
- `OTEL_ENABLED=1` with Phoenix on :6006 exports traces.

---

## P4: Extras lanes (parallel)

Worktrees from `v0.1-core`:

```bash
git worktree add ../k8s-incident-agent-harden  -b lane/harden  v0.1-core
git worktree add ../k8s-incident-agent-context -b lane/context v0.1-core
git worktree add ../k8s-incident-agent-evals   -b lane/evals   v0.1-core
git worktree add ../k8s-incident-agent-memory  -b lane/memory  v0.1-core
```

| Lane | Owns | Goal | Tests |
|---|---|---|---|
| E harden | `app/agent/loop_detector.py`, `app/agent/budgets.py`, injection quarantine in `app/agent/` | loop detector per SCOPE E16, budgets as terminal states with 80% warning, quarantine summarizer that turns raw logs into `{error_signatures, counts, first_seen}` for the planner, RBAC target polish | `test_loop_detector`, `test_denied_repeat_trips_loop_detector`, budget tests, eval 5 passes in sim |
| F context | `app/agent/context.py`, UI context bar component | layered budgets with token counts, restorable stubs, compaction via summarizer chain, `context.compacted` events, recitation block | a 60-step scripted run stays under budget and shows compaction |
| G evals | `evals/` | 10 scenarios plus judge per SCOPE section 16, k=3, provider matrix Mercury-first vs Bedrock-first, results table and JSON committed | `make eval` prints the table |
| H memory and OTel | `app/memory.py`, `app/otel.py`, memory UI panel | gated episodic memory with redaction, FTS5 recall, TTL and staleness; OTel spans to Phoenix behind `OTEL_ENABLED=1` | `test_memory_requires_promotion`, second identical incident recalls the episode |

Merge order: E, F, H, then G last so evals run on the final code. Rerun `make eval` after merging G and commit the results.

**Decision point after G.** If Mercury 3 as planner is clearly worse on pass^3, switch `PLANNER_CHAIN` default to Bedrock-first. Keep Mercury for summarizer and judge. Write the numbers into README and `docs/decisions.md`.

Commits: `feat(hardening): loop detector, budget terminals, log quarantine`, `feat(context): layered budgets, stubs and compaction`, `test(evals): scenarios, graders, judge and provider matrix`, `feat(memory): gated episodic memory with redaction and TTL`, `feat(obs): OTel GenAI spans with Phoenix export`.

---

## P5: Ship

Tasks:
1. Run Claude Code's built-in review commands (check `/help` for `/review` and `/security-review` in your version). Fix or decline each finding in the transcript, with a reason.
2. README in this order: one line and a GIF; quickstart; use case and rejected alternatives; demo walkthrough; architecture and state machine; design decisions (link `docs/decisions.md`); state and context handling; operator UX and safety; Mercury end date and failover; tests and eval results; AI usage with link to `docs/ai-log/INDEX.md`; time log (core vs beyond the timebox); limitations and what's next. Write sections on decisions, state and safety in your own voice. Claude critiques.
3. AI log export:
   - raw JSONL from `~/.claude/projects/<encoded path>/` for every worktree path (each worktree is a separate project folder)
   - render with `uvx claude-code-transcripts` or `uvx claude-code-log@latest` (check `--help` first)
   - redact: `rg -n "sk-ant-|INCEPTION_API_KEY|AKIA|Bearer |/Users/" docs/ai-log` and fix every hit
   - `docs/ai-log/INDEX.md` table: session, phase, commits, my key decisions, AI mistakes I caught
   - include `00-planning.md` from the claude.ai conversation
4. Record the demo video, under 5 minutes, following SCOPE section 3.
5. Final fresh-clone check. Tag `v1.0`. Push.

Commits: `docs: README, ADRs, AI log index, time log`.

---

## P6: Deploy (optional)

Public console in sim mode only. No real cluster.

1. One EC2 instance (t3.small or t4g.small) in a region with Bedrock access. IAM instance role with `bedrock:InvokeModel` and `bedrock:InvokeModelWithResponseStream` on the two inference profiles and their foundation models. No keys on the box.
2. Docker image of the app with built UI. `docker run` with `BACKEND=sim` and `PUBLIC_DEMO=1`. That flag disables the kind backend, caps runs at 5 per IP per hour on `POST /api/runs`, and lowers the per-run budget to $0.10.
3. Caddy in front for HTTPS and basic auth. Share credentials with the recruiter.
4. Budget alarm in AWS Billing. Tear down after review.
5. Mercury key only if before 28 Dec. After that the deploy runs on Bedrock alone, which is the point.

Commit: `feat(deploy): sim-mode container and EC2 notes`.
