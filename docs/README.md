# Documentation map

Start here. Each file has one job. Link to a file rather than copying from it.

| File | Job | Who updates it |
|---|---|---|
| `../CLAUDE.md` | Rules every coding session follows (invariants, conventions, git) | author |
| `SCOPE.md` | Product and technical spec: what to build and why | author; code and spec change together |
| `PHASES.md` | Build plan per phase and lane; lane handoffs are appended at the end of P1 | author; lanes append handoffs |
| `TODO.md` | Checklist; ticked as items land | every session |
| `LOCAL_SETUP.md` | Runbook: set up and test on a Mac (Apple Silicon) or Linux, with inputs and expected outputs per tier | any session that changes setup, make targets or demo behaviour |
| `PROMPTS.md` | Prompts and steer lines for each session | author |
| `decisions.md` | ADRs: one paragraph per decision, append-only | whoever makes the decision |
| `NEEDS_INPUT.md` | Questions and credentials waiting on the author | any session that is blocked on the author |
| `phases/` | Per-phase working folders: plan, lane briefs, handoffs, review notes | the session running that phase |
| `reference/` | Living reference for the code as built: architecture, contracts, events and fold semantics, testing | any session that changes the code it describes |
| `ai-log/` | AI session logs (the take-home asks for the complete interaction log) | each session |

## Phase folders

```
phases/
  p0-contracts/   PLAN.md, REVIEW.md, HANDOFF.md
  p1-core/        PLAN.md, lane-a-runtime.md, lane-b-tools.md, lane-c-llm.md, lane-d-web.md,
                  REVIEW.md, HANDOFF.md
```

A lane brief (`lane-*.md`) is the full context a lane session needs. It names what the lane
owns, which contracts it uses, the tests that come first, and the traps. The lane appends its handoff
to its own brief and to `PHASES.md` ("Lane handoffs"), using the PHASES template.

## Reference pages

| Page | Covers |
|---|---|
| `reference/architecture.md` | Module map, ownership, import graph, data flow of one step |
| `reference/contracts.md` | Index of `app/contracts/`, Protocols and who implements them |
| `reference/events.md` | Event conventions, idem keys, call order, fold semantics (spec for both reducers) |
| `reference/run-state.md` | Every RunState field, who reads it, derived values |
| `reference/llm-contracts.md` | Canonical LLM types, adapter mapping, verified Bedrock facts, errors, judge, replay |
| `reference/testing.md` | Test layout, fixtures, rules |

## Keeping reference docs current

`reference/` describes the code as it is, not as planned. When a change alters a module's
behaviour, update the matching reference page in the same commit. If they disagree, fix one of
them (the same rule as SCOPE).
