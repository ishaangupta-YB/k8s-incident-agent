# Lane D handoff (2026-12-09, operator console, branch `lane/web`)

Done:
- `web/src/lib/events.ts`, `state.ts` and `api-types.ts` mirror `app/contracts/{common,llm,tools,events,api}.py`. The names are identical. `Event` is a discriminated union on `type`. `HISTORY_FORMATS` and `TOOL_RESULT_WRAPPER` are copied verbatim.
- `web/src/lib/fold.ts` is the client reducer and follows `docs/reference/events.md` row by row. It is pure: each event builds new objects. It requires contiguous seqs and keeps `ReasoningPart`s in history. It folds in the recitation (ADR-016), groups tool results per turn, and computes `waiting_s` / `waiting_since` from exact microseconds (ADR-014).
- Fold self-check: `src/lib/fold-check.ts`. It folds both fixtures with deep-frozen inputs and states, so any mutation throws. After every event it checks the events.md invariants. On `bad_deploy_run` it checks: `resolved`, `remediation_attempts == 2`, two decided approvals, `waiting_s == 135.03`, the edited mutation, the failover marker, and the history strings. On `injection_run` it checks: `inconclusive`, one injection flag, two policy denials. It runs in the browser under VITE_MOCK=1 (header pill "fold self-check ok") and headlessly with `npm run fold-check`.
- `web/src/lib/stream.ts`:
  - `RunStream` wraps EventSource. It listens to every named event type, because `onmessage` never fires for `event: <type>` frames. It drops duplicates by seq and resyncs when it sees a gap. When the connection is closed for good it reopens it with backoff. After a reconnect it reports "reconnected, replayed N events", where N is the server head (`GET /api/runs/{id}` `state.seq`) minus the seq at the disconnect.
  - `MockStream` replays the fixtures. The connection indicator's "drop" button simulates a disconnect, in both live and mock mode.
- `web/src/lib/api.ts` is a fetch client for every SCOPE section 9 route the console uses. It parses `ErrorResponse` into `ApiError(status, code)`.
- `web/src/lib/mock.ts` is the VITE_MOCK=1 backend. It replays `tests/fixtures/events/*.jsonl` through a `virtual:fixtures` Vite plugin (`web/vite.config.ts`). The fixtures are read at build time and never copied or edited. Non-mock builds do not include the fixtures.
- Layout per SCOPE section 13:
  - Left: alert header, triage probabilities, audited mode selector, pending question, hypotheses with status pills and evidence links that scroll to and outline the event, recalled memories.
  - Centre: step cards built from events. Each card shows the rationale, the planner provider badge and a failover marker. Tool calls have collapsible args, inline policy decisions (including the edited re-check), "what ran" taken from `tool.started` (ADR-015), results with evidence highlights (code-point offsets) and the injection badge, failures, verify results and judge lines.
  - Right: connection indicator, meter (tokens in, out, cached and reasoning; cost against budget; steps against cap; agent wall clock excluding operator waits; context bar; per-role calls), controls, providers with health and the active provider.
  - End: report card with outcome, root cause, confidence, evidence links, actions with approvers, "Promote to memory" and "Download audit log".
- Approval card: action and "will run" `resolved_args`, target snapshot, diff, tier and reasons, blast radius, targets, pods affected, warnings, inverse, and a verify criterion selector with validation. It also shows the rationale, evidence links, and the support probability with a calibrated or uncalibrated tag. There is an expiry countdown; in mock mode it uses a clock derived from the fixture. The buttons are Approve, Edit and approve (JSON editor with client-side validation; the tool can change) and Reject with reason (reason required). Buttons disable on click. A 409 shows "already decided by <operator>".
- Controls: pause, resume, cancel (confirm; cancel never reverts), steer (sends `answers_tool_call_id` when there is a `pending_question`), inject fault (navigates to the new run), simulate provider outage, and restore.
- Runs list (`#/`, polls `GET /api/runs`) and run detail (`#/runs/<id>`), using hash routing with no router dependency. The operator name is kept in localStorage.
- `ReasoningPart.data` is never rendered; a "reasoning (hidden)" pill is shown instead. The recitation is not shown on step cards. Blob links use `GET /api/runs/{id}/blobs/{blob_id}`.
- shadcn components added with `npx shadcn@latest add`: `card`, `badge`, `input`, `textarea`. No npm dependencies were added.
- Screenshot: `docs/phases/p1-core/lane-d-console.png`. It is the mock build after the full replay, scrolled to the edited approval in step 6.

Stubbed or faked:
- The mock backend answers mode, steer, outage, memory promote and blob requests locally, without appending events. It does this to keep the replayed seqs contiguous, so these actions do not show up in the timeline in mock mode.
- In mock mode, pause and cancel halt the replay, and resume continues it.
- With `?hold=1` the replay waits at each pending approval. Your decision replaces the recorded `approval.decided` at the same seq, but the recorded continuation still plays afterwards, even if you rejected.
- Mock URL options: `?delay=<ms>` and `?hold=1`, placed before the `#`.

Contract change requests:
- None.

Shared file changes needed (Makefile, pyproject):
- Optional: add `cd web && npm run fold-check` to `make test` or `make lint`.
- Optional: a `make web-mock` target that runs `cd web && npm run dev:mock`.

Known issues:
- Fold ambiguities, where I chose one behaviour and lane A's `app/fold.py` should match it or the spec should be clarified:
  1. `llm.failover` for a provider key that does not exist yet creates `ProviderStatus(model=null, last_seq=null)`.
  2. `approval.decided` with no matching `pending_approval` leaves `approvals` unchanged but still applies the tool status rule.
  3. "Leaving waiting_input" is read as `from_status == waiting_input and to_status != waiting_input`.
  4. The failover step flag uses `state.step`, not `payload.step`.
- To compare with the server fold, diff `npm run fold-check -- --dump bad_deploy_run` against `fold(all events).model_dump(mode="json")`.
- After a hard reconnect, a manually reopened EventSource cannot set `Last-Event-ID`, so the server replays from seq 1 and the client drops the duplicates. P2 could also accept `?last_event_id=` as an optimisation.
- The approval countdown in live mode uses the browser clock, so clock skew against the server shows up directly.
- `npm run lint` (oxlint) was not run in this lane. `make lint` runs `tsc --noEmit`, and that passes.

How to verify:
```
cd web && npm ci
npm run typecheck && npm run build          # both pass
npm run fold-check                          # ok bad_deploy_run / ok injection_run
npm run dev:mock                            # VITE_MOCK=1; open http://localhost:5173/#/  (add ?hold=1 to decide approvals yourself)
cd .. && UV_SYSTEM_CERTS=1 uv run pytest -q # unchanged, passes
```
