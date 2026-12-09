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
| `tests/fixtures/live/` | Real provider responses recorded on 2026-12-09 (Mercury chat, Decide). Adapter tests replay them. No credentials (a test checks) |

## Rules

- Regenerate the JSONL after changing the builder:
  `uv run python -m tests.fixtures.events.build_fixtures`. `test_fixture_builder_is_in_sync_with_the_jsonl` fails otherwise.
- Write a failing test first for any change in `store`, `fold`, `runtime`, `policy`, `verify`,
  `llm/chain` (CLAUDE.md).
- Tests never call real providers. Live recordings are made by hand or by `make record` and
  committed under `tests/fixtures/live/` with secrets removed.
- Use `ScriptedLLM` and fake judges for loop tests, the `SimCluster` with a fixed seed for tool
  tests, and in-memory SQLite (`:memory:` or `tmp_path`) for store tests.
- Each SCOPE §15 edge case names its test (for example `test_unknown_tool_denied`). Keep those
  names so the table stays a checklist.
