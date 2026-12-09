# AI session 01: P0 contracts and P1 core lanes (overnight run)

- **Date:** 2026-12-09 (UTC)
- **Tool:** Claude Code (cloud session), one orchestrating session plus background agents
- **Branch:** `claude/blissful-hypatia-k3nzuz` (lane branches `lane/*` were merged into it, see `docs/NEEDS_INPUT.md` B2)
- **Raw transcript:** export it from the session at P5 (PHASES P5 task 3). This file is the curated index.

## The author's brief (summary)

Read CLAUDE.md, SCOPE §5 to 11 and the P0 section of PHASES. Plan P0 tasks 2 to 5. Claude was also
asked to write `docs/decisions.md` (a departure from PHASES P0 task 1, which says the author
writes it). Implement P0, verify it end to end with any tools, agents or APIs available, then
implement P1. Keep a folder per phase with handoffs. Keep reference docs current. Record
anything that needs the author in a separate file and do not stop to ask. Do not deviate from
the phase docs. Contracts hold models and interfaces only. Every SCOPE §8 event gets a payload. RunState
must carry everything. The fixture must cover a listed set of events. Only the PHASES P0
dependencies may be used.

## What happened, in order

| # | Step | Evidence |
|---|---|---|
| 1 | Read every doc. Probed the toolchain: uv, Python 3.12, Node 22, Docker present; kind, kubectl and the AWS CLI absent. | — |
| 2 | Probed the Mercury API with the session key. Recorded six live fixtures. Found three spec problems: the PHASES Decide curl is missing `source` (422); mixing extract with other question types gives 504 three times out of three; there is an undocumented `reasoning_details` field. | `tests/fixtures/live/`, ADR-010, NEEDS_INPUT D2 and D3 |
| 3 | A docs-fetch agent read Inception's docs. It confirmed the wind-down date of 2026-12-28, the usage shape ambiguity, the reasoning_effort default conflict and the error codes. | NEEDS_INPUT D1 and D4 |
| 4 | Wrote the P0 plan with the RunState and LLM types marked for the author's review. | `docs/phases/p0-contracts/PLAN.md` |
| 5 | Skeleton: pyproject (only the PHASES deps), Makefile, env example, gitignore, `.claude/settings.json`, and a web scaffold (Vite 8, TS 7, Tailwind 4, shadcn radix-nova). | P0 commit 2 |
| 6 | Contracts, a code-built fixture, and contract tests. Corrupting the fixture made the right tests fail. | P0 commit 3 |
| 7 | An independent reviewer agent critiqued the contracts before the freeze: 24 findings, 3 blockers. | `docs/phases/p0-contracts/REVIEW.md` |
| 7a | Checked the Claude-on-Bedrock facts (claude-api skill, then the live Bedrock doc pages): model IDs, preserved thinking, forced tool choice 400 on Sonnet 5.5, sampling params, strict tools, caching, prices. | `docs/reference/llm-contracts.md` |
| 7b | Applied every finding before the freeze. Added ReasoningPart and ordered `parts`, policy kwargs, `DryRun` targets and resolved args, `approved` status, waiting time, history formats, JudgeChain, and more. Recorded a 38-character tool call ID live against Mercury. While writing the lane C brief, found that the unstored recitation edits history every step (finding 25), so it is now stored in history (ADR-016). | REVIEW.md, ADR-011 to ADR-016 |
| 8 | P1: four lane agents ran in parallel worktrees from `p0-contracts`, each from a single brief. | `docs/phases/p1-core/` |

## Decisions Claude made that the author should check

See `docs/NEEDS_INPUT.md` section A and ADR-006 to ADR-016 in `docs/decisions.md`.

## Mistakes caught during the session

- The first Decide request from the PHASES pre-flight curl failed with 422. The fix (question-level `source`)
  is now in the contract docstring and the lane C brief.
- The initial TypeScript config used `baseUrl`, which TypeScript 7 removed. Fixed to `paths` only.
- `config.py` first tied `DEMO_CONTROLS` to `PUBLIC_DEMO`, but PHASES P6 does not say that. Reverted.
- The first draft of the contracts would have failed on Claude 5.5 on Bedrock in two ways: it
  dropped thinking blocks, and it rewrote history every step through the recitation. The
  review caught the first; the second was found while writing the lane C brief. Both were fixed
  before the freeze (ADR-013, ADR-016).
- A test assumed `LLMRequest.role` excludes `judge`. Finding 19 reversed that on purpose, and
  the test was updated with a comment.
- `grep` on `.env.example` was refused by the `.env.*` read-deny rule. The file was not
  touched again (NEEDS_INPUT B5).
- The Agent tool's isolated worktrees started at `origin/main`, not at `p1-start`. Each lane agent
  was told to `git switch -C lane/<name> p1-start` before working; all four did, before making edits.
- All four lane agents then stopped at the weekly usage limit mid-task. Status was captured in
  `docs/phases/p1-core/STATUS.md` and NEEDS_INPUT E1/E2. Lane code is unmerged and unreviewed.
- P1 resumed after the limit reset; lanes merged A, B, C, D (`--no-ff`), closeout pushed.
- P2 in one session. The user pre-approved every change request (decisions in
  `docs/phases/p2-integration/PLAN.md`). Things the tests caught: event actor `judge` is invalid
  (used `agent`); the offline judge matched the wrong spans; the dead-provider test had to
  relabel the replay response as Bedrock; and a `rm -rf` in the record target was blocked, so it
  now writes to a timestamped directory instead.
- Review before commit found three gaps, all fixed with tests first: manual `POST /api/runs`
  was debounced (the contract says it must not be); E7 had no cooldown; and a recorded replay
  kept answering by step after the operator diverged from the recorded story (ADR-017 story
  signature). `demo_script` also parsed the brief target wrongly and only worked through its
  default.
- Live `make record` with Mercury resolved for $0.0039. Bedrock returned 403 (NEEDS_INPUT F1).
- More entries are appended as the run continues.
