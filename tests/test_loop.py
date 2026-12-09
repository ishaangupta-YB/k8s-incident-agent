"""The agent loop: policy order, approvals, verify, conclude, prompts and context."""

from __future__ import annotations

from pathlib import Path

from app.agent import loop_detector
from app.agent.context import unanswered_calls
from app.agent.prompts import build_system_prompt
from app.contracts.common import Budgets, RunMode, RunStatus
from app.contracts.llm import Message, TextPart, ToolCallPart, ToolResultPart
from tests.fakes.harness import make_env
from tests.fakes.llm import call, conclude, resp

UNDO = call("rollout_undo", ns="demo", name="api")
SCALE = call("scale", ns="demo", name="api", replicas=2)
PODS = call("list_pods", ns="demo")


def _texts(msgs: list[Message]) -> list[str]:
    return [p.text for m in msgs for p in m.parts if isinstance(p, TextPart)]


async def test_one_mutation_per_turn(tmp_path: Path) -> None:
    """E14: calls are evaluated in order with state reloaded after each policy decision, so
    the injected policy sees the first mutation and denies the second."""
    env = make_env(tmp_path, [resp(UNDO, SCALE), resp(conclude("inconclusive"))])
    run_id = await env.start(RunMode.AUTONOMOUS)
    state = await env.executor.drive(run_id)
    await env.check(run_id)
    undo, scale = list(state.tool_calls.values())[:2]
    assert undo.status == "completed" and undo.policy and undo.policy.kind == "allow"
    assert (scale.status, scale.error_class) == ("failed", "policy")
    assert scale.message == "one mutation at a time"
    assert env.backend.mutation_count == 1 and len(state.mutations) == 1
    seen = {c["tool_call_id"]: c["seen_seq"] for c in env.policy.calls}
    assert seen[scale.id] > undo.requested_seq and seen[scale.id] > seen[undo.id]
    # the denial reached the model as an error tool_result (invariant 9)
    results = [
        p
        for m in env.llm.requests[1].messages
        for p in m.parts
        if isinstance(p, ToolResultPart) and p.call_id == scale.id
    ]
    assert results and results[0].is_error


async def test_one_mutation_per_turn_in_review_mode(tmp_path: Path) -> None:
    env = make_env(tmp_path, [resp(UNDO, SCALE), resp(conclude("inconclusive"))])
    run_id = await env.start(RunMode.REVIEW)
    state = await env.executor.drive(run_id)
    assert state.status == RunStatus.WAITING_APPROVAL and state.pending_approval
    await env.executor.decide_approval(
        run_id, state.pending_approval.approval_id, "approve", operator="alice"
    )
    final = await env.executor.join(run_id)
    await env.check(run_id)
    assert env.backend.mutation_count == 1
    assert [c.error_class for c in final.tool_calls.values()][:2] == [None, "policy"]


async def test_conclude_requires_verify(tmp_path: Path) -> None:
    """E28 / invariant 8: resolved is rejected by code after a failed verify."""
    env = make_env(tmp_path, [resp(UNDO), resp(conclude("resolved")), resp(conclude())])
    env.backend.healthy_after = set()  # the undo does not fix it: verify fails
    run_id = await env.start(RunMode.AUTONOMOUS)
    state = await env.executor.drive(run_id)
    await env.check(run_id)
    assert state.status == RunStatus.INCONCLUSIVE and state.last_verify
    assert not state.last_verify.passed
    claims = [c for c in state.tool_calls.values() if c.tool == "conclude"]
    assert (claims[0].status, claims[0].error_class) == ("failed", "precondition")
    assert claims[1].status == "completed"


async def test_conclude_resolved_without_any_verify_is_rejected(tmp_path: Path) -> None:
    env = make_env(tmp_path, [resp(conclude("resolved")), resp(conclude())])
    run_id = await env.start()
    state = await env.executor.drive(run_id)
    first = next(iter(state.tool_calls.values()))
    assert first.error_class == "precondition" and state.outcome == "inconclusive"


async def test_self_healed_conclude_appends_a_passing_verify_first(tmp_path: Path) -> None:
    """E6 (P0 review): no mutation, healthy target: verify.result, then resolved."""
    env = make_env(tmp_path, [resp(conclude("resolved"))])
    env.backend.dep.healthy = True
    run_id = await env.start()
    state = await env.executor.drive(run_id)
    await env.check(run_id)
    (cid,) = state.tool_calls
    assert state.status == RunStatus.RESOLVED and state.last_verify
    assert state.last_verify.mutation_call_id == cid and state.mutations == []


async def test_edited_approval_runs_the_edited_action_with_a_note(tmp_path: Path) -> None:
    """E25: edit re-runs policy (edited=true) and the result says what really ran."""
    env = make_env(tmp_path, [resp(UNDO), resp(conclude())])
    run_id = await env.start()
    state = await env.executor.drive(run_id)
    assert state.pending_approval
    await env.executor.decide_approval(
        run_id, state.pending_approval.approval_id, "edit", operator="alice",
        edited_tool="restart_deployment", edited_args={"ns": "demo", "name": "api"},
    )  # fmt: skip
    final = await env.executor.join(run_id)
    await env.check(run_id)
    events = await env.events(run_id)
    rechecks = [e for e in events if e.type == "policy.decided" and e.payload.edited]
    assert len(rechecks) == 1 and rechecks[0].payload.tool == "restart_deployment"
    done = next(e for e in events if e.type == "tool.completed")
    assert done.payload.content.startswith(
        '[operator alice edited this action to restart_deployment({"name": "api", "ns": "demo"})]'
    )
    assert env.backend.applied[0][0] == "restart_deployment"
    assert final.mutations[0].tool == "restart_deployment"


async def test_rejection_is_fed_back_as_an_error_result(tmp_path: Path) -> None:
    """E26: reject -> tool.failed(rejected) -> the model sees the reason."""
    env = make_env(tmp_path, [resp(UNDO), resp(conclude())])
    run_id = await env.start()
    state = await env.executor.drive(run_id)
    assert state.pending_approval
    await env.executor.decide_approval(
        run_id,
        state.pending_approval.approval_id,
        "reject",
        operator="alice",
        reason="needs a change ticket",
    )
    final = await env.executor.join(run_id)
    await env.check(run_id)
    assert next(iter(final.tool_calls.values())).error_class == "rejected"
    assert env.backend.mutation_count == 0
    errors = [
        p.content
        for m in env.llm.requests[1].messages
        for p in m.parts
        if isinstance(p, ToolResultPart) and p.is_error
    ]
    assert errors == ["error (rejected): needs a change ticket (operator alice)"]


async def test_approval_expiry_rejects(tmp_path: Path) -> None:
    env = make_env(tmp_path, [resp(UNDO), resp(conclude())])
    run_id = await env.start()
    state = await env.executor.drive(run_id)
    assert state.pending_approval
    await env.executor.expire_approval(run_id, state.pending_approval.approval_id)
    final = await env.executor.join(run_id)
    assert next(iter(final.tool_calls.values())).error_class == "expired"
    assert final.approvals[0].decision and final.approvals[0].decision.operator == "system"


async def test_steer_queued_while_waiting_is_delivered_on_resume(tmp_path: Path) -> None:
    """E32: a steer message during an approval wait reaches the next model call."""
    env = make_env(tmp_path, [resp(UNDO), resp(conclude())])
    run_id = await env.start()
    state = await env.executor.drive(run_id)
    assert state.pending_approval
    after = await env.executor.post_message(run_id, "v2 shipped 15 min ago", "bob")
    seq = after.queued_messages[0].seq
    await env.executor.decide_approval(
        run_id, state.pending_approval.approval_id, "approve", operator="alice"
    )
    final = await env.executor.join(run_id)
    await env.check(run_id)
    expected = f"[operator message from bob, seq {seq}]\nv2 shipped 15 min ago"
    assert expected in _texts(env.llm.requests[1].messages)
    assert expected in _texts(final.history) and final.queued_messages == []


async def test_request_operator_input_waits_for_the_answer(tmp_path: Path) -> None:
    ask = call("request_operator_input", question="Was there a deploy?")
    env = make_env(tmp_path, [resp(ask), resp(conclude())])
    run_id = await env.start()
    state = await env.executor.drive(run_id)
    assert state.status == RunStatus.WAITING_INPUT and state.pending_question
    cid = state.pending_question.tool_call_id
    await env.executor.post_message(run_id, "yes, v2", "alice", answers_tool_call_id=cid)
    final = await env.executor.join(run_id)
    await env.check(run_id)
    assert final.status == RunStatus.INCONCLUSIVE
    assert any(
        t.startswith(f"[operator answer from alice to {cid}")
        for t in _texts(env.llm.requests[1].messages)
    )


async def test_unknown_tool_denied(tmp_path: Path) -> None:
    """E13 / ADR-011: requested, denied by policy, answered with an error."""
    env = make_env(tmp_path, [resp(call("delete_namespace", ns="demo")), resp(conclude())])
    run_id = await env.start()
    state = await env.executor.drive(run_id)
    await env.check(run_id)
    rec = next(iter(state.tool_calls.values()))
    assert (rec.tool, rec.error_class, rec.tier) == ("delete_namespace", "policy", None)


async def test_invalid_args_and_guards_fail_before_policy(tmp_path: Path) -> None:
    env = make_env(tmp_path, [resp(call("get_logs", ns="demo"), PODS), resp(conclude())])
    env.registry.guard_reasons["list_pods"] = ["namespace not allowed"]
    run_id = await env.start()
    state = await env.executor.drive(run_id)
    logs, pods = list(state.tool_calls.values())[:2]
    assert (logs.error_class, pods.error_class) == ("invalid_args", "guard")
    assert {c["tool"] for c in env.policy.calls} == {"conclude"}


async def test_read_retry(tmp_path: Path) -> None:
    """E10: transient READ errors retry with the same call id; attempts get tool.started."""
    env = make_env(tmp_path, [resp(PODS), resp(conclude())])
    env.backend.transient_reads = 2
    run_id = await env.start()
    state = await env.executor.drive(run_id)
    events = await env.events(run_id)
    assert [e.payload.attempt for e in events if e.type == "tool.started"] == [1, 2, 3]
    assert next(iter(state.tool_calls.values())).status == "completed"


async def test_failed_verify_twice_escalates(tmp_path: Path) -> None:
    env = make_env(tmp_path, [resp(UNDO), resp(SCALE), resp(conclude())])
    env.backend.healthy_after = set()
    run_id = await env.start(RunMode.AUTONOMOUS)
    state = await env.executor.drive(run_id)
    await env.check(run_id)
    assert state.status == RunStatus.ESCALATED and state.remediation_attempts == 2


async def test_budget_exceeded_ends_the_run(tmp_path: Path) -> None:
    env = make_env(tmp_path, [resp(PODS), resp(PODS)])
    run_id = await env.start(budgets=Budgets(max_steps=2))
    state = await env.executor.drive(run_id)
    await env.check(run_id)
    assert state.status == RunStatus.BUDGET_EXCEEDED and state.step == 2
    assert state.budget_warnings == ["steps"] and "steps 2/2" in (state.status_reason or "")


async def test_loop_detector_nudges_then_stops(tmp_path: Path) -> None:
    """E16: the third identical call nudges, the fourth ends the run inconclusive."""
    env = make_env(tmp_path, [resp(PODS) for _ in range(6)])
    run_id = await env.start()
    state = await env.executor.drive(run_id)
    await env.check(run_id)
    assert state.status == RunStatus.INCONCLUSIVE and state.loop_trips == 2
    assert len(env.llm.requests) == 4
    assert any("loop detected (repeat, 3x list_pods)" in t for t in _texts(state.history))
    assert loop_detector.call_hash("a", {"x": 1, "y": 2}) == loop_detector.call_hash(
        "a", {"y": 2, "x": 1}
    )


async def test_system_prompt_and_tools_are_byte_stable(tmp_path: Path) -> None:
    """Invariant 10: identical system prompt and tool list on every request of a run."""
    env = make_env(tmp_path, [resp(PODS), resp(call("get_events", ns="demo")), resp(conclude())])
    run_id = await env.start()
    await env.executor.drive(run_id)
    systems = {r.system for r in env.llm.requests}
    tools = {tuple(t.model_dump_json() for t in r.tools) for r in env.llm.requests}
    assert len(systems) == 1 and len(tools) == 1 and len(env.llm.requests) == 3
    specs = env.registry.specs()
    assert build_system_prompt(specs) == build_system_prompt(env.registry.specs())
    assert "do not repeat a denied action unchanged" in build_system_prompt(specs).lower()
    assert "inconclusive" in build_system_prompt(specs)


async def test_history_is_append_only_and_matches_what_the_model_saw(tmp_path: Path) -> None:
    """ADR-016: each request is brief + previous history + new recitation, so request N+1
    extends request N."""
    env = make_env(
        tmp_path, [resp(PODS, text="look"), resp(call("get_events", ns="demo")), resp(conclude())]
    )
    run_id = await env.start()
    state = await env.executor.drive(run_id)
    r1, r2, r3 = (r.messages for r in env.llm.requests)
    assert r2[: len(r1)] == r1 and r3[: len(r2)] == r2
    assert r1[-1].parts[0].text.startswith("[state before step 1]")  # type: ignore[union-attr]
    assert state.history[: len(r3) - 1] == r3[1:]  # history = the requests minus the brief
    assert r1[1:] == state.history[: len(r1) - 1]
    assert unanswered_calls(state.history) == []
    assert all(
        isinstance(p, ToolCallPart) for p in state.history[-2].parts if not isinstance(p, TextPart)
    )
