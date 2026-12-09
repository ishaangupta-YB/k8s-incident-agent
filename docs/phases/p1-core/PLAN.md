# P1 plan: core lanes A, B, C, D in parallel

Source: `docs/PHASES.md` P1. Contracts are frozen at tag `p0-contracts`.

## How the lanes run in this session

PHASES runs one Claude Code session per worktree. In this overnight run, each lane is one
background agent working in its own git worktree, on its own branch. The branches start at tag
`p1-start`, the `docs(p1)` commit right after `p0-contracts`. It adds only these briefs, so the
contracts are identical:

```
git worktree add ../k8s-incident-agent-runtime -b lane/runtime p1-start   # lane A
git worktree add ../k8s-incident-agent-tools   -b lane/tools   p1-start   # lane B
git worktree add ../k8s-incident-agent-llm     -b lane/llm     p1-start   # lane C
git worktree add ../k8s-incident-agent-web     -b lane/web     p1-start   # lane D
```

Lane agents commit on their lane branch (PHASES commit messages plus trailers) and never push.
Only the orchestrator pushes, and only the session branch (`docs/NEEDS_INPUT.md` B1, B2).

Handoff design (context engineering):

- **One brief per lane** (`lane-<x>-<name>.md` in this folder) is the lane's whole context. It
  names what to read, what the lane owns, the contracts it uses, the fakes it builds, the tests
  that come first, the traps (the PROMPTS steer lines, turned into rules), and the done criteria.
  The agent prompt only points at the brief, so the brief is the single source.
- **Shared semantics live in one place.** Fold semantics are in `docs/reference/events.md` and are used by
  lane A (`app/fold.py`) and lane D (`web/src/lib/fold.ts`). Adapter mappings are in
  `docs/reference/llm-contracts.md` (lane C).
- **Lanes never edit `app/contracts/`, `pyproject.toml` or `Makefile`.** A lane that needs a
  change writes it in its handoff and works around it with a local type or fake.
- **Handoff out:** each lane appends the PHASES template to its brief and commits on its branch.
  The orchestrator copies all four into `PHASES.md` "Lane handoffs" and writes `HANDOFF.md`.

## Orchestrator review after the lanes

1. Run `make test` and `make lint` in each worktree.
2. Read each lane's key files against the brief and the invariants. Independent reviewer
   agents run `code-review` style checks on lanes A, B and C.
3. Fix or send back. Tests must fail for the right reason (PROMPTS: "That test passes for the
   wrong reason").
4. Merge lanes into the session branch with `--no-ff` in the order A, B, C, D, running tests after each
   (`docs/NEEDS_INPUT.md` B2 explains why the merge happens here).
5. Tick `docs/TODO.md`, write `HANDOFF.md`, update `docs/reference/`, and commit.

## Lane order of risk

Lane A is the critical path (crash-resume test, deadline rule at 2:30). Lane C has the most
provider detail. Lane B has the most surface (policy table, sim faults). Lane D is the most
self-contained.
