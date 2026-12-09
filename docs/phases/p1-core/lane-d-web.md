# Lane D brief: operator console

Worktree: `../k8s-incident-agent-web`, branch `lane/web`, from tag `p1-start` (the `docs(p1)` commit right after `p0-contracts`; same contracts).

## Read first

1. `CLAUDE.md` conventions (TypeScript strict, Fetch and EventSource only, no state library
   beyond React hooks).
2. `docs/SCOPE.md` sections 3 (demo story), 8 (events), 9 (API) and 13 (console regions).
3. `docs/PHASES.md` P1, "Lane D".
4. `docs/reference/events.md`: **fold semantics**. `web/src/lib/fold.ts` must produce the same
   `RunState` shape as the server fold (`app/fold.py`, lane A). The same table is your spec.
5. `app/contracts/events.py`, `app/contracts/api.py` and the types they use: mirror their names exactly in TS.
6. `tests/fixtures/events/bad_deploy_run.jsonl` (the main run) and `injection_run.jsonl`
   (injection badge, policy denials).

## You own

`web/` only. Do not edit anything outside `web/`. In particular, the fixtures are read-only:
copy or import them at build time (for example, a Vite plugin or a small `scripts/` step inside
`web/` that copies `../tests/fixtures/events/*.jsonl` into `web/public/fixtures/`, or
`import ... ?raw`).

## Tasks (PHASES order)

1. `src/lib/events.ts`: TypeScript types mirroring `app/contracts/events.py`. Hand-written is fine;
   keep the names identical, and model `Event` as a discriminated union on `type`.
2. `src/lib/fold.ts`: client reducer with the same shape as the server fold, following
   `docs/reference/events.md`. Pure: return new objects and never mutate. Add a Node-free self-check
   (for example, a dev-only assertion that folding the fixture gives `status: "resolved"`,
   `remediation_attempts: 2` and two decided approvals).
3. `src/lib/stream.ts`: an `EventSource` wrapper. It tracks the last seq, reconnects with
   `Last-Event-ID` (EventSource sends it automatically when the server sets `id:`), and reports
   "reconnected, replayed N events". `MockStream` replays a fixture with short delays when
   `VITE_MOCK=1`. The API client (`src/lib/api.ts`) uses fetch, and its mock mode answers locally.
4. Layout per SCOPE §13:
   - **Left:** alert header, triage with probabilities, mode selector (audited: sends
     `PUT /mode`), hypotheses with status pills and evidence links that scroll to the event.
   - **Centre:** step timeline. Each step card shows rationale (`llm.called.text`), provider badge
     (failover marker when `llm.failover` occurred), tool calls with collapsible args and result,
     policy decisions inline, approval cards inline, verify results. Step cards are built from
     events, **not chat bubbles, no token streaming.**
   - **Right:** meter (tokens in, out and cached, dollars against budget, steps against cap, provider
     health and badges) and controls (pause, resume, cancel, steer box, inject fault, simulate
     provider outage), plus a connection indicator.
   - **End:** report card (outcome, root cause, confidence, evidence links, actions with
     approvers, "Promote to memory", "Download audit log").
5. Approval card: action and args, diff view (`dry_run.diff`), tier and policy reasons, blast
   radius, inverse, verify criterion selector (`pods_ready`, `restarts_stable_for`,
   `error_rate_below`), rationale with evidence links, support probability with an
   "uncalibrated" tag when `calibrated=false`, expiry countdown, **Approve**, **Edit and
   approve** (JSON editor with validation; the tool can change too, as in the demo), **Reject with
   reason**. Disable the buttons on click. A 409 shows "already decided by <operator>".
6. Evidence highlights in tool results using `evidence.extracted` offsets (on `tool.completed`
   content). Injection flag badge on the result named by `injection.flagged.source_seq`.
7. Runs list page and run detail page (hash routing; no router dependency needed).

### Added by the P0 review

- `llm.called.parts` may hold `ReasoningPart`s (opaque provider blocks). Keep them in the
  folded history exactly like the server fold, but **never render their `data`**. At most show
  a small "reasoning (hidden)" marker on the step card.
- History text uses the `HISTORY_FORMATS` strings from `app/contracts/events.py`. Copy them
  into `src/lib/events.ts` verbatim so both folds agree.
- `llm.called.recitation` is folded into history (ADR-016). Do not show it on step cards.
- `RunState.waiting_s` / `waiting_since`: the meter shows agent wall clock excluding operator
  waits (ADR-014).
- `tool.started` for a mutation carries the `dry_run`, `inverse` and `verify_criterion` that
  actually ran. After an edit, the step card shows these, not the approval card's.
- `DryRun` has `targets` (list), `pods_affected` and `resolved_args`. The approval card shows
  `resolved_args` as "will run".
- The steer box sends `answers_tool_call_id` when the run has a `pending_question`.
- Blob links go to `GET /api/runs/{id}/blobs/{blob_id}` (ADR-012).

## Rules (PROMPTS steer lines)

- It is not a chat UI. Render step cards from events.
- Approve must be disabled after a decision, and a 409 handled.
- Plain styling with shadcn defaults. No animation work. Get the approval edit flow working
  before polishing.
- Ask before adding a dependency. Already present: react, radix-ui, lucide-react, tailwind,
  shadcn. Adding shadcn components (`npx shadcn@latest add card badge ...`) is allowed: they are source
  files plus radix, which is already installed. Record each one in the handoff.

## Done when

`cd web && VITE_MOCK=1 npm run dev` shows the fixture run end to end, and `npm run typecheck`
and `npm run build` pass. Commits follow PHASES (`feat(web): event types, client fold, SSE
stream with replay`, `feat(web): timeline, hypotheses and meter`, `feat(web): approval card
and controls`), each with the trailer `AI-Session: docs/ai-log/01-p0-p1-overnight.md`. Take one
screenshot of the mock run with Playwright (Chromium is preinstalled; `require('playwright')`
works) and save it to `docs/phases/p1-core/lane-d-console.png`. That file is the one exception to
the `web/`-only rule. `docs/TODO.md` lane D items are ticked. The handoff is appended below.

## Handoff

(Lane D appends the PHASES template here.)
