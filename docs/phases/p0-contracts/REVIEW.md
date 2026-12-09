# P0 review: contracts before the freeze

An independent reviewer agent read `app/contracts/`, the fixtures and the reference docs against
CLAUDE.md, SCOPE sections 5 to 17 and PHASES P0/P1. It checked whether each P1 lane could build
on the contracts without a contract change. It returned 24 findings, three of them blockers.
Claude on Bedrock facts were checked against the Claude API reference and the Bedrock pages on
platform.claude.com before any change (2026-12-09). Each finding is listed with what was done.
Tests: 72 passing after the changes (from 65). `make lint` clean.

## Blockers

| # | Finding | Disposition |
|---|---|---|
| 1 | Claude 5.5 returns thinking blocks that must be passed back unchanged. The canonical history had nowhere to keep them, and rebuilding the assistant turn from `text` + `tool_calls` can reorder content. | **Fixed.** `ReasoningPart(provider, model, data)` (assistant only). `parts: list[AssistantPart]` on `LLMResponse` and `llm.called` holds the exact provider order. A validator checks that `text` and `tool_calls` agree with it. Fold rebuilds from `parts`. Adapters resend only their own provider and model's blocks. ADR-013. |
| 2 | Policy must judge blast radius and reversibility (SCOPE §10 Autonomous row), but `PolicyEvaluator` got neither, and it must stay pure. | **Fixed.** Keyword arguments `tool_call_id`, `dry_run`, `has_inverse`. `DryRun` now has `targets: list[TargetRef]`, `pods_affected`, `resolved_args` (it replaces the single `target`). The loop computes them before policy. ADR-015. |
| 3 | After an edit (undo → restart) the approval card's dry run, inverse and verify criterion no longer describe what runs, and nothing records the real ones. | **Fixed.** `tool.started` carries `dry_run`, `inverse`, `verify_criterion` for the action that runs. Fold copies them into `MutationRecord`. A fixture test checks it. |

## Should fix

| # | Finding | Disposition |
|---|---|---|
| 4 | The answer to `request_operator_input` cannot be linked to the question. | **Fixed.** `answers_tool_call_id` on `OperatorMessagePayload`, `MessageRequest`, `QueuedMessage`. Fold clears `pending_question`. History uses `OPERATOR_ANSWER`. |
| 5 | Wall-clock budget (10 min) would end a run while it waits for an approval that expires after 10 min. | **Fixed.** `RunState.waiting_since`, `waiting_s`, folded from status changes. The budget excludes waits. ADR-014. SCOPE §13 clarified. |
| 6 | The resolved check said `last_verify.seq > last_mutation_seq` (None for self-healed), and the PRECONDITION comment was unclear. | **Fixed.** Rule is `last_verify.passed and last_verify.seq > (last_mutation_seq or 0)`. The self-healed path appends a passing `verify.result` first. Convention 10 in `events.py`. |
| 7 | `GET /api/blobs/{id}` is not run-scoped, while `fetch_blob` and `BlobStore.get_blob(run_id, ...)` are. | **Fixed.** Route is `GET /api/runs/{id}/blobs/{blob_id}`. SCOPE §9 updated. ADR-012. |
| 8 | No Protocol for the judge chain, while the LLM side has `ProviderChain`. | **Fixed.** `JudgeChain(Judge)` with `role`, `health()`, `simulate_outage()`. |
| 9 | History text formats (operator message, tool error, verify note, loop nudge, compaction summary) are in the docs but not in code, so the two folds will drift. | **Fixed.** `HISTORY_FORMATS` (read-only mapping) in `events.py`, plus `OPERATOR_ANSWER`. Table in `docs/reference/events.md`. A test renders every format. |
| 10 | `model_copy(update=...)` neither validates nor deep-copies. A fold that edits a nested list mutates the input. | **Documented** in the `events.py` docstring and `run-state.md`. Lane A brief: build new nested objects. Lane A's fold test compares the input before and after. |
| 11 | `rollout_undo` without `to_revision` is ambiguous between approval and execution, and reconcile by idem key alone can miss a rollback that landed differently. | **Fixed.** `DryRun.resolved_args` is what the operator approves and the registry runs. Reconcile compares revision or image too (lane A brief). ADR-015. |
| 12 | `tool_choice="required"` maps to Anthropic `any`, which Sonnet 5.5 rejects (400). The Bedrock judge planned a forced tool. | **Fixed (adapter rule).** Bedrock sends `auto` and raises `INVALID_OUTPUT` when no call comes back. The Bedrock judge uses a `strict` tool with `auto` plus a check. `LLMRequest` docstring, `llm-contracts.md`, lane C brief. |
| 13 | SCOPE §11 says the chain repairs "unknown tool", while E13 says policy denies it. | **Fixed.** The chain repairs bad JSON and registered-schema failures only. Unknown names pass to policy. SCOPE §11 row edited. ADR-011. |
| 14 | Replay keyed by request hash breaks, because history holds seqs and timestamps. | **Fixed (brief).** Replay keys are `(role, call index)`. Lane C brief and `llm-contracts.md`. |
| 15 | `TriageResult` lacks `severity_probs` and `model`; `InjectionFlag` lacks `provider` and `calibrated` (the UI shows "uncalibrated"). | **Fixed.** Fields added. Fold rows updated. |
| 16 | Severity level labels and the extract-alone rule live only in docs. | **Fixed.** `SEVERITY_LEVELS` constant. The `Judge` docstring states the extract rule (ADR-010). |
| 17 | `operator` fields mix bare names and `operator:<name>`. | **Fixed (convention).** `operator` holds the bare name. `*_by` fields hold an actor string. Convention 9. |
| 18 | `Event.payload` is `SerializeAsAny[Payload]`, so its JSON schema shows only the base class. | **Documented** (`events.py` docstring). The API documents payloads per type. |
| 19 | The Bedrock fallback judge is a chat model, but `LLMRequest.role` excluded `judge`. | **Fixed.** `role: ModelRole`. Test updated. |
| 20 | No status between "approval decided" and "started". A crash there would ask the operator again. | **Fixed.** `ToolCallStatus` adds `approved`. Fold sets it on approve, or on an edited re-check that allows. Recovery executes it. |
| 21 | `ToolCallPart.id` allowed 128 characters, but our real IDs were untested live at full length. | **Fixed.** A 38-character ID in our format was sent to Mercury live and accepted (`tests/fixtures/live/mercury_chat_long_tool_call_id.json`). `max_length=64`. |
| 22 | Fixture realism: Bedrock calls showed no cache use and costs did not match any price list. The untrusted `get_events` result had no injection check. | **Fixed.** Bedrock planner calls use cache reads and writes and Sonnet 5.5 list prices (a test checks the arithmetic), and carry empty thinking blocks in `parts`. An injection judge call follows `get_events`. 100 events now. |
| 23 | Fault toggles (`log_injection`, `flaky_tools`) raise no alert, but `inject_fault` must return an `Alert`. | **Fixed.** `inject_fault -> Alert | None`. `FaultInjectResponse.alert` is optional. |
| 24 | What happens when a mutation target is locked by another run was not defined. | **Fixed (brief).** `tool.failed(precondition, "target locked by run <id>")`, with no blocking. Lane A brief. |

## Found while applying the fixes

| # | Finding | Disposition |
|---|---|---|
| 25 | The recitation block (SCOPE §12) was rebuilt each step and not stored. So each new request removed the previous recitation from in front of the previous assistant turn. That edit fails Claude 5.5's preserved-thinking check (400 on Bedrock accounts first used after 2026-08-31) and breaks the prompt cache every step. | **Fixed.** `llm.called.recitation` holds the exact text. Fold appends it before the assistant turn, so history is append-only between compactions. Fold also drops every `ReasoningPart` when it applies `context.compacted`. ADR-016 (amends ADR-009). SCOPE §12 note added. |

## Verified Claude on Bedrock facts used above

See `docs/reference/llm-contracts.md`, "Claude on Bedrock: verified facts": model IDs, client,
thinking and preserved thinking, forced tool choice, sampling parameters, strict tools and
structured outputs, caching, refusals, list prices, tool_use id pattern. Open items that need a
live AWS call are `docs/NEEDS_INPUT.md` C1, D5 to D8.
