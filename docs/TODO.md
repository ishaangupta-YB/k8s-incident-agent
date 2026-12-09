# TODO

Tick items as they land. Each item points to its spec. Lanes tick only their own section. Details live in `docs/PHASES.md` and `docs/SCOPE.md`.

## Pre-flight (you)

- [ ] Tools installed: uv, Python 3.12, Node 20+, Docker (6 GB), kind, kubectl, AWS CLI, Claude Code
- [ ] `cleanupPeriodDays: 90` in `~/.claude/settings.json`
- [ ] Bedrock Sonnet 5.5 profile call works; Haiku 5.5 profile ID found and called
- [ ] Mercury 3 tool-call request saved to `tests/fixtures/live/`
- [ ] Mercury Decide four-type request saved to `tests/fixtures/live/`
- [ ] kind create and delete timed
- [ ] Empty public GitHub repo created
- [ ] `docs/TIME_LOG.md` started
- [ ] claude.ai planning chat exported to `docs/ai-log/00-planning.md`

## P0 frame and contracts

- [x] `docs/decisions.md` written by me (5 ADRs). Written by Claude at your request, ADR-001 to ADR-016 (NEEDS_INPUT A4)
- [x] Skeleton: pyproject, Makefile with all targets, `.env.example`, `.gitignore`, `.claude/settings.json`
- [x] `web/` Vite React TS with Tailwind and shadcn
- [x] `app/contracts/events.py`
- [x] `app/contracts/llm.py`
- [x] `app/contracts/tools.py`
- [x] `app/contracts/api.py`
- [x] `tests/fixtures/events/bad_deploy_run.jsonl`
- [x] `tests/test_contracts.py`
- [ ] Tag `p0-contracts`, push

## P1 lane A runtime

- [ ] store: WAL, tables, transactional append, DuplicateEvent, load, events_since
- [ ] store: leases, resource locks, blobs
- [ ] fold: pure reducer for every event type
- [ ] agent/prompts.py byte-stable system prompt
- [ ] agent/loop.py step()
- [ ] agent/context.py minimal with recitation block
- [ ] runtime: drive, reconcile_inflight, recover_on_startup, approval suspension
- [ ] test_fold_matches_snapshot
- [ ] test_crash_mid_mutation_resumes_without_duplicate (deadline 2:30)
- [ ] test_restart_preserves_pending_approval
- [ ] test_conclude_requires_verify
- [ ] test_pause_at_boundary, test_cancel_reports_applied
- [ ] test_expired_lease_redriven, test_one_mutation_per_turn
- [ ] Handoff note

## P1 lane B tools

- [ ] tools/defs.py all tools with schemas and tiers
- [ ] tools/registry.py truncation, provenance, dry_run, inverse
- [ ] SimCluster with bad_deploy_oom, bad_config, redis_zero, image_pull, log_injection, flaky_tools
- [ ] policy.py per SCOPE section 10
- [ ] verify.py three criteria with polling
- [ ] redact.py
- [ ] kind backend stub
- [ ] Policy table tests incl. uncalibrated downgrade and edited args
- [ ] Sim fault tests (right fix passes verify, wrong fix fails)
- [ ] test_truncation_handle, test_redaction, test_notfound_relists
- [ ] Handoff note

## P1 lane C llm

- [ ] llm/translate.py both directions, ID mapping
- [ ] llm/mercury.py
- [ ] llm/bedrock.py
- [ ] llm/scripted.py ScriptedLLM and RecordingLLM
- [ ] llm/pricing.py
- [ ] llm/chain.py retry, dead-mark, circuit breaker, repair retry, failover callback, simulate_outage
- [ ] judge/decide.py, judge/bedrock_judge.py, judge/chain.py
- [ ] test_history_roundtrip_both_adapters
- [ ] test_retry_then_failover, test_dead_provider_failover, test_circuit_breaker, test_all_providers_down_resumable
- [ ] test_invalid_args_repair_then_failover, test_mercury_usage_both_shapes
- [ ] test_decide_parses_all_types, test_bedrock_judge_marks_uncalibrated
- [ ] Handoff note

## P1 lane D web

- [ ] lib/events.ts, lib/fold.ts, lib/stream.ts with MockStream
- [ ] Layout: left panel, timeline, meter and controls, report card
- [ ] Approval card with diff, edit, reject, countdown, support probability
- [ ] Evidence highlights, injection badge, provider badges, failover marker
- [ ] Controls wired (mocked)
- [ ] Runs list and run detail
- [ ] `tsc --noEmit` passes
- [ ] Handoff note

## P2 integration

- [ ] Merge A, B, C, D with `--no-ff`; tests green after each
- [ ] main.py wiring and backend selection
- [ ] api.py all routes, SSE replay and heartbeat
- [ ] Approval expiry task, 409s
- [ ] Alert dedupe and debounce
- [ ] Triage, evidence, injection, evidence_supports, failover events wired
- [ ] Stale approval and self-healed checks
- [ ] FastAPI serves web/dist; single-process `make sim`
- [ ] `scripts/demo_curl.sh`
- [ ] `make record` and `REPLAY=1`
- [ ] P2 tests (SCOPE E2 to E7, E21, E31 to E33)
- [ ] Manual kill -9 with pending approval works

## P3 kind and core

- [ ] demo app image for host arch
- [ ] kind manifests and RBAC
- [ ] `make up` with agent kubeconfig
- [ ] chaos scripts (4)
- [ ] kind backend with server dry-run
- [ ] `make verify-rbac`
- [ ] README quickstart
- [ ] Fresh-clone check
- [ ] Tag `v0.1-core`

## P4 extras

- [ ] Lane E hardening merged
- [ ] Lane F context merged
- [ ] Lane H memory and OTel merged
- [ ] Lane G evals merged; `make eval` results committed
- [ ] Planner default decided from eval numbers and recorded

## P5 ship

- [ ] Review and security review findings handled in transcript
- [ ] README complete
- [ ] AI log exported, redacted, indexed (all worktree paths)
- [ ] Demo video
- [ ] Fresh-clone check, tag `v1.0`, push

## P6 deploy (optional)

- [ ] EC2 with instance role, PUBLIC_DEMO=1, Caddy with basic auth
- [ ] Billing alarm
- [ ] Teardown date noted
