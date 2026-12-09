# Testing

`make test` runs `pytest -q` with no network and no credentials. `make lint` runs ruff check,
ruff format --check and `tsc --noEmit` in `web/`.

## Layout

| Path | What it checks |
|---|---|
| `tests/test_contracts.py` | Contract completeness against SCOPE §8 and §10 (parsed from the doc), payload round-trips, envelope and shape rules, LLM and judge types, tool arg schemas, RunState, API models, import hygiene, and the fixture runs (story coverage, lifecycle, idem keys, evidence offsets, cited seqs, reasoning parts, Bedrock cost arithmetic) |
| `tests/test_config_ids.py` | Chain spec parsing, settings defaults, replay flag, secrets not in repr, ULIDs, tool call ID format, clock |
| `tests/fixtures/events/build_fixtures.py` | Writes the fixture runs. Every event goes through the contracts, so a broken fixture cannot be written |
| `tests/fixtures/events/*.jsonl` | `bad_deploy_run.jsonl` (100 events, SCOPE §3 demo) and `injection_run.jsonl` (demo step 8). Lane A folds them, lane D renders them (`VITE_MOCK=1`) |
| `tests/test_api.py` | Every P2 route through ASGI (no network): dedupe, debounce, cooldown, manual start, 409s, expiry, steer, mode switch, controls, outage, blob scope; `test_sse_replay` runs a real uvicorn |
| `tests/test_integration.py` | Real store, SimCluster, registry, policy, verifier and loop: the demo story with the demo script and with the recording, recording fallback, E5 stale, E6 self-healed, E21 dead provider, and `test_kill9_pending_approval` (subprocess server, SIGKILL, restart) |
| `tests/p2_helpers.py` | `services_for(tmp_path, **env)` (replay, tmp DB and sim state, no debounce), `api_client`, `wait_until`, `start_demo_run` |
| `tests/fixtures/replay/bad_deploy.jsonl` | `make record` output: a live Mercury run of the demo (planner and judge calls). `REPLAY=1` serves it; no credentials (checked) |
| `tests/test_kind.py` | `KindBackend` against `FakeKubectl`: every read, mutations as atomic JSON patches with the idem key, idempotent replay, stale generation, server dry run and diffs, snapshot, `check` (current revision only, controller settled), `error_rate` from access logs, `memory_usage_mb` from metrics-server (the raw URL, mean and per-pod values, `no sample` pods, no metrics API, RBAC refusal, API down), reconcile via `actions.landed` |
| `tests/test_kubectl.py` | The kubectl runner: argv shape (agent kubeconfig, request timeout), error classification table, timeouts, missing binary, bad JSON, `create_subprocess_exec` without `KUBECONFIG`, and no shell anywhere in the kind modules |
| `tests/test_kind_wiring.py` | `BACKEND=kind` in `build_services` (and the missing-kubeconfig error), the registry boundary over kind logs (untrusted, redacted, NotFound retryable), and that the demo app's own log lines parse as traffic |
| `tests/fakes/kubectl.py`, `tests/fixtures/kind/*.json` | `FakeKubectl` (in-memory objects, RFC 6902 patches, dry run, `get --raw` for pod metrics, canned errors) over JSON captured from the live kind cluster in the bad-deploy state (`managedFields` removed). `bad_deploy_pod_metrics.json` is a live PodMetricsList with pod names mapped to the fixture pods and one sample added for a 2.0.0 pod; the other 2.0.0 pod has none, as when it crashes faster than the 15 s scrape |
| `tests/fixtures/live/` | Real provider responses recorded on 2026-12-09 (Mercury chat, Decide). Adapter tests replay them. No credentials (a test checks) |

## Rules

- Regenerate the JSONL after changing the builder:
  `uv run python -m tests.fixtures.events.build_fixtures`. `test_fixture_builder_is_in_sync_with_the_jsonl` fails otherwise.
- Write a failing test first for any change in `store`, `fold`, `runtime`, `policy`, `verify`,
  `llm/chain` (CLAUDE.md).
- Tests never call real providers. Live recordings are made by hand or by `make record` and
  committed under `tests/fixtures/live/` with secrets removed.
- Use `ScriptedLLM` and fake judges for loop tests, the `SimCluster` with a fixed seed for tool
  tests, `FakeKubectl` for kind backend tests (no test needs a cluster; `make verify-rbac` and the
  chaos runs are the live checks), and in-memory SQLite (`:memory:` or `tmp_path`) for store tests.
- Each SCOPE §15 edge case names its test (for example `test_unknown_tool_denied`). Keep those
  names so the table stays a checklist.
- Re-record the replay fixture with `make record` (needs `API_KEY` or `INCEPTION_API_KEY`;
  Bedrock is the fallback). Then run `make test`: both demo story tests must pass on it.
