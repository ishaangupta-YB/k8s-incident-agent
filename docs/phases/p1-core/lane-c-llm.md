# Lane C brief: providers, chain, judge

Worktree: `../k8s-incident-agent-llm`, branch `lane/llm`, from tag `p1-start` (the `docs(p1)` commit right after `p0-contracts`; same contracts).

## Read first

1. `CLAUDE.md` "Provider rules" and invariants 10 to 12.
2. `docs/SCOPE.md` sections 2 (Mercury end date) and 11 (roles, judge questions, failover table).
3. `docs/PHASES.md` P1, "Lane C".
4. `docs/reference/llm-contracts.md`: the adapter mapping, usage normalisation and error
   classification tables. This is your spec.
5. `app/contracts/llm.py`.
6. `tests/fixtures/live/` and its README. **These recorded responses are the source of truth
   for response shapes.** Parse what they contain, not what the docs say.
7. `app/config.py` (`ChainEntry`, `parse_chain`, `Settings`).

## You own

`app/llm/` (`translate.py`, `mercury.py`, `bedrock.py`, `chain.py`, `scripted.py`,
`pricing.py`), `app/judge/` (`decide.py`, `bedrock_judge.py`, `chain.py`), their tests
(`tests/test_translate.py`, `tests/test_mercury.py`, `tests/test_bedrock.py`,
`tests/test_chain.py`, `tests/test_judge.py`, `tests/test_scripted.py`), and
`tests/fixtures/live/`. Do **not** edit `app/contracts/`, `pyproject.toml`, `Makefile`, or other
lanes' files.

## Tasks (PHASES order, tests first)

1. **Tests first:** `test_history_roundtrip_both_adapters` (canonical, then OpenAI, then canonical, and
   canonical, then Anthropic, then canonical; include an assistant turn with **two tool calls produced by
   Mercury that Bedrock then continues**, plus an error result) and the chain failover tests.
   Use `httpx.MockTransport` for Mercury and a stubbed client object for Bedrock. **No network in
   tests.**
2. `translate.py`: canonical to and from OpenAI chat, canonical to and from Anthropic messages, per the mapping
   table. Anthropic: merge consecutive same-role turns, put tool results in the user turn right
   after the assistant turn with matching IDs, and set cache points on the system prompt and the last tool.
   Our tool call IDs go out unchanged. Incoming provider IDs are mapped to
   `f"{req.call_id_prefix}_{n}"` in emission order.
3. `mercury.py`: `httpx.AsyncClient`, **not the OpenAI SDK**. Base URL from settings,
   `/chat/completions`, explicit `reasoning_effort` (from the chain entry, else the request), **no
   temperature**. Parse tool `arguments` JSON strings (on failure raise
   `LLMError(INVALID_OUTPUT)` carrying the raw text for the repair prompt). Read usage from both
   shapes. Keep the undocumented `reasoning_details` as `ReasoningPart(provider="mercury",
   model, data)` at the start of `LLMResponse.parts`, but do **not** send it back: omitting it
   was verified accepted, while resending is unverified (`docs/NEEDS_INPUT.md` D3). Map HTTP
   errors to `LLMErrorKind` per the table, and honour `Retry-After`. Compute `cost_usd` with `pricing.py`.
4. `bedrock.py`: `anthropic.AsyncAnthropicBedrock(aws_region=...)`, model ID (an inference profile)
   from the chain entry. **No temperature, top_p or top_k** (Claude 5.x rejects them). Read
   the "Claude on Bedrock: verified facts" table in `docs/reference/llm-contracts.md` first.
   - Send no `thinking` parameter (adaptive is the default; `disabled` is a 400 on Sonnet 5.5).
     Send effort as `output_config={"effort": ...}` (`instant` → `low`).
   - Return the exact content as `LLMResponse.parts`: `thinking` and `redacted_thinking`
     blocks become `ReasoningPart(provider="bedrock", model, data=<block as dict>)`, in place.
     On the way out, send a ReasoningPart back unchanged only if its provider and model match
     this adapter's; skip all others (ADR-013).
   - If Bedrock answers 400 for a changed history, strip every ReasoningPart from the request
     and retry once. Then classify as usual.
   - `tool_choice="required"` is sent as `auto` (Sonnet 5.5 returns 400 for `any`/`tool`). If
     the response has no tool call, raise `LLMError(INVALID_OUTPUT)`.
   - `stop_reason == "refusal"` maps to `StopReason.refusal` and `LLMError(BAD_REQUEST)`.
   - Explicit cache breakpoints only (system block, last tool). No top-level `cache_control`. Cache
   points on system and tools. Usage includes cache read and write tokens. Map
   `anthropic` exceptions to `LLMErrorKind` (auth or permission or not found means dead; rate limit or
   overloaded or 5xx or connection means retryable; bad request is bad_request). Import `anthropic` lazily, so a
   missing AWS config never breaks import or replay mode.
5. `chain.py`: `ProviderChainImpl(role, providers, *, sleep=asyncio.sleep, clock=...)`
   implements the `ProviderChain` Protocol. Per-provider retry with full-jitter exponential
   backoff (injectable RNG and sleep, so tests are instant), dead-marking for the process, circuit
   breaker (3 consecutive failures, 60 s open, half-open probe), invalid-output repair retry
   (append the validation error as a user message, once) and then failover for that step,
   `simulate_outage(name)`, and `health()`. Validate tool calls against `req.tools`: args that
   are not valid JSON, or that fail a **registered** tool's JSON schema, count as invalid
   output. An unknown tool name is **not** invalid output: pass it through, and policy denies it
   (E13, ADR-011). A lightweight required-keys
   and type check is enough; do not add a jsonschema dependency. Every switch is recorded as
   `FailoverNotice` on the response, or on `ProviderChainExhausted` when everything fails.
   **Show the failover state machine (states and transitions) in your handoff.**
6. `judge/decide.py`: Mercury Decide client (`/decisions`). It builds the four question types and
   maps answers per `docs/reference/llm-contracts.md` (noul key `noul` becomes `probability`; score keys
   `"0"`, `"1"` map to labels through `legend`). Extract questions go in their **own request** with
   string state (ADR-010). Images only as base64 data URLs. `calibrated=True`.
7. `judge/bedrock_judge.py`: the same `Judge` Protocol, using Haiku with one `strict: true`
   tool whose input schema mirrors the questions, `tool_choice` auto plus an instruction to call
   it (a forced call works on Haiku 5.5 but skips thinking), and a check that the call happened. It returns the model's stated probabilities with
   **`calibrated=False`**. For extract, compute offsets with `str.find` on the source text and
   drop spans that are not found verbatim.
8. `judge/chain.py`: implements the `JudgeChain` Protocol, with the same classification rules.
9. `scripted.py`: `ScriptedLLM` (implements `LLMProvider`), which returns responses from a list or
   from a recorded JSONL keyed by `(role, call index within that role)`. Do not key on a hash
   of the request: history holds seqs and timestamps that differ between recording and replay.
   Running out of recordings raises `LLMError(DEAD)`. `RecordingLLM` wraps a provider and appends
   `{hash, request, response}` lines. Provide a `ScriptedJudge` too, for replay mode.
10. `pricing.py`: a price table per model and `cost(usage, model) -> float`. Mercury 3:
    $0.10/M input, $0.01/M cached input, $0.35/M output (50% launch promo, checked 2026-12-09;
    regular $0.20/$0.70). Decide: $0.02/M input, output free. Mark the promo with the date. For
    Bedrock Claude Sonnet 5.5 ($2 in, $10 out, $0.10 cache read, $2.50 cache write) and Haiku
    5.5 ($0.10 in, $0.50 out up to 100K prompt tokens, $0.50 / $2.50 above; cache read 0.1x,
    write 1.25x), use the Anthropic list prices in `docs/reference/llm-contracts.md` and mark
    them "verify against Bedrock pricing" (NEEDS_INPUT D6).

## Rules that are easy to get wrong (PROMPTS steer lines)

- httpx directly for Mercury: one less dependency, and we control retries.
- 401, 402, 403 and 404 mean the key is bad or the API is gone after 28 Dec. Mark dead, no retry.
- The Bedrock judge returns `calibrated=False`. Policy depends on that flag.
- Anthropic requires the tool results in the user turn right after the assistant turn, with matching IDs.
- 400 means the next provider once, never a loop.
- Never log prompts or keys at INFO.

## Required tests (PHASES)

`test_history_roundtrip_both_adapters`, `test_retry_then_failover`,
`test_dead_provider_failover`, `test_circuit_breaker`, `test_all_providers_down_resumable`
(the chain raises `ProviderChainExhausted` with `retryable=True`),
`test_invalid_args_repair_then_failover`, `test_mercury_usage_both_shapes` (use the live
fixture and a synthetic top-level variant), `test_decide_parses_all_types` (use the live
fixtures), `test_bedrock_judge_marks_uncalibrated`.

## Done when

`uv run pytest -q`, `uv run ruff check .` and `uv run ruff format --check .` pass, and no test
touches the network. Commits follow PHASES (`feat(llm): canonical translation ...`, `feat(llm):
Mercury and Bedrock adapters`, `feat(llm): provider chain ...`, `feat(judge): ...`, `feat(llm):
scripted replay and recording`), each green, with the trailer `AI-Session:
docs/ai-log/01-p0-p1-overnight.md`. `docs/TODO.md` lane C items are ticked. The handoff, including the
failover state machine, is appended below.

## Handoff

(Lane C appends the PHASES template here.)
