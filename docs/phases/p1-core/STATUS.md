# P1 status: lanes paused by the usage limit

Written 2026-12-09 by the orchestrating session. This page supersedes itself once the lanes merge;
then `HANDOFF.md` and `REVIEW.md` in this folder take over.

## What happened

The four lane agents ran in parallel worktrees under `.claude/worktrees/` (local only, excluded from
git through `.git/info/exclude`). All four stopped at the same moment with HTTP 429 "weekly limit,
resets Dec 13 05:00 UTC". Nothing is merged into the session branch yet. Each lane's committed work
passes `pytest -q` (checked after the stop, uncommitted files included).

Nothing here is pushed (see `docs/NEEDS_INPUT.md` B1). The worktrees live only in this container.
If the container is reclaimed, the lane commits are lost. Pushing the lane branches is the one way
to keep them; it needs your approval.

## Per lane

| Lane | Worktree | Branch | Committed (on top of `p1-start`) | Uncommitted, in progress | Not started |
|---|---|---|---|---|---|
| A runtime | `agent-af1f0ea14e27be95b` | `lane/runtime` | nothing | `app/store.py`, `app/fold.py`, `tests/test_store.py`, `tests/test_fold.py`, `tests/fakes/` (tests pass) | tasks 4 to 8: `agent/prompts.py`, `agent/context.py`, `agent/budgets.py`, `agent/loop_detector.py`, `agent/loop.py`, `runtime.py`; required tests `test_crash_mid_mutation_resumes_without_duplicate`, approval suspension, cancel |
| B tools | `agent-ac12a49392c9781b1` | `lane/tools` | `tools/defs.py`, `policy.py`, `redact.py`, `verify.py` with tests | SimCluster split: `backends/sim_model.py`, `sim_render.py`, `sim_metrics.py` | `backends/sim.py` facade, `tools/registry.py`, `backends/kind.py` stub, SimCluster tests |
| C llm | `agent-a58c08d398393770c` | `lane/llm` | `translate.py`, `mercury.py`, `bedrock.py`, `chain.py` (+ `errors`, `resilience`, `validate`, `factory`, `pricing`), `judge/decide.py`, `judge/bedrock_judge.py`, `judge/chain.py`, with tests | `llm/scripted.py` | judge tests (it was writing them), live smoke recording |
| D web | `agent-abdbf47e08e4740c3` | `lane/web` | `lib/events.ts`, `lib/fold.ts`, `lib/stream.ts` | components: LeftPanel, Meter, ReportCard, RunDetail, RunsList, Timeline, ToolCallView, ToolResult, ui/*, `lib/format.ts`, App, CSS | visual check in Chromium, handoff |

## How to resume

After the limit resets, the cheapest path is to resume each agent with its context intact: send it
a message (`SendMessage` to the agent id in the table) saying "continue from where you stopped;
commit your in-progress work first once tests and lint pass". Then the orchestrator reviews and
merges A, B, C, D in that order with `--no-ff`, as `PLAN.md` describes.

If the agents cannot be resumed (new session, container gone but branches pushed), start one fresh
session per lane on its branch with the brief in this folder plus this page.

Review notes on unmerged lane code have not been written yet. Do not merge a lane until its
`make test` and `make lint` pass and the review in `PLAN.md` is done.
