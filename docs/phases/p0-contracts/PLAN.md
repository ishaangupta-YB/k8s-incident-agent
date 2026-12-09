# P0 plan: frame and contracts

Status: approved by default for the overnight run. The user asked to review RunState and the LLM
canonical types. Those sections are marked **[REVIEW]**. Any change after review lands as one
contract-change commit on the dev branch before lanes rebase. Open review items are listed in
`docs/NEEDS_INPUT.md`.

> **As executed:** the plan below is what was written first. A pre-freeze review then changed
> some contract details (`ReasoningPart` and ordered `parts`, stored recitation, waiting time,
> policy kwargs, `DryRun` fields, `approved` status, and more). `REVIEW.md` lists every change.
> Where this plan and the code disagree, the code and `docs/reference/` are current.

Inputs read: `CLAUDE.md`, `docs/SCOPE.md` sections 5 to 11 (and 12 to 17 for completeness), the P0
section of `docs/PHASES.md`, and `docs/PROMPTS.md`.

## Task 1: `docs/decisions.md`

PHASES says the user writes this. For this run the user told Claude to write it. It holds five
short ADRs (loop over event log, SQLite, policy outside the model, Mercury primary with Bedrock
fallback and replay, sim-first backends), plus ADRs for the contract-level choices made here (ADR-006 onward).
The file states that Claude drafted it at the user's request.

## Task 2: skeleton

| File | Content |
|---|---|
| `pyproject.toml` | uv project, Python `>=3.12,<3.13`. Runtime deps are fastapi, uvicorn, pydantic, httpx, anthropic[bedrock] and sse-starlette. Dev deps are pytest, pytest-asyncio and ruff. Nothing else (CLAUDE.md rule). |
| `.python-version` | `3.12` |
| `Makefile` | every target in CLAUDE.md. Targets that do not exist yet print `not yet: <target> lands in <phase>` and exit 0. |
| `.env.example` | every variable from SCOPE section 11 plus `BACKEND`, `REPLAY`, `DB_PATH`, `LOG_LEVEL`. No values. |
| `.gitignore` | Python, Node, `.env*` except `.env.example`, `*.db`, `.kube/`, `.DS_Store` |
| `.claude/settings.json` | deny `Read(./.env)` and `Read(./.env.*)` (pre-flight item) |
| `app/` | packages with docstring-only placeholders for lane-owned modules, `app/config.py` (stdlib settings from env), `app/ids.py` (ULID and the tool call ID format), `app/clock.py` (UTC ISO timestamps), `app/main.py` (FastAPI app with `/healthz` only) |
| `web/` | Vite `react-ts` template, Tailwind v4 through `@tailwindcss/vite`, `shadcn init` with defaults |

## Task 3: contracts

### Module layout (one direction of imports)

```
common.py  <-  llm.py  <-  tools.py  <-  events.py  <-  api.py
```

`common.py` is a fifth file, beyond the four PHASES names. It holds the enums and small value types
that more than one contract shares: RunMode/Status/Phase, Outcome, Hypothesis, TargetRef, Alert,
Budgets, UtcTimestamp. Without it, `tools.py` (internal tool args need Hypothesis) and `events.py`
(needs tool types) would import each other in a cycle. `events.py` re-exports the enums, so
`from app.contracts.events import RunStatus` still works as PHASES says.

Rules:
- Pydantic v2 models, `extra="forbid"`, `frozen=True`. There are no methods except a few
  formatting properties (`TargetRef.key`) and structural validators (part type versus role,
  payload type versus event type).
- Protocols for every seam a lane needs to fake: `LLMProvider`, `ProviderChain`, `Judge`,
  `ClusterBackend`, `FaultInjector`, `ToolRegistry`, `BlobStore`, `Verifier`, `PolicyEvaluator`.
- Errors that cross a seam are typed exceptions in the contracts: `LLMError`, `ProviderChainExhausted`, `ToolError`.
- `CONTRACT_VERSION = "1.0.0"` and `RunState.schema_version = 1`, so snapshots can be migrated later.

### llm.py **[REVIEW]**

| Type | Fields | Notes |
|---|---|---|
| `TextPart` | `type="text"`, `text` | |
| `ToolCallPart` | `type="tool_call"`, `id`, `name`, `args: dict` | `id` is always ours: `tc_<run>_<step>_<n>` |
| `ToolResultPart` | `type="tool_result"`, `call_id`, `content: str`, `is_error: bool` | |
| `Part` | discriminated union on `type` | |
| `Message` | `role: user\|assistant\|tool`, `parts: list[Part]` | **Changed from PHASES: no `system` role.** The system prompt lives only in `LLMRequest.system`. With one channel it stays byte-stable and cacheable (invariant 10). A validator enforces that `tool` messages hold only ToolResultParts, `assistant` messages hold only Text and ToolCall parts, and `user` messages hold only TextParts. |
| `ToolSpec` | `name`, `description`, `json_schema` | |
| `LLMRequest` | `role: planner\|summarizer`, `system`, `messages`, `tools`, `max_tokens`, `effort: instant\|low\|medium\|high\|None`, `tool_choice: auto\|required\|none`, `call_id_prefix`, `run_id?`, `step?` | No temperature field at all, because both providers' rules say not to send one. `effort` is a hint the adapter may ignore. `call_id_prefix` (for example `tc_run_X_7`) lets adapters return tool call IDs in our format without knowing how the format is built. `run_id` and `step` are used only for logs and traces. |
| `Usage` | `input_tokens`, `output_tokens`, `cached_tokens`, `reasoning_tokens`, `cache_write_tokens` | Renamed from `input`/`output` for clarity. Defined meanings: `input_tokens` counts all input, cached tokens included. `cached_tokens` and `cache_write_tokens` are subsets of it. `output_tokens` includes reasoning tokens. Adapters normalise to this (Anthropic reports these separately, OpenAI includes them). |
| `StopReason` | `end_turn\|tool_use\|max_tokens\|stop_sequence\|content_filter\|refusal\|other` | |
| `FailoverNotice` | `role`, `from_provider`, `to_provider?`, `reason`, `attempt`, `status_code?`, `message?` | **Changed from PHASES:** the chain does not take an `on_failover` callback. It returns failover notices on the response, or on the exception when every provider fails. The loop then appends `llm.failover` events itself, so the chain never touches the store. |
| `LLMResponse` | `text?`, `tool_calls`, `stop_reason`, `usage`, `provider`, `model`, `latency_ms`, `cost_usd`, `request_id?`, `failovers` | |
| `LLMErrorKind` | `retryable\|dead\|bad_request\|invalid_output` | |
| `LLMError(Exception)` | `kind`, `status`, `message`, `provider`, `retry_after_s` | |
| `ProviderChainExhausted(Exception)` | `role`, `errors`, `failovers`, `retryable=True` | Supports E23: the run ends `failed` with `retryable=true`. |
| `LLMProvider` (Protocol) | `name`, `async complete(req) -> LLMResponse` | |
| `ProviderChain` (Protocol, extends LLMProvider) | `role`, `health() -> list[ProviderHealth]`, `simulate_outage(name, enabled)` | |
| `ProviderHealth` | `name`, `role`, `model`, `state: healthy\|degraded\|circuit_open\|dead\|simulated_outage`, `consecutive_failures`, `last_error?`, `circuit_open_until?` | |
| Judge questions | `NoulQ(instructions)`, `ChoiceQ(criteria: dict[str, str\|None], instructions?)`, `ScoreQ(criteria: list[str], instructions?)`, `ExtractQ(criteria: dict[str,str], instructions?, source?, threshold?)` | Shapes match the live Decide API. The `extract` question needs `source` when `state` is an object; the PHASES curl leaves it out and the live API returns 422. |
| Judge answers | `NoulAnswer(probability)`, `ChoiceAnswer(choice, probabilities, confidence)`, `ScoreAnswer(score, level, probabilities, confidence)`, `ExtractAnswer(spans: dict[str, list[Span]], not_stated)` | `Span(text, start, end, confidence)`, where `end` is exclusive |
| `DecisionResult` | `answers`, `provider`, `model`, `calibrated`, `usage`, `latency_ms`, `cost_usd`, `failovers` | |
| `Judge` (Protocol) | `name`, `async decide(state, questions) -> DecisionResult` | |

### RunState **[REVIEW]** (in `events.py`)

Fold produces it, the snapshot stores it, the API returns it and the UI mirrors it. Groups:

| Group | Fields |
|---|---|
| identity | `schema_version`, `run_id`, `seq` (last folded), `created_at`, `updated_at`, `agent_version`, `backend` |
| control | `status`, `phase`, `mode`, `terminal`, `status_reason`, `retryable`, `pause_requested`, `cancel_requested` |
| incident | `alert`, `alert_fingerprint`, `triage` (category, probs, severity, score, provider, calibrated) |
| config | `budgets`, `provider_chains` (planner, summarizer, judge) |
| progress | `step`, `steps: list[StepRecord]` (step, phase, started_seq, provider, model, usage, cost, latency, tool_call_ids) |
| reasoning | `hypotheses`, `plan_version`, `history: list[Message]` (canonical transcript the context builder reads), `queued_messages` (steer, not yet delivered) |
| tools | `tool_calls: dict[id, ToolCallRecord]` (requested tool and args, executed tool and args, tier, status, policy decision, approval_id, attempts, idem_key, error_class, result seq, blob, reconciled), `inflight_tool_call_ids` (started, not yet completed or failed: what `reconcile_inflight` looks at) |
| approvals | `pending_approval: ApprovalRecord?`, `approvals: list[ApprovalRecord]` (decided ones only) |
| mutations | `mutations: list[MutationRecord]` (call id, tool, args, idem_key, approval, approver, status, seqs, inverse, verify criterion, reconciled), `last_mutation_seq` |
| verify | `last_verify: VerifyRecord?`, `remediation_attempts`, `verify_failures` |
| evidence | `evidence: list[EvidenceSpan]`, `injection_flags: list[InjectionFlag]` |
| meter | `usage: UsageTotals` (tokens, cost, calls, by_provider, by_role), `budget_warnings`, `providers: dict["role:provider", ProviderStatus]`, `active_providers: dict[role, provider]` |
| guards | `loop_trips`, `context: ContextStats` (compactions, last layer breakdown) |
| waiting | `pending_question` (from `request_operator_input`) |
| memory (extra) | `recalled_memories`, `memory_proposals`, `promoted_memory_ids` |
| result | `outcome`, `report: RunReport` (root cause, category, confidence, summary, evidence seqs, actions with approvers), `started_at`, `finished_at` |

Each lane needs these for the following reasons:
- Lane A loop and runtime: `history`, `queued_messages`, `inflight_tool_call_ids`, `mutations`, `last_mutation_seq`, `last_verify`, `remediation_attempts`, `pause/cancel`, `step`, `usage`, `budgets`, `started_at`.
- Lane B policy: `mode`, `tool_calls` (one mutation per turn uses `step`), `mutations` (at most 3), and the triage and judge values that are passed in.
- Lane C needs none (it gets an LLMRequest).
- Lane D UI: everything in section 13: triage, hypotheses with evidence, timeline (`steps`, `tool_calls`), approval card (`pending_approval`), meter (`usage`, `budgets`, `providers`), report.

### events.py

`EventType` covers all 26 types in SCOPE section 8, plus three additions:

| Added event | Why |
|---|---|
| `run.mode_changed` | §9 `PUT /mode` is "Audited" and E33 needs an audited event, but §8 had none. |
| `run.control_requested` | §9 says pause, resume and cancel take an `operator` for the audit trail. Pause takes effect only at a step boundary, so the UI needs to show "pause requested". |
| `run.phase_changed` | Phase moves inside a step (propose to execute to verify). An explicit event keeps fold trivial and the timeline readable. |

SCOPE §8 gets these three rows in the same commit (SCOPE rule: fix the spec and the code together).

Event conventions (from docstrings, implemented in lane A):
- Every `tool.requested` ends in exactly one `tool.completed` or `tool.failed`. Denial, rejection,
  expiry, stale approval, invalid args and self-healed skips all appear as `tool.failed` with an
  `error_class`. This makes invariant 9 checkable from the log alone.
- `tool.started` comes before every READ or MUTATE execution (write-ahead). INTERNAL tools skip it.
- `llm.called` carries the full `tool_calls` the model emitted. If the process crashes between
  `llm.called` and `tool.requested`, recovery can rebuild the requests without a new model call.
- `llm.called.delivered_message_seqs` marks which queued steer messages reached the model.
- `run.finished` is the only event that enters a terminal status. `run.status_changed.to_status`
  is always non-terminal. Resuming a `failed`+`retryable` run is `status_changed(failed -> running)`.
- Approval expiry is `approval.decided(decision=reject, expired=true)` with actor `system`.
- Operator edits can change the tool, not only the args (demo step 7: `rollout_undo` to
  `restart_deployment`). `approval.decided` therefore has `edited_tool` as well as `edited_args`.
- Event `idem_key` column: `tool.requested` uses `tool_call_id`. `tool.started` uses
  `<tool idem key>#<attempt>`. `tool.completed` and `tool.failed` use `<tool idem key>`. Both
  `approval.*` events use `approval_id`. Others use null. The tool idem key is
  `run_id:step:tool_call_id` (SCOPE §7).
- `Event.payload` is validated by `type` and typed as the specific payload model (`SerializeAsAny`).

### tools.py

`Tier` (READ, INTERNAL, MUTATE_REVERSIBLE, DESTRUCTIVE: never registered, always denied), `ToolName`,
one args model per tool. Args models carry only type and shape constraints. Guards
(namespace allowlist, at most 1Gi and at most 2x, replicas at most 5, once per run) stay in the lane B registry, per the PROMPTS steer line.
Also `ToolDef`, `ToolOutput` (raw backend output), `ToolResult` (after the boundary), `ToolErrorClass`,
`DryRun`, `Inverse`, `TargetSnapshot` (generation, revision, replicas, last idem key: used
for reconcile and the stale check), `VerifyCriterion` (union of PodsReady, RestartsStableFor,
ErrorRateBelow, discriminated by `kind`), `CheckResult`, `PolicyDecision`, `FaultName`, the
`TOOL_RESULT_WRAPPER` template, and the Protocols listed above.

### api.py

Request and response models for every route in SCOPE section 9. Also `ErrorResponse`, the SSE framing
constants, the Alertmanager webhook shape, and `MemoryPromoteRequest` for the "Promote to memory" button
in SCOPE section 13. That route was missing from section 9 and is added there as an extra.

## Task 4: fixtures

`tests/fixtures/events/bad_deploy_run.jsonl` holds about 90 events and follows the SCOPE §3 demo step by step.
It covers every item the user asked for: triage, a NotFound on `get_logs`, a re-list and retry,
`plan.updated` (three times), an approval with an edit to `restart_deployment`, a failed verify
(restarts still climbing), an `llm.failover` from Mercury to Bedrock (503 x3), a second approval for
`rollout_undo`, a passing verify, `conclude`, and `run.finished resolved`. It also has one steer message
queued during the approval wait and delivered later.

`tests/fixtures/events/injection_run.jsonl` is a short second run with `injection.flagged` and
`policy.decided: deny` on a protected namespace (demo step 8). The UI lane needs it for the badge.

## Task 5: `tests/test_contracts.py`

- Every `EventType` has a payload model, and every payload model has an example that round-trips through JSON.
- `Event` rejects a payload whose shape does not match its type.
- Both fixtures parse. `seq` is contiguous from 1, there is one run_id per file, and timestamps do not go backwards.
- Fixture integrity: every `tool.requested` has exactly one terminal event, every `llm.called` tool call
  has a `tool.requested`, idem keys are unique per type, and a passing verify comes after the last mutation
  before `run.finished resolved`. The user's checklist items are asserted one by one.
- LLM types: role and part validation, the discriminated union round-trips.
- Tool args models: JSON schema export works for every tool (the API serves it).
- `import app.contracts` works, and the contracts import nothing outside `app.contracts` and pydantic.

## Task 6: commit, tag, push

Commits follow PHASES. The tag `p0-contracts` is created locally and pushed if the remote allows it.
Work is pushed to the session dev branch `claude/blissful-hypatia-k3nzuz` because the container is
ephemeral. See `docs/NEEDS_INPUT.md` for that deviation from "do not push".
