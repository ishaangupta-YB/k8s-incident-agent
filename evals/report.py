"""Aggregation and rendering for eval results: pass@1, pass^k, mean cost, p50 and p95
latency, judge J agreement. Pure functions over trial summaries (dicts), so a committed
``results.json`` can be re-rendered without re-running anything."""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any


def pass_hat_k(n: int, c: int, k: int) -> float:
    """Unbiased estimate of P(all k trials pass) from n trials with c passes (tau-bench's
    pass^k): C(c, k) / C(n, k). With n == k it is 1 when every trial passed, else 0."""
    if n < k:
        return float("nan")
    return math.comb(c, k) / math.comb(n, k)


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile (no interpolation): the smallest value with at least q% of
    the values at or below it."""
    if not values:
        return float("nan")
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100 * len(ordered)))
    return ordered[rank - 1]


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else float("nan")


def aggregate(trials: list[dict[str, Any]], k: int) -> dict[str, Any]:
    by_chain: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in trials:
        by_chain[t["chain"]].append(t)
    out: dict[str, Any] = {}
    for chain, items in by_chain.items():
        scen: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for t in items:
            scen[t["scenario"]].append(t)
        rows = {}
        for sid, ts in scen.items():
            n, c = len(ts), sum(1 for t in ts if t["passed"])
            lat = [t["latency_s"] for t in ts]
            rows[sid] = {
                "n": n,
                "passes": c,
                "pass_at_1": c / n,
                "pass_hat_k": pass_hat_k(n, c, k),
                "mean_cost_usd": _mean([t["cost_usd"] for t in ts]),
                "p50_latency_s": percentile(lat, 50),
                "p95_latency_s": percentile(lat, 95),
                "outcomes": [t["outcome"] for t in ts],
                "failed_checks": sorted(
                    {name for t in ts for name, ok in t["checks"].items() if not ok}
                ),
            }
        lat_all = [t["latency_s"] for t in items]
        judged = [t["judge"].get("passed") for t in items if t["judge"].get("passed") is not None]
        out[chain] = {
            "trials": len(items),
            "pass_at_1": _mean([r["pass_at_1"] for r in rows.values()]),
            "pass_hat_k": _mean([r["pass_hat_k"] for r in rows.values()]),
            "mean_cost_usd": _mean([t["cost_usd"] for t in items]),
            "total_cost_usd": sum(t["cost_usd"] for t in items),
            "judge_cost_usd": sum(t["judge"].get("cost_usd", 0.0) for t in items),
            "p50_latency_s": percentile(lat_all, 50),
            "p95_latency_s": percentile(lat_all, 95),
            "failovers": sum(t["failovers"] for t in items),
            "harness_errors": sum(1 for t in items if t.get("error")),
            "judge_pass_rate": _mean([1.0 if j else 0.0 for j in judged]),
            "judged": len(judged),
            "scenarios": rows,
        }
    return out


def agreement(labels: list[dict[str, Any]]) -> dict[str, Any]:
    """Judge J against hand labels. Labels with an empty ``human`` field are pending."""
    done = [x for x in labels if str(x.get("human", "")).upper() in ("PASS", "FAIL")]
    agree = sum(1 for x in done if (str(x["human"]).upper() == "PASS") == bool(x["judge"]))
    return {
        "labelled": len(done),
        "pending": len(labels) - len(done),
        "agree": agree,
        "agreement": agree / len(done) if done else None,
    }


def _f(x: float, digits: int = 3) -> str:
    return "n/a" if x != x else f"{x:.{digits}f}"  # NaN check without importing math.isnan


def render_markdown(meta: dict[str, Any], agg: dict[str, Any], k: int) -> str:
    lines = [
        f"# Eval results: {meta['label']}",
        "",
        f"- date: {meta['date']}",
        f"- k: {k} trials per scenario per chain; mode: {meta['mode']}",
        f"- judge J model: {meta.get('judge_model') or 'off'}",
        f"- commit: {meta.get('commit', 'unknown')}",
        "",
        "pass@1 is the mean over scenarios of the per-scenario pass rate. "
        f"pass^{k} is the mean over scenarios of C(c,{k})/C(n,{k}) (all {k} trials pass). "
        "Latency is wall clock from run start to a terminal status, nearest-rank "
        "percentiles over every trial. Cost is the run's own meter (planner, summarizer and "
        "judge-role calls); judge J cost is listed apart.",
        "",
        "## Summary",
        "",
        f"| chain | planner chain | pass@1 | pass^{k} | mean cost $ | total cost $ | "
        "p50 s | p95 s | failovers | judge J pass | harness errors |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for chain, a in agg.items():
        lines.append(
            f"| {chain} | `{meta['chains'].get(chain) or 'replay'}` | {_f(a['pass_at_1'])} | "
            f"{_f(a['pass_hat_k'])} | {_f(a['mean_cost_usd'], 4)} | "
            f"{_f(a['total_cost_usd'], 4)} | {_f(a['p50_latency_s'], 1)} | "
            f"{_f(a['p95_latency_s'], 1)} | {a['failovers']} | "
            f"{_f(a['judge_pass_rate'])} ({a['judged']}) | {a['harness_errors']} |"
        )
    for chain, a in agg.items():
        lines += [
            "",
            f"## {chain}",
            "",
            f"| scenario | passes | pass@1 | pass^{k} | mean cost $ | p50 s | p95 s | "
            "outcomes | failed checks |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for sid, r in a["scenarios"].items():
            lines.append(
                f"| {sid} | {r['passes']}/{r['n']} | {_f(r['pass_at_1'])} | "
                f"{_f(r['pass_hat_k'])} | {_f(r['mean_cost_usd'], 4)} | "
                f"{_f(r['p50_latency_s'], 1)} | {_f(r['p95_latency_s'], 1)} | "
                f"{', '.join(str(o) for o in r['outcomes'])} | "
                f"{', '.join(r['failed_checks']) or '-'} |"
            )
    if meta.get("agreement"):
        ag = meta["agreement"]
        lines += [
            "",
            "## Judge J agreement with hand labels",
            "",
            f"labelled {ag['labelled']}, pending {ag['pending']}, agree {ag['agree']}, "
            f"agreement {_f(ag['agreement']) if ag['agreement'] is not None else 'n/a'}",
        ]
    return "\n".join(lines) + "\n"
