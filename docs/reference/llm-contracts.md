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
| `effort` | `reasoning_effort` (always sent explicitly; the default is documented inconsistently) | `output_config={"effort": ...}`: `instant`→`low`, others by name. Always sent: Sonnet 5.5 defaults to `high`, Haiku 5.5 to `medium` |
| `tool_choice` | `"auto"` / `"required"` / `"none"` | `auto` / **`auto` + check** / `none`. Sonnet 5.5 returns 400 for `any` and `tool`, so `required` is sent as `auto`; if no tool call comes back the adapter raises `LLMError(invalid_output)` (repair, then failover) |
| temperature, top_p, top_k | never sent (Mercury accepts 0.5 to 1 and silently resets out-of-range values) | never sent (Claude 5.x returns 400 for non-default values) |
| thinking | n/a | never sent: adaptive thinking is on by default on both 5.5 models. Sonnet 5.5 returns 400 for `{"type": "disabled"}` |
| response tool call IDs | provider `call_...` → ours `f"{call_id_prefix}_{n}"` | provider `toolu_...` → ours |
| arguments | JSON **string**: parse, and on error raise `LLMError(invalid_output)` | already a dict |
| stop reason | `tool_calls`→`tool_use`, `stop`→`end_turn`, `length`→`max_tokens`, `content_filter` | `tool_use`, `end_turn`, `max_tokens`, `stop_sequence`, `refusal` |

Our IDs travel as provider IDs on the way out. This was verified live for Mercury
(`mercury_chat_tool_result_followup.json`). Anthropic needs `^[a-zA-Z0-9_-]+$`, which the
`ToolCallPart.id` pattern enforces. A run can therefore switch providers mid-history without
remapping (E24).

## Claude on Bedrock: verified facts (2026-12-09)

Checked against the Claude API reference and the Bedrock pages on platform.claude.com.

| Fact | Value | Consequence |
|---|---|---|
| Client | `anthropic.AsyncAnthropicBedrock(aws_region=...)` reaches `bedrock-runtime` (InvokeModel). `AnthropicBedrockMantle` reaches the newer `bedrock-mantle` endpoint with `anthropic.`-prefixed IDs. | CLAUDE.md names `AsyncAnthropicBedrock`, so lane C uses it (NEEDS_INPUT D5). |
| Model IDs | `global.anthropic.claude-sonnet-5-5`, `global.anthropic.claude-haiku-5-5` (also `us.` and others). A bare `anthropic.` base ID fails on-demand in most regions. | Defaults in `.env.example` are right. `us.` costs 10% more than `global.`. |
| SDK | Recent `anthropic` releases send API version `2026-10-21` through Bedrock, which 4.7+ models accept. | No pin needed for 5.5 models. |
| Thinking | Adaptive by default; blocks come back with empty text (`display: "omitted"`). Blocks must be passed back unchanged. The API checks that system, tools and earlier messages are unchanged since a block was made ("preserved thinking"). | ReasoningPart and ordered `parts` (ADR-013). The system prompt and tool list must stay byte-stable (invariant 10 already requires it). After compaction, strip reasoning parts. On a history-mismatch 400, strip all and retry once. |
| Cross-model blocks | Sonnet 5.5 cannot read Haiku 5.5 blocks on Bedrock. Unreadable blocks are dropped silently. | Adapters skip parts from another provider or model anyway. |
| Forced tool choice | Sonnet 5.5: `any`/`tool` → 400. Haiku 5.5: accepted, but the call then skips thinking. | `required` → `auto` + check (table above). |
| Sampling | `temperature`, `top_p`, `top_k`: 400 for non-default values (all values on API `2026-10-21`). | Never sent. |
| Structured outputs / `strict: true` tools | Supported on Bedrock. | The Bedrock judge uses one strict tool per question set (or `output_config.format`) to get schema-valid JSON. |
| Prompt caching | Explicit `cache_control` breakpoints only. Top-level automatic caching is not supported on `bedrock-runtime`. | Breakpoints on the system block and the last tool. Minimum cacheable prompt is 512 tokens on both 5.5 models. |
| Refusals | `stop_reason: "refusal"` with `stop_details.category`. Server-side `fallbacks` is not available on Bedrock. | Map to `StopReason.refusal`. The chain treats it like `bad_request` (next provider once). |
| Pricing (Anthropic list) | Sonnet 5.5: $2 in, $10 out, $0.10 cache read, $2.50 5-min write. Haiku 5.5: $0.10 in, $0.50 out (prompts ≤ 100K; $0.50/$2.50 above), cache read 0.1×, 5-min write 1.25×. | `app/llm/pricing.py`. Bedrock bills partner prices (`global.` has no premium). Confirm before quoting (NEEDS_INPUT D6). |
| tool_use ids | Must match `^[a-zA-Z0-9_-]+$`. Our ids (about 38 characters) fit. | `ToolCallPart.id` allows up to 64. |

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
