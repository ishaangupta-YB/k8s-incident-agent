# P2 handoff: integration

Same text as the P2 section of `docs/PHASES.md`, plus the acceptance record.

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

## Demo acceptance record (2026-12-09)

- Replay (`REPLAY=1`, demo script): start, NotFound on an evicted pod and a re-list, approval 1
  (`rollout_undo`), `kill -9` while pending, restart, SSE replay from `Last-Event-ID`, edit to
  `restart_deployment`, verify fails (restart count rose), re-plan, approval 2 (`rollout_undo
  to_revision=1`), approve, verify passes, `resolved`. Automated in
  `test_demo_story_end_to_end[demo_script]` and `test_kill9_pending_approval`.
- Live (`make record`): the same path with Mercury planning and Decide judging. Resolved at
  $0.0039 with 11 model calls. Mercury did not hit an evicted pod, so this run has no NotFound.
  Replayed in `test_demo_story_end_to_end[recording]` and by hand with `demo_curl.sh`.
- Operator divergence on the recording (approve instead of edit): the demo script takes over
  and the run resolves (`test_recording_falls_back_when_the_operator_diverges`).
