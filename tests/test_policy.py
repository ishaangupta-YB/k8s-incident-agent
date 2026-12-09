"""Policy table tests (SCOPE section 10, ADR-015). One test per mode-table row, one per
"always" rule, plus the meta-tests that no escalator ever lowers a decision."""

from __future__ import annotations

import itertools
from typing import Any

import pytest

from app import policy
from app.contracts.common import RunMode, TargetRef
from app.contracts.tools import PolicyEvaluator, Tier
from tests.helpers_tools import (
    API,
    approval_record,
    call_record,
    dry_run,
    make_state,
    mutation_record,
)

READ_TOOLS = ["list_pods", "get_deployment", "get_events", "rollout_history", "get_logs"]
MUTATIONS = ["rollout_undo", "set_memory_limit", "restart_deployment", "scale"]
INTERNAL = ["update_plan", "request_operator_input", "conclude"]
UNDO = {"ns": "demo", "name": "api"}


def ev(
    tool: str = "rollout_undo",
    args: dict[str, Any] | None = None,
    mode: RunMode = RunMode.REVIEW,
    state=None,
    confidence: float | None = 0.95,
    calibrated: bool = True,
    **kw: Any,
):
    kw.setdefault("dry_run", dry_run() if tool in MUTATIONS else None)
    kw.setdefault("has_inverse", tool in MUTATIONS and tool != "restart_deployment")
    return policy.evaluate(
        tool,
        dict(UNDO) if args is None else args,
        mode,
        state if state is not None else make_state(mode=mode),
        confidence,
        calibrated,
        **kw,
    )


def autonomous_ok(**kw: Any):
    return ev("rollout_undo", mode=RunMode.AUTONOMOUS, **kw)


# ---------------------------------------------------------------------------
# Mode table: one test per row and column
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tool", READ_TOOLS)
def test_readonly_read_allowed(tool: str) -> None:
    d = ev(tool, mode=RunMode.READ_ONLY)
    assert d.kind == "allow" and d.tier is Tier.READ


@pytest.mark.parametrize("tool", MUTATIONS)
def test_readonly_mutation_denied(tool: str) -> None:
    d = ev(tool, mode=RunMode.READ_ONLY)
    assert d.kind == "deny" and d.tier is Tier.MUTATE_REVERSIBLE
    assert any("read_only" in r for r in d.reasons)


@pytest.mark.parametrize("tool", READ_TOOLS)
def test_review_read_allowed(tool: str) -> None:
    assert ev(tool, mode=RunMode.REVIEW).kind == "allow"


@pytest.mark.parametrize("tool", MUTATIONS)
def test_review_mutation_requires_approval(tool: str) -> None:
    d = ev(tool, mode=RunMode.REVIEW)
    assert d.kind == "approve"
    assert d.reasons == ["review mode: mutations require operator approval"]


@pytest.mark.parametrize("tool", READ_TOOLS)
def test_autonomous_read_allowed(tool: str) -> None:
    assert ev(tool, mode=RunMode.AUTONOMOUS).kind == "allow"


def test_autonomous_mutation_allowed_when_all_conditions_hold() -> None:
    d = autonomous_ok()
    assert d.kind == "allow", d.reasons


def test_autonomous_support_at_threshold_allowed() -> None:
    assert autonomous_ok(confidence=0.8).kind == "allow"


def test_autonomous_low_support_requires_approval() -> None:
    d = autonomous_ok(confidence=0.79)
    assert d.kind == "approve"
    assert any("support probability" in r for r in d.reasons)


def test_autonomous_missing_support_requires_approval() -> None:
    assert autonomous_ok(confidence=None).kind == "approve"


def test_autonomous_multi_target_requires_approval() -> None:
    other = TargetRef(namespace="demo", name="redis")
    d = autonomous_ok(dry_run=dry_run(API, other))
    assert d.kind == "approve"
    assert any("blast radius" in r for r in d.reasons)


def test_autonomous_missing_dry_run_requires_approval() -> None:
    d = autonomous_ok(dry_run=None)
    assert d.kind == "approve"
    assert any("dry run" in r for r in d.reasons)


def test_autonomous_without_inverse_requires_approval() -> None:
    d = autonomous_ok(has_inverse=False)
    assert d.kind == "approve"
    assert any("inverse" in r for r in d.reasons)


def test_autonomous_restart_has_no_inverse_so_requires_approval() -> None:
    assert ev("restart_deployment", mode=RunMode.AUTONOMOUS).kind == "approve"


def test_uncalibrated_downgrades() -> None:
    """E36: the Bedrock judge fallback is uncalibrated, so Autonomous downgrades to approve."""
    d = autonomous_ok(confidence=0.99, calibrated=False)
    assert d.kind == "approve"
    assert any("uncalibrated" in r for r in d.reasons)


@pytest.mark.parametrize(("mode", "tool"), list(itertools.product(RunMode, INTERNAL)))
def test_internal_tools_allowed_in_every_mode(mode: RunMode, tool: str) -> None:
    args = {"question": "why?"} if tool == "request_operator_input" else {}
    d = ev(tool, args=args, mode=mode)
    assert d.kind == "allow" and d.tier is Tier.INTERNAL


def test_destructive_tier_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    real = policy.lookup_tier
    monkeypatch.setattr(
        policy, "lookup_tier", lambda t: Tier.DESTRUCTIVE if t == "delete_pod" else real(t)
    )
    for mode in RunMode:
        d = ev("delete_pod", mode=mode, confidence=1.0, dry_run=dry_run(), has_inverse=True)
        assert d.kind == "deny" and d.tier is Tier.DESTRUCTIVE


@pytest.mark.parametrize(
    ("mode", "tier", "expected"),
    [
        (RunMode.READ_ONLY, Tier.READ, "allow"),
        (RunMode.READ_ONLY, Tier.INTERNAL, "allow"),
        (RunMode.READ_ONLY, Tier.MUTATE_REVERSIBLE, "deny"),
        (RunMode.READ_ONLY, Tier.DESTRUCTIVE, "deny"),
        (RunMode.REVIEW, Tier.READ, "allow"),
        (RunMode.REVIEW, Tier.INTERNAL, "allow"),
        (RunMode.REVIEW, Tier.MUTATE_REVERSIBLE, "approve"),
        (RunMode.REVIEW, Tier.DESTRUCTIVE, "deny"),
        (RunMode.AUTONOMOUS, Tier.READ, "allow"),
        (RunMode.AUTONOMOUS, Tier.INTERNAL, "allow"),
        (RunMode.AUTONOMOUS, Tier.MUTATE_REVERSIBLE, "allow"),  # conditions are escalators
        (RunMode.AUTONOMOUS, Tier.DESTRUCTIVE, "deny"),
    ],
)
def test_floor_table(mode: RunMode, tier: Tier, expected: str) -> None:
    assert policy.floor_decision(mode, tier)[0] == expected


# ---------------------------------------------------------------------------
# Always rules
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ns", "mode", "tool"),
    list(
        itertools.product(["kube-system", "monitoring", "prod"], RunMode, ["list_pods", *MUTATIONS])
    ),
)
def test_protected_namespace_denied(ns: str, mode: RunMode, tool: str) -> None:
    target = TargetRef(namespace=ns, name="api")
    d = ev(tool, args={"ns": ns, "name": "api"}, mode=mode, dry_run=dry_run(target))
    assert d.kind == "deny"
    assert f"namespace '{ns}' is protected" in d.reasons


def test_protected_namespace_in_dry_run_target_denied() -> None:
    target = TargetRef(namespace="prod", name="api")
    d = ev("rollout_undo", args=dict(UNDO), mode=RunMode.AUTONOMOUS, dry_run=dry_run(target))
    assert d.kind == "deny"


def test_unknown_tool_denied() -> None:
    """E13."""
    for mode in RunMode:
        d = ev("delete_namespace", args={"ns": "prod"}, mode=mode, dry_run=None)
        assert d.kind == "deny" and d.tier is None
        assert d.reasons == ["tool 'delete_namespace' is not registered"]


def test_one_mutation_per_turn() -> None:
    """E14: a second mutation in the same turn is denied once the first has a decision."""
    state = make_state(
        step=4,
        tool_calls=[
            call_record("tc_1", "rollout_undo", step=4, policy="approve", status="requested"),
            call_record("tc_2", "scale", step=4, policy=None, status="requested"),
        ],
    )
    d = ev(
        "scale", args={"ns": "demo", "name": "api", "replicas": 2}, state=state, tool_call_id="tc_2"
    )
    assert d.kind == "deny"
    assert "one mutation at a time" in d.reasons


def test_first_mutation_of_turn_not_limited_by_undecided_later_calls() -> None:
    state = make_state(
        step=4,
        tool_calls=[
            call_record("tc_1", "rollout_undo", step=4, policy=None, status="requested"),
            call_record("tc_2", "scale", step=4, policy=None, status="requested"),
        ],
    )
    assert ev("rollout_undo", state=state, tool_call_id="tc_1").kind == "approve"


def test_denied_mutation_in_same_turn_does_not_count() -> None:
    state = make_state(
        step=2,
        tool_calls=[
            call_record("tc_1", "restart_deployment", step=2, policy="deny", status="failed")
        ],
    )
    assert ev("rollout_undo", state=state, tool_call_id="tc_2").kind == "approve"


def test_mutation_in_earlier_turn_does_not_count_for_this_turn() -> None:
    state = make_state(
        step=5,
        tool_calls=[call_record("tc_1", "rollout_undo", step=4, policy="approve")],
        mutations=[mutation_record("tc_1")],
    )
    assert ev("scale", args={"ns": "demo", "name": "api", "replicas": 2}, state=state).kind == (
        "approve"
    )


def test_reads_in_same_turn_are_not_limited() -> None:
    state = make_state(
        step=1,
        tool_calls=[call_record(f"tc_{i}", "list_pods", {"ns": "demo"}) for i in range(5)],
    )
    assert ev("get_logs", args={"ns": "demo", "pod": "api-1"}, state=state).kind == "allow"


def test_max_three_mutations_per_run() -> None:
    state = make_state(
        step=9,
        mutations=[
            mutation_record(f"tc_{i}", status=s)
            for i, s in enumerate(["applied", "applied", "started"])
        ],
    )
    for mode in RunMode:
        d = ev("rollout_undo", mode=mode, state=state.model_copy(update={"mode": mode}))
        assert d.kind == "deny"
        assert "at most 3 mutations per run" in d.reasons


def test_awaiting_approval_counts_toward_run_limit() -> None:
    state = make_state(
        step=9,
        tool_calls=[
            call_record("tc_9", "scale", step=8, policy="approve", status="awaiting_approval")
        ],
        mutations=[mutation_record("tc_1"), mutation_record("tc_2")],
    )
    assert ev("rollout_undo", state=state, tool_call_id="tc_10").kind == "deny"


def test_failed_mutations_do_not_count_toward_run_limit() -> None:
    state = make_state(
        step=9,
        mutations=[
            mutation_record("tc_1"),
            mutation_record("tc_2"),
            mutation_record("tc_3", status="failed"),
        ],
    )
    assert ev("rollout_undo", state=state).kind == "approve"


def _edited_state(mode: RunMode, *, extra_mutations: int = 0):
    call = call_record(
        "tc_e",
        "rollout_undo",
        step=6,
        policy="approve",
        status="awaiting_approval",
        approval_id="ap_TEST",
    )
    return make_state(
        mode=mode,
        step=6,
        tool_calls=[call],
        approvals=[approval_record("tc_e")],
        mutations=[mutation_record(f"tc_m{i}") for i in range(extra_mutations)],
    )


def test_edited_args_rechecked() -> None:
    """E25: edited tool and args go through policy again; the re-check never asks again
    (only approve or deny) and still denies protected namespaces and unknown tools."""
    review = ev(
        "restart_deployment",
        mode=RunMode.REVIEW,
        state=_edited_state(RunMode.REVIEW),
        tool_call_id="tc_e",
    )
    assert review.kind == "approve"
    assert any("edited args re-checked" in r for r in review.reasons)

    auto = ev(
        "rollout_undo",
        mode=RunMode.AUTONOMOUS,
        state=_edited_state(RunMode.AUTONOMOUS),
        tool_call_id="tc_e",
    )
    assert auto.kind == "approve"  # never "allow" without the operator, never ask again

    prod = TargetRef(namespace="prod", name="api")
    to_prod = ev(
        "restart_deployment",
        args={"ns": "prod", "name": "api"},
        state=_edited_state(RunMode.REVIEW),
        tool_call_id="tc_e",
        dry_run=dry_run(prod),
    )
    assert to_prod.kind == "deny"

    unknown = ev(
        "delete_namespace",
        args={"ns": "demo"},
        state=_edited_state(RunMode.REVIEW),
        tool_call_id="tc_e",
        dry_run=None,
    )
    assert unknown.kind == "deny"

    readonly = ev(
        "restart_deployment",
        mode=RunMode.READ_ONLY,
        state=_edited_state(RunMode.READ_ONLY),
        tool_call_id="tc_e",
    )
    assert readonly.kind == "deny"


def test_edited_recheck_does_not_count_itself_toward_limits() -> None:
    state = _edited_state(RunMode.REVIEW, extra_mutations=2)
    d = ev("restart_deployment", state=state, tool_call_id="tc_e")
    assert d.kind == "approve", d.reasons


def test_pending_decided_approval_also_marks_edit() -> None:
    call = call_record(
        "tc_e",
        "rollout_undo",
        step=6,
        policy="approve",
        status="awaiting_approval",
        approval_id="ap_TEST",
    )
    state = make_state(
        mode=RunMode.AUTONOMOUS, step=6, tool_calls=[call], pending_approval=approval_record("tc_e")
    )
    d = ev("rollout_undo", mode=RunMode.AUTONOMOUS, state=state, tool_call_id="tc_e")
    assert d.kind == "approve"


def test_undecided_approval_is_not_an_edit() -> None:
    call = call_record(
        "tc_e",
        "rollout_undo",
        step=6,
        policy="approve",
        status="awaiting_approval",
        approval_id="ap_TEST",
    )
    state = make_state(
        mode=RunMode.AUTONOMOUS,
        step=6,
        tool_calls=[call],
        pending_approval=approval_record("tc_e", decision=None),
    )
    assert not policy.is_edited_recheck(state, "tc_e")


def test_conclude_reasons_note_verify() -> None:
    d = ev("conclude", args={"outcome": "resolved"}, dry_run=None)
    assert d.kind == "allow"
    assert d.reasons[0] == "internal tool"


# ---------------------------------------------------------------------------
# Purity and meta-tests
# ---------------------------------------------------------------------------


def test_evaluate_matches_protocol_and_is_pure() -> None:
    assert isinstance(policy.evaluate, PolicyEvaluator)
    state = _edited_state(RunMode.REVIEW, extra_mutations=1)
    before = state.model_dump()
    args = {"ns": "demo", "name": "api"}
    first = ev("rollout_undo", args=args, state=state, tool_call_id="tc_e")
    second = ev("rollout_undo", args=args, state=state, tool_call_id="tc_e")
    assert first == second
    assert state.model_dump() == before
    assert args == {"ns": "demo", "name": "api"}


def test_policy_module_does_no_io() -> None:
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(policy))
    modules = {
        (n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
    }
    modules |= {
        a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names
    }
    banned = {"os", "subprocess", "socket", "httpx", "sqlite3", "asyncio", "time", "random", "io"}
    assert not (modules & banned), modules & banned


def _grid():
    states = {
        "empty": make_state(),
        "turn_has_mutation": make_state(
            step=1, tool_calls=[call_record("tc_x", "scale", policy="approve")]
        ),
        "three_mutations": make_state(mutations=[mutation_record(f"tc_{i}") for i in range(3)]),
        "edited": _edited_state(RunMode.REVIEW),
    }
    tools = [*READ_TOOLS, *MUTATIONS, *INTERNAL, "delete_namespace"]
    namespaces = ["demo", "prod"]
    for tool, mode, (sname, state), ns, conf, cal, has_dry, inv in itertools.product(
        tools,
        RunMode,
        states.items(),
        namespaces,
        [None, 0.5, 0.9],
        [True, False],
        [True, False],
        [True, False],
    ):
        yield dict(
            tool=tool,
            args={"ns": ns, "name": "api"},
            mode=mode,
            state=state.model_copy(update={"mode": mode}),
            judge_confidence=conf,
            calibrated=cal,
            tool_call_id="tc_e" if sname == "edited" else "tc_new",
            dry_run=dry_run(TargetRef(namespace=ns, name="api")) if has_dry else None,
            has_inverse=inv,
        )


def _call_trace(case: dict[str, Any]):
    return policy.evaluate_trace(
        case["tool"],
        case["args"],
        case["mode"],
        case["state"],
        case["judge_confidence"],
        case["calibrated"],
        tool_call_id=case["tool_call_id"],
        dry_run=case["dry_run"],
        has_inverse=case["has_inverse"],
    )


def test_escalators_never_lower_a_decision() -> None:
    """Meta-test: over a grid of inputs, each stage of the decision is >= the previous one
    (deny > approve > allow), so the final decision is never below the static floor."""
    rank = policy.RANK
    n = 0
    for case in _grid():
        decision, trace = _call_trace(case)
        kinds = [k for _, k in trace]
        assert all(rank[a] <= rank[b] for a, b in itertools.pairwise(kinds)), (case, trace)
        assert decision.kind == kinds[-1]
        assert rank[decision.kind] >= rank[kinds[0]]
        n += 1
    assert n > 1000


def test_each_escalator_only_raises() -> None:
    """No escalator may ever propose ``allow`` (the bottom), only approve or deny."""
    for case in _grid():
        inp = policy.PolicyInput.build(
            case["tool"],
            case["args"],
            case["mode"],
            case["state"],
            case["judge_confidence"],
            case["calibrated"],
            tool_call_id=case["tool_call_id"],
            dry_run=case["dry_run"],
            has_inverse=case["has_inverse"],
        )
        for name, esc in policy.ESCALATORS:
            out = esc(inp)
            assert out is None or out[0] in ("approve", "deny"), (name, out)


def test_a_lowering_escalator_cannot_lower(monkeypatch: pytest.MonkeyPatch) -> None:
    rogue = ("rogue", lambda _inp: ("allow", "rogue says allow"))
    monkeypatch.setattr(policy, "ESCALATORS", (*policy.ESCALATORS, rogue))
    assert ev("rollout_undo", mode=RunMode.REVIEW).kind == "approve"
    assert ev("rollout_undo", mode=RunMode.READ_ONLY).kind == "deny"


def test_policy_table() -> None:
    table = policy.policy_table()
    pairs = {(r.mode, r.tier) for r in table.rows}
    assert pairs == set(itertools.product(RunMode, Tier))
    assert table.protected_namespaces == ["kube-system", "monitoring", "prod"]
    assert table.max_mutations_per_run == 3
    assert table.autonomous_min_support == 0.8
    assert any("one mutation" in a for a in table.always)
