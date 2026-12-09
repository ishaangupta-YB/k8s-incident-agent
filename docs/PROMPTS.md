# Prompts

Prompts to paste into Claude Code for each phase, plus steering lines for when a session drifts. Edit them before pasting. Graders read the transcript, and a prompt you changed with a reason reads as judgment. Pasting the whole spec and typing "fix it" reads as the opposite.

Text in angle brackets is yours to fill in.

## How to run each session

1. Start the session in the right directory (main repo or the lane worktree).
2. Paste the phase prompt.
3. Switch to plan mode (Shift+Tab) and ask for a plan. Read it. Push back on at least one thing with a reason.
4. Ask for the acceptance tests first. Check they fail for the right reason.
5. Let it implement. Review diffs as they come.
6. End with the session-close prompt.

Use medium thinking for lanes B, D and P5. Use high thinking for P0, lane A, lane C and P2.

---

## Pre-flight check (optional, first session)

```
Read CLAUDE.md, docs/SCOPE.md and docs/PHASES.md. Do not write code.
Tell me: (1) anything in the three files that contradicts another file, (2) anything in SCOPE you think is unbuildable in the stated time, (3) the three riskiest assumptions. I will decide what to change.
```

---

## P0 frame and contracts

```
We are in Phase 0 of docs/PHASES.md. Read CLAUDE.md, docs/SCOPE.md (sections 5 to 11) and the P0 section of docs/PHASES.md.

I already wrote docs/decisions.md myself. Critique it in five bullets max. Do not rewrite it.

Then plan the P0 tasks 2 to 5: skeleton, app/contracts/{events,llm,tools,api}.py, the fixture run, and test_contracts.py.

Constraints:
- Contracts are interfaces and Pydantic models only. No business logic.
- Every event type in SCOPE section 8 gets a payload model.
- RunState must carry everything the UI and the loop need, so no lane has to change it later.
- Fixture bad_deploy_run.jsonl must include: triage.decided, a NotFound tool failure and retry, plan.updated twice, approval.requested, approval.decided with edit, a failed verify, llm.failover, a second approval, a passing verify, run.finished resolved.
- Dependencies: only those listed in PHASES P0 task 2. Ask before anything else.

Show me the plan first. I want to review the RunState fields and the LLM canonical types before you write them.
```

Steer lines for P0:

```
RunState is missing <field>. The UI needs it for <reason>. Add it now, because contracts freeze after this phase.
```

```
Remove business logic from contracts/. Validation of args belongs in the tool registry, not in the contract.
```

```
The LLMRequest should not know about providers. Remove <field>. Effort is a hint the adapter may ignore.
```

---

## P1 lane A runtime

Run in `../k8s-incident-agent-runtime`.

```
We are in Phase 1, lane A (runtime) of docs/PHASES.md. Read CLAUDE.md, docs/SCOPE.md sections 5 to 8 and 17, and the lane A section of PHASES.

You own only: app/store.py, app/fold.py, app/runtime.py, app/agent/, and their tests. Do not edit app/contracts/. Use fakes for LLMProvider, Judge, ClusterBackend and policy that implement the contracts.

Order:
1. Write test_crash_mid_mutation_resumes_without_duplicate and test_fold_matches_snapshot first. Show me both before implementing.
2. store.py with transactional append and snapshot update.
3. fold.py pure.
4. loop.py and runtime.py.
5. Remaining required tests from PHASES.

Decisions already made, do not revisit: hand-rolled loop, no LangGraph unless I invoke the 2:30 fallback, SQLite WAL, write-ahead tool.started with idem key.

Plan first.
```

Steer lines for lane A:

```
No. Don't add a checkpointer library. The events table is the only source of truth because the UI and audit already read it.
```

```
fold() mutates the snapshot dict in place. Make it return a new state, or the property test proves nothing.
```

```
The retry wraps the mutating call. Only READ tools retry blindly. Mutations go through reconcile: read live state first.
```

```
drive() blocks while waiting for approval. It must return and be re-driven by decide_approval(). A waiting run holds no task.
```

```
Append and snapshot update are two transactions. Put them in one, or a crash between them breaks fold == snapshot.
```

```
It is 2:30 and the crash test is red. Stop. Switch loop internals to a LangGraph StateGraph behind the same RunExecutor interface, keep the event log as projection, and record the reason in docs/decisions.md.
```

---

## P1 lane B tools

Run in `../k8s-incident-agent-tools`.

```
We are in Phase 1, lane B (tools, policy, verify) of docs/PHASES.md. Read CLAUDE.md, docs/SCOPE.md sections 10, 14 and 17, and the lane B section of PHASES.

You own only: app/tools/, app/policy.py, app/verify.py, app/redact.py and their tests. Do not edit app/contracts/.

Order:
1. Policy table tests first, one test per row of the mode table plus the "always" rules. Show me the test names before implementing.
2. policy.py as a pure function.
3. Tool defs and registry.
4. SimCluster with the faults. restart_deployment must NOT fix bad_deploy_oom.
5. verify.py and redact.py.

SimCluster must be seeded and deterministic. Simulated time advances per tool call, not wall clock.

Plan first.
```

Steer lines for lane B:

```
policy.evaluate does I/O. It must be pure. Pass in what it needs as arguments.
```

```
An escalator lowered the tier. Escalators can only raise it. Add a test that fails if any rule lowers a decision.
```

```
The sim fixes bad_deploy_oom on restart. It must not, or the restart-trap scenario disappears.
```

```
Truncation happens after redaction in your code. Redact first, then truncate, so a secret on line 201 still never reaches the blob unredacted.
```

---

## P1 lane C llm

Run in `../k8s-incident-agent-llm`.

```
We are in Phase 1, lane C (providers and judge) of docs/PHASES.md. Read CLAUDE.md (Provider rules), docs/SCOPE.md sections 2 and 11, and the lane C section of PHASES.

You own only: app/llm/, app/judge/ and their tests. Do not edit app/contracts/.

The saved live responses in tests/fixtures/live/ are the source of truth for response shapes. Parse what they actually contain, not what you expect.

Order:
1. test_history_roundtrip_both_adapters and the chain failover tests first, using httpx.MockTransport and a stubbed Bedrock client. No network in tests.
2. translate.py.
3. mercury.py, bedrock.py.
4. chain.py.
5. Judge clients and chain.
6. scripted.py and pricing.py.

Hard rules: no temperature to Claude 5.x on Bedrock; Mercury temperature unset; our tool IDs, mapped per adapter; 401/402/403/404 mark a provider dead.

Plan first. I want to see the failover state machine before code.
```

Steer lines for lane C:

```
You used the OpenAI SDK for Mercury. Use httpx directly. One less dependency, and we control retries ourselves.
```

```
The chain retries a 401. A 401 means the key is bad or the API is gone after 28 Dec. Mark dead, move on, no retry.
```

```
Bedrock judge returns calibrated=True. It must be False. The policy depends on that flag.
```

```
Anthropic requires tool results in the user turn right after the assistant turn, with matching IDs. Add a test where Mercury produced two tool calls and Bedrock continues the history.
```

---

## P1 lane D web

Run in `../k8s-incident-agent-web`.

```
We are in Phase 1, lane D (web console) of docs/PHASES.md. Read CLAUDE.md, docs/SCOPE.md sections 3, 8 and 13, and the lane D section of PHASES.

You own only web/. Build against tests/fixtures/events/bad_deploy_run.jsonl with VITE_MOCK=1.

Priorities in order: timeline with step cards, approval card, controls, meter with provider badges, evidence highlights, report card, runs list. Plain styling with shadcn defaults. No animation work.

Client fold must have the same shape as the server fold so the two can be compared.

Plan first. Show me the component tree.
```

Steer lines for lane D:

```
This is a chat UI. The brief says not a chatbot wrapper. Render step cards from events, no message bubbles, no token streaming.
```

```
Approve button stays clickable after a decision. Disable it on click and handle a 409 by showing "already decided by <operator>".
```

```
Stop polishing styles. Get the approval card edit flow working first.
```

---

## Lane close (every lane)

```
Before we stop: run make test and make lint. Tick our items in TODO.md. Append the lane handoff to docs/PHASES.md using the template: done, stubbed, contract change requests, shared file changes needed, known issues, how to verify. Then propose a commit message. Do not commit until I approve.
```

---

## P2 integration

Run on `main` after all four lanes have handoffs.

```
We are in Phase 2 (integration) of docs/PHASES.md. Read CLAUDE.md, the P2 section, and every lane handoff in docs/PHASES.md.

Step 1: list every contract change request and shared-file change from the handoffs, and what you propose for each. Wait for my decision.
Step 2: merge lane/runtime, lane/tools, lane/llm, lane/web in that order with --no-ff, running make test after each. Stop on the first red test and show me.
Step 3: P2 tasks 2 to 8.

The demo must work: start a run, NotFound retry, approval, kill -9 with approval pending, restart, reconnect, edit to restart_deployment, verify fails, re-plan, approve undo, resolved.

Plan step 3 before coding.
```

Steer lines for P2:

```
SSE replays from seq 0 every reconnect. Honor Last-Event-ID and replay only after it.
```

```
The approval expiry approves by default. Expiry must reject. Never promote or mutate by default.
```

```
The executor runs before the approval check re-reads the deployment. Add the stale-approval check: compare generation and revision with what the approval showed.
```

```
make sim needs node at runtime. Build web once and serve web/dist from FastAPI so a grader runs one process.
```

---

## P3 kind tier

```
We are in Phase 3 of docs/PHASES.md. Read CLAUDE.md and the P3 section.

Build the demo app for the host architecture and load it with kind load. Do not use public stress images.
The kind backend calls kubectl with an argv list and the agent kubeconfig only. Never the admin context.
Write make verify-rbac before the backend, and show me its output. Adjust the Role from that output, not from memory.

Plan first.
```

Steer lines for P3:

```
The backend falls back to the default kubeconfig when the agent one is missing. It must fail loudly instead. Using admin credentials silently defeats RBAC.
```

```
kind is still not green and we are at hour 4.25. Tag v0.1-core as sim-only and move kind to P4.
```

---

## P4 extras lanes

Use the same lane pattern. One prompt per lane, edited from this template:

```
We are in Phase 4, lane <E|F|G|H> of docs/PHASES.md. Read CLAUDE.md, the lane row in the P4 table, and docs/SCOPE.md sections <12 | 15 | 16 | 17>.
You own only: <paths>. Tests first: <tests from the table>. Plan first.
```

Lane G extra:

```
Run every scenario k=3 with PLANNER_CHAIN Mercury-first, then Bedrock-first. Report pass@1, pass^3, mean cost, p50 and p95 latency per chain. Do not round away differences. If Mercury fails a scenario, keep the trace so I can read why.
```

---

## P5 ship

```
We are in Phase 5 of docs/PHASES.md. First run the built-in review commands. List findings. For each, propose fix or decline with a reason. I decide.
Then draft only these README sections: quickstart, demo walkthrough, architecture, tests and eval results, time log table. I will write design decisions, state handling and safety myself, and you will critique them.
```

```
Critique my README section below like a skeptical senior reviewer. Point to unclear claims, missing tradeoffs and anything that reads like marketing. Do not rewrite it.
<paste section>
```

---

## General steering

Short and reasoned works best. Name the rule and the reason.

```
Stop. You are editing <file>, which lane <X> owns. Revert that change and write it as a request in the handoff.
```

```
You added <dependency>. Remove it. CLAUDE.md says ask first. What does it give us that stdlib does not?
```

```
That test passes for the wrong reason: it mocks the thing under test. Rewrite it to use the real <store | policy | fold>.
```

```
You said done but make test is red. Run it, show me the output, fix it.
```

```
Revert to before <change> with /rewind. That approach puts authorization in the prompt. Try again with the policy check in code.
```

```
Summarize what you changed in this session in five bullets, then list anything you assumed without asking.
```

## Session close (non-lane phases)

```
Before we stop: run make test and make lint, tick TODO.md, summarize what changed and what I should verify by hand, then propose a commit message. Do not commit until I approve.
```
