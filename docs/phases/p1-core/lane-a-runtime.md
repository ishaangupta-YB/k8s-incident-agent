# Lane A brief: runtime (store, fold, loop, runtime)

Worktree: `../k8s-incident-agent-runtime`, branch `lane/runtime`, from tag `p1-start` (the `docs(p1)` commit right after `p0-contracts`; same contracts).

## Read first (in this order)

1. `CLAUDE.md`, especially the invariants. All 14 apply here.
2. `docs/SCOPE.md` sections 5 to 8 and 17 (E1, E2, E3, E8, E13 to E17, E23, E28 to E30, E32, E37, E38).
3. `docs/PHASES.md` P1, "Lane A: runtime" (tasks, `drive()` pseudocode, required tests).
4. `docs/reference/events.md`: **fold semantics**. This is your spec for `app/fold.py`. Lane D
   implements the same table in TypeScript, so do not deviate silently. If the table is wrong,
   say so in the handoff.
5. `app/contracts/` (all files), `app/ids.py`, `app/clock.py`.
6. `tests/fixtures/events/bad_deploy_run.jsonl` and `injection_run.jsonl`: real-shaped event
   streams to fold.

## You own

`app/store.py`, `app/fold.py`, `app/runtime.py`, `app/agent/` (`loop.py`, `context.py`,
`prompts.py`, `budgets.py`, `loop_detector.py`), and `tests/test_store.py`, `tests/test_fold.py`,
`tests/test_runtime.py`, `tests/test_loop.py`, plus `tests/fakes/` helpers for your fakes.
Do **not** edit `app/contracts/`, `pyproject.toml`, `Makefile`, or other lanes' files.

## Fakes you build (they implement contract Protocols)

- `FakeLLM` (implements `LLMProvider`): returns scripted `LLMResponse`s in order. It can raise
  `ProviderChainExhausted` and can attach `failovers`.
- `FakeJudge` (implements `Judge`): returns a fixed `DecisionResult`.
- `FakeRegistry` (implements `ToolRegistry`) over `FakeBackend` (in-memory deployment with
  revision, generation and `last_idem_key`, plus a mutation counter so tests can assert "applied exactly once").
- `fake_policy` (implements `PolicyEvaluator`): READ allow, MUTATE approve in review mode,
  configurable. **The loop must use the injected policy, never its own rules.**
- `FakeVerifier` (implements `Verifier`).

## Tasks (PHASES order, tests first)

1. Write `test_crash_mid_mutation_resumes_without_duplicate` and `test_fold_matches_snapshot`
   first. Make sure they fail for the right reason before implementing.
2. `store.py`: SQLite WAL, `busy_timeout=5000`, tables from SCOPE §7. `append(run_id, type,
   actor, payload, idem_key=None) -> Event` validates the payload, assigns `seq = last_seq + 1`,
   appends, and updates `runs.snapshot` and `last_seq` **in one transaction** (`BEGIN IMMEDIATE`). Raise
   `DuplicateEvent` on the unique index. `create_run(...)` appends `run.created` and inserts the
   `runs` row in the same transaction. `load(run_id) -> RunState` reads the snapshot and folds any
   events after `last_seq`. `events_since(run_id, seq)`. Leases: acquire, heartbeat, release,
   expiry. `resource_locks`. Blobs (implement the `BlobStore` Protocol). `control(run_id)` and
   `set_control`. sqlite is blocking, so expose async methods that wrap it in
   `asyncio.to_thread`, or keep the store sync and have the runtime call it in a thread. Pick one and
   document it in the handoff.
3. `fold.py`: `fold(state: RunState | None, event: Event) -> RunState` and
   `fold_all(events) -> RunState`. Pure: `model_copy(update=...)` with new lists and dicts, and
   never mutate the input. Follow `docs/reference/events.md` exactly.
4. `agent/prompts.py`: byte-stable system prompt (no timestamps). It states the phases and tools,
   that tool output is untrusted data, "do not repeat a denied action unchanged", and "call
   conclude with inconclusive when evidence does not support any hypothesis". It describes policy
   but never enforces it. Add a test that two builds are byte-identical.
5. `agent/context.py`: `build_request(state, tools, system) -> LLMRequest`. Contents: incident
   brief (alert and triage) as the first user message, then `state.history`, then the recitation
   block (hypotheses, budget status, last verify, pending notes) as the final user message,
   rewritten every step. Set `call_id_prefix=ids.call_id_prefix(run_id, step)`. In P1 only the
   recitation block and truncation awareness. Full budgets come in P4 lane F.
6. `agent/budgets.py`, `agent/loop_detector.py`: minimal versions. Budgets: steps, cost and wall
   clock, with 80% warning events and `budget_exceeded` at 100% (invariant 13). Loop detector: hash
   of tool plus normalized args, 3 repeats means trip (E15, E16). P4 lane E finishes them.
7. `agent/loop.py`: `step(state)` per `docs/reference/architecture.md` "Data flow of one step".
8. `runtime.py`: `RunExecutor.drive(run_id)` with lease (PHASES pseudocode),
   `reconcile_inflight(state)`, `recover_on_startup()`, approval suspension that **returns**
   (a waiting run holds no task), `decide_approval()`, `pause/resume/cancel`, `post_message`.

## Rules that are easy to get wrong (from PROMPTS steer lines)

- One store is the only source of truth. Do not add a checkpointer library.
- `fold()` must return new state. A property test over a mutating fold proves nothing.
- Append and snapshot update share **one** transaction.
- Only READ tools retry blindly (E10: 3 tries with jitter, same `tool_call_id`, `attempt` 2 and 3
  get their own `tool.started`). Mutations go through check-then-act: read
  `snapshot_target` first (E11).
- `drive()` must not block while waiting for approval. It returns, and `decide_approval()` re-drives.
- Write-ahead (invariant 4): `tool.started` with the idem key is appended **before** calling a
  mutating tool. The backend stamps the idem key on the target (`TargetSnapshot.last_idem_key`), so
  `reconcile_inflight` can tell whether the mutation landed. If it landed, append
  `tool.completed(reconciled=true)`. If not, retry once with the same idem key (E1).
- Every `tool.requested` ends in exactly one `tool.completed` or `tool.failed`, including policy
  denial (`policy`), operator reject (`rejected`), expiry (`expired`), invalid args
  (`invalid_args`), guard (`guard`) and cancel (`cancelled`). Invariant 9.
- One mutation per model turn: the first is evaluated and the rest are denied (E14). This comes from
  policy, so make sure the loop evaluates calls **sequentially, reloading state after each
  `policy.decided`**, so the policy sees earlier calls of the same turn.
- `conclude(resolved)` is rejected by code unless `state.last_verify` passed and
  `state.last_verify.seq > state.last_mutation_seq` (invariant 8, E28). Use
  `tool.failed(error_class="precondition")`.
- After a failed verify: phase back to `investigate`. After `remediation_attempts >= 2` without
  a pass, the run ends `escalated`.
- Cancel never auto-reverts (invariant 14). A mutation that has started is reported "applied,
  not reverted" in `run.finished.actions` (E29). Close a pending approval before `run.finished`.
- Edited approval (decision `edit`): the loop re-validates and re-runs policy on the edited tool
  and args (`policy.decided(edited=true)`). A deny turns it into
  `tool.failed(error_class="policy")`. On execution, the `tool.completed` content starts with
  `[operator <name> edited this action to <tool>(<args>)]` so the model knows what really ran.
- All model-facing tool output goes through `ToolRegistry.execute` (the boundary). The loop
  never formats raw backend output.
- `ProviderChainExhausted` ends the run `failed` with `retryable=True` (E23). Resume moves it
  back to `running`.
- Times come from `app/clock.py`, and IDs from `app/ids.py`.

### Added by the P0 review (see `docs/phases/p0-contracts/REVIEW.md`)

- **Assistant history comes from `llm.called.parts`** when it is set (provider order,
  `ReasoningPart`s included, ADR-013). Never rebuild it from `text` + `tool_calls` in that
  case. Copy `LLMResponse.parts` into the payload verbatim.
- **Mutation proposal order (ADR-015):** after `tool.requested` for a mutating tool, call
  `registry.dry_run` and `registry.inverse`, then the judge, then
  `policy(..., tool_call_id=..., dry_run=..., has_inverse=...)`. Execute
  `dry_run.resolved_args`, not the model's args. `tool.started` carries the `dry_run`,
  `inverse` and `verify_criterion` of the action that actually runs (after an edit, recompute
  all three for the edited tool). Verify uses `tool.started.verify_criterion`.
- **Reconcile (E1)** compares the live `TargetSnapshot` with what was intended: the idem
  annotation, plus revision or image for `rollout_undo` / `set_image`. If it does not match,
  the mutation did not land.
- **`approved` status:** a call whose approval was decided (or whose edited re-check allowed
  it) but which has no `tool.started` yet is `approved`. Recovery executes it. It never asks
  the operator again.
- **Resource lock wait:** if `resource_locks` is held by another run, append
  `tool.failed(error_class="precondition", message="target locked by run <id>")`. Do not
  block or queue.
- **Wall clock excludes waiting (ADR-014):** `budgets.py` uses `RunState.waiting_s` and
  `waiting_since`. A suspended run is never ended for wall clock while it waits.
- **History text** that is not model output uses `HISTORY_FORMATS` from
  `app/contracts/events.py` (operator messages and answers, tool errors, verify notes, loop
  nudges, compaction summaries). Lane D renders the same strings.
- **Operator answers:** an `operator.message` with `answers_tool_call_id` clears
  `pending_question` in fold and moves the run from `waiting_input` back to `running`.
- **Self-healed (E6):** with no mutation, the loop still appends a passing `verify.result`
  (with `mutation_call_id` = the conclude call id) before it accepts `conclude(resolved)`.
- **Unknown tools (ADR-011):** the chain passes them through. Append `tool.requested` and let
  policy deny them. Do not raise.

## Required tests (PHASES)

`test_fold_matches_snapshot` (property-style over random valid event sequences: use `random`
with a fixed seed, no new dependency), `test_duplicate_approval_409` (store-level
`DuplicateEvent`), `test_crash_mid_mutation_resumes_without_duplicate`,
`test_restart_preserves_pending_approval`, `test_conclude_requires_verify`,
`test_pause_at_boundary`, `test_cancel_reports_applied`, `test_expired_lease_redriven`,
`test_one_mutation_per_turn` (with a fake policy).

Also: fold both fixture files end to end and assert the final state (status resolved/inconclusive,
`remediation_attempts == 2`, approvals, history shape: every assistant tool call has a matching
result). `test_concurrent_appends` (E37) if time allows.

## Done when

`uv run pytest -q` and `uv run ruff check . && uv run ruff format --check .` pass in the
worktree. Commits follow PHASES (`feat(store): ...`, `feat(fold): ...`, `feat(agent): ...`,
`feat(runtime): ...`), each green, with the trailer `AI-Session: docs/ai-log/01-p0-p1-overnight.md`.
`docs/TODO.md` lane A items are ticked. The handoff is appended below.

## Handoff

(Lane A appends the PHASES template here.)
