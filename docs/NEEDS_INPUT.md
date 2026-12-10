# Needs your input

Items that need a decision or a credential from you. Nothing here blocked the overnight run:
each item records what was done in the meantime. Newest items are at the bottom of each section. Tick or reply inline.

## A. Review requests (you asked to see these before they freeze)

- [ ] **A1. RunState fields.** Full list in `docs/phases/p0-contracts/PLAN.md` ("RunState") and
  `docs/reference/run-state.md`. The contracts were frozen with them because the run could not
  pause. If you want a field added or renamed, it is one contract-change commit and the lanes
  rebase (CLAUDE.md "Contract changes").
- [ ] **A2. LLM canonical types.** See `docs/reference/llm-contracts.md`. Two deliberate
  deviations from the PHASES sketch need your OK: (1) `Message.role` has no `system`
  (ADR-006a); (2) failovers travel on `LLMResponse.failovers` instead of an `on_failover`
  callback (ADR-006b). `Usage` field names are `input_tokens`/`output_tokens`/... instead of
  `input`/`output`.
- [ ] **A3. Three added events** (`run.phase_changed`, `run.mode_changed`,
  `run.control_requested`, ADR-008) and one added route (`POST /api/runs/{id}/memory/promote`).
  SCOPE §8 and §9 were updated to match.
- [ ] **A5. Contract changes from the P0 review** (`docs/phases/p0-contracts/REVIEW.md`, before
  the freeze): `ReasoningPart` and ordered `parts` on responses and `llm.called` (ADR-013); the
  per-step recitation stored in history (ADR-016); `waiting_s`/`waiting_since` and wait time
  excluded from the wall-clock budget (ADR-014); policy gets `dry_run` and `has_inverse`, and the
  operator approves `resolved_args` (ADR-015); unknown tools are denied by policy and not repaired
  by the chain (ADR-011); blobs are read through the run (ADR-012). SCOPE was edited in the same
  commit: §9 blob route, §11 invalid-tool row, §12 recitation note, §13 wall clock.
- [ ] **A4. `docs/decisions.md` was written by Claude**, not by you as PHASES P0 task 1 says. You
  asked for this in the overnight brief. A reviewer reading the AI log will see that. You may
  want to rewrite ADR-001 to ADR-005 in your own voice before shipping (PHASES P5 says the
  design decisions are yours).

## B. Process deviations taken overnight

- [ ] **B1. Commits and pushes. ACTION NEEDED: nothing is pushed yet.** CLAUDE.md says
  "propose a commit message and wait for approval; do not push." The overnight brief said not
  to stop, so commits were made locally with the PHASES messages and trailers, on the session
  branch `claude/blissful-hypatia-k3nzuz`, with tags `p0-contracts` and `p1-start`. The push to
  the session branch was **refused by the session's permission check** (consistent with "do not
  push"). It was not retried another way. The cloud container is ephemeral, so please push (or
  approve a push) soon:
  `git push -u origin claude/blissful-hypatia-k3nzuz && git push origin p0-contracts p1-start`.
  `main` was not touched.
- [ ] **B2. Lane branches.** P1 lanes ran as parallel agents on local `lane/*` branches in
  worktrees. Only the session branch can be pushed, so each lane was merged into it with
  `--no-ff`, which keeps every lane commit. That is P2 task 1 (merge) done early for
  preservation only. No P2 wiring was started. Contract change requests and shared-file requests
  from the handoffs are still open for your P2 decision (PROMPTS "P2 Step 1").
- [x] **B3. Tags.** `p0-contracts` (contracts commit) and `p1-start` (P1 briefs commit, where
  lanes branch) exist locally only. See B1. **RESOLVED 2026-12-09: the author pushed both annotated tags from a local clone; `git ls-remote --tags origin` shows `p0-contracts` -> `8c1f5ba74a33b2894d859412afee58dafc70735b` and `p1-start` -> `e9efbc4fb53bc3feb5246f4429bd6bf38f26e542`, the original commits (see F3).**
- [ ] **B5. The `.env` read-deny rule also blocks `.env.example`.** `Read(./.env.*)` matches it.
  If you want sessions to maintain `.env.example`, add an allow rule for it, or narrow the deny
  to `./.env` and `./.env.local`-style names.
- [ ] **B4. `TODO.md` location.** CLAUDE.md says `TODO.md` at the root, but the file lives at
  `docs/TODO.md` (your "restructured" commit). It was left there and is ticked there. Say if you
  want it moved.

## C. Credentials and verifications (pre-flight items)

- [x] **C1. AWS Bedrock.** **RESOLVED 2026-12-09 with F1 (ADR-020).** Original note: not touched, as you asked. The Claude docs model table (checked
  2026-12-09) lists `global.anthropic.claude-sonnet-5-5` and `global.anthropic.claude-haiku-5-5`
  for `bedrock-runtime`. `app/config.py` uses both. **`.env.example` still has a
  `<verified haiku 5.5 profile id>` placeholder**: the permission rule `Read(./.env.*)` in
  `.claude/settings.json` also matches `.env.example`, so it was not edited (see B5). Still to do
  live: confirm both profiles are enabled for your account and region. Run the PHASES pre-flight `aws bedrock list-inference-profiles` and
  `converse` calls, then record live Bedrock responses in `tests/fixtures/live/`.
- [x] **C2. Mercury key.** The `API_KEY` in the session env works for `mercury-3` and
  `mercury-decide`. Live fixtures were recorded (see `tests/fixtures/live/README.md`). The app
  reads `INCEPTION_API_KEY`. Set it to the same value in your `.env`.
- [ ] **C3. kind timing.** Docker exists in this container but kind was not measured (P3
  item).
- [ ] **C4. Pre-flight items only you can do:** `cleanupPeriodDays: 90`, the public GitHub repo,
  `docs/TIME_LOG.md`, the claude.ai planning chat export to `docs/ai-log/00-planning.md`.

## D. Facts learned overnight that may change your plan

- **D1. The Mercury API ends 2026-12-28** (19 days from the run date), per Inception's
  wind-down page. The fallback design already covers this, but evals comparing Mercury and
  Bedrock (P4 lane G) must run before that date.
- **D2. Mercury Decide quirks** (ADR-010): extract needs `source` for object state, and mixing
  extract with other question types timed out with 504 three times in a row. The PHASES pre-flight curl as
  written returns 422.
- **D3. Mercury returns an undocumented `reasoning_details` (encrypted) field.** A follow-up turn
  without it was accepted, and our own tool call IDs were accepted as provider IDs (also a
  38-character one, `mercury_chat_long_tool_call_id.json`). The adapter keeps the field as a
  `ReasoningPart` in `parts` but does not send it back. If multi-turn quality on Mercury looks
  poor in evals, sending it back is the first thing to try (verify that Mercury accepts it).
- **D4. The Mercury reasoning effort default is documented inconsistently** (schema says medium, guide
  says low). The chain always sends it explicitly.

- **D5. Bedrock client.** CLAUDE.md names `anthropic.AsyncAnthropicBedrock` (the `bedrock-runtime`
  endpoint, `global.`-prefixed IDs). Anthropic's docs now recommend `AnthropicBedrockMantle`
  (the `bedrock-mantle` endpoint, `anthropic.`-prefixed IDs) for models it serves, and both 5.5
  models are on both. The plan was followed as written. Switching later only changes
  `app/llm/bedrock.py` and the chain spec strings.
- **D6. Bedrock prices.** Pricing uses Anthropic list prices (Sonnet 5.5 $2/$10, Haiku 5.5
  $0.10/$0.50). Bedrock bills its own partner rates (`global.` has no premium, `us.` +10%).
  Check the AWS pricing page before quoting cost numbers in the README. **Update 2026-12-09:**
  the defaults are now Sonnet 4.6 ($3/$15) and Haiku 4.5 ($1/$5), with Opus 4.6 and 4.5 at
  $5/$25, all Anthropic list prices. The agent's IAM user cannot call the AWS Price List API
  (correct least privilege), so this still needs a look at the Bedrock pricing page. Still open.
- **D7. Preserved thinking on Bedrock.** Claude 5.5 checks that earlier messages are unchanged
  when thinking blocks are replayed. Accounts first used on Bedrock after 2026-08-31 get a 400 on a
  mismatch. ADR-013 and ADR-016 make history append-only and strip blocks at compaction. The
  first live Bedrock run should confirm there are no 400s on multi-step runs. **Checked
  2026-12-09 on Sonnet 4.6:** an 8-step Bedrock-only run and a failover run resent every thinking
  block (35 in the recording) with no 400 and no strip-and-retry (`bedrock_strip_reasoning_retry`
  never logged). 5.x is still unverified (no access).
- **D8. Refusals.** Claude can stop with `stop_reason: "refusal"`. SCOPE §11 does not list it. The
  lane C brief classifies it as `bad_request` (next provider once). Say if you want a different rule.

## E. Phase 1 is paused (read first)

- **E1. All four P1 lane agents stopped on 2026-12-09 at the weekly usage limit** (HTTP 429,
  resets Dec 13 05:00 UTC). P1 is about half done and nothing is merged. Status per lane, and
  how to resume, are in `docs/phases/p1-core/STATUS.md`. Your action: after the reset, tell the
  session to resume the lanes.
- **E2. The lane work exists only in this container.** It sits on local branches `lane/runtime`,
  `lane/tools`, `lane/llm`, `lane/web` in worktrees under `.claude/worktrees/`. Lane A's work so far
  is uncommitted. If you want it kept even if the container goes away, approve pushing the session
  branch and the lane branches (B1).

E1 and E2 are resolved: the lanes were resumed, merged with `--no-ff` and pushed on 2026-12-09
(`docs/phases/p1-core/HANDOFF.md`).

## F. After P2 (2026-12-09)

- [x] **F1. AWS Bedrock credentials.** **RESOLVED 2026-12-09 (ADR-020).** The credentials work
  (IAM user in us-east-1). Of 33 listed Claude profiles, 8 are invocable: Haiku 4.5, Sonnet 4.6,
  Opus 4.6 and Opus 4.5, each as `global.` and `us.`. All 5.x profiles, including the old
  defaults, answer AccessDenied, so the defaults moved to Sonnet 4.6 (planner) and Haiku 4.5
  (summarizer, judge), and the adapter now shapes requests per model. Live fixtures are in
  `tests/fixtures/live/bedrock_*.json` and `tests/fixtures/replay/bad_deploy_bedrock.jsonl`. A
  Bedrock-only demo run and a forced Mercury outage both resolved. Re-check with
  `uv run python scripts/bedrock_check.py`. Original note: during `make record`, Bedrock answered `HTTP 403
  PermissionDenied` for the planner and judge fallback. The AWS variables in this environment do
  not grant Bedrock access yet. Until they do, a Mercury outage ends live runs with
  `ProviderChainExhausted` (replay is unaffected). After you set the credentials, check with
  `aws bedrock list-inference-profiles --region us-east-1` and a `converse` call on
  `global.anthropic.claude-haiku-5-5`, then record live Bedrock fixtures.
- [x] **F2. `.env.example`.** **RESOLVED 2026-12-09 (P3).** The Bedrock chain lines hold the
  verified profile IDs (with a test), and the file now documents `SIM_STATE_PATH`,
  `REPLAY_PATH`, `DEBOUNCE_S`, `COOLDOWN_S`, `APPROVAL_CHECK_S`, the `API_KEY` fallback for
  `INCEPTION_API_KEY`, and the kind kubeconfig notes.
- [x] **F3. Tags.** `p0-contracts` and `p1-start` exist only locally; the session proxy refused
  tag pushes. Push them from your machine if you want them on GitHub (`git push origin --tags`
  after fetching), or drop them. **RESOLVED 2026-12-09: the author pushed both annotated tags from a local clone; `git ls-remote --tags origin` shows `p0-contracts` -> `8c1f5ba74a33b2894d859412afee58dafc70735b` and `p1-start` -> `e9efbc4fb53bc3feb5246f4429bd6bf38f26e542`, the original commits. Do not recreate or move them.**
- [x] **F4. A3 `DryRun.expected`** deferred to P3 (kind reconcile decides). No contract changed
  in P2. **RESOLVED 2026-12-09 (ADR-021): not needed.** Every kind mutation is one JSON patch
  that also stamps the idem annotation, so the annotation lands if and only if the change does,
  and `actions.landed` stays exact without an image check. No contract change.
- [ ] **F5. Bedrock cost versus the P6 public-demo budget.** A Bedrock-only demo run (Sonnet 4.6
  planner, Haiku 4.5 judge) cost $0.167, against $0.0039 on Mercury. The default per-run budget
  ($0.50) is fine, but PHASES P6 plans `PUBLIC_DEMO=1` with $0.10 per run, and after Mercury ends
  (2026-12-28) every run is Bedrock-only, so a public-demo run would end as `budget_exceeded`.
  Options for P6: raise that cap to about $0.30, use Haiku 4.5 as the public-demo planner, or keep
  $0.10 and accept it. Not changed now (out of scope for this task).
- [x] **F6. Kind RBAC narrower than PHASES P3 task 2.** The task listed `get`, `update`, `patch`
  on `deployments/scale`. The kind backend scales with a deployment patch (so the idem key lands
  atomically, ADR-021), so `kind/rbac.yaml` does not grant the scale subresource, and
  `make verify-rbac` checks that it is denied. **RESOLVED 2026-12-09: the author chose to keep
  the Role narrow.** The only rule added since is the pod metrics read for F7 (`metrics.k8s.io`
  pods, get and list, `demo` only; ADR-022). `make verify-rbac` passes, with the scale
  subresource, node metrics and other namespaces' metrics denied. No setup or permission is
  needed from the author.
- [x] **F7. No metrics-server on kind.** `get_metrics(memory_usage_mb)` answered "not available"
  on kind. **RESOLVED 2026-12-09 (ADR-022): the author asked for metrics-server wherever it is
  needed.** `make up` installs metrics-server v0.9.1 (vendored manifest in
  `kind/metrics-server/`, `--kubelet-insecure-tls` for kind only; `METRICS_SERVER=0` skips it).
  The agent Role reads pod metrics in `demo`, and `memory_usage_mb` reports the mean MiB with
  per-pod values (`no sample` for pods that crash faster than the 15 s scrape). Checked live:
  `make up` from scratch, `make verify-rbac`, and a bad-deploy run on kind that called
  `memory_usage_mb` and resolved.
- [x] **F8. Publish the `v0.1-core` tag.** The session proxy cut off the tag push at the end of
  P3. **RESOLVED 2026-12-09: the author pushed the annotated tag from a local clone;
  `git ls-remote --tags origin` shows `v0.1-core` -> `c8d4ce6478b8021c545e34eed332e3cb9c4118e0`,
  peeled to `e4b5e14e0ef40f6b482857d27e12f76943a81142` (the P3 merge on `main`). Do not
  recreate or move it.**


## G. P4 and P5 (2026-12-10)

- [ ] **G1. Nothing from P4/P5 is pushed. ACTION NEEDED.** The session's permission check
  refused `git push -u origin claude/magical-fermat-dhj77i` (consistent with CLAUDE.md "do not
  push"). It was not retried another way. Every P4/P5 commit exists only in the cloud
  container, which is reclaimed when the session idles. Push the session branch, or approve a
  push from the session, soon.
- [ ] **G2. Hand-label judge J.** `evals/results/<latest>/judge_labels.toml` lists ten judged
  reports (J's FAIL verdicts first). Set `human = "PASS"` or `"FAIL"` for each, then run
  `uv run python -m evals.run_evals --agreement <that file>`. Until then, J's agreement is
  "pending" in the README.
- [ ] **G3. Scenario files are TOML, not YAML** (ADR-028: `tomllib` is stdlib, `pyyaml` would
  be a new dependency). CLAUDE.md's layout line was updated. Say if you want YAML and the
  dependency.
- [ ] **G4. Four graders read SCOPE's intent rather than its words** (scenarios 5, 7, 9, 10;
  ADR-028). Each change came from a trace in `evals/results/2026-12-10-v1`. Please confirm or
  overrule them; the graders are small functions in `evals/graders.py`.
- [ ] **G5. Two agent changes came out of the evals:** the planner prompt now defines the
  incident categories, and a code instruction pattern flags injection when the judge does not
  (ADR-029). Both changed `agent_version`. Recorded replays still match, because
  `story_signature` does not include the system prompt.
- [ ] **G6. README sections in your own voice, and the time log.** PHASES P5 task 2 asks the
  author to write "design decisions", "state and context handling" and "operator UX and safety".
  Claude wrote drafts, marked in the README. Rewrite them, and fill the time log table (core
  versus beyond the timebox). Check the two summary columns in `docs/ai-log/INDEX.md` too.
- [ ] **G7. Raw transcripts.** PHASES P5 task 3 wants the raw JSONL of every session, rendered,
  plus `00-planning.md` from the claude.ai planning conversation. The local worktree sessions
  live on your machine (`~/.claude/projects/`), and the cloud sessions' transcripts carry
  account context that should not be committed unredacted. Export them, render them (check
  `--help` of the renderer first), and run the redaction grep from P5 task 3 before committing.
  The curated logs `01` to `05` and `INDEX.md` are in place.
- [ ] **G8. Tag `v1.0` and push.** Not done here, because nothing can be pushed from this
  session (G1). After G1, from a clone with the merged branch on `main`:
  `git tag -a v1.0 -m "v1.0" && git push origin main v1.0`.
