# AI session 04: after `v0.1-core`: tag docs, F6, F7 metrics-server, Mac runbook

- **Date:** 2026-12-09 (UTC)
- **Tool:** Claude Code (cloud session), the same session as 02 and 03 (continued after context
  summaries), no subagents
- **Branch:** `claude/cool-newton-aogeb7`, after the P3 merge `e4b5e14`
- **Raw transcript:** export it from the session at P5 (PHASES P5 task 3). This file is the
  curated index.

## The author's brief (summary)

1. The author published the annotated `v0.1-core` tag from a local clone (`e4b5e14`). Update the
   docs and resolve the tag note. Do not touch the tag or runtime code for that part.
2. F6: keep the kind RBAC narrow, break nothing, and say if the author must set anything up.
3. F7: add metrics-server wherever it is needed, without mistakes.
4. Set up and test everything locally on a MacBook Pro (Apple Silicon, 24 GB): setup,
   credentials, how to start it, what to type and what to expect.
5. Keep README, TODO and the other docs accurate (`/engineering:documentation`).

## What happened, in order

| # | Step | Evidence |
|---|---|---|
| 1 | Tag docs: PHASES task 9, ai-log 03 step 14 and NEEDS_INPUT F8 now record the published tag (`c8d4ce6` → `e4b5e14`). The local tag ref was aligned to the published one with a fetch. Nothing was pushed or re-tagged. | commit `ad30cfa` |
| 2 | metrics-server v0.9.1 vendored unchanged (sha256 recorded). A kustomize patch adds `--kubelet-insecure-tls` for kind only. `make up` loads the image and installs it. The Role gains `metrics.k8s.io` pods get and list in `demo`. | `kind/metrics-server/`, `kind/rbac.yaml` |
| 3 | On a fresh cluster the APIService stayed `FailedDiscoveryCheck ... 403`. Wrong first guess: proxy variables. The API server had none, and stripping them from `kind create cluster` changed nothing (reverted). Evidence that settled it: (a) curl to the Service with the front-proxy cert got 200; (b) metrics-server's request log (`--v=6`) never saw the discovery probes; (c) conntrack showed the API server's connection to the Service IP with no DNAT. So the connection left the node before kube-proxy had programmed the new Service, the sandbox egress proxy answered 403, and HTTP/2 kept reusing that connection. A metrics-server restart did not help; an API server restart did. Fix: install in two stages, the APIService only after the EndpointSlice is ready. A fresh `make up` then passed first time, and a re-run is idempotent (`kubectl diff` empty). | ADR-022, `scripts/kind-up.sh` |
| 4 | `memory_usage_mb` test first: 7 new tests, the fake serves `get --raw`, and a fixture comes from a live PodMetricsList. Then the implementation in `kind_metrics.py` (`kind.py` stays under 400 lines). | `tests/test_kind.py` |
| 5 | Live during bad-deploy, the crash-looping 2.0.0 pods never got a metrics sample (OOMKilled faster than the 15 s scrape), so a silent mean of the healthy pods would mislead. Added a test, then the output lists every pod, with `no sample` where there is none. | live output in the session |
| 6 | `make verify-rbac`: 47 rows (pod metrics allowed in `demo`; node metrics and `kube-system` denied) plus a real metrics read as the agent. Passes. | `scripts/verify-rbac.sh` |
| 7 | Found a pre-existing bug: `make chaos-reset` (`kubectl apply`) kept the `ALLOC_MB=256` that bad-deploy had added with a strategic patch, so the "healthy" 1.4.2 pods were OOMKilled. The reset now applies, then replaces each Deployment. Every fault was run with a reset after it, and the app came back healthy each time. | `chaos/reset.sh` |
| 8 | Mac portability: `sha256sum` and `base64 -d` were replaced with python3, and `datetime.UTC` with `timezone.utc` (macOS python3 is 3.9). Every script passes `bash -n` under bash 3.2 (the `bash:3.2` image), and the helpers were run under Python 3.9. Added `make doctor` (tools, Docker memory, credential variable names only). | `scripts/doctor.sh` |
| 9 | Live end to end on kind with `make kind` and `make chaos-bad-deploy`. There was no Mercury key in this shell, so it failed over to Bedrock. The agent called `memory_usage_mb`, proposed `rollout_undo`, verify passed, and the run resolved. The server log had no errors. | run `run_01M9DMAYMXR94WQNHR665HSQAJ` (scratch DB) |
| 10 | Replay check for the runbook: `REPLAY=1 make sim` and `make demo` resolved in 2 s. Its output is quoted in the runbook. | `docs/LOCAL_SETUP.md` |
| 11 | Docs: ADR-022; SCOPE tool table and RBAC paragraph; the architecture "Kind tier"; the testing reference; NEEDS_INPUT F6 and F7 resolved; TODO "Post-P3 follow-ups"; the PHASES follow-up note; README; docs map; `docs/LOCAL_SETUP.md`. Runbook claims were checked against the code (cooldown 300 s, debounce 30 s, result strings, console controls), and three wrong first drafts were fixed. | the files |

## Prompts and steering that mattered

- "make no mistakes" on F7: every metrics-server claim was checked on a fresh cluster.
  Re-runs alone were not enough; the 403 only showed on a fresh cluster.
- "don't break anything anywhere": the full test suite, lint, a fresh `make up`,
  `make verify-rbac`, all four chaos faults with reset, and one live agent run on kind.

## What the author may need to do

Nothing for F6 or F7. On the Mac:
- Install the prerequisites in `docs/LOCAL_SETUP.md` §0.
- Give Docker Desktop 6 to 8 GB of memory.
- Put credentials in `.env`.
- For Bedrock, the IAM identity needs `bedrock:InvokeModel` on the two `global.` inference
  profiles and their models, with model access enabled in `us-east-1`.
