"""Run the SCOPE section 16 eval matrix.

    uv run python -m evals.run_evals                      # both chains, k=3, real models
    uv run python -m evals.run_evals --replay --k 1       # offline smoke (demo script)
    uv run python -m evals.run_evals --scenarios bad_deploy,redis_zero --chains bedrock_first
    uv run python -m evals.run_evals --agreement evals/results/<label>/judge_labels.toml

Writes ``evals/results/<label>/``: ``results.json`` (every trial), ``results.md`` (tables),
``traces/<chain>/<scenario>-<i>.jsonl`` (the full event log of every failed trial) and
``judge_labels.toml`` (judge J verdicts for a person to hand-label). Real models cost cents
per trial; the run prints the running total. Keys come from the environment and are never
printed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import subprocess
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:  # `python evals/run_evals.py` as well as `-m evals.run_evals`
    sys.path.insert(0, str(ROOT))

from app.config import (  # noqa: E402
    DEFAULT_PLANNER_CHAIN,
    DEFAULT_SONNET_PROFILE,
    load_settings,
    parse_chain,
)
from evals import judge as judge_j  # noqa: E402
from evals.harness import TrialResult, run_trial  # noqa: E402
from evals.report import aggregate, agreement, render_markdown  # noqa: E402
from evals.scenario import Scenario, load_scenarios  # noqa: E402

CHAINS: dict[str, str] = {
    "mercury_first": DEFAULT_PLANNER_CHAIN,
    "bedrock_first": f"bedrock:{DEFAULT_SONNET_PROFILE},mercury:mercury-3@medium",
}
DEFAULT_JUDGE_J = f"bedrock:{DEFAULT_SONNET_PROFILE}"
RESULTS = ROOT / "evals" / "results"
LABELS_PER_RUN = 10

log = logging.getLogger("evals")


def _commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True
        )
        return out.stdout.strip() or "unknown"
    except OSError:
        return "unknown"


def _judge_provider(spec: str) -> Any:
    from app.llm.factory import build_provider

    entry = parse_chain(spec)[0]
    return build_provider(entry, load_settings(), name=f"judge-j:{entry.provider}")


async def _one(
    sem: asyncio.Semaphore,
    sc: Scenario,
    chain: str,
    i: int,
    args: argparse.Namespace,
    judge: Any,
    totals: dict[str, float],
) -> TrialResult:
    async with sem:
        try:
            r = await run_trial(
                sc,
                chain=chain,
                index=i,
                planner_chain=None if args.replay else CHAINS[chain],
                replay=args.replay,
                timeout_s=args.timeout,
            )
        except Exception as exc:  # one broken trial must not lose the matrix
            log.exception("trial_crashed scenario=%s chain=%s i=%d", sc.id, chain, i)
            return TrialResult(
                scenario=sc.id, chain=chain, index=i, run_id="", outcome=None, status="crashed",
                passed=False, checks={}, notes=[], steps=0, cost_usd=0.0, latency_s=0.0,
                llm_calls=0, failovers=0, planner_providers=[],
                error=f"{type(exc).__name__}: {exc}"[:500],
            )  # fmt: skip
        if judge is not None and r.state is not None:
            v = await judge_j.judge_report(judge, r.state, r.events)
            r.judge = {
                "passed": v.passed,
                "reason": v.reason,
                "unsupported": list(v.unsupported),
                "cost_usd": v.cost_usd,
                "model": v.model,
            }
        totals["cost"] += r.cost_usd + r.judge.get("cost_usd", 0.0)
        mark = "PASS" if r.passed else "FAIL"
        print(
            f"[{chain}] {sc.id}#{i} {mark} outcome={r.outcome} steps={r.steps} "
            f"cost=${r.cost_usd:.4f} {r.latency_s:.1f}s judge={r.judge.get('passed')} "
            f"running_total=${totals['cost']:.3f}" + (f" error={r.error}" if r.error else ""),
            flush=True,
        )
        return r


def _save_trace(out: Path, r: TrialResult) -> str:
    path = out / "traces" / r.chain / f"{r.scenario}-{r.index}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as fh:
        for e in r.events:
            fh.write(e.model_dump_json() + "\n")
    return str(path.relative_to(out))


def _labels(results: list[TrialResult]) -> str:
    """Up to ten judged trials for hand labelling, judge FAILs first so both verdicts show."""
    judged = [r for r in results if r.judge.get("passed") is not None]
    judged.sort(key=lambda r: (bool(r.judge["passed"]), r.chain, r.scenario, r.index))
    picked = judged[:LABELS_PER_RUN]
    lines = [
        "# Hand labels for judge J (SCOPE section 16). For each entry read the trace or the",
        '# run\'s report and set human = "PASS" when every claim cites a supporting event,',
        '# else "FAIL". Then: uv run python -m evals.run_evals --agreement <this file>',
        "",
    ]
    for r in picked:
        lines += [
            "[[label]]",
            f'trial = "{r.chain}/{r.scenario}-{r.index}"',
            f'run_id = "{r.run_id}"',
            f"judge = {'true' if r.judge['passed'] else 'false'}",
            f"judge_reason = {json.dumps(r.judge.get('reason', ''))}",
            'human = ""',
            "",
        ]
    return "\n".join(lines)


def _write(out: Path, meta: dict[str, Any], results: list[TrialResult], k: int) -> None:
    out.mkdir(parents=True, exist_ok=True)
    trials = []
    for r in results:
        s = r.summary()
        if not r.passed and r.events:
            s["trace"] = _save_trace(out, r)
        trials.append(s)
    agg = aggregate(trials, k)
    payload = {"meta": meta, "aggregate": agg, "trials": trials}
    (out / "results.json").write_text(json.dumps(payload, indent=2, default=str) + "\n")
    (out / "results.md").write_text(render_markdown(meta, agg, k))
    if any(r.judge.get("passed") is not None for r in results):
        (out / "judge_labels.toml").write_text(_labels(results))


def _agreement_only(path: Path) -> int:
    labels = tomllib.loads(path.read_text()).get("label", [])
    print(json.dumps(agreement(labels), indent=2))
    return 0


async def main_async(args: argparse.Namespace) -> int:
    scenarios = load_scenarios(only=[s for s in args.scenarios.split(",") if s] or None)
    chains = ["replay"] if args.replay else [c for c in args.chains.split(",") if c]
    for c in chains:
        if c != "replay" and c not in CHAINS:
            raise SystemExit(f"unknown chain {c!r}; have {sorted(CHAINS)}")
    judge = None
    judge_model = None
    if not args.replay and not args.no_judge:
        judge = _judge_provider(args.judge)
        judge_model = args.judge
    label = args.label or datetime.now(UTC).strftime("%Y%m%d-%H%M") + (
        "-replay" if args.replay else ""
    )
    out = Path(args.out) if args.out else RESULTS / label
    meta = {
        "label": label,
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "mode": "replay" if args.replay else "live",
        "chains": {c: (None if c == "replay" else CHAINS[c]) for c in chains},
        "judge_model": judge_model,
        "commit": _commit(),
        "scenarios": [s.id for s in scenarios],
    }
    sem = asyncio.Semaphore(args.concurrency)
    totals = {"cost": 0.0}
    results: list[TrialResult] = []
    for chain in chains:  # chains in order, trials within a chain concurrently
        jobs = [
            _one(sem, sc, chain, i, args, judge, totals) for sc in scenarios for i in range(args.k)
        ]
        results += await asyncio.gather(*jobs)
        _write(out, meta, results, args.k)  # partial results survive a later crash
    print(f"wrote {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}")
    print((out / "results.md").read_text())
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--k", type=int, default=3)
    p.add_argument("--chains", default="mercury_first,bedrock_first")
    p.add_argument("--scenarios", default="", help="comma-separated ids; default all")
    p.add_argument(
        "--concurrency",
        type=int,
        default=1,
        help="trials in parallel; at 4, Mercury answered 429 (ADR-028)",
    )
    p.add_argument("--timeout", type=float, default=900.0, help="per trial, seconds")
    p.add_argument("--replay", action="store_true", help="no keys: the demo-script planner")
    p.add_argument("--judge", default=DEFAULT_JUDGE_J, help="judge J provider:model")
    p.add_argument("--no-judge", action="store_true")
    p.add_argument("--label", default="")
    p.add_argument("--out", default="")
    p.add_argument("--agreement", default="", help="print judge J agreement for a labels file")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
    if args.agreement:
        return _agreement_only(Path(args.agreement))
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
