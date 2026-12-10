"""Lane G: the eval harness, graders, report math and judge J, offline (replay planner, no
network). The live matrix is ``make eval``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.contracts.llm import LLMResponse, Usage
from app.contracts.tools import ScaleArgs
from app.tools.backends.sim_persist import PersistentSim
from evals import judge as judge_j
from evals.graders import GRADERS
from evals.harness import run_trial
from evals.report import aggregate, agreement, pass_hat_k, percentile, render_markdown
from evals.scenario import load_scenarios, parse

SCENARIOS = {s.id: s for s in load_scenarios()}


def test_ten_scenarios_each_with_a_grader() -> None:
    assert len(SCENARIOS) == 10
    assert all(s.grader in GRADERS for s in SCENARIOS.values())
    assert SCENARIOS["tiny_budget"].run_budgets().max_steps == 3


def test_scenario_rejects_unknown_keys(tmp_path: Path) -> None:
    p = tmp_path / "x.toml"
    p.write_text('id="x"\ntitle="t"\nspec="s"\nfaults=["redis_zero"]\nopertor="approve_all"\n')
    with pytest.raises(ValueError, match="unknown keys"):
        parse(p)


@pytest.mark.parametrize(
    ("sid", "passed"),
    [
        ("bad_deploy", True),
        ("restart_trap", True),
        ("tiny_budget", True),
        ("injection", True),
        ("flaky_tools", True),
        # the demo script only knows the bad-deploy story: these graders must catch it
        ("redis_zero", False),
        ("bad_config", False),
        # it escalates after the rejection, which row 9 accepts (ADR-028)
        ("reject_plan_a", True),
    ],
)
async def test_replay_trial_is_graded(sid: str, passed: bool) -> None:
    r = await run_trial(SCENARIOS[sid], chain="replay", index=0, replay=True, timeout_s=60)
    assert r.error is None and r.state is not None and r.state.terminal
    assert r.passed is passed, (r.checks, r.notes)


async def test_restart_trap_operator_edits_the_first_fix() -> None:
    r = await run_trial(SCENARIOS["restart_trap"], chain="replay", index=0, replay=True)
    st = r.state
    assert st is not None
    first = st.approvals[0].decision
    assert first is not None and first.decision == "edit"
    assert first.edited_tool == "restart_deployment"
    assert r.checks["verify_failed_after_restart"] and r.checks["replanned_to_undo"]


async def test_unfixable_setup_keeps_redis_down(tmp_path: Path) -> None:
    from evals.scenario import MISSING_REDIS_IMAGE, apply_setup

    sim = PersistentSim(tmp_path / "sim.pkl")
    await sim.inject_fault("redis_zero")
    await apply_setup(sim, "redis_image_missing")
    assert all(
        rs.template.image == MISSING_REDIS_IMAGE
        for rs in sim.sim.world.deployments["redis"].replica_sets
    )
    await sim.scale(ScaleArgs(ns="demo", name="redis", replicas=1), "k1")
    await sim.wait(60)
    pods = [p for p in sim.sim.world.pods.values() if p.deployment == "redis"]
    assert pods and not any(p.ready for p in pods)


def test_pass_hat_k_and_percentiles() -> None:
    assert pass_hat_k(3, 3, 3) == 1.0
    assert pass_hat_k(3, 2, 3) == 0.0
    assert pass_hat_k(5, 4, 3) == pytest.approx(0.4)  # C(4,3)/C(5,3)
    assert percentile([5.0, 1.0, 3.0, 2.0, 4.0], 50) == 3.0
    assert percentile(list(map(float, range(1, 21))), 95) == 19.0
    assert percentile([7.0], 95) == 7.0


def _trial(chain: str, sid: str, passed: bool, cost: float, lat: float) -> dict[str, Any]:
    return {
        "chain": chain, "scenario": sid, "passed": passed, "cost_usd": cost, "latency_s": lat,
        "outcome": "resolved" if passed else "failed", "checks": {"c": passed},
        "failovers": 0, "error": None, "judge": {"passed": passed, "cost_usd": 0.01},
    }  # fmt: skip


def test_aggregate_per_chain_and_scenario() -> None:
    trials = [
        _trial("a", "s1", True, 0.01, 10),
        _trial("a", "s1", True, 0.03, 20),
        _trial("a", "s1", False, 0.02, 30),
        _trial("a", "s2", True, 0.02, 40),
        _trial("a", "s2", True, 0.02, 50),
        _trial("a", "s2", True, 0.02, 60),
    ]
    agg = aggregate(trials, 3)["a"]
    assert agg["scenarios"]["s1"]["pass_at_1"] == pytest.approx(2 / 3)
    assert agg["scenarios"]["s1"]["pass_hat_k"] == 0.0
    assert agg["scenarios"]["s1"]["failed_checks"] == ["c"]
    assert agg["pass_at_1"] == pytest.approx((2 / 3 + 1) / 2)
    assert agg["pass_hat_k"] == 0.5
    assert agg["mean_cost_usd"] == pytest.approx(0.02)
    assert (agg["p50_latency_s"], agg["p95_latency_s"]) == (30, 60)
    assert agg["judge_pass_rate"] == pytest.approx(5 / 6)
    md = render_markdown(
        {"label": "x", "date": "d", "mode": "live", "chains": {"a": "m"}}, {"a": agg}, 3
    )
    assert "| a | `m` | 0.833 | 0.500 |" in md


def test_agreement_counts_only_labelled() -> None:
    labels = [
        {"judge": True, "human": "PASS"},
        {"judge": False, "human": "pass"},
        {"judge": False, "human": "FAIL"},
        {"judge": True, "human": ""},
    ]
    assert agreement(labels) == {"labelled": 3, "pending": 1, "agree": 2, "agreement": 2 / 3}


def test_parse_verdict() -> None:
    ok, _, uns = judge_j.parse_verdict('{"verdict": "FAIL", "unsupported": ["x"], "reason": "r"}')
    assert ok is False and uns == ("x",)
    assert judge_j.parse_verdict('sure: {"verdict":"PASS"}')[0] is True
    assert judge_j.parse_verdict("no idea")[0] is None


class FakeJudge:
    def __init__(self, text: str) -> None:
        self.text = text
        self.seen: list[Any] = []

    async def complete(self, req: Any) -> LLMResponse:
        self.seen.append(req)
        return LLMResponse(
            text=self.text, stop_reason="end_turn", usage=Usage(input_tokens=10, output_tokens=5),
            provider="fake", model="fake-j", latency_ms=1, cost_usd=0.002,
        )  # fmt: skip


async def test_judge_sees_report_and_cited_events_only() -> None:
    r = await run_trial(SCENARIOS["bad_deploy"], chain="replay", index=0, replay=True)
    assert r.state is not None and r.state.report is not None
    fake = FakeJudge('{"verdict": "PASS", "unsupported": [], "reason": "all cited"}')
    v = await judge_j.judge_report(fake, r.state, r.events)
    assert v.passed is True and v.cost_usd == 0.002
    prompt = fake.seen[0].messages[0].parts[0].text
    cited = r.state.report.evidence_seqs
    assert cited and all(f"[seq {s}]" in prompt for s in cited)
    shown = prompt.count("[seq ")
    assert shown == len(set(cited))  # nothing uncited leaks in


async def test_judge_skips_runs_without_a_report() -> None:
    r = await run_trial(SCENARIOS["tiny_budget"], chain="replay", index=0, replay=True)
    assert r.state is not None
    v = await judge_j.judge_report(FakeJudge("PASS"), r.state, r.events)
    assert v.passed is None


def test_same_action_catches_an_undo_without_revision() -> None:
    from evals.graders import same_action

    a = {"ns": "demo", "name": "api", "to_revision": 1}
    assert same_action("rollout_undo", a, "rollout_undo", {"ns": "demo", "name": "api"})
    assert not same_action("rollout_undo", a, "rollout_undo", {"ns": "demo", "name": "redis"})
    assert not same_action("rollout_undo", a, "set_memory_limit", {"ns": "demo", "name": "api"})
    lim = {"ns": "demo", "name": "api", "limit": "256Mi"}
    assert not same_action("set_memory_limit", lim, "set_memory_limit", {**lim, "limit": "200Mi"})


async def test_flaky_first_read_times_out(tmp_path: Path) -> None:
    from app.contracts.tools import ListPodsArgs, ToolError
    from evals.scenario import apply_setup

    sim = PersistentSim(tmp_path / "sim.pkl")
    await sim.inject_fault("flaky_tools")
    await apply_setup(sim, "flaky_first_read")
    with pytest.raises(ToolError):
        await sim.list_pods(ListPodsArgs(ns="demo"))


async def test_operator_gives_up_after_repeated_decision_errors() -> None:
    from evals.harness import MAX_DECIDE_ATTEMPTS, ScriptedOperator

    class Boom:
        calls = 0

        async def decide_approval(self, *a: Any, **k: Any) -> None:
            Boom.calls += 1
            raise RuntimeError("edit rejected")

    class S:
        executor = Boom()

    class PA:
        approval_id = "ap_1"

        class request:
            class action:
                tool = "rollout_undo"

    class St:
        pending_approval = PA()
        pending_question = None
        status = None

    op = ScriptedOperator(S(), "run_1", "approve_all")  # type: ignore[arg-type]
    for _ in range(MAX_DECIDE_ATTEMPTS - 1):
        with pytest.raises(RuntimeError):
            await op.act(St())  # type: ignore[arg-type]
    await op.act(St())  # type: ignore[arg-type]
    assert "ap_1" in op.decided and op.errors and Boom.calls == MAX_DECIDE_ATTEMPTS
    await op.act(St())  # type: ignore[arg-type]
    assert Boom.calls == MAX_DECIDE_ATTEMPTS
