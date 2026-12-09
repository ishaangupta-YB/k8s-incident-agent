# P1 handoff: core lanes

Merged into `claude/blissful-hypatia-k3nzuz` on 2026-12-09, in order A, B, C, D, each with
`--no-ff` (`merge: lane/<name>`). After every merge: `pytest` green (404 tests at the end),
`make lint` clean, `npm run fold-check` ok on both fixtures.

The four lane agents stopped once at the weekly usage limit and were resumed with their context.
Lane notes, in the PHASES template, are in `HANDOFF-lane-{a,b,c,d}.md` and summarised in
`docs/PHASES.md` under "Lane handoffs".

## Checks done at merge

- Python `fold_all` and the TypeScript fold produce identical state for `bad_deploy_run` and
  `injection_run` (field by field diff of `--dump` against `model_dump(mode="json")`).
- The crash-resume test fails for the right reason when reconcile is forced to "not landed"
  (lane A).
- Fixture seq 66 now carries the convention 7 edit prefix (lane A request 4), and the fixture
  builder writes it with tool-only line counts, as `app/agent/actions.py` does.
- `docs/reference/events.md`: idem-key row for `tool.started` fixed; operator message history
  uses the `operator.message` seq (lane A requests 1 and 2).

## Open, carried to P2

Every other change request and shared-file request is decided in
`docs/phases/p2-integration/PLAN.md`, step 1.
