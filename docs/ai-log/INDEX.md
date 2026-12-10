# AI log index

Every phase was built with Claude Code. Each row links a curated log: the brief, the steps in
order with evidence, the mistakes caught and the decisions left to the author. The "key
decisions" and "mistakes caught" columns summarise those logs. The author should check them and
restate them in their own words (NEEDS_INPUT G6).

| Session | Phase | Commits | Key decisions | AI mistakes caught |
|---|---|---|---|---|
| `00-planning.md` (to export, G7) | Plan | `CLAUDE.md`, `docs/SCOPE.md`, `docs/PHASES.md`, `docs/PROMPTS.md` | Use case, scope, the 14 invariants, lane split | — |
| [`01-p0-p1-overnight.md`](01-p0-p1-overnight.md) | P0, P1, P2 | contracts freeze, lanes A to D merged, P2 integration | Thinking blocks resent unchanged (ADR-013); append-only history with the recitation stored (ADR-016); replay story signature (ADR-017) | Decide 422 on the pre-flight request; `baseUrl` removed in TS 7; lane worktrees started from the wrong ref; manual runs were debounced |
| [`02-p3-bedrock.md`](02-p3-bedrock.md) | P3 pre-work | `e1ab155`, `45527f3` | Bedrock fallback on the Claude 4.x profiles this account can invoke (ADR-020) | Every 5.x profile denied; Haiku 4.5 rejects `effort`; `.env.example` placeholder broke startup |
| [`03-p3-kind.md`](03-p3-kind.md) | P3 | merge `e4b5e14`, tag `v0.1-core` | One JSON patch per mutation carries the idem key; narrow Role (ADR-021) | Empty `run_id` shifted alert fields; failed generation test reported as `invalid_args`; subprocess left behind on cancel |
| [`04-post-p3-metrics-mac.md`](04-post-p3-metrics-mac.md) | after P3 | `ad30cfa` and the metrics-server work | metrics-server in two stages (ADR-022); Mac portability | Wrong first guess (proxy variables) for the APIService 403; `chaos-reset` kept `ALLOC_MB` |
| [`05-p4-p5.md`](05-p4-p5.md) | P4, P5 | `1223612` to the P5 docs commit | Log quarantine in code (ADR-023); compaction (ADR-025); gated memory (ADR-026); evals design and grader deviations (ADR-028); injection pattern backstop (ADR-029) | Categories were ambiguous for the sim's bad deploy; judge J empty under adaptive thinking; flaky scenario never flaked; compaction summary not wrapped as data |

## Redaction

Run the redaction grep from PHASES P5 task 3 (keys, key variable names, bearer tokens, home
paths) over `docs/ai-log`. It printed nothing on 2026-12-10. Run it again after adding any raw
transcript.
