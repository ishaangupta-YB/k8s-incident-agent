"""RunExecutor: crash recovery, leases, approvals across restarts, pause and cancel."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.contracts.common import RunMode, RunStatus
from app.contracts.llm import FailoverNotice, FailoverReason, ProviderChainExhausted
from app.store import DuplicateEvent
from tests.fakes.cluster import SimulatedCrash
from tests.fakes.harness import make_env
from tests.fakes.llm import call, conclude, resp

UNDO = call("rollout_undo", ns="demo", name="api")


def _script() -> list:
    return [
        resp(UNDO, text="revision 2 is bad; roll back"),
        resp(conclude("resolved", root_cause="bad revision 2", confidence=0.9)),
    ]


async def _crash_then_recover(tmp_path: Path, *, after_apply: bool):  # type: ignore[no-untyped-def]
    script = _script()
    a = make_env(tmp_path, script)
    run_id = await a.start(RunMode.AUTONOMOUS)
    if after_apply:
        a.backend.crash_after_apply = True
    else:
        a.backend.crash_before_apply = True
    with pytest.raises(SimulatedCrash):
        await a.executor.drive(run_id)
    crashed = await a.store.load(run_id)
    assert crashed.status == RunStatus.RUNNING and len(crashed.inflight_tool_call_ids) == 1
    # a killed process never releases its lease: model that, then let it expire
    assert await a.store.acquire_lease(run_id, "w1", ttl_s=30)
    b = make_env(tmp_path, script, backend=a.backend, clock=a.clock, worker="w2")
    assert await b.executor.recover_on_startup() == []
    a.clock.advance(31)
    assert await b.executor.recover_on_startup() == [run_id]
    await b.executor.join_all()
    state = await b.check(run_id)
    events = await b.events(run_id)
    cid = crashed.inflight_tool_call_ids[0]
    mine = [e for e in events if getattr(e.payload, "tool_call_id", None) == cid]
    return a.backend, state, mine


async def test_crash_mid_mutation_resumes_without_duplicate(tmp_path: Path) -> None:
    """E1: crash after the mutation landed, before tool.completed. Recovery records it as
    reconciled and never runs it again."""
    backend, state, mine = await _crash_then_recover(tmp_path, after_apply=True)
    assert backend.mutation_count == 1
    started = [e for e in mine if e.type == "tool.started"]
    completed = [e for e in mine if e.type == "tool.completed"]
    assert len(started) == 1 and len(completed) == 1
    assert completed[0].payload.reconciled is True
    assert state.mutations[0].status == "applied" and state.mutations[0].reconciled
    assert state.status == RunStatus.RESOLVED and state.last_verify and state.last_verify.passed


async def test_crash_before_mutation_lands_retries_once_with_same_idem_key(
    tmp_path: Path,
) -> None:
    backend, state, mine = await _crash_then_recover(tmp_path, after_apply=False)
    assert backend.mutation_count == 1
    started = [e for e in mine if e.type == "tool.started"]
    assert [e.payload.attempt for e in started] == [1, 2]
    assert started[0].payload.idem_key == started[1].payload.idem_key == backend.applied[0][1]
    completed = [e for e in mine if e.type == "tool.completed"]
    assert len(completed) == 1 and completed[0].payload.reconciled is False
    assert state.status == RunStatus.RESOLVED


async def test_restart_preserves_pending_approval(tmp_path: Path) -> None:
    """E2: a run waiting for approval survives a restart; nothing re-drives it until the
    decision, and the operator is not asked twice."""
    script = _script()
    a = make_env(tmp_path, script)
    run_id = await a.start(RunMode.REVIEW)
    state = await a.executor.drive(run_id)
    assert state.status == RunStatus.WAITING_APPROVAL and state.pending_approval
    approval_id = state.pending_approval.approval_id
    n_events = len(await a.events(run_id))

    b = make_env(tmp_path, script, backend=a.backend, clock=a.clock, worker="w2")
    assert await b.executor.recover_on_startup() == []
    assert len(await b.events(run_id)) == n_events
    reloaded = await b.store.load(run_id)
    assert reloaded.pending_approval and reloaded.pending_approval.approval_id == approval_id

    await b.executor.decide_approval(run_id, approval_id, "approve", operator="alice")
    final = await b.executor.join(run_id)
    await b.check(run_id)
    assert final.status == RunStatus.RESOLVED and a.backend.mutation_count == 1
    assert (await b.types(run_id)).count("approval.requested") == 1
    assert len(a.llm.requests) + len(b.llm.requests) == 2
    assert final.mutations[0].approved_by == "operator:alice"
    with pytest.raises(DuplicateEvent):  # E3 through the runtime: the API answers 409
        await b.executor.decide_approval(run_id, approval_id, "reject", operator="bob")


async def test_crash_between_decision_and_execution_executes_without_asking(
    tmp_path: Path,
) -> None:
    """The ``approved`` status: recovery executes the decided call, it never re-asks."""
    script = _script()
    a = make_env(tmp_path, script)
    run_id = await a.start(RunMode.REVIEW)
    state = await a.executor.drive(run_id)
    assert state.pending_approval
    ap = state.pending_approval
    await a.store.append(
        run_id,
        "approval.decided",
        "operator:alice",
        {
            "approval_id": ap.approval_id,
            "tool_call_id": ap.request.tool_call_id,
            "decision": "approve",
            "operator": "alice",
        },
        idem_key=ap.approval_id,
    )  # then the process dies
    b = make_env(tmp_path, script, backend=a.backend, clock=a.clock, worker="w2")
    assert await b.executor.recover_on_startup() == [run_id]
    final = await b.executor.join(run_id)
    await b.check(run_id)
    assert final.status == RunStatus.RESOLVED and a.backend.mutation_count == 1
    assert (await b.types(run_id)).count("approval.requested") == 1


async def test_expired_lease_redriven(tmp_path: Path) -> None:
    """E38: a run leased by a dead worker is re-driven once the lease expires."""
    env = make_env(tmp_path, [resp(conclude("inconclusive"))])
    run_id = await env.start()
    assert await env.store.acquire_lease(run_id, "dead-worker", ttl_s=30)
    assert await env.executor.recover_on_startup() == []
    assert (await env.executor.drive(run_id)).step == 0  # lease held: drive is a no-op
    env.clock.advance(31)
    assert await env.executor.recover_on_startup() == [run_id]
    final = await env.executor.join(run_id)
    assert final.status == RunStatus.INCONCLUSIVE
    assert (await env.store.lease_info(run_id))[0] is None


async def test_pause_at_boundary(tmp_path: Path) -> None:
    """E30: pause during a tool call takes effect after the tool, at the next boundary."""
    script = [
        resp(call("list_pods", ns="demo"), call("get_events", ns="demo")),
        resp(conclude("inconclusive")),
    ]
    env = make_env(tmp_path, script)
    run_id = await env.start()

    async def pause_once(tool: str) -> None:
        env.backend.on_read = None
        await env.executor.pause(run_id, "alice", "look at it")

    env.backend.on_read = pause_once
    state = await env.executor.drive(run_id)
    assert state.status == RunStatus.PAUSED and not state.pause_requested
    types = await env.types(run_id)
    i_ctl = types.index("run.control_requested")
    assert i_ctl < types.index("tool.completed") < types.index("run.status_changed")
    assert len(env.llm.requests) == 1
    assert [c.status for c in state.tool_calls.values()] == ["completed", "requested"]
    assert await env.executor.recover_on_startup() == []  # paused runs wait for resume

    assert await env.executor.resume(run_id, "alice")
    final = await env.executor.join(run_id)
    await env.check(run_id)
    assert final.status == RunStatus.INCONCLUSIVE and final.waiting_since is None
    assert [c.status for c in final.tool_calls.values()][:2] == ["completed", "completed"]


async def test_cancel_reports_applied(tmp_path: Path) -> None:
    """E29 / invariant 14: cancel mid-mutation reconciles, reports "applied, not reverted"
    and never reverts."""
    env = make_env(tmp_path, [resp(UNDO)])
    run_id = await env.start(RunMode.AUTONOMOUS)
    gate = asyncio.Event()

    async def block(tool: str) -> None:
        await gate.wait()  # the mutation landed; the process is still inside the call

    env.backend.on_mutation = block
    env.executor.spawn(run_id)
    for _ in range(200):
        if env.backend.mutation_count:
            break
        await asyncio.sleep(0.01)
    assert env.backend.mutation_count == 1
    assert await env.executor.cancel(run_id, "alice", "wrong incident")
    state = await env.check(run_id)
    assert state.status == RunStatus.CANCELLED and env.backend.mutation_count == 1
    (action,) = state.report.actions if state.report else []
    assert (action.tool, action.applied, action.reverted) == ("rollout_undo", True, False)
    assert "applied, not reverted" in state.report.summary  # type: ignore[union-attr]
    assert state.tool_calls[action.tool_call_id].reconciled
    assert not await env.executor.cancel(run_id, "alice")  # idempotent


async def test_cancel_while_waiting_closes_the_approval(tmp_path: Path) -> None:
    env = make_env(tmp_path, _script())
    run_id = await env.start(RunMode.REVIEW)
    await env.executor.drive(run_id)
    await env.executor.cancel(run_id, "alice")
    state = await env.check(run_id)
    assert state.status == RunStatus.CANCELLED and state.pending_approval is None
    assert state.approvals[0].decision and state.approvals[0].decision.decision == "reject"
    (rec,) = state.tool_calls.values()
    assert rec.error_class == "cancelled" and env.backend.mutation_count == 0


async def test_all_providers_down_resumable(tmp_path: Path) -> None:
    """E23: the run ends failed + retryable; resume reuses the step and goes on."""
    notice = FailoverNotice(
        role="planner",
        from_provider="mercury",
        to_provider=None,
        reason=FailoverReason.DEAD,
        status_code=401,
    )
    script = [ProviderChainExhausted("planner", [], [notice]), resp(conclude("inconclusive"))]
    env = make_env(tmp_path, script)
    run_id = await env.start()
    state = await env.executor.drive(run_id)
    assert (state.status, state.retryable) == (RunStatus.FAILED, True)
    assert state.providers["planner:mercury"].state == "dead"
    assert await env.executor.resume(run_id, "alice")
    final = await env.executor.join(run_id)
    await env.check(run_id)
    assert final.status == RunStatus.INCONCLUSIVE and len(final.steps) == 1
