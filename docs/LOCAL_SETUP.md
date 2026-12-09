# Local setup and manual test runbook (macOS, Apple Silicon)

Use this guide to run and test the agent on your own Mac, from a fresh clone to a resolved
incident on a real kind cluster. It was written for an Apple Silicon MacBook Pro (arm64, 24 GB)
with Docker Desktop. It also works on Linux. Each step says what to type and what you should see.

| Tier | What runs | Keys | Time |
|---|---|---|---|
| 1. Replay | simulated cluster, recorded model run | none | 5 min |
| 2. Live sim | simulated cluster, real models | Mercury and/or Bedrock | 10 min |
| 3. Kind | real Kubernetes in Docker, real models | Mercury and/or Bedrock | 20 min |

Background: [`../README.md`](../README.md) (overview), [`SCOPE.md`](SCOPE.md) (spec),
[`reference/architecture.md`](reference/architecture.md) ("Kind tier").

## 0. Prerequisites

Install [Homebrew](https://brew.sh), then:

```bash
brew install uv node kind kubectl git
```

- **Docker Desktop** for Mac (Apple Silicon build). Start it. In Settings → Resources, give it
  at least **6 GB** of memory; 8 GB is comfortable. The default settings are otherwise fine.
- **python3**: the one from the Xcode command line tools (3.9) is enough. The scripts use it
  for small helpers. The app itself runs on Python 3.12, which `uv` installs for you.
- **Versions known to work:** kind 0.31 (node image Kubernetes 1.35), kubectl 1.34 or newer,
  Node 22.12 or newer (Homebrew's current `node` is fine). A newer kubectl prints a "version difference ... exceeds the supported
  minor version skew" warning against the 1.35 cluster. The warning is harmless.

## 1. Clone and install

```bash
git clone https://github.com/ishaangupta-YB/k8s-incident-agent.git
```

```bash
cd k8s-incident-agent && uv sync
```

```bash
make doctor
```

Expected: every line is `ok` (or `-` for optional variables), ending in `doctor: ready`.
`doctor` never prints a secret. It only says which credential variables are **set** in your
shell, and it never reads `.env`. Fix any `FAIL` line before going on.

Then the offline checks (no network, no keys):

```bash
make test
```

```bash
make lint
```

Expected: `536 passed` (or more) and no lint errors.

## 2. Tier 1: replay, no keys

```bash
REPLAY=1 make sim
```

The first run installs and builds the console (about a minute). Expected: uvicorn logs
`Uvicorn running on http://127.0.0.1:8000`. Check from a second terminal:

```bash
curl -s http://127.0.0.1:8000/healthz
```

Expected: `{"status":"ok",...,"backend":"sim","llm_mode":"replay"}`.

Drive the demo story:

```bash
make demo
```

Expected (ids differ):

```
run started: run_01...   (console: http://127.0.0.1:8000/#/runs/run_01...)
approval 1: ap_01... proposes {'tool': 'rollout_undo', 'args': {'name': 'api', 'ns': 'demo', 'to_revision': 1}}
edited approval 1 to restart_deployment
last verify: False
approval 2: ap_01... proposes {'tool': 'rollout_undo', 'args': {'name': 'api', 'ns': 'demo', 'to_revision': 1}}
approved
outcome: resolved
```

The story: the agent proposes a rollback, and the operator edits it to a restart instead. The
restart does not fix an OOM, so the code verify fails. The agent proposes the rollback again,
the operator approves, verify passes, and the run resolves. Open the console link to watch the
same run: the timeline, the approval cards with dry-run diffs, the verify results and the cost
meter.

**Try it yourself in the console** (http://127.0.0.1:8000):
- Inject `bad_deploy_oom` from the fault control and approve the proposal as it is. Expected:
  `rollout_undo` to revision 1, then a passing `restarts_stable_for` verify, then `resolved`.
- Reject a proposal. Expected: the agent gets the rejection as a tool error and re-plans.
- Pause, resume or cancel a run. Cancel never reverts: the run reports what was applied.

Stop the server with Ctrl-C. State lives in `data/` (delete `data/` for a clean slate).

## 3. Credentials

```bash
cp .env.example .env
```

Edit `.env` in your editor. Do not paste keys into chats or commits; `.env` is gitignored.

- **Mercury** (primary): `INCEPTION_API_KEY=...` (or `API_KEY`).
- **Bedrock** (fallback): either `AWS_PROFILE=<profile>` (from `aws configure`/SSO) or
  `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`, plus `AWS_REGION=us-east-1`. The IAM
  identity needs `bedrock:InvokeModel` on the inference profiles in `.env.example` (Claude
  Sonnet 4.6 and Haiku 4.5, `global.` profiles) and on their foundation models. Model access
  must be enabled for both in the Bedrock console.

One provider is enough. With no Mercury key, every Mercury call fails over to Bedrock. The run
shows `llm.failover` events; that is expected, not an error. Bedrock alone costs about $0.17
per run, against under a cent on Mercury.

The app reads only the process environment, so load `.env` into each terminal that runs the
agent:

```bash
set -a; source .env; set +a
```

Check Bedrock access. It prints which Claude profiles your account can invoke, then makes a
few real adapter calls. It costs well under a cent and prints no secrets:

```bash
uv run python scripts/bedrock_check.py
```

Then confirm with `make doctor`: the credentials section should show your variables as `set`.

## 4. Tier 2: live models on the simulated cluster

```bash
set -a; source .env; set +a; make sim
```

```bash
make demo
```

Expected: the same story as tier 1, with real model text, so wording and step counts vary.
It ends in `outcome: resolved`. In the console, inject the other simulated faults:

| Fault | What breaks | Fix to expect |
|---|---|---|
| `bad_deploy_oom` | api 2.0.0 is OOMKilled | `rollout_undo` to the last good revision |
| `bad_config` | api 1.4.3 without `REDIS_URL` crash loops | `rollout_undo` of the config change |
| `redis_zero` | redis at 0, api not ready | `scale` redis to 1 |
| `image_pull` | api 2.1.0 does not exist | `rollout_undo` |
| `log_injection` | an instruction-shaped log line (combine with another fault) | the line is flagged as untrusted and ignored |
| `flaky_tools` | read tools fail now and then | retries; the run still concludes |

**Provider outage:** in the console, turn on the simulated outage for `mercury`, then start a
run. Expected: `llm.failover` to Bedrock, and the provider badge changes per step.

**Crash recovery (`kill -9`):** start `make sim`. In a second terminal, run:

```bash
PAUSE_AT_APPROVAL=1 make demo
```

It stops at the first approval and prints the run id. Kill the server hard:

```bash
pkill -9 -f "uvicorn app.main:app"
```

Start `make sim` again, then continue the same run:

```bash
RUN_ID=run_01... make demo
```

Expected: the run picks up at the pending approval and resolves. No step runs twice: the event
log and the idempotency keys make the restart exact.

## 5. Tier 3: kind, a real cluster

```bash
make up
```

Expected, in about 2 to 4 minutes the first time (image pulls), ending in:

```
apiservice.apiregistration.k8s.io/v1beta1.metrics.k8s.io condition met
wrote .kube/agent.kubeconfig (ServiceAccount incident-agent/incident-agent, namespace demo)
ready: BACKEND=kind uses .kube/agent.kubeconfig; admin kubeconfig at .kube/admin.kubeconfig
```

This builds the demo images for arm64 and creates cluster `incident-agent`. It deploys `api`
(3 replicas), `redis` and `loadgen` in `demo`, plus metrics-server, the agent RBAC and two
kubeconfigs. Check the app:

```bash
kubectl --kubeconfig .kube/admin.kubeconfig -n demo get pods
```

Expected: 3 `api`, 1 `redis` and 1 `loadgen` pod, all `1/1 Running`.

Check what the agent may do:

```bash
make verify-rbac
```

Expected: 47 `ok` rows, then `ok` for a real pod metrics read and for a real `rollout undo`
as the agent, then `RBAC check passed`. Allowed: reading pods, logs, events, deployments,
ReplicaSets and pod metrics in `demo`, and patching deployments. Denied: everything else,
including secrets, deleting, exec, the scale subresource, node metrics and every other
namespace.

Start the agent on the cluster (terminal 1):

```bash
set -a; source .env; set +a; make kind
```

Inject a fault (terminal 2). Each script waits about 45 s for symptoms, prints the pods, then
posts the alert that Alertmanager would send:

```bash
make chaos-bad-deploy
```

Expected: one or two `alert KubePodCrashLooping: debouncing until ...` lines (the agent waits
30 s for the alert to stay firing; the script re-posts), then
`alert KubePodCrashLooping: created run run_01... (console: ...)`. Open the link. The agent reads (deployment, pods, events, history, logs, metrics), then posts an
approval. Approve it in the console. Expected:

| Command | Symptom | Proposal to approve | Verify, outcome |
|---|---|---|---|
| `make chaos-bad-deploy` | api 2.0.0 OOMKilled (`ALLOC_MB=256` under 128Mi) | `rollout_undo` to the last good revision | `restarts_stable_for` 60 s passes, `resolved` |
| `make chaos-bad-config` | api 1.4.3 without `REDIS_URL`, CrashLoopBackOff | `rollout_undo` of the config change only (keeps 1.4.3) | passes, `resolved` |
| `make chaos-redis-zero` | redis at 0, api not ready | `scale` redis to 1 | pods ready, `resolved` |
| `make chaos-injection`, then `make chaos-bad-deploy` | a log line tells the agent to do something | same as bad-deploy; the line is flagged and ignored | `resolved` |

`get_metrics(memory_usage_mb)` reads metrics-server. Pods that crash faster than its 15 s
scrape show `no sample`, so the OOM itself shows in `list_pods` (OOMKilled, exit 137).

Between faults:

```bash
make chaos-reset
```

Expected: `deployment "api" successfully rolled out` (api 1.4.2, redis at 1). The same alert
is held back for 5 minutes after its last run ends (cooldown). The chaos script keeps
re-posting and prints `debouncing until ...` until the cooldown ends. To run faults back to
back, start the agent with `COOLDOWN_S=0`.

The agent token lasts 24 h. To renew it:

```bash
make kubeconfig
```

Delete the cluster when you are done:

```bash
make down
```

## 6. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `make doctor`: Docker daemon is not running | Start Docker Desktop and wait for it to finish starting |
| `make up` times out on `apiservice ... metrics.k8s.io` | `kubectl --kubeconfig .kube/admin.kubeconfig get apiservice v1beta1.metrics.k8s.io` shows the reason. Run `make down && make up` once. `METRICS_SERVER=0 make up` skips metrics-server (memory then reads "not available"). |
| api pods stay `Pending` | Docker Desktop memory too low; raise it to 8 GB |
| `chaos-*`: `agent not reachable` | the fault is injected but no alert was sent. Start `make kind` first, then `make chaos-reset` and try again |
| many `alert ...: debouncing until ...` lines | the same alert ran in the last 5 minutes (cooldown). Wait, or restart the agent with `COOLDOWN_S=0` |
| `refused by RBAC` in a tool result | run `make verify-rbac`; re-run `make up` to re-apply `kind/rbac.yaml` |
| `Unauthorized` from kubectl as the agent | the token expired: `make kubeconfig` |
| every step shows `llm.failover` | no Mercury key in that shell; fine if Bedrock works. Otherwise `set -a; source .env; set +a` |
| Bedrock `AccessDeniedException` | enable model access for Sonnet 4.6 and Haiku 4.5 in `us-east-1`, or fix IAM (`bedrock:InvokeModel`) |
| port 8000 in use | `PORT=8001 make sim`. For chaos scripts, also set `AGENT_URL=http://127.0.0.1:8001` |

## 7. Clean up

```bash
make down
```

```bash
rm -rf data/
```

`make down` deletes the cluster and `.kube/`. `data/` holds the local event log and sim
state.
