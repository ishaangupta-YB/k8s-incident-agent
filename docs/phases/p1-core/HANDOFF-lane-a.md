### Lane A handoff (2026-12-09, overnight run)

Branch `lane/runtime` from `p1-start`. 132 tests pass (`uv run pytest -q`), ruff check and
format clean.

**Done:**
- `app/store.py`: SQLite WAL, `busy_timeout=5000`, SCOPE §7 tables (no `memories`, that is
  an extra). `append()` validates the payload, assigns `seq = last_seq + 1`, inserts the event
  and updates `runs.snapshot`, `last_seq`, `status`, `phase`, `mode`, `control` in one
  `BEGIN IMMEDIATE` transaction. `DuplicateEvent` on `ux_events_idem`. `create_run`, `load`
  (snapshot plus a fold of newer events), `events_since`, `list_runs`,
  `active_run_for_fingerprint`, leases (`acquire_lease`, `heartbeat`, `release_lease`,
  `lease_info`, `recoverable_runs`), resource locks, run-scoped blobs (implements
  `BlobStore`), `control` / `set_control`.
- `app/fold.py`: `fold`, `fold_all`, `render_queued_message`. Every row of the
  `docs/reference/events.md` table. Pure: new lists, dicts and models only; rejects a missing
  `run.created`, another run's event and seq gaps (`FoldError`).
- `app/agent/`: `prompts.py` (byte-stable prompt, `agent_version`), `context.py`
  (`build_context` / `build_request`: brief, history, queued operator messages, recitation;
  refuses to build while a tool call has no result), `budgets.py`, `loop_detector.py`,
  `deps.py` (`AgentDeps`, per-run emitter), `loop.py` (`AgentLoop.step`), `actions.py` (READ
  retry, mutation write-ahead, reconcile, verify), `approvals.py` (approval request,
  decisions, edit re-check, judge `evidence_supports`), `finish.py` (close open calls and
  approvals, `run.finished` with actions).
- `app/runtime.py`: `RunExecutor` with `start_run`, `drive` (lease plus heartbeat),
  `reconcile_inflight`, `recover_on_startup`, `spawn` / `join`, `decide_approval`,
  `expire_approval`, `pause`, `resume` (also failed + retryable), `cancel`, `post_message`,
  `set_mode`. `InvalidState` and `ApprovalNotFound` for the API's 409 and 404.
- Fakes in `tests/fakes/`: `FakeLLM`, `FakeJudge`, `FakeBackend` + `FakeRegistry`
  (stamps idem keys, counts mutations, crash hooks), `FakePolicy`, `FakeVerifier`,
  `FakeClock`, a random valid event generator, and a harness.

**Store sync/async choice:** the store API is **async**. Each method runs its SQLite work in
`asyncio.to_thread` on one connection per `Store`, serialised by a lock. If the awaiting task
is cancelled, the SQLite call still finishes before the cancellation propagates, so an
append can never land after the caller moved on. Several `Store` instances or processes on
one file are safe (WAL, `busy_timeout`, `BEGIN IMMEDIATE`; `test_concurrent_appends`).

**Tests (exact names):** `tests/test_fold.py`: test_fold_matches_snapshot (8 seeds, store
backed, fresh reopen), test_fold_never_mutates_its_input, test_bad_deploy_fixture_folds_to_resolved,
test_injection_fixture_folds_to_inconclusive, test_fold_rejects_bad_order,
test_resume_from_failed_clears_terminal_fields, test_compaction_stubs_summarizes_and_drops_reasoning,
test_operator_answer_clears_question_and_is_delivered_as_answer. `tests/test_store.py`:
test_duplicate_approval_409, test_concurrent_appends, test_append_and_snapshot_share_one_transaction,
test_load_folds_events_newer_than_the_snapshot, test_leases_acquire_heartbeat_release_and_expire,
test_resource_locks, test_blobs_are_run_scoped, test_control_is_derived_from_control_events,
test_sqlite_runs_in_wal_mode_with_busy_timeout, plus create/append/validation/list tests.
`tests/test_runtime.py`: test_crash_mid_mutation_resumes_without_duplicate,
test_crash_before_mutation_lands_retries_once_with_same_idem_key,
test_restart_preserves_pending_approval, test_crash_between_decision_and_execution_executes_without_asking,
test_expired_lease_redriven, test_pause_at_boundary, test_cancel_reports_applied,
test_cancel_while_waiting_closes_the_approval, test_all_providers_down_resumable.
`tests/test_loop.py`: test_one_mutation_per_turn (+ review-mode variant),
test_conclude_requires_verify, test_conclude_resolved_without_any_verify_is_rejected,
test_self_healed_conclude_appends_a_passing_verify_first,
test_edited_approval_runs_the_edited_action_with_a_note, test_rejection_is_fed_back_as_an_error_result,
test_approval_expiry_rejects, test_steer_queued_while_waiting_is_delivered_on_resume,
test_request_operator_input_waits_for_the_answer, test_unknown_tool_denied,
test_invalid_args_and_guards_fail_before_policy, test_read_retry,
test_failed_verify_twice_escalates, test_budget_exceeded_ends_the_run,
test_loop_detector_nudges_then_stops, test_system_prompt_and_tools_are_byte_stable,
test_history_is_append_only_and_matches_what_the_model_saw.
The crash test was checked to fail for the right reason: with reconcile forced to "not
landed" it fails on `mutation_count == 2`. The LangGraph fallback was not needed.

**Stubbed or faked:**
- LLM, judge, registry, backend, policy and verifier are fakes until P2 wires lanes B and C.
- Judge `log_spans` and `injection` after untrusted output (`evidence.extracted`,
  `injection.flagged`) and triage at run start are not called (PHASES P2 task 4).
- E5 stale-approval check and E6 pre-execution self-healed skip are P2. The E6 path at
  `conclude(resolved)` (passing verify first, `mutation_call_id` = conclude id) is done.
- Loop detector: `repeat` and `denied_repeat` only; `no_new_evidence` is P4 lane E.
  Context: no layer budgets or compaction trigger (P4 lane F); `context_layers` not filled.
- Approval expiry timer: `expire_approval()` exists; the 5 s background checker is P2.

**Contract change requests:**
1. `docs/reference/events.md`, idem-key table: the `tool.started` row holds the fold text
   of the `tool.started` fold row instead of the key. It should say
   `<tool idem key>#<attempt>` (as `events.py` convention 6 and `ids.tool_started_event_key`).
2. `HISTORY_FORMATS` `OPERATOR_MESSAGE` / `OPERATOR_ANSWER` seq: the doc says "`seq` is
   always the seq of the event being folded", which for a delivered message is the
   `llm.called` seq. The context builder renders the message before `llm.called` exists, so
   history would differ from what the model saw (breaks ADR-016). Lane A renders them with
   the **`operator.message` event's own seq**. Lane D must do the same; please amend the doc.
3. `DryRun` has no machine-readable intended result (for example the image or template
   revision a `rollout_undo` restores). Reconcile therefore checks the idem annotation plus
   `memory_limits` / `replicas` / "revision newer than `to_revision`", not the image. Proposal:
   `DryRun.expected: dict[str, Any]` (for example `{"image": ...}`), copied to
   `MutationRecord`.
4. Fixture: `bad_deploy_run.jsonl` seq 66 (`tool.completed` of the edited action) lacks the
   `[operator alice edited this action to ...]` prefix that convention 7 requires. The loop
   writes it; the fixture builder should too.

**Shared file changes needed (Makefile, pyproject):** none.

**Known issues / decisions for review:**
- `drive()` checks waiting statuses **before** pause (the PHASES pseudocode has pause
  first). A pause requested while waiting for an approval takes effect when the run is
  re-driven after the decision, so a pending approval is never hidden behind `paused`.
- Control is also checked between the calls of one turn, so a pause can leave later calls
  of the turn `requested`; they run after resume.
- `runs.control` is derived from `run.control_requested` in the append transaction.
  `Store.set_control(run_id, action, operator=..., reason=...)` appends that event instead of
  writing the column, so the column cannot disagree with the log.
- The step budget blocks only *starting* a step; cost and wall clock end a run anytime.
- A self-healed verify counts toward `remediation_attempts` (fold table says every
  `verify.result` does).
- `test_cancel_reports_applied` uses a short polling wait (max 2 s) for the background task.
- `app/fold.py` (about 650 lines after `ruff format`) and `app/store.py` (about 500) are over
  the 400-line guideline. Both are one responsibility each; splitting `fold.py` would mean a
  new module path outside the lane's listed files.
- Lane commits: store and fold landed in one commit (the store folds on append), and
  `app/runtime.py` landed with the agent commit because `test_loop.py` drives through it.

**Needs input:** items 2 and 3 above (doc wording and a possible `DryRun` field).

**How to verify:**
```
export UV_SYSTEM_CERTS=1; unset UV_NATIVE_TLS
uv run pytest -q && uv run ruff check . && uv run ruff format --check .
uv run pytest -q tests/test_runtime.py -k crash
```
