# k8s-incident-agent

A governed Kubernetes incident agent. An alert starts a run; the agent investigates with
read-only tools, proposes a fix, waits for an operator's approval, applies it, verifies the
result in code, and concludes. Every step is an event in a SQLite log, so a run survives a
crash and the operator console replays it exactly.

- Backend: FastAPI, SQLite event log, a hand-rolled agent loop (`app/`).
- Console: Vite, React and TypeScript (`web/`), served by the backend.
- Models: Mercury (Inception) first, Claude on AWS Bedrock as fallback. Replay mode needs no
  keys.
- Clusters: a deterministic simulated cluster (default), or a real kind cluster.
- Safety: authorization in code (`app/policy.py`) and RBAC, never in prompts; no shell tool;
  every mutation has a dry run, an inverse and an idempotency key; tool output is untrusted.

Spec and rationale: [`docs/SCOPE.md`](docs/SCOPE.md). Decisions:
[`docs/decisions.md`](docs/decisions.md). Docs map: [`docs/README.md`](docs/README.md).
**Running it on a Mac, step by step, with what to type and what you should see:
[`docs/LOCAL_SETUP.md`](docs/LOCAL_SETUP.md).**

## Requirements

- Python 3.12 and [uv](https://docs.astral.sh/uv/).
- Node.js 22.12+ and npm, to build the console (`make sim` builds it on first run).
- python3 3.9+ for the helper scripts (the macOS system one is fine).
- For the kind tier only: Docker (6 GB+ memory), [kind](https://kind.sigs.k8s.io/) 0.31+ and
  kubectl.

```bash
uv sync
```

```bash
make doctor
```

`make doctor` checks the tools, Docker and which credential variables are set (names only).

## 1. Replay: no keys

```bash
REPLAY=1 make sim
```

Open http://127.0.0.1:8000. Start the demo from the console (inject `bad_deploy_oom`), or drive
it from another terminal:

```bash
make demo
```

Replay serves a recorded live run and falls back to a scripted planner if you take a different
path. The judge is rule based. Nothing leaves your machine.

## 2. Live models on the simulated cluster

```bash
cp .env.example .env
```

Fill in `INCEPTION_API_KEY` (or `API_KEY`) for Mercury and/or AWS credentials for Bedrock
(`AWS_PROFILE` or the standard AWS variables, region `us-east-1`). The app reads settings from
the environment, so load the file into your shell first:

```bash
set -a; source .env; set +a; make sim
```

A demo run costs well under a cent on Mercury and about $0.17 on Bedrock alone. Check Bedrock
access with `uv run python scripts/bedrock_check.py`.

## 3. Kind tier: a real cluster

```bash
make up
```

This creates the kind cluster `incident-agent`, builds the demo app images for your
architecture, and deploys `api`, `redis` and `loadgen` in namespace `demo`. It also installs
metrics-server (for `memory_usage_mb`; `METRICS_SERVER=0` skips it), applies the agent's RBAC
and writes two kubeconfigs: `.kube/admin.kubeconfig` (setup and chaos only) and
`.kube/agent.kubeconfig` (the agent's ServiceAccount, read-mostly, 24 h token). Then:

```bash
make verify-rbac
```

```bash
set -a; source .env; set +a; make kind
```

In another terminal, inject a fault. Each script waits for symptoms, then posts the alert
Alertmanager would send to the running agent:

```bash
make chaos-bad-deploy
```

The other faults are `make chaos-bad-config`, `make chaos-redis-zero` and
`make chaos-injection` (a planted log line; combine it with another fault). Approve the proposed
fix in the console. `make chaos-reset` restores the healthy app (api 1.4.2, redis at 1), `make kubeconfig` renews the
agent token, and `make down` deletes the cluster. Set `COOLDOWN_S=0` to run faults back to
back. Kind specifics: `docs/reference/architecture.md` ("Kind tier"), ADR-021 and ADR-022.
Expected output for each fault: [`docs/LOCAL_SETUP.md`](docs/LOCAL_SETUP.md).

## 4. Tests and checks

```bash
make test
```

```bash
make lint
```

`make test` needs no network and no credentials (536+ tests: store, fold, runtime, policy,
tools, both cluster backends with a fake kubectl, adapters on recorded provider responses, the
API and the full demo story, including a `kill -9` restart). `make lint` runs ruff and the
TypeScript checks.

## 5. Evals

`make eval` (scenario evals with real models, a few cents per run) lands in P4; see
[`docs/PHASES.md`](docs/PHASES.md).

## Layout

```
app/        backend: contracts, store, fold, runtime, agent loop, policy, verify, tools, llm, judge, api
web/        operator console
kind/       cluster config, demo app, manifests, RBAC, metrics-server
chaos/      fault scripts for the kind tier
scripts/    make up/down, verify-rbac, doctor, demo driver, Bedrock check
tests/      pytest suite and fixtures
docs/       scope, phases, decisions, reference, session logs
```
