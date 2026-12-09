# AI session 02: P3 pre-work, Bedrock fallback on the models this account can invoke

- **Date:** 2026-12-09 (UTC)
- **Tool:** Claude Code (cloud session), single session, no subagents
- **Branch:** `claude/cool-newton-aogeb7`, from `main` at `d7b0dca`
- **Raw transcript:** export it from the session at P5 (PHASES P5 task 3). This file is the curated index.

## The author's brief (summary)

Do only the Bedrock item from the P3 brief, not the rest of Phase 3. AWS credentials are now
set. Test them, find which models can be invoked, and finish the pending Bedrock changes
(NEEDS_INPUT F1 and C1: verify, then record live fixtures). The author's own check found four
Claude models working (Haiku 4.5, Sonnet 4.6, Opus 4.6, Opus 4.5, each as `global.` and `us.`)
and gave the exact IDs.

## What happened, in order

| # | Step | Evidence |
|---|---|---|
| 1 | Read CLAUDE.md, PHASES (P2 handoff, P3), the P2 HANDOFF, NEEDS_INPUT F, architecture "Process (P2)", ADR-017 to 019, TODO P3. Loaded the claude-api skill. It warns that `anthropic` 2.x sends API version `2026-10-21`, which Bedrock documents for 4.7+ only, and all four models are older. | — |
| 2 | No AWS CLI in the container, so boto3 from the venv. STS: IAM user, us-east-1. 33 Claude inference profiles listed. Converse on every one: exactly the author's 8 pass. Every 5.x profile, including the configured defaults (`claude-sonnet-5-5`, `claude-haiku-5-5`), answers AccessDenied, so the fallback was broken regardless of credentials. | ADR-020 |
| 3 | Probed the app's real path, `AsyncAnthropicBedrock`, with a wire hook: the SDK does send `anthropic_version: 2026-10-21`, and a caller value wins (`setdefault`). | ADR-020 |
| 4 | Feature matrix, 4 models × 9 request shapes × 2 API versions. Identical across versions, so no SDK pin or override. Haiku 4.5 rejects `effort` (the adapter always sent it, so every Haiku judge call would have been a 400), adaptive thinking is a 400 on Haiku 4.5 and Opus 4.5, Opus 4.5 rejects effort `max`, 4.6 needs `thinking: adaptive` explicitly, forced tool choice works everywhere. | `docs/reference/llm-contracts.md` live matrix |
| 5 | AWS Price List API: AccessDenied for this IAM user, which is correct least privilege, so I did not ask to widen it. Used Anthropic list prices; D6 stays open. | NEEDS_INPUT D6 |
| 6 | Tests first: `tests/test_bedrock_models.py` and the 4.x pricing tests failed. Then the capability table `app/llm/bedrock_models.py`, the adapter wiring, dated-ID price normalisation and the new defaults. One test was order-dependent because of a process-wide "warn once" set; I replaced it with a warning per construction (providers are built once per chain). | 450 tests at that point |
| 7 | `scripts/bedrock_check.py` runs the real planner prompt, tools and judge questions through `BedrockProvider` and `BedrockJudge`. Recorded 7 live fixtures, pinned by `tests/test_bedrock_live.py` (parse, ID mapping, thinking resent unchanged, cost, judge mapping). | `tests/fixtures/live/bedrock_*` |
| 8 | Full demo story with every role on Bedrock. Sonnet 4.6 chose `set_memory_limit` first (Mercury chose `rollout_undo`). Verify failed (still OOMKilled), it re-planned to `rollout_undo to_revision=1`, verify passed, resolved for $0.167. `demo_curl.sh` only scripts the Mercury path, so the last approval was given by hand. The recording is a replay fixture with its own test. | `tests/fixtures/replay/bad_deploy_bedrock.jsonl` |
| 9 | Forced Mercury outage (invalid `INCEPTION_API_KEY`, default chains): planner and judge both failed over to Bedrock with `llm.failover` (`dead`) and the run resolved for $0.071. No preserved-thinking 400 in either run (D7). | NEEDS_INPUT D7 |
| 10 | Found that `.env.example` still had the `<verified haiku 5.5 profile id>` placeholder, which `parse_chain` rejects, so a copied `.env` would not start. Fixed the chain lines and added a test. Left the rest of F2 (out of scope). | NEEDS_INPUT F2 |
| 11 | Docs: ADR-020 (and a pointer in ADR-004), llm-contracts facts and live matrix, SCOPE §11 and §19, the PHASES pre-flight, P2 known issues, P3 progress, the fixture README, NEEDS_INPUT C1, F1 (resolved), D6, D7, F2 and a new F5 (Bedrock cost versus the P6 $0.10 public-demo cap), TODO. | this commit |

## Decisions the author owns

- F5: what the P6 public-demo budget should be now that runs after 2026-12-28 are Bedrock-only.
- D6: confirm Bedrock partner prices before quoting costs in the README.
- Opus 4.5 is supported but deprecated (retires 2027-01-22); it is not a default.

## Live spend

Measured from adapter costs: about $0.45 (two `bedrock_check.py` passes, about $0.21; the
Bedrock-only run, $0.167; the failover run, $0.071). The raw SDK probes and the feature matrix
were not metered: they used short replies, a few cents at most.
