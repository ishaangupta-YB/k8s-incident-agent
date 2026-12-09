# LLM and judge contracts

Source: `app/contracts/llm.py`. Rules: CLAUDE.md "Provider rules", SCOPE section 11. Live response
shapes: `tests/fixtures/live/README.md`.

## Canonical types

```
Message(role: user | assistant | tool, parts: [Part])
  Part = TextPart(text) | ToolCallPart(id <= 64 chars, name, args: dict)
       | ToolResultPart(call_id, content, is_error) | ReasoningPart(provider, model, data: dict)
  user      -> TextPart only
  assistant -> TextPart, ToolCallPart and ReasoningPart, in provider order
  tool      -> ToolResultPart only (all results of one assistant turn, in call order)

LLMRequest(role: planner | summarizer | judge, system, messages, tools: [ToolSpec], max_tokens,
           effort: instant|low|medium|high|None, tool_choice: auto|required|none,
           call_id_prefix, run_id?, step?)
LLMResponse(text?, tool_calls: [ToolCallPart], parts: [AssistantPart], stop_reason, usage: Usage,
            provider, model, latency_ms, cost_usd, request_id?, failovers: [FailoverNotice])
  parts = exact assistant content in provider order (may be empty for fakes; then
          [TextPart(text)] + tool_calls). A validator checks text and tool_calls agree with it.
Usage(input_tokens, output_tokens, cached_tokens, reasoning_tokens, cache_write_tokens)
LLMError(kind: retryable | dead | bad_request | invalid_output, message, provider, status, retry_after_s)
ProviderChainExhausted(role, errors, failovers, retryable=True)
```

There is no system role and no temperature (ADR-006). The system prompt exists only in
`LLMRequest.system`.

## Adapter mapping

| Canonical | OpenAI chat (Mercury) | Anthropic messages (Bedrock Claude) |
|---|---|---|
| `LLMRequest.system` | first message `{"role": "system", "content": ...}` | `system=[{"type": "text", "text": ..., "cache_control": {"type": "ephemeral"}}]` |
| `user` + TextPart | `{"role": "user", "content": text}` | `{"role": "user", "content": [{"type": "text", ...}]}` |
| `assistant` + Text + ToolCall | `{"role": "assistant", "content": text or null, "tool_calls": [{"id": <ours>, "type": "function", "function": {"name", "arguments": json.dumps(args)}}]}` | `{"role": "assistant", "content": [{"type": "text"}, {"type": "tool_use", "id": <ours>, "name", "input": args}]}` |
| `tool` + ToolResult* | one `{"role": "tool", "tool_call_id": <ours>, "content": ...}` per part | one user turn: `[{"type": "tool_result", "tool_use_id": <ours>, "content": ..., "is_error": bool}]`, merged with a following user text turn (strict alternation) |
| `tools` | `[{"type": "function", "function": {"name", "description", "parameters": json_schema}}]` | `[{"name", "description", "input_schema": json_schema}]`, with a cache point on the last tool |
| `assistant` + ReasoningPart | kept in `parts` from `reasoning_details`, never sent back (omission verified accepted; resending unverified, NEEDS_INPUT D3) | sent back as the original `thinking` / `redacted_thinking` block, unchanged and in place, only when provider and model match; else skipped |
| `effort` | `reasoning_effort` (always sent explicitly; the default is documented inconsistently) | `output_config={"effort": ...}`: `instant`→`low`, others by name. Sent only when the model's capability row (`app/llm/bedrock_models.py`) lists the level: never on Haiku 4.5 (400), `low`–`high` on Opus 4.5, `low`–`max` on the 4.6 models, `low`–`high` on unknown (5.x) families |
| `tool_choice` | `"auto"` / `"required"` / `"none"` | `auto` / **`any` or `auto`, + check** / `none`. `required` is sent as `any` when the model accepts forced tool choice and thinking is off (Haiku 4.5, Opus 4.5), else as `auto` (4.6 models keep thinking on; Sonnet 5.5 returns 400 for `any`). If no tool call comes back the adapter raises `LLMError(invalid_output)` (repair, then failover) |
| temperature, top_p, top_k | never sent (Mercury accepts 0.5 to 1 and silently resets out-of-range values) | never sent (Claude 5.x returns 400 for non-default values; API version `2026-10-21` rejects them on every model) |
| thinking | n/a | `{"type": "adaptive"}` on Sonnet 4.6 and Opus 4.6 (omitted means no thinking there). Not sent on Haiku 4.5 and Opus 4.5 (adaptive is a 400; manual `budget_tokens` is not used) or on 5.x (adaptive is their default) |
| response tool call IDs | provider `call_...` → ours `f"{call_id_prefix}_{n}"` | provider `toolu_...` → ours |
| arguments | JSON **string**: parse, and on error raise `LLMError(invalid_output)` | already a dict |
| stop reason | `tool_calls`→`tool_use`, `stop`→`end_turn`, `length`→`max_tokens`, `content_filter` | `tool_use`, `end_turn`, `max_tokens`, `stop_sequence`, `refusal` |

Our IDs travel as provider IDs on the way out. This was verified live for Mercury
(`mercury_chat_tool_result_followup.json`). Anthropic needs `^[a-zA-Z0-9_-]+$`, which the
`ToolCallPart.id` pattern enforces. A run can therefore switch providers mid-history without
remapping (E24).

## Claude on Bedrock: verified facts (2026-12-09)

Checked against the Claude API reference and the Bedrock pages on platform.claude.com, then
against live calls once AWS credentials worked (next section). Live results win.

| Fact | Value | Consequence |
|---|---|---|
| Client | `anthropic.AsyncAnthropicBedrock(aws_region=...)` reaches `bedrock-runtime` (InvokeModel). `AnthropicBedrockMantle` reaches the newer `bedrock-mantle` endpoint with `anthropic.`-prefixed IDs. | CLAUDE.md names `AsyncAnthropicBedrock`, so lane C uses it (NEEDS_INPUT D5). |
| Model IDs | Invocable on this account (live, 2026-12-09): `global.anthropic.claude-sonnet-4-6`, `global.anthropic.claude-haiku-4-5-20251001-v1:0`, `global.anthropic.claude-opus-4-6-v1`, `global.anthropic.claude-opus-4-5-20251101-v1:0`, and the same four with `us.`. The 5.x profiles are listed but answer `AccessDenied`. A bare `anthropic.` base ID fails on-demand in most regions. | Defaults: Sonnet 4.6 planner, Haiku 4.5 summarizer and judge (ADR-020). `us.` costs 10% more than `global.`. |
| SDK | `anthropic` 2.18.0 sends API version `2026-10-21` in the Bedrock body (`anthropic_version`, set only if unset). Docs say Bedrock accepts it for 4.7+; live, the 4.x models above gave identical results under `2026-10-21` and `bedrock-2023-05-31`. | No pin, no override (ADR-020 says what to do if that changes). |
| Thinking | 5.x: adaptive by default; blocks come back with empty text (`display: "omitted"`). 4.6: adaptive only when sent; blocks carry readable summary text (seen live). Blocks must be passed back unchanged. The API checks that system, tools and earlier messages are unchanged since a block was made ("preserved thinking"). | ReasoningPart and ordered `parts` (ADR-013). The system prompt and tool list must stay byte-stable (invariant 10 already requires it). After compaction, strip reasoning parts. On a history-mismatch 400, strip all and retry once. |
| Cross-model blocks | Sonnet 5.5 cannot read Haiku 5.5 blocks on Bedrock. Unreadable blocks are dropped silently. | Adapters skip parts from another provider or model anyway. |
| Forced tool choice | 4.x: `any` accepted on all four (with adaptive thinking on a 4.6 model the call skips thinking). Sonnet 5.5: `any`/`tool` → 400. | `required` → `any` with thinking off, else `auto` + check (table above). |
| Sampling | `temperature`, `top_p`, `top_k`: 400 for non-default values (all values on API `2026-10-21`). | Never sent. |
| Structured outputs / `strict: true` tools | Supported on Bedrock. | The Bedrock judge uses one strict tool per question set (or `output_config.format`) to get schema-valid JSON. |
| Prompt caching | Explicit `cache_control` breakpoints only. Top-level automatic caching is not supported on `bedrock-runtime`. | Breakpoints on the system block and the last tool. Live: the planner prompt plus tools (about 4,800 tokens) is read from cache on 4.6 and Opus 4.5; the Haiku 4.5 judge prompt (about 1,450 tokens) is below Haiku 4.5's minimum and is not cached. |
| Refusals | `stop_reason: "refusal"` with `stop_details.category`. Server-side `fallbacks` is not available on Bedrock. | Map to `StopReason.refusal`. The chain treats it like `bad_request` (next provider once). |
| Pricing (Anthropic list) | Sonnet 4.6: $3 in, $15 out. Haiku 4.5: $1 / $5. Opus 4.6 and 4.5: $5 / $25. Cache read 0.1×, 5-min write 1.25× of input. (Sonnet 5.5: $2 / $10; Haiku 5.5: $0.10 / $0.50 up to 100K.) | `app/llm/pricing.py`. Bedrock bills partner prices (`global.` has no premium). Confirm before quoting (NEEDS_INPUT D6). |
| tool_use ids | Must match `^[a-zA-Z0-9_-]+$`. Our ids (about 38 characters) fit. | `ToolCallPart.id` allows up to 64. |

## Claude on Bedrock: live matrix (2026-12-09)

`AsyncAnthropicBedrock`, `bedrock-runtime`, us-east-1, the agent's IAM user. Each cell is one
call; results were identical under API version `2026-10-21` and `bedrock-2023-05-31`.
Reproduce the access part and the adapter calls with `uv run python scripts/bedrock_check.py`.

| Request feature | Haiku 4.5 | Sonnet 4.6 | Opus 4.6 | Opus 4.5 |
|---|---|---|---|---|
| plain message | ok | ok | ok | ok |
| `output_config.effort` medium | **400** | ok | ok | ok |
| `output_config.effort` max | **400** | ok | ok | **400** (low, medium, high only) |
| `thinking: adaptive` | **400** | ok, thinking block | ok, thinking block | **400** |
| `thinking: enabled, budget_tokens 1024` | ok | ok | ok | ok |
| `strict: true` tool + `tool_choice: auto` + cache points | ok | ok | ok | ok |
| `tool_choice: any` | ok | ok | ok | ok |
| `tool_choice: any` + adaptive | **400** | ok, no thinking block | ok, no thinking block | **400** |
| Turn 2: thinking resent unchanged, our tool IDs, `tool_result` | n/a | ok | ok | ok (no thinking) |

Recorded request and response pairs are in `tests/fixtures/live/bedrock_*.json` and pinned by
`tests/test_bedrock_live.py`. The capability table that encodes this matrix is
`app/llm/bedrock_models.py`.

## Usage normalisation

| Canonical | Mercury | Anthropic |
|---|---|---|
| `input_tokens` (all input) | `prompt_tokens` | `input_tokens + cache_read_input_tokens + cache_creation_input_tokens` |
| `cached_tokens` | `prompt_tokens_details.cached_tokens` **or** top-level `cached_input_tokens` | `cache_read_input_tokens` |
| `cache_write_tokens` | 0 | `cache_creation_input_tokens` |
| `output_tokens` (incl. reasoning) | `completion_tokens` | `output_tokens` |
| `reasoning_tokens` | `completion_tokens_details.reasoning_tokens` **or** top-level `reasoning_tokens` | 0 |

## Error classification (`app/llm/chain.py`, SCOPE section 11)

| Signal | `LLMErrorKind` | Chain action |
|---|---|---|
| 429, 5xx, timeout, connection reset | `retryable` | 2 retries with full-jitter backoff, honouring `Retry-After`, then the next provider |
| 401, 402, 403, 404, DNS, TLS | `dead` | mark dead for the process, next provider at once |
| 400 (and 413, 422) | `bad_request` | next provider once, `FailoverReason.BAD_REQUEST` |
| bad tool JSON, a registered tool's schema failure, `required` with no tool call | `invalid_output` | one repair retry on the same provider, then the next |
| unknown tool name | — | not an error: passes through, policy denies it (E13, ADR-011) |
| `stop_reason == refusal` | `bad_request` | next provider once |
| 3 consecutive failures | — | circuit open 60 s, then a half-open probe |
| all failed | — | raise `ProviderChainExhausted(retryable=True)` |

## Judge (Mercury Decide)

| Question | Canonical | Decide request | Decide answer → canonical |
|---|---|---|---|
| yes/no | `NoulQ(instructions)` | `{"type": "noul", "instructions"}` | `{"noul": p}` → `NoulAnswer(probability=p)` |
| choice | `ChoiceQ(criteria, instructions?)` | same keys | `{"choice", "probabilities", "confidence"}` → `ChoiceAnswer` |
| score | `ScoreQ(criteria: [levels])` | same keys | `{"score", "legend": {"0": label}, "probabilities": {"0": p}}` → `ScoreAnswer(level=argmax label, probabilities keyed by label)` |
| extract | `ExtractQ(criteria, source?, threshold)` | same keys; **send alone, string state** (ADR-010) | `{"spans": {field: [{text,start,end,confidence}]}, "not_stated"}` → `ExtractAnswer` |

Decide usage is `{"input_tokens", "output_tokens"}` (sometimes with `cost`). Only input is billed,
at $0.02 per 1M. `DecisionResult.calibrated` is True for Decide and False for the Bedrock fallback judge
(policy relies on it, E36).

`JudgeChain` (Decide, then the Bedrock judge) has the same retry, circuit and failover rules as
`ProviderChain`. Its failovers come back on `DecisionResult.failovers`, and the caller appends
`llm.failover(role=judge)`. The Bedrock judge sends `LLMRequest(role="judge")` with one strict tool
whose schema mirrors the questions, and returns `calibrated=False`.

## Tool errors on OpenAI-compatible providers (lane C request C2)

OpenAI-style tool messages have no error flag. The Mercury adapter sends a
`ToolResultPart(is_error=True)` as a tool message whose content starts with `[tool error] `.
The Bedrock adapter uses Anthropic's native `is_error`. This is a convention inside the adapter,
not a contract change.

## Replay

`REPLAY=1` (P2, ADR-017) wires `app.services.ReplayPlanner` and `app.judge.offline.OfflineJudge`,
not the per-run `ReplayProvider`. `ReplayPlanner` answers step N with the Nth recorded planner
response from `REPLAY_PATH` (default `tests/fixtures/replay/bad_deploy.jsonl`), but only while
`demo_script.story_signature(request)` equals the recorded request's signature. The signature
covers the alert, tool calls, error and edit flags, and verify outcomes. Otherwise it falls back
to `app/llm/demo_script.py`, which answers from the request history. `OfflineJudge` is rule
based and `calibrated=False`.

`ReplayProvider` and `ReplayJudge` (tests and lane C) key recordings by `(role, call index within that role)` for one
run (neither request type carries a purpose). They do not key on prompt hashes, because the history includes event seqs and
timestamps that change between recording and replay. A replay that runs out of recordings for a
key raises `LLMError(dead)`, so the chain shows the failure instead of hanging.
