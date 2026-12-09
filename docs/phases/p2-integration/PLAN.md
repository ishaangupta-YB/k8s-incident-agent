# P2 plan: integration

Mode: one session on the session branch (stands in for `main` until the final merge). Inputs:
`docs/PHASES.md` P2, the four lane handoffs, SCOPE §9, §11, §17.

## Step 1: change requests from the handoffs, and decisions

The user pre-approved proposals for this run ("I accept everything"). Decisions:

| # | From | Request | Decision |
|---|---|---|---|
| A1 | lane A | events.md idem-key row for `tool.started` wrong | Fixed in the P1 closeout commit (doc only). |
| A2 | lane A | operator message history seq | Use the `operator.message` seq. Lane D already does. events.md amended. No contract change. |
| A3 | lane A | `DryRun.expected` for reconcile | **Deferred to P3.** Sim reconcile is exact with the idem annotation; kind reconcile in P3 decides if the image check is needed. Logged in NEEDS_INPUT. |
| A4 | lane A | fixture seq 66 missing edit prefix | Fixed in the P1 closeout commit. |
| B1 | lane B | `validate()` on unknown tool | No change. The loop already checks `registry.get` first (ADR-011). |
| B2 | lane B | truncation hint as a footer in `content` | Accepted as a convention, documented in `docs/reference/contracts.md`. No contract change. |
| B3 | lane B | `get_deployment` and `rollout_history` untrusted | Keep untrusted (E18: annotations and change causes are free text). Injection checks run on them. |
| C1 | lane C | `ToolSpec.strict` | Deferred. The adapter option works and only the judge needs it. |
| C2 | lane C | `[tool error] ` prefix for OpenAI tool errors | Accepted, documented in `docs/reference/llm-contracts.md`. |
| D1 | lane D | `fold-check` in make | Added to `make lint` (needs node, so not in `make test`, which is pytest only). |
| D2 | lane D | `make web-mock` | Added. |
| D3 | lane D | `?last_event_id=` on SSE | Added to the SSE route (header wins when both are present). |
| - | lane C | build each chain once per process | `app/services.py` builds every chain once. |
| - | lane C | collapse repeated failover notices | Deferred (P4 lane E). Notices are accurate. |

No file in `app/contracts/` changes in P2.

## Step 2: merge

Done in the P1 closeout: A, B, C, D with `--no-ff`, tests green after each (404).

## Step 3: tasks 2 to 8

1. **`app/services.py`** (new): `build_services(settings) -> Services` holding store, backend
   (`SimCluster(seed)` or `KindBackend`), registry, policy, verifier, planner chain, judge
   chain, annotator and executor. Built once per process. Replay mode swaps in per-run
   replay providers (below). `app/main.py` creates the app with a lifespan that builds
   services, runs `recover_on_startup()` and the 5 s approval-expiry task.
2. **`app/agent/judging.py`** (new): `Annotator` with `triage(run)` at run start (choice +
   score, `llm.called(purpose=triage)` then `triage.decided`) and `after_untrusted(run,
   call)` after each untrusted `tool.completed` (`log_spans` extract for `get_logs`, then the
   `injection` noul; flag at p >= 0.5). Judge failures never stop a run (display only).
   Injected through `AgentDeps.annotator` (default `None`, so lane A tests are unchanged).
   `evidence_supports` before mutations and `llm.failover` from chain notices are already
   wired by lane A.
3. **Pre-execution checks** in `app/agent/actions.execute_mutation`, after approval:
   - E5 stale approval: compare the live snapshot's `generation` and `revision` with
     `approval.requested.target_snapshot`. Mismatch: `tool.failed(precondition, "stale
     approval: ...")`, phase investigate, the model re-plans.
   - E6 self-healed: if the alert target passes `pods_ready` now, skip the mutation:
     `tool.failed(precondition, "target healthy; mutation skipped")` so the model concludes
     with a note.
4. **`app/api.py`**: every SCOPE §9 route with `app/contracts/api.py` models and the
   `{"error": {code, message}}` envelope. SSE via `sse-starlette`: replay from
   `Last-Event-ID` (or `?last_event_id=`), then tail via an in-process per-run notifier fed by
   the store's append hook, heartbeat comment every 15 s. Dedupe on fingerprint (active run
   returns `existing`), 30 s debounce (`debouncing` with `debounce_until`, the run starts when
   the same alert is posted again after the window, or immediately when `debounce_s=0`
   in tests and the sim fault route). 409 on decided or expired approvals.
5. **Serve `web/dist`** at `/` when it exists. `make sim` builds the web app if needed and
   runs uvicorn once.
6. **Replay**: `REPLAY=1` uses `tests/fixtures/replay/bad_deploy.jsonl` when present (from
   `make record`), else the deterministic demo script `app/llm/demo_script.py` (a
   `ScriptedLLM` whose answers read the request history, so pod names fit the live sim).
   Replay providers are per run (keyed by run id through a context variable set by
   `drive()`). The replay judge is `app/judge/offline.py` (rule based, `calibrated=False`).
7. **`scripts/demo_curl.sh`**: start a run, wait for the approval, edit to
   `restart_deployment`, wait for the failed verify and the second approval, approve the
   undo, print the outcome.
8. **`make record`**: start the server with `LLM_MODE=record`, drive `demo_curl.sh`, and save
   `tests/fixtures/replay/bad_deploy.jsonl`.

### Required tests

`tests/test_api.py`: `test_sse_replay`, `test_alert_dedupe`, `test_debounce`,
`test_steer_queued`, `test_mode_switch_audited`, `test_approval_expiry_rejects` (API),
`test_duplicate_approval_409` (API). `tests/test_integration.py`: `test_stale_approval_replans`,
`test_self_healed_skips_mutation`, `test_dead_provider_failover` (sim end to end),
`test_demo_story_end_to_end` (the full demo through the API with replay), and
`test_kill9_pending_approval` (subprocess server, SIGKILL, restart, approve, resolved).

### Demo acceptance (manual and scripted)

Start a run, NotFound then re-list, approval, `kill -9` while pending, restart, console
reconnects, edit to `restart_deployment`, verify fails, re-plan, approve `rollout_undo`,
resolved.
