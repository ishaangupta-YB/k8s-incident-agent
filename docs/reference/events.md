# Events and fold semantics

Source: `app/contracts/events.py`. This page is the **spec for both reducers**: `app/fold.py`
(lane A) and `web/src/lib/fold.ts` (lane D). They must agree, so change this page in the same
commit as either reducer.

## Envelope

`Event(run_id, seq, type, actor, payload, ts, idem_key)`. `seq` starts at 1 and is contiguous per run. `actor` is
`agent | policy | system | operator:<name>`. `ts` is UTC ISO 8601 ending in `Z`. `payload` is
parsed into the model for `type` (`PAYLOAD_MODELS`).

## Conventions

1. **Exactly one terminal per tool call.** Each `tool.requested` ends in exactly one `tool.completed` or
   `tool.failed`. Every non-success becomes `tool.failed` with an `error_class`.
2. **Write-ahead.** `tool.started` comes before every READ or MUTATE execution. INTERNAL tools
   (`update_plan`, `request_operator_input`, `conclude`) skip it. A READ retry (E10) appends
   another `tool.started` with `attempt + 1`.
3. **`llm.called` is the record of the model's output**, including every tool call. All
   `tool.requested` events for a turn follow it before any call is processed.
4. **Terminal statuses come only from `run.finished`.** `run.status_changed.to_status` is always active.
   Resuming a `failed` + `retryable` run is `status_changed(failed -> running)`.
5. **Expiry** is `approval.decided(decision="reject", expired=true)` by `system`.
6. **Close before finishing.** Before `run.finished`, the runtime closes a pending approval
   (`approval.decided` reject, reason given) and gives every open tool call a terminal event.
7. **The edit note is in the content.** When an approval was edited, the `tool.completed`
   content starts with `[operator <name> edited this action to <tool>(<args>)]`.
8. **History text that is not model output** uses `HISTORY_FORMATS` (table below), so both
   reducers render identical strings.
9. **Naming.** A field called `operator` holds the bare operator name (`system` for an expiry).
   Fields ending in `_by` hold an actor string (`operator:<name>`, `system`,
   `verified_resolution`).
10. **Resolved needs a fresh verify.** `conclude(resolved)` is accepted only when
    `last_verify.passed and last_verify.seq > (last_mutation_seq or 0)` (invariant 8). A
    self-healed incident with no mutation still appends a passing `verify.result` first; its
    `mutation_call_id` is the conclude call's id.

### Idempotency keys (`events.idem_key`, unique per `(run_id, type, idem_key)`)

| Event | idem_key |
|---|---|
| `tool.requested` | `tool_call_id` |
| `tool.started` | `tool_calls[id]`: `status = running`, `executed_tool = tool`, `executed_args = args`, `idem_key`, `attempts = attempt`. Add the id to `inflight_tool_call_ids` if absent. **If `mutating`:** if no `MutationRecord` with this `tool_call_id` exists, append `MutationRecord(tool_call_id, tool, args, idem_key, target = target_before.target (else dry_run.targets[0]), approval_id, approved_by = "operator:<decision.operator>" from the matching decided approval (null when there is none), status = started, started_seq = seq, inverse = payload.inverse, verify_criterion = payload.verify_criterion)`. Set `last_mutation_seq = seq`. |
| `tool.completed`, `tool.failed` | `<run_id>:<step>:<tool_call_id>` |
| `approval.requested`, `approval.decided` | `approval_id` (a second decision is `DuplicateEvent`, then 409) |
| everything else | null |

Helpers are in `app/ids.py`.

### Order of one tool call

```
tool.requested
  -> [mutation] registry.dry_run + registry.inverse (no event; recorded on approval.requested
                and tool.started)
  -> [mutation] llm.called(role=judge, purpose=evidence_supports)
  -> policy.decided   (policy gets dry_run and has_inverse as arguments, ADR-015)
       deny    -> tool.failed(policy)
       approve -> approval.requested -> run.status_changed(waiting_approval)
                  ... approval.decided
                      reject/expired -> tool.failed(rejected|expired) -> status running
                      approve/edit   -> [edit: policy.decided(edited=true)] -> status running
                                        -> run.phase_changed(execute) -> tool.started -> ...
       allow   -> tool.started -> tool.completed | tool.failed
  -> [untrusted output] llm.called(judge, log_spans) -> evidence.extracted*
                        llm.called(judge, injection) -> injection.flagged?
  -> [mutation applied] run.phase_changed(verify) -> verify.started -> verify.result
                        -> run.phase_changed(investigate | report)
```

## Fold semantics

Every event sets `seq = event.seq` and `updated_at = event.ts`. Rows below say what else changes.
"History" is `RunState.history` (canonical `Message`s). History text formats are constants in
`app/contracts/events.py` (`HISTORY_FORMATS`), so both reducers render identical strings.

| Event | RunState changes |
|---|---|
| `run.created` | Initialise every field. `run_id`, `created_at = started_at = updated_at = ts`, `agent_version`, `backend`, `alert`, `alert_fingerprint`, `mode`, `budgets`, `provider_chains`. `status = running`, `phase = investigate`. Everything else takes its default. |
| `run.status_changed` | `status = to_status`, `status_reason = reason`. If `from_status` was terminal (resume): `terminal = false`, `outcome = null`, `finished_at = null`, `retryable = false`. If `to_status == paused`: `pause_requested = false`. If leaving `waiting_input`: `pending_question = null`. **Waiting time (ADR-014):** if `to_status` is `paused`, `waiting_approval` or `waiting_input` and `waiting_since` is null, `waiting_since = ts`. If `to_status == running` and `waiting_since` is set, `waiting_s += seconds(ts - waiting_since)`, `waiting_since = null`. |
| `run.phase_changed` | `phase = to_phase`. |
| `run.mode_changed` | `mode = to_mode`. |
| `run.control_requested` | `pause` → `pause_requested = true`. `resume` → `pause_requested = false`. `cancel` → `cancel_requested = true`. |
| `triage.decided` | `triage = TriageResult(category, category_probs, severity, severity_score, severity_probs, provider, model, calibrated, seq)`. |
| `step.started` | `step = payload.step`, `phase = payload.phase`, append `StepRecord(step, phase, started_seq = seq)`. |
| `llm.called` | Add usage to `usage` (totals, `by_provider[provider]`, `by_role[role]`). If a `StepRecord` with `step == payload.step` exists, add usage, cost and latency to it. If `role == planner`, also set its `provider` and `model`. `providers["<role>:<provider>"] = {state: healthy, model, last_seq: seq, last_error: null}`. `active_providers[role] = provider`. If `context_layers` is non-empty: `context.last_layers = context_layers`. **Planner only:** (1) for each seq in `delivered_message_seqs`, in order, remove it from `queued_messages` and append a user message to history: `OPERATOR_ANSWER` if the queued message has `answers_tool_call_id`, else `OPERATOR_MESSAGE`; (2) if `recitation` is set, append a user message with `TextPart(recitation)` (ADR-016); (3) append an assistant message whose parts are `payload.parts` if non-empty, else `[TextPart(text)]` (if text) followed by the `tool_calls`; skip it if there are no parts (ADR-013). |
| `llm.failover` | `providers["<role>:<from_provider>"].state` = `dead` (reason `dead`), `circuit_open` (`circuit_open`), `simulated_outage` (`simulated_outage`), otherwise `degraded`. `last_error = message`. If `role == planner` and the current step's record exists, set `failover = true`. |
| `plan.updated` | `hypotheses = payload.hypotheses`, `plan_version += 1`. |
| `tool.requested` | `tool_calls[id] = ToolCallRecord(id, step, tool, args, tier, mutating, status = requested, requested_seq = seq)`. Append the id to the matching `StepRecord.tool_call_ids`. |
| `policy.decided` | `tool_calls[id].policy = decision`. If `edited` and `decision.kind` is `allow` or `approve`: `tool_calls[id].status = approved` (the operator already approved; the re-check only validates the edit). |
| `approval.requested` | `pending_approval = ApprovalRecord(approval_id, requested_seq = seq, request = payload)`. `tool_calls[id].status = awaiting_approval`, `.approval_id = approval_id`. |
| `approval.decided` | Move `pending_approval` (matching `approval_id`) into `approvals` with `decision = payload` and `decided_seq = seq`. Set `pending_approval = null`. If `decision` is `approve`: `tool_calls[id].status = approved`. If `edit`: status stays `awaiting_approval` until the edited re-check (`policy.decided` with `edited = true`) arrives. Reject leaves it for the `tool.failed` that follows. |
| `tool.started` | `tool_calls[id]`: `status = running`, `executed_tool = tool`, `executed_args = args`, `idem_key`, `attempts = attempt`. Add the id to `inflight_tool_call_ids` if absent. **If `mutating`:** if no `MutationRecord` with this `tool_call_id` exists, append `MutationRecord(tool_call_id, tool, args, idem_key, target = target_before.target (else dry_run.targets[0]), approval_id, approved_by = "operator:<decision.operator>" from the matching decided approval (null when there is none), status = started, started_seq = seq, inverse = payload.inverse, verify_criterion = payload.verify_criterion)`. Set `last_mutation_seq = seq`. |
| `tool.completed` | `tool_calls[id]`: `status = completed`, `result_seq = seq`, `blob_id`, `truncated`, `reconciled`. Remove from `inflight_tool_call_ids`. If a mutation record exists: `status = applied`, `finished_seq = seq`, `reconciled`. History: add `ToolResultPart(call_id = id, content = TOOL_RESULT_WRAPPER.format(seq, tool, source, trust, content), is_error = false)` (see "Tool results in history"). If `tool == request_operator_input`: `pending_question = PendingQuestion(id, args.question, asked_seq = seq)`. |
| `tool.failed` | `tool_calls[id]`: `status = failed`, `result_seq = seq`, `error_class`, `message`. Remove from `inflight_tool_call_ids`. If a mutation record exists: `status = failed`, `finished_seq = seq`. History: add `ToolResultPart(call_id = id, content = TOOL_ERROR.format(error_class, message), is_error = true)`. |
| `evidence.extracted` | Append `EvidenceSpan(seq, source_seq, tool_call_id, field, text, start, end, confidence, hypothesis_id)`. |
| `injection.flagged` | Append `InjectionFlag(seq, source_seq, tool_call_id, probability, excerpt, provider, calibrated)`. |
| `verify.started` | No change beyond `seq`. |
| `verify.result` | `last_verify = VerifyRecord(..., seq)`. `remediation_attempts += 1`. If not passed, `verify_failures += 1`. Mutation record with `tool_call_id == mutation_call_id`: `verify_passed = passed`. History: append a user message `VERIFY_NOTE` (`verdict` = `passed`/`failed`, `criterion_kind` = `criterion.kind`, `target` = `TargetRef.key`). |
| `operator.message` | Append `QueuedMessage(seq, text, operator, ts, answers_tool_call_id)` to `queued_messages`. If `answers_tool_call_id` matches `pending_question.tool_call_id`: `pending_question = null`. |
| `context.compacted` | History: (1) for each `call_id → stub` in `stubs`, replace that `ToolResultPart.content` with the stub; (2) if `summarized_messages > 0`, replace the first `summarized_messages` messages with one user message `COMPACTION_SUMMARY`; (3) remove every `ReasoningPart` from every assistant message (ADR-013), and drop an assistant message left with no parts. `context.compactions += 1`, `last_tokens_before`, `last_tokens_after`. |
| `budget.warning` | Add `budget` to `budget_warnings` if absent. |
| `loop.detected` | `loop_trips += 1`. If `action == nudge`, append a user message `LOOP_NUDGE` (`tool` = `-` when null) to history. |
| `memory.recalled` | `recalled_memories = memories`. |
| `memory.proposed` | Append `MemoryProposal(..., seq)`. |
| `memory.promoted` | Add `memory_id` to `promoted_memory_ids`. Set the matching proposal's `promoted_memory_id`. |
| `run.finished` | `status = outcome`, `terminal = true`, `outcome`, `report = RunReport(root_cause, category, confidence, summary, evidence_seqs, actions, reason)`, `retryable`, `status_reason = reason`, `finished_at = ts`, `pause_requested = cancel_requested = false`. If `waiting_since` is set: `waiting_s += seconds(ts - waiting_since)`, `waiting_since = null`. |

### History formats (`HISTORY_FORMATS`)

| Key | Format | Used by |
|---|---|---|
| `OPERATOR_MESSAGE` | `[operator message from {operator}, seq {seq}]\n{text}` | steer delivered at `llm.called` |
| `OPERATOR_ANSWER` | `[operator answer from {operator} to {tool_call_id}, seq {seq}]\n{text}` | answer to `request_operator_input` |
| `TOOL_ERROR` | `error ({error_class}): {message}` | `tool.failed` result content |
| `VERIFY_NOTE` | `[verify seq {seq}] {verdict} for {mutation_call_id} ({criterion_kind} on {target}): {message}` | `verify.result` |
| `LOOP_NUDGE` | `[guard seq {seq}] loop detected ({reason}, {count}x {tool}). Do not repeat this call. Try a different hypothesis or conclude.` | `loop.detected(nudge)` |
| `COMPACTION_SUMMARY` | `[summary of earlier steps, seq {seq}]\n{summary}` | `context.compacted` |

`seq` is always the seq of the event being folded. Successful tool results use
`TOOL_RESULT_WRAPPER` from `app/contracts/tools.py` instead.

### Tool results in history

Results are grouped per assistant turn. If the last history message has role `tool`, append the
part to it. Otherwise append a new `tool` message. Because steer messages are delivered only at
`llm.called`, and verify notes come after the mutation's result, this keeps every assistant
tool-call turn followed directly by its results (Anthropic needs that). The context builder
(lane A) must still make sure every tool call in the last assistant turn has a result before
calling the model. The run is either still processing calls or suspended for approval.

## Invariants a test can check on any fold

- `fold_all(events) == stored snapshot` (invariant 2).
- `terminal == (status in TERMINAL_STATUSES)`.
- `pending_approval` is null, or its `tool_calls[...]` entry is `awaiting_approval`.
- Every id in `inflight_tool_call_ids` has status `running`.
- `len([m for m in mutations if m.status != "failed"]) <= 3` (policy guarantees it, not the fold).
- `outcome == "resolved"` implies `last_verify.passed and last_verify.seq > (last_mutation_seq or 0)`.
- `waiting_since` is set exactly when `status` is `paused`, `waiting_approval` or `waiting_input`.
- Every assistant history message built from `parts` has the same tool calls as its `llm.called`.
