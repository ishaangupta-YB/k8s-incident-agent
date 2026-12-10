# TODO

Tick items as they land. Each item points to its spec. Lanes tick only their own section. Details live in `docs/PHASES.md` and `docs/SCOPE.md`.

## Pre-flight (you)

- [ ] Tools installed: uv, Python 3.12, Node 20+, Docker (6 GB), kind, kubectl, AWS CLI, Claude Code
- [ ] `cleanupPeriodDays: 90` in `~/.claude/settings.json`
- [x] Bedrock profile calls work: Sonnet 4.6 and Haiku 4.5 are the defaults (5.5 is AccessDenied on this account; ADR-020, `scripts/bedrock_check.py`)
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

- [x] store: WAL, tables, transactional append, DuplicateEvent, load, events_since
- [x] store: leases, resource locks, blobs
- [x] fold: pure reducer for every event type
- [x] agent/prompts.py byte-stable system prompt
- [x] agent/loop.py step()
- [x] agent/context.py minimal with recitation block
- [x] runtime: drive, reconcile_inflight, recover_on_startup, approval suspension
- [x] test_fold_matches_snapshot
- [x] test_crash_mid_mutation_resumes_without_duplicate (deadline 2:30)
- [x] test_restart_preserves_pending_approval
- [x] test_conclude_requires_verify
- [x] test_pause_at_boundary, test_cancel_reports_applied
- [x] test_expired_lease_redriven, test_one_mutation_per_turn
- [x] Handoff note

## P1 lane B tools

- [x] tools/defs.py all tools with schemas and tiers
- [x] tools/registry.py truncation, provenance, dry_run, inverse
- [x] SimCluster with bad_deploy_oom, bad_config, redis_zero, image_pull, log_injection, flaky_tools
- [x] policy.py per SCOPE section 10
- [x] verify.py three criteria with polling
- [x] redact.py
- [x] kind backend stub
- [x] Policy table tests incl. uncalibrated downgrade and edited args
- [x] Sim fault tests (right fix passes verify, wrong fix fails)
- [x] test_truncation_handle, test_redaction, test_notfound_relists
- [x] Handoff note

## P1 lane C llm

- [x] llm/translate.py both directions, ID mapping
- [x] llm/mercury.py
- [x] llm/bedrock.py
- [x] llm/scripted.py ScriptedLLM and RecordingLLM
- [x] llm/pricing.py
- [x] llm/chain.py retry, dead-mark, circuit breaker, repair retry, failover callback, simulate_outage
- [x] judge/decide.py, judge/bedrock_judge.py, judge/chain.py
- [x] test_history_roundtrip_both_adapters
- [x] test_retry_then_failover, test_dead_provider_failover, test_circuit_breaker, test_all_providers_down_resumable
- [x] test_invalid_args_repair_then_failover, test_mercury_usage_both_shapes
- [x] test_decide_parses_all_types, test_bedrock_judge_marks_uncalibrated
- [x] Handoff note

## P1 lane D web

- [x] lib/events.ts, lib/fold.ts, lib/stream.ts with MockStream
- [x] Layout: left panel, timeline, meter and controls, report card
- [x] Approval card with diff, edit, reject, countdown, support probability
- [x] Evidence highlights, injection badge, provider badges, failover marker
- [x] Controls wired (mocked)
- [x] Runs list and run detail
- [x] `tsc --noEmit` passes
- [x] Handoff note

## P2 integration

- [x] Merge A, B, C, D with `--no-ff`; tests green after each
- [x] main.py wiring and backend selection
- [x] api.py all routes, SSE replay and heartbeat
- [x] Approval expiry task, 409s
- [x] Alert dedupe and debounce
- [x] Triage, evidence, injection, evidence_supports, failover events wired
- [x] Stale approval and self-healed checks
- [x] FastAPI serves web/dist; single-process `make sim`
- [x] `scripts/demo_curl.sh`
- [x] `make record` and `REPLAY=1`
- [x] P2 tests (SCOPE E2 to E7, E21, E31 to E33)
- [x] Manual kill -9 with pending approval works

## P3 kind and core

- [x] demo app image for host arch
- [x] kind manifests and RBAC
- [x] `make up` with agent kubeconfig
- [x] chaos scripts (4)
- [x] kind backend with server dry-run
- [x] `make verify-rbac`
- [x] README quickstart
- [x] Fresh-clone check
- [x] Tag `v0.1-core` (published by the author, NEEDS_INPUT F8)

## Post-P3 follow-ups

- [x] F6: keep the kind Role narrow (no `deployments/scale`)
- [x] F7: metrics-server on kind, `memory_usage_mb` from `metrics.k8s.io` (ADR-022)
- [x] `make verify-rbac` covers pod metrics (allowed in `demo`; node metrics and other
  namespaces denied)
- [x] `make chaos-reset` really restores the healthy app (replaces the Deployments)
- [x] Mac portability: no `sha256sum`/`base64 -d`, Python 3.9 and bash 3.2 safe scripts
- [x] `make doctor` prerequisite check
- [x] `docs/LOCAL_SETUP.md`: macOS setup and manual test runbook

## P4 extras

- [x] Lane E hardening merged
- [x] Lane F context merged
- [x] Lane H memory and OTel merged
- [x] Lane G evals merged; `make eval` results committed (`evals/results/2026-12-10-final`)
- [x] Planner default decided from eval numbers and recorded (Mercury-first stays, ADR-030, README)

## P5 ship

- [x] Review and security review findings handled in transcript (9 review findings and 1 security finding fixed: `9435f77`, `2da915b`; ai-log 05)
- [ ] README complete. Every section is written; the author's own-voice rewrite and the time log are left (NEEDS_INPUT G6)
- [ ] AI log exported, redacted, indexed (all worktree paths). Curated logs 01 to 05, `INDEX.md` and the redaction grep are done; raw exports and `00-planning.md` wait on the author (NEEDS_INPUT G7)
- [x] Demo video (`docs/media/demo.gif` and `demo.webm`, replay, walkthrough steps 2 to 7; the live injection and kind steps are not recorded)
- [ ] Fresh-clone check, tag `v1.0`, push. The fresh-clone check passed on 2026-12-10 (`uv sync`, `make test` 595, `make lint`, `REPLAY=1 make sim`, `make demo` resolved; no kind tools in that container). `main` was pushed on 2026-12-10 (`cbd9841`); the `v1.0` tag waits on NEEDS_INPUT G8

## P6 deploy (optional)

- [ ] EC2 with instance role, PUBLIC_DEMO=1, Caddy with basic auth
- [ ] Billing alarm
- [ ] Teardown date noted
