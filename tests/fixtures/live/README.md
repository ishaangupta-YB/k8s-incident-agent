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

Bedrock fixtures are still to be recorded (`docs/NEEDS_INPUT.md` C1).
