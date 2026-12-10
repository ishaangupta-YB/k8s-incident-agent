# k8s-incident-agent

Governed Kubernetes incident agent. FastAPI, SQLite event log, hand-rolled agent loop, Vite React console. Mercury dLLMs are primary, Claude on Bedrock is fallback, replay mode needs no keys.

Read `docs/SCOPE.md` for what to build and why. Read `docs/PHASES.md` for which phase you are in and what your lane owns. Update `TODO.md` when you finish a task.

## Commands

- `make sim` runs backend and built UI against SimCluster. One process. Needs keys, or `REPLAY=1`.
- `make dev` runs backend with reload and Vite dev server.
- `make test` runs `pytest -q`. No network. Uses ScriptedLLM.
- `make lint` runs `ruff check` and `ruff format --check` and `tsc --noEmit` in `web/`.
- `make up` creates the kind cluster and deploys the demo app. `make down` deletes it.
- `make chaos-bad-deploy`, `make chaos-bad-config`, `make chaos-redis-zero`, `make chaos-injection` inject kind faults.
- `make verify-rbac` checks the agent ServiceAccount permissions.
- `make eval` runs scenario evals with real models. The full matrix costs about $4 and takes about an hour.
- `make record` runs the demo scenarios live and saves replay fixtures.

## Layout

```
app/
  contracts/      frozen interfaces: events.py, llm.py, tools.py, api.py   (change only via contract change, see below)
  config.py       settings from env
  store.py        SQLite: events, runs, snapshots, locks, blobs
  fold.py         pure reducer: events -> RunState
  runtime.py      RunExecutor: leases, drive(), startup recovery, reconcile_inflight
  agent/          loop.py, context.py, budgets.py, loop_detector.py, prompts.py
  policy.py       pure function, no I/O
  verify.py       code-based verify criteria
  tools/          registry.py, defs.py, backends/sim.py, backends/kind.py
  llm/            chain.py, mercury.py, bedrock.py, scripted.py, pricing.py, translate.py
  judge/          decide.py (Mercury Decide), bedrock_judge.py, chain.py
  redact.py
  memory.py       extra
  otel.py         extra
  api.py          FastAPI routes and SSE
  main.py
tests/            mirrors app/; fixtures/ holds replay recordings
evals/            scenarios/*.toml (ADR-028), scenario.py, harness.py, graders.py, judge.py, report.py, run_evals.py, results/
web/              Vite + React + TS + Tailwind + shadcn/ui
kind/             cluster.yaml, app.yaml, rbac.yaml, demo-app/
chaos/            fault scripts
docs/             SCOPE.md, PHASES.md, PROMPTS.md, decisions.md, ai-log/
```

## Invariants

Do not break these. If a change seems to need it, stop and ask.

1. `events` is append-only and is the source of truth. Snapshot update happens in the same transaction as the event append.
2. `fold()` is pure. It returns new state and never mutates its input. `fold(all events) == stored snapshot` must always hold.
3. Every mutating tool has a Pydantic arg schema, `dry_run()`, `inverse()`, an idempotency key, and runs only after `approval.decided` or an Autonomous policy allow.
4. Write-ahead: append `tool.started` with its idem key before calling a mutating tool. Append `tool.completed` or `tool.failed` after.
5. Authorization lives in `app/policy.py` and RBAC. Never in prompts. The model cannot change a policy decision.
6. No raw shell tool. `kubectl` runs via argv list with `subprocess` or `asyncio.create_subprocess_exec`. Never `shell=True`.
7. Tool output is untrusted. Truncate at the tool boundary, wrap with provenance, redact secrets, strip control characters.
8. `conclude(resolved)` is rejected unless a passing `verify.result` exists after the last mutation.
9. Every `tool_use` gets a `tool_result` in the next turn, including denials, rejections and expiries (as errors).
10. The system prompt and tool list stay byte-stable for a run. No timestamps. No adding or removing tools mid-run.
11. The loop only sees canonical types from `app/contracts/llm.py`. Provider formats stay inside adapters.
12. No code path requires Mercury. Every role has a Bedrock fallback. Replay mode needs no credentials.
13. Budgets (steps, dollars, wall clock) end a run as `budget_exceeded`. They are never silently ignored.
14. Cancel never auto-reverts. It reports what was applied.

## Provider rules

- Mercury is OpenAI-compatible at `https://api.inceptionlabs.ai/v1`. Chat at `/chat/completions`, Decide at `/decisions`. Use `httpx.AsyncClient`, not the OpenAI SDK.
- Mercury `temperature` must be 0.5 to 1. Leave it unset unless needed.
- Mercury `reasoning_effort` is `instant`, `low`, `medium` or `high`.
- Mercury tool call `arguments` is a JSON string. Parse and validate.
- Mercury usage: read cached and reasoning tokens from both `usage.*_details` and top-level keys.
- Mercury Decide has no chat, streaming or tools. Images must be base64 data URLs.
- Bedrock: use `anthropic.AsyncAnthropicBedrock`. Model IDs are inference profiles (`global.` or `us.` prefix). Read them from env.
- Claude 5.x on Bedrock rejects `temperature`, `top_p`, `top_k`. Send none.
- Tool call IDs are ours (`tc_<run>_<step>_<n>`). Adapters map provider IDs to ours.
- Failover rules live in `app/llm/chain.py` and match `docs/SCOPE.md` section 11. Every switch emits `llm.failover`.

## Conventions

- Python 3.12, uv, Pydantic v2, ruff, pytest, pytest-asyncio. Type hints everywhere. `mypy` not required.
- TypeScript strict in `web/`. Fetch and EventSource only. No state library beyond React hooks unless asked.
- Ask before adding any dependency. Prefer stdlib.
- Write a failing test first for any change in `store`, `fold`, `runtime`, `policy`, `verify`, `llm/chain`.
- Async I/O everywhere in the request path. Wrap blocking calls with `asyncio.to_thread`.
- Times are UTC ISO 8601 strings. IDs are ULIDs or prefixed strings, never auto-increment except `seq`.
- Logging with stdlib `logging`, structured as key=value. Never log secrets or full prompts at INFO.
- Never read `.env` or print secrets. Use `.env.example` for documentation.
- Keep files under about 400 lines. Split by responsibility, not by layer count.

## Contract changes

Files in `app/contracts/` are frozen after Phase 0. A lane that needs a change writes a short request in its handoff note and stops. The change lands on `main` in one commit, then lanes rebase. Never change a contract inside a lane branch.

## Git

- Branch per lane: `lane/<name>`. Worktree per lane in `../k8s-incident-agent-<name>`.
- Conventional commits: `feat(store): ...`, `fix(policy): ...`, `test(...)`, `docs(...)`, `refactor(...): ... because ...`.
- Small commits, each passing `make test` and `make lint`.
- Propose a commit message and wait for approval. Do not push.
- Merge lanes into `main` with `--no-ff`. Never squash. Never rewrite pushed history.
- Add a trailer `AI-Session: docs/ai-log/<session>.md` to commit bodies.

## When you finish a task

1. Run `make test` and `make lint`.
2. Tick the item in `TODO.md`.
3. If you are in a lane, append to your lane's handoff section in `docs/PHASES.md`: what is done, what is stubbed, contract change requests, known issues.
4. Propose the commit message.
