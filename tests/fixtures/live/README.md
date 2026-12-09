# Live provider fixtures

Real responses recorded on 2026-12-09 from the Inception API (PHASES pre-flight). They are the
source of truth for adapter parsing in lane C: parse what these files contain, not what the docs
say. The request bodies are included. Headers and keys are not.

| File | Endpoint | Status | What it shows |
|---|---|---|---|
| `mercury_chat_tool_call.json` | `/v1/chat/completions` | 200 | one tool call, `arguments` as a JSON string, usage in the `*_details` shape, undocumented `reasoning_details` (encrypted) on the message, `finish_reason: tool_calls` |
| `mercury_chat_tool_result_followup.json` | `/v1/chat/completions` | 200 | second turn sending **our** tool call ID (`tc_run_X_1_0`) and a `role: tool` result, without `reasoning_details`. Accepted. |
| `mercury_chat_long_tool_call_id.json` | `/v1/chat/completions` | 200 | same follow-up with a full-length ID in our format (`tc_run_<ULID>_30_9`, 38 chars). Accepted. This is why `ToolCallPart.id` allows up to 64 characters. |
| `mercury_chat_401.json` | `/v1/chat/completions` | 401 | `{"error": {"type": "authentication_error", "code": "invalid_api_key"}}`, which must mark the provider dead |
| `decide_choice_score_noul.json` | `/v1/decisions` | 200 | `noul` answer key is `noul` (not `probability`). `score` uses `"0"`/`"1"`/`"2"` keys plus `legend`. `choice` has `confidence`. |
| `decide_extract_string_state.json` | `/v1/decisions` | 200 | `spans.<field>[] = {text, start, end, confidence}`, `not_stated`. Undocumented `usage.cost` and top-level `elapsedMs`. |
| `decide_mixed_extract_object_state_504.json` | `/v1/decisions` | 504 | mixing extract (object state plus `source`) with other types timed out 3 times out of 3 (ADR-010) |

Documented but not recorded: Decide returns 422 FastAPI-style `{"detail": [...]}` for an extract
question on an object state without `source`. This is what the PHASES pre-flight curl does.

## Bedrock

Recorded on 2026-12-09 by `uv run python scripts/bedrock_check.py --record`, through the app's
own `BedrockProvider` and `BedrockJudge` (us-east-1, `anthropic` 2.18.0). Each file holds the
exact kwargs passed to `messages.create` and the raw response. No headers, no AWS credentials.
Pinned by `tests/test_bedrock_live.py`.

| File | Model | What it shows |
|---|---|---|
| `bedrock_sonnet46_tool_call.json` | `global.anthropic.claude-sonnet-4-6` | planner turn 1 with the real system prompt and tool list: `thinking: adaptive`, effort `medium`, `tool_choice: auto`. Reply: thinking block with summary text, text, three parallel `tool_use`. System and tools read from cache. |
| `bedrock_sonnet46_tool_result_followup.json` | same | turn 2: turn-1 content resent unchanged (thinking signature intact) with our IDs `tc_run_LIVE_1_n` and `tool_result` blocks. Accepted. |
| `bedrock_opus46_tool_call.json`, `bedrock_opus46_tool_result_followup.json` | `global.anthropic.claude-opus-4-6-v1` | the same two turns on Opus 4.6 (six parallel calls on turn 1) |
| `bedrock_opus45_tool_call.json`, `bedrock_opus45_tool_result_followup.json` | `global.anthropic.claude-opus-4-5-20251101-v1:0` | effort but no `thinking` (adaptive is a 400 on Opus 4.5), so no thinking blocks. Deprecated, retires 2027-01-22. |
| `bedrock_haiku45_judge.json` | `global.anthropic.claude-haiku-4-5-20251001-v1:0` | fallback judge: one `strict` tool, `tool_choice: any`, no `output_config` (effort is a 400 on Haiku 4.5), triage plus injection questions. One schema-valid `tool_use`. |

Also recorded, as a replay fixture: `tests/fixtures/replay/bad_deploy_bedrock.jsonl`, a full
demo run with every role on Bedrock (Sonnet 4.6 planner, Haiku 4.5 judge). It resolved for
$0.167; `tests/test_integration.py::test_bedrock_recording_replays_its_own_story` replays it.
