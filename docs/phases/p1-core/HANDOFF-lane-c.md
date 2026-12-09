### Lane C handoff (2026-12-09)

Branch `lane/llm`, from tag `p1-start`. All of it was tested offline: Mercury and Decide through
`httpx.MockTransport` with the recorded live fixtures, Bedrock through a stub client. Nothing in
this lane called a real provider.

**Done:**
- `app/llm/translate.py`: canonical history to and from OpenAI chat and Anthropic messages.
  - Our tool call IDs go out unchanged. Provider IDs come back as `<prefix>_<n>` in the order
    the model emitted them.
  - Anthropic: turns with the same role are merged, and tool results go in the user turn right
    after the assistant turn. Cache points sit on the system block and on the last tool.
  - ReasoningParts go back only to the same provider and model. Mercury's
    `reasoning_details` are kept but never resent.
- `app/llm/mercury.py`: built on httpx.
  - Sends an explicit `reasoning_effort` (chain entry first, then the request, else
    `medium`) and no temperature.
  - Parses the tool-argument JSON strings. Bad JSON raises `invalid_output` and carries the
    raw text.
  - Reads usage in both shapes and honours `Retry-After`.
  - No API key means `dead`, and no request is sent.
- `app/llm/bedrock.py`: `AsyncAnthropicBedrock`, imported lazily, with the SDK's own retries
  turned off (`max_retries=0`).
  - Effort goes in `output_config` (`instant` becomes `low`).
  - Never sent: sampling parameters, `thinking`, or a top-level `cache_control`.
  - `required` is sent as `auto`, and the adapter checks that a tool call came back.
  - A refusal becomes `bad_request`.
  - On a 400 for a request that carried reasoning blocks, it strips them and retries once.
  - Usage includes cache reads and writes, plus `output_tokens_details.thinking_tokens` as
    reasoning tokens.
  - Optional `strict_tools` marks named tools `strict: true` (the judge uses it).
- `app/llm/errors.py`: shared classification of HTTP and transport errors.
  - 401, 402, 403 and 404, and DNS or TLS failures, mean `dead`.
  - 400, 413 and 422 mean `bad_request`.
  - 408, 409, 425, 429, 5xx, timeouts and resets mean `retryable`.
- `app/llm/pricing.py`: a price table.
  - The Mercury promo price is marked with the date it was checked.
  - Bedrock uses list prices, marked "verify".
  - Regional (`us.`) inference profiles get the +10% premium. Haiku switches to its
    long-context price above 100K input tokens.
- `app/llm/validate.py`: a small schema check with no new dependency (type, required,
  properties, additionalProperties, enum, const, items, anyOf/oneOf/allOf, local `$ref`).
  Unknown tools pass through to policy.
- `app/llm/resilience.py` (`FailoverEngine`) and `app/llm/chain.py` (`ProviderChainImpl`):
  retry, dead-marking, circuit breaker, a repair retry, then failover. Clock, sleep and RNG
  can be injected, so the tests run instantly.
- `app/judge/decide.py`: `DecideJudge`.
  - Maps noul, choice, score (legend keys to labels) and extract answers.
  - Extract questions are split into their own request with string state (an object state
    uses its `source` field). Offsets are checked against the source and repaired with
    `str.find`.
  - Images are accepted only as base64 data URLs. Results have `calibrated=True`.
- `app/judge/bedrock_judge.py`: `BedrockJudge`.
  - Uses one strict tool whose shape mirrors the questions. Probabilities come back as
    `[{label, probability}]` lists, so no label ever becomes a property name.
  - `tool_choice` is `required`, which the adapter sends as `auto` plus a check.
  - The answer is validated against the schema. Span offsets come from `str.find`, and spans
    not found verbatim are dropped. Results have `calibrated=False`.
- `app/judge/chain.py`: `JudgeChainImpl`, using the same engine. An invalid answer gets one
  plain retry, then the chain moves to the next judge.
- `app/llm/scripted.py`:
  - `ScriptedLLM` and `ScriptedJudge` answer from a list, a per-role mapping, or a JSONL file
    keyed by `(role, index)`. They raise `dead` when they run out, and expose `health` and
    `simulate_outage` too.
  - `RecordingLLM` and `RecordingJudge` record responses, and also `LLMError` and
    `ProviderChainExhausted`.
  - Replayed tool call IDs are rewritten to the prefix of the replaying request.
- `app/llm/factory.py`: `build_chain(role, settings)` and `build_judge_chain(settings)` build
  the chains from the chain specs. Building never calls a provider and never imports
  `anthropic`.
- Tests: 157 pass offline (`test_translate`, `test_mercury`, `test_bedrock`, `test_pricing`,
  `test_chain`, `test_validate`, `test_judge`, `test_scripted`). They include every test the
  PHASES list requires.

**Failover state machine** (one per provider slot, per chain, for the life of the process):

```
                 success (resets failures)
   +---------------------------------------------+
   v                                             |
 CLOSED --retryable--> CLOSED (failures+1, backoff, retry; at most 2 retries per call)
   |  failures >= 3                              |
   +--------------> OPEN --60 s elapse--> HALF_OPEN (exactly one caller probes, 1 attempt)
                     ^                        |  success -> CLOSED (failures = 0)
                     +---- retryable ---------+  bad_request / invalid_output -> CLOSED, handled as below
 any state --dead (401/402/403/404/DNS/TLS)--> DEAD (skipped until restart)
 any state --simulate_outage(on)--> SIMULATED_OUTAGE --simulate_outage(off)--> previous state
```

Per call: the chain walks the providers in order.
- A slot that is DEAD, OPEN, SIMULATED_OUTAGE, or HALF_OPEN with a probe already running is
  skipped, and a notice with reason `dead`, `circuit_open` or `simulated_outage` is recorded.
- `retryable`: retry with full-jitter backoff (0.5 s base, 8 s cap, Retry-After honoured up to
  30 s; a longer Retry-After means fail over at once). Then `retries_exhausted`.
- `bad_request` (including a refusal): next provider once, never a loop.
- `invalid_output`: one repair on the same provider, then `invalid_output`. The repair appends
  a user message with the validation error; system and tools stay unchanged.
- Every switch, skips included, becomes `FailoverNotice(from, to=next slot or None)` on
  `LLMResponse.failovers` or `DecisionResult.failovers`. When every slot fails, the chain
  raises `ProviderChainExhausted(retryable=True)` with all errors and notices.
- `health()` reports the state: `simulated_outage`, `dead`, `circuit_open` (with
  `circuit_open_until`), `degraded` (failures > 0 or half-open), or `healthy`.

**Stubbed or faked:**
- No live Bedrock call has been made, so the Bedrock response parsing follows the SDK types
  and the docs. No recorded fixture exists yet (NEEDS_INPUT C1).
- The Decide image check only covers dicts shaped like `{"type": "image", "url"/"image_url"/"data": ...}`.
  No caller sends images yet.

**Contract change requests:**
- C-1 (optional): add `strict: bool = False` to `ToolSpec`. The workaround in this lane is
  the `BedrockProvider(strict_tools=...)` constructor option.
- C-2 (optional): add an `is_error`-aware convention for OpenAI. Today an error result is
  sent to Mercury with a `[tool error] ` prefix on its content, because `role: tool` has no
  error flag. Document it in llm-contracts.md, or move it to the contract.

**Shared file changes needed (Makefile, pyproject):** none. No new dependencies; `httpx2` is
used only in tests and comes with `anthropic`.

**Known issues:**
- `make lint` fails at the `tsc` step in this worktree because `web/node_modules` is not
  installed (lane D or P2). The ruff checks pass.
- Repair prompts, and the strip-and-retry on Bedrock, mean the thinking blocks in a reply may
  belong to a history the loop does not store. A later turn can then get a history-mismatch
  400, and the adapter recovers by stripping reasoning and retrying once. Confirm on the first
  live Bedrock run (NEEDS_INPUT D7).
- Every call that skips a dead or open provider emits a failover notice. After 28 Dec, every
  step will therefore show one `llm.failover(mercury -> bedrock, dead)`. That is accurate but
  noisy. Lane A may want to collapse repeated identical notices.
- On Bedrock, any 400 on a request that carried thinking blocks triggers the strip-and-retry,
  not only history-mismatch 400s. The cost is one extra call before it gives up.
- `FailoverEngine` state is per chain instance. Build each chain once per process
  (`app/main.py`, P2) so that dead-marking and the circuit breaker are shared across runs.

**Needs input:**
- D3, D5, D6, D7 from `docs/NEEDS_INPUT.md` are still open. In particular, Bedrock prices
  must be verified before anyone quotes them.
- Refusals are treated as `bad_request` (D8). Confirm.

**How to verify:**
```
export UV_SYSTEM_CERTS=1; unset UV_NATIVE_TLS
uv run pytest -q && uv run ruff check . && uv run ruff format --check .
```
