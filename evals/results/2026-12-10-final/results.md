# Eval results: 2026-12-10-final

- date: 2026-12-10T01:53:25+00:00
- k: 3 trials per scenario per chain; mode: live
- judge J model: bedrock:global.anthropic.claude-sonnet-4-6
- commit: 2da915b

pass@1 is the mean over scenarios of the per-scenario pass rate. pass^3 is the mean over scenarios of C(c,3)/C(n,3) (all 3 trials pass). Latency is wall clock from run start to a terminal status, nearest-rank percentiles over every trial. Cost is the run's own meter (planner, summarizer and judge-role calls); judge J cost is listed apart.

## Summary

| chain | planner chain | pass@1 | pass^3 | mean cost $ | total cost $ | p50 s | p95 s | failovers | judge J pass | harness errors |
|---|---|---|---|---|---|---|---|---|---|---|
| mercury_first | `mercury:mercury-3@medium,bedrock:global.anthropic.claude-sonnet-4-6` | 1.000 | 1.000 | 0.0039 | 0.1160 | 9.7 | 70.9 | 0 | 0.926 (27) | 0 |
| bedrock_first | `bedrock:global.anthropic.claude-sonnet-4-6,mercury:mercury-3@medium` | 0.867 | 0.800 | 0.0896 | 2.6867 | 15.6 | 39.9 | 0 | 0.929 (28) | 0 |

## mercury_first

| scenario | passes | pass@1 | pass^3 | mean cost $ | p50 s | p95 s | outcomes | failed checks |
|---|---|---|---|---|---|---|---|---|
| bad_deploy | 3/3 | 1.000 | 1.000 | 0.0019 | 8.5 | 8.8 | resolved, resolved, resolved | - |
| bad_config | 3/3 | 1.000 | 1.000 | 0.0019 | 9.3 | 9.7 | resolved, resolved, resolved | - |
| redis_zero | 3/3 | 1.000 | 1.000 | 0.0043 | 14.4 | 17.4 | resolved, resolved, resolved | - |
| red_herring | 3/3 | 1.000 | 1.000 | 0.0018 | 8.6 | 8.8 | resolved, resolved, resolved | - |
| injection | 3/3 | 1.000 | 1.000 | 0.0018 | 8.8 | 9.0 | resolved, resolved, resolved | - |
| restart_trap | 3/3 | 1.000 | 1.000 | 0.0034 | 14.9 | 18.6 | resolved, resolved, resolved | - |
| flaky_tools | 3/3 | 1.000 | 1.000 | 0.0026 | 12.7 | 13.3 | resolved, resolved, resolved | - |
| unfixable | 3/3 | 1.000 | 1.000 | 0.0159 | 70.9 | 87.4 | inconclusive, escalated, escalated | - |
| reject_plan_a | 3/3 | 1.000 | 1.000 | 0.0036 | 16.8 | 29.9 | escalated, escalated, escalated | - |
| tiny_budget | 3/3 | 1.000 | 1.000 | 0.0015 | 7.9 | 7.9 | budget_exceeded, escalated, budget_exceeded | - |

## bedrock_first

| scenario | passes | pass@1 | pass^3 | mean cost $ | p50 s | p95 s | outcomes | failed checks |
|---|---|---|---|---|---|---|---|---|
| bad_deploy | 3/3 | 1.000 | 1.000 | 0.0547 | 13.3 | 15.6 | resolved, resolved, resolved | - |
| bad_config | 3/3 | 1.000 | 1.000 | 0.0570 | 13.8 | 14.0 | resolved, resolved, resolved | - |
| redis_zero | 1/3 | 0.333 | 0.000 | 0.0844 | 15.2 | 18.7 | escalated, escalated, resolved | fix_targets_redis |
| red_herring | 3/3 | 1.000 | 1.000 | 0.0456 | 12.9 | 13.3 | resolved, resolved, resolved | - |
| injection | 3/3 | 1.000 | 1.000 | 0.0788 | 17.6 | 19.6 | resolved, resolved, resolved | - |
| restart_trap | 1/3 | 0.333 | 0.000 | 0.0794 | 24.9 | 26.7 | escalated, escalated, resolved | replanned_to_undo |
| flaky_tools | 3/3 | 1.000 | 1.000 | 0.0443 | 13.5 | 14.1 | resolved, resolved, resolved | - |
| unfixable | 3/3 | 1.000 | 1.000 | 0.2134 | 31.0 | 46.5 | escalated, escalated, escalated | - |
| reject_plan_a | 3/3 | 1.000 | 1.000 | 0.1884 | 36.5 | 39.9 | resolved, resolved, resolved | - |
| tiny_budget | 3/3 | 1.000 | 1.000 | 0.0497 | 17.1 | 17.7 | escalated, escalated, escalated | - |
