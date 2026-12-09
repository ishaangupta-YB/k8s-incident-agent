# Contracts index

`app/contracts/` holds interfaces only: Pydantic models, enums, Protocols and typed errors. No
business logic. Frozen after P0 (`CONTRACT_VERSION = "1.0.0"`). Change them only through the
contract change process in `CLAUDE.md`. Import graph: `common <- llm <- tools <- events <- api`.

| File | Holds | Detailed reference |
|---|---|---|
| `common.py` | `Contract` base (`extra="forbid"`, frozen), `UtcTimestamp`, `Probability`, `Seq`, `Actor`, run enums (`RunMode`, `RunPhase`, `RunStatus`, `TERMINAL_STATUSES`, `Outcome`), `ModelRole`, `IncidentCategory`, `Severity`, `Hypothesis`, `TargetRef`, `Alert`, `Budgets` | this page |
| `llm.py` | Canonical messages and parts, `LLMRequest`, `LLMResponse`, `Usage`, failover types, `LLMError`, `ProviderChainExhausted`, `ProviderHealth`; judge questions, answers, `DecisionResult`, `SEVERITY_LEVELS`; Protocols `LLMProvider`, `ProviderChain`, `Judge`, `JudgeChain` | `llm-contracts.md` |
| `tools.py` | `Tier`, `ToolName`, `ToolErrorClass`, one args model per tool (`TOOL_ARGS_MODELS`), verify criteria, `ToolDef`, `ToolResult`, `TOOL_RESULT_WRAPPER`, `DryRun`, `Inverse`, `TargetSnapshot`, `ToolContext`, `ToolError`, `PolicyDecision`, `FaultName`; Protocols `ClusterBackend`, `FaultInjector`, `BlobStore`, `ToolRegistry`, `Verifier`, `PolicyEvaluator` | this page |
| `events.py` | `EventType` (29), one payload model per type (`PAYLOAD_MODELS`), `Event`, `HISTORY_FORMATS`, `RunState` and its components | `events.md`, `run-state.md` |
| `api.py` | Request and response bodies for every SCOPE §9 route, `ErrorResponse`, SSE and approval constants | SCOPE §9 |

## Protocols and who implements them

| Protocol | Real implementation (lane) | Fake for other lanes |
|---|---|---|
| `LLMProvider`, `ProviderChain` | `app/llm/mercury.py`, `bedrock.py`, `chain.py` (C) | `FakeLLM` in lane A tests; `ScriptedLLM` (C) |
| `Judge`, `JudgeChain` | `app/judge/decide.py`, `bedrock_judge.py`, `chain.py` (C) | `FakeJudge` in lane A tests |
| `ClusterBackend`, `FaultInjector` | `app/tools/backends/sim.py` (B), `kind.py` (P3, `ClusterBackend` only; faults are `make chaos-*`) | — |
| `ToolRegistry` | `app/tools/registry.py` (B) | `FakeRegistry` in lane A tests |
| `Verifier` | `app/verify.py` (B) | fake in lane A tests |
| `PolicyEvaluator` | `app/policy.evaluate` (B) | fake in lane A tests |
| `BlobStore` | `app/store.py` (A) | in-memory dict in lane B tests |

## Tool tiers and error classes

Tiers: `read`, `internal`, `mutate_reversible`, `destructive`. A tool call that does not succeed
ends in `tool.failed` with one `ToolErrorClass`: `transient`, `permanent`, `not_found`,
`invalid_args`, `guard`, `policy`, `rejected`, `expired`, `stale`, `precondition`, `cancelled`.

## Model rules all contracts share

- Unknown fields are rejected everywhere except the two Alertmanager webhook models, which
  accept extra fields from Alertmanager.
- Models are frozen. Reducers create new objects (`model_copy(update=...)`, see `run-state.md`).
- Timestamps are `YYYY-MM-DDTHH:MM:SS.mmmZ` (`app/clock.py`). IDs are ULIDs with prefixes
  (`app/ids.py`).

## Conventions decided in P2 (no contract change)

- **Truncation footer (lane B request B2).** When the registry truncates tool output, the hint
  goes at the end of `ToolResult.content` as one footer line from
  `app/tools/boundary.truncation_footer`:
  `[truncated: showing lines 1-200 of 1834; read more with fetch_blob(handle="<id>", offset_line=200)]`.
  `ToolResult.truncated`, `total_lines` and `shown_lines` carry the same facts as fields.
- **`get_deployment` and `rollout_history` output is untrusted** (B3). Annotations and change
  causes are free text, so they are wrapped and get the injection check like logs and events.
- **`DryRun.expected` is not added** (A3, closed in P3 by ADR-021). Sim reconcile is exact
  through the idem annotation. On kind every mutation is one JSON patch that carries the idem
  annotation, so the annotation lands if and only if the change does, and no image check is
  needed.
