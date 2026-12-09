# Lane B handoff: tools, policy, verify, redact, SimCluster

Branch `lane/tools`, from tag `p1-start`. `uv run pytest -q`: 259 passed. `ruff check` and
`ruff format --check` clean. No contract, `pyproject.toml`, `Makefile` or other lanes' files
touched.

## Done

- `app/tools/defs.py`: one `ToolDef` per SCOPE §10 tool (`TOOL_DEFS`, `get_def`, `tier_of`,
  `is_mutating`). Default verify: `restarts_stable_for(60)` for `rollout_undo`,
  `restart_deployment` and `set_memory_limit`; `pods_ready` for `scale`. `has_inverse` is false
  for `restart_deployment`, so Autonomous never auto-allows a restart.
- `app/policy.py`: `evaluate(...)` matching `PolicyEvaluator` (ADR-015 keyword args). Pure: no
  I/O imports (a test checks the module's imports). Static floor (`floor_decision`) plus
  `ESCALATORS`, combined with `max`, so no escalator can lower a decision.
  `evaluate_trace` returns the decision after each stage for the meta-tests. `policy_table()`
  returns `PolicyTableResponse` for `GET /api/policy`. Reasons reuse the fixture strings
  (`read tool: allowed in every mode`, `internal tool`,
  `review mode: mutations require operator approval`, `namespace 'prod' is protected`,
  `tool 'x' is not registered`, `one mutation at a time`).
- `app/verify.py`: `CodeVerifier(backend, poll_s=10)` implements `Verifier`. Time is counted
  from `backend.wait`, so it is simulated time on sim. `restarts_stable_for` watches the
  **whole** window, fails as soon as the count changes, and also needs the target healthy at
  the end of the window (otherwise ImagePullBackOff, which never restarts, would pass).
  Observed keys: `restart_count_start`, `restart_count_end`, `window_s`, `elapsed_s`, `polls`
  plus the backend's own keys (`last_termination_reason`, `updated_ready`, ...).
- `app/redact.py`: `redact` (idempotent) and `redact_obj`. AWS access key ids, bearer and
  basic tokens, PEM private keys (also unterminated), URL credentials, generic
  key/token/password/secret/credentials pairs, emails, IPv4.
- `app/tools/boundary.py` + `app/tools/registry.py`: `Registry(backend, blobs, namespaces=("demo",))`
  implements `ToolRegistry`. Boundary order: redact, strip control characters (and bidi or
  zero-width characters), neutralise `<tool_result` and `</tool_result` (to `&lt;...`), truncate
  to 200 lines (and 4000 characters per line), full redacted text to the blob. `structured` is
  redacted too. `execute` never raises: unexpected exceptions become `PERMANENT`,
  `TimeoutError` becomes `TRANSIENT`. Internal tools (`update_plan`,
  `request_operator_input`, `conclude`) also go through `execute` with source `agent:<tool>`.
  `dry_run` validates `resolved_args` before returning it.
- `app/tools/backends/sim*.py`: `SimCluster(seed)` implements `ClusterBackend` and
  `FaultInjector`. Modules: `sim_model` (state, controllers), `sim_kubelet`, `sim_metrics`,
  `sim_render` (kubectl-like text), `sim_logs`, `sim_faults` (initial world, faults, alerts),
  `sim` (facade). 1 s ticks. Reads advance 2 s and mutations 1 s. `wait()` advances time. Dry
  runs, snapshots and checks do not advance time. Rolling update uses surge 1 and
  unavailable 1. `rollout undo` reuses the old ReplicaSet and renumbers it, as Kubernetes does.
  Restart adds `restartedAt`, so it creates a new revision with the same template. The restart
  trap therefore comes out of the model, not from a special case: after a restart, plain
  `rollout_undo` goes back to revision 2 (bad) and only `to_revision=1` fixes it.
  Faults: `bad_deploy_oom`, `bad_config` (rev 2 benign, rev 3 drops `REDIS_URL`),
  `redis_zero` (alert targets api; only `scale(redis, 1)` fixes it), `image_pull`,
  `log_injection`, `flaky_tools` (30%, own seeded RNG, reads only). Repeatedly OOMKilled pods
  are evicted and replaced, so stale pod names produce `NOT_FOUND` naturally.
  `SimCluster.evict_pod(name)` forces it for tests. The worker distractor has noisy WARN logs,
  probe-timeout events and AWS's documented example key in its logs, which the boundary redacts.
- `app/tools/backends/kind.py`: `KindBackend` stub with the same shape (`NotImplementedError`).

### Policy test names (`tests/test_policy.py`)

`test_readonly_read_allowed`, `test_readonly_mutation_denied`, `test_review_read_allowed`,
`test_review_mutation_requires_approval`, `test_autonomous_read_allowed`,
`test_autonomous_mutation_allowed_when_all_conditions_hold`,
`test_autonomous_support_at_threshold_allowed`, `test_autonomous_low_support_requires_approval`,
`test_autonomous_missing_support_requires_approval`,
`test_autonomous_multi_target_requires_approval`,
`test_autonomous_missing_dry_run_requires_approval`,
`test_autonomous_without_inverse_requires_approval`,
`test_autonomous_restart_has_no_inverse_so_requires_approval`, `test_uncalibrated_downgrades`,
`test_internal_tools_allowed_in_every_mode`, `test_destructive_tier_denied`, `test_floor_table`,
`test_protected_namespace_denied`, `test_protected_namespace_in_dry_run_target_denied`,
`test_unknown_tool_denied`, `test_one_mutation_per_turn`,
`test_first_mutation_of_turn_not_limited_by_undecided_later_calls`,
`test_denied_mutation_in_same_turn_does_not_count`,
`test_mutation_in_earlier_turn_does_not_count_for_this_turn`,
`test_reads_in_same_turn_are_not_limited`, `test_max_three_mutations_per_run`,
`test_awaiting_approval_counts_toward_run_limit`,
`test_failed_mutations_do_not_count_toward_run_limit`, `test_edited_args_rechecked`,
`test_edited_recheck_does_not_count_itself_toward_limits`,
`test_pending_decided_approval_also_marks_edit`, `test_undecided_approval_is_not_an_edit`,
`test_conclude_reasons_note_verify`, `test_evaluate_matches_protocol_and_is_pure`,
`test_policy_module_does_no_io`, **`test_escalators_never_lower_a_decision`** (meta, grid of
more than 1000 inputs), `test_each_escalator_only_raises`, `test_a_lowering_escalator_cannot_lower`,
`test_policy_table`.

Other required tests: `test_truncation_handle`, `test_redaction` (`tests/test_redact.py`),
`test_notfound_relists` (`tests/test_sim.py`). Fault tests are in `tests/test_sim_faults.py`
(right fix passes verify, wrong fix fails, including the restart trap, mutating api on
`redis_zero`, and a 2x memory bump on OOM). `test_same_seed_same_outputs` covers determinism.

## Stubbed or faked

- `KindBackend`: every method raises `NotImplementedError` (P3).
- `MemoryBlobStore` in `tests/helpers_tools.py` stands in for lane A's store. Tests build
  `RunState` directly from contract models, not through `fold`.

## Contract change requests

None blocking. Notes for the next contract window:

1. `ToolRegistry.validate` on an unregistered name has no natural error class. It raises
   `ToolError(POLICY, "tool 'x' is not registered")`. The loop should check `registry.get(name)`
   first and let policy deny unknown tools (ADR-011), as the fixture does.
2. `ToolResult` has no field for a truncation hint the model sees, and `TOOL_RESULT_WRAPPER`
   only renders `content`. So the registry appends a footer line to `content`:
   `[truncated: showing lines 1-200 of N; read more with fetch_blob(handle="blob_...", offset_line=200)]`.
   `shown_lines` counts the tool lines and excludes the footer. Evidence offsets are unaffected,
   because the footer comes last. If lane A or D prefer a separate field, that needs a contract change.

## Shared file changes needed (Makefile, pyproject)

None. No new dependencies.

## Known issues

- `get_deployment` and `rollout_history` are marked `untrusted_output` (annotations and change
  causes are free text, E18) in addition to `get_logs`, `get_events` and `fetch_blob`. The
  bad_deploy fixture shows `rollout_history` as trusted. More untrusted results also mean more
  judge injection checks (cost).
- Policy applies the protected-namespace deny to every tier that carries an `ns` arg, reads
  included. That is stricter than SCOPE's table strictly requires, and consistent with RBAC.
- "Mutations this turn" counts only calls that already have a non-deny policy decision. The
  loop must therefore evaluate calls in order and reload state after each `policy.decided`.
  Lane A's brief already says so.
- An edited re-check returns `approve` (never `allow`). The loop must read `approve` on a
  re-check (`policy.decided.edited=true`) as "the operator's approval stands, execute".
- The sim does not reset the back-off after successful runs, and terminating pods disappear
  at once (no Terminating phase). After `redis_zero` is fixed, api pods can take up to the
  current back-off (up to 300 s) to become ready again. Verify for `scale` targets redis, so
  that check passes quickly.
- `sim_model` imports `sim_kubelet` and `sim_metrics` lazily inside `tick()` to avoid an
  import cycle.
- The real Kubernetes default `maxUnavailable` for 3 replicas is 0. The sim uses 1 so that a
  stuck rollout looks like the fixture (some old pods serving, new pods crash looping).

## Needs input

- Whether `rollout_history` should stay untrusted (see above).
- Whether the truncation footer in `content` is acceptable, or whether a contract field is
  preferred.

## How to verify

```
export UV_SYSTEM_CERTS=1; unset UV_NATIVE_TLS
uv run pytest -q tests/test_policy.py tests/test_registry.py tests/test_sim.py \
  tests/test_sim_faults.py tests/test_verify.py tests/test_redact.py
uv run pytest -q && uv run ruff check . && uv run ruff format --check .
```
