# RunState

Source: `app/contracts/events.py` (`RunState` and its component models). How each event changes
it: `docs/reference/events.md` ("Fold semantics"). One shape is used for the snapshot row, the
`GET /api/runs/{id}` body and the UI model.

`fold()` builds a new `RunState` per event with `model_copy(update=...)`. That call neither
validates nor deep-copies, so reducers must build new nested lists, dicts and models instead of
mutating shared ones (invariant 2). `schema_version` is `1`. Any field change after P0 is a
contract change.

## Who reads what

| Group | Fields | Loop / runtime | Policy | UI |
|---|---|---|---|---|
| Identity | `run_id`, `seq`, `created_at`, `updated_at`, `started_at`, `finished_at`, `agent_version`, `backend` | lease, resume from `seq` | | header, SSE resume |
| Control | `status`, `phase`, `mode`, `terminal`, `status_reason`, `retryable`, `pause_requested`, `cancel_requested` | stop at a boundary, resume | `mode` | status pill, buttons |
| Waiting (ADR-014) | `waiting_since`, `waiting_s` | wall-clock budget excludes waits | | meter |
| Incident | `alert`, `alert_fingerprint`, `triage` | first prompt layer | | header, triage card |
| Config | `budgets`, `provider_chains` | budget checks, chain setup | | meter, provider panel |
| Progress | `step`, `steps: [StepRecord]` | step budget, call ids | | step cards |
| Reasoning | `hypotheses`, `plan_version`, `history: [Message]`, `queued_messages` | context builder input | | plan panel, steer queue |
| Tools | `tool_calls: {id: ToolCallRecord}`, `inflight_tool_call_ids` | `reconcile_inflight`, loop detector | guards (limits per run) | tool cards |
| Approvals | `pending_approval`, `approvals` | resume after decision | | approval card, history |
| Mutations and verify | `mutations: [MutationRecord]`, `last_mutation_seq`, `last_verify`, `remediation_attempts`, `verify_failures` | conclude check (invariant 8), cancel report | max 3 mutations, 2 remediations | actions list |
| Evidence | `evidence: [EvidenceSpan]`, `injection_flags` | cited seqs | | log highlights, warning banner |
| Meter | `usage: UsageTotals`, `budget_warnings`, `providers`, `active_providers` | cost budget | | cost meter, provider strip |
| Guards | `loop_trips`, `context: ContextStats` | loop detector, compaction | | context bar |
| Waiting for input | `pending_question` | resume on answer | | question card |
| Memory (extra) | `recalled_memories`, `memory_proposals`, `promoted_memory_ids` | context layer | | memory panel |
| Result | `outcome`, `report: RunReport` | | | report card |

## Component models

| Model | Fields | Notes |
|---|---|---|
| `TriageResult` | `category`, `category_probs`, `severity`, `severity_score`, `severity_probs`, `provider`, `model`, `calibrated`, `seq` | from `triage.decided` |
| `StepRecord` | `step`, `phase`, `started_seq`, `provider?`, `model?`, `usage`, `cost_usd`, `latency_ms`, `failover`, `tool_call_ids` | planner provider and model per step |
| `ToolCallRecord` | `id`, `step`, `tool`, `args`, `tier?`, `mutating`, `status`, `requested_seq`, `policy?`, `approval_id?`, `executed_tool?`, `executed_args?`, `idem_key?`, `attempts`, `result_seq?`, `error_class?`, `message?`, `blob_id?`, `truncated`, `reconciled` | `executed_*` differ from `tool`/`args` after an edit |
| `ToolCallStatus` | `requested` → `awaiting_approval` → `approved` → `running` → `completed` / `failed` | `approved` covers the gap between the decision and `tool.started`. A crash there resumes by executing, not by asking again |
| `ApprovalRecord` | `approval_id`, `requested_seq`, `request: ApprovalRequestedPayload`, `decided_seq?`, `decision?` | full card content |
| `MutationRecord` | `tool_call_id`, `tool`, `args`, `idem_key`, `target?`, `approval_id?`, `approved_by?`, `status` (started/applied/failed), `started_seq`, `finished_seq?`, `reconciled`, `inverse?`, `verify_criterion?`, `verify_passed?` | from `tool.started`, so it describes the action that actually ran (ADR-015) |
| `VerifyRecord` | `criterion`, `target`, `mutation_call_id`, `passed`, `observed`, `message`, `seq` | |
| `EvidenceSpan` | `seq`, `source_seq`, `tool_call_id`, `field`, `text`, `start`, `end`, `confidence`, `hypothesis_id?` | `text == content[start:end]` of the `tool.completed` at `source_seq` |
| `InjectionFlag` | `seq`, `source_seq`, `tool_call_id`, `probability`, `excerpt`, `provider`, `calibrated` | display only |
| `QueuedMessage` | `seq`, `text`, `operator`, `ts`, `answers_tool_call_id?` | dequeued by `llm.called.delivered_message_seqs` |
| `PendingQuestion` | `tool_call_id`, `question`, `asked_seq` | |
| `UsageTotals` | `llm_calls`, token totals, `cost_usd`, `by_provider`, `by_role` | `by_*` hold `ProviderUsage` |
| `ProviderStatus` | `role`, `provider`, `model?`, `state`, `last_error?`, `last_seq?` | keyed `<role>:<provider>` |
| `ContextStats` | `compactions`, `last_tokens_before?`, `last_tokens_after?`, `last_layers` | |
| `MemoryProposal` | `proposal_id`, `kind`, `scope`, `content`, `ttl_days`, `seq`, `promoted_memory_id?` | |
| `RunReport` | `root_cause?`, `category?`, `confidence?`, `summary`, `evidence_seqs`, `actions`, `reason?` | |

## History

`history` is the canonical transcript the context builder sends (after compaction). It is
append-only between compactions and holds each step's recitation (ADR-016). The system prompt
and the incident brief are rebuilt each step and never stored. Assistant
turns keep the provider's exact parts, reasoning included (ADR-013). Tool results are grouped
per assistant turn. Text that is not model output uses `HISTORY_FORMATS`.

## Derived values (computed, not stored)

| Value | Formula |
|---|---|
| wall clock used | `now - started_at - waiting_s - (now - waiting_since if waiting_since else 0)` |
| mutations applied | `[m for m in mutations if m.status == "applied"]` |
| can conclude resolved | `last_verify and last_verify.passed and last_verify.seq > (last_mutation_seq or 0)` |
| cost used | `usage.cost_usd` |
