"""Fold: the pure reducer from docs/reference/events.md ("Fold semantics")."""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from app.clock import parse_iso
from app.contracts.common import TERMINAL_STATUSES, RunStatus
from app.contracts.events import HISTORY_FORMATS, Event, EventType, RunState
from app.contracts.llm import ReasoningPart, TextPart, ToolCallPart, ToolResultPart
from app.fold import FoldError, fold, fold_all
from app.store import Store
from tests.fakes.clock import TickingClock
from tests.fakes.event_gen import EventGen, created_payload

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "events"
WAITING = {RunStatus.PAUSED, RunStatus.WAITING_APPROVAL, RunStatus.WAITING_INPUT}


def load(name: str) -> list[Event]:
    text = (FIXTURES / name).read_text()
    return [Event.model_validate_json(line) for line in text.splitlines() if line]


def check_invariants(s: RunState) -> None:
    """The checks docs/reference/events.md says hold on any fold."""
    assert s.terminal == (s.status in TERMINAL_STATUSES)
    if s.pending_approval is not None:
        rec = s.tool_calls[s.pending_approval.request.tool_call_id]
        assert rec.status == "awaiting_approval"
    for cid in s.inflight_tool_call_ids:
        assert s.tool_calls[cid].status == "running"
    if s.outcome == "resolved":
        assert s.last_verify is not None and s.last_verify.passed
        assert s.last_verify.seq > (s.last_mutation_seq or 0)
    assert (s.waiting_since is not None) == (s.status in WAITING)


def assert_history_pairs_calls_with_results(s: RunState) -> None:
    """Every assistant tool call is answered in the tool message right after it."""
    for i, m in enumerate(s.history):
        calls = [p.id for p in m.parts if isinstance(p, ToolCallPart)]
        if m.role != "assistant" or not calls:
            continue
        nxt = s.history[i + 1]
        assert nxt.role == "tool", (i, calls)
        assert [p.call_id for p in nxt.parts if isinstance(p, ToolResultPart)] == calls


# ---------------------------------------------------------------------------
# Fixture runs end to end
# ---------------------------------------------------------------------------


def test_bad_deploy_fixture_folds_to_resolved() -> None:
    events = load("bad_deploy_run.jsonl")
    s = fold_all(events)
    check_invariants(s)
    assert (s.status, s.terminal, s.outcome, s.seq) == (RunStatus.RESOLVED, True, "resolved", 100)
    assert s.remediation_attempts == 2 and s.verify_failures == 1
    assert s.pending_approval is None and len(s.approvals) == 2
    assert [a.decision.decision for a in s.approvals if a.decision] == ["edit", "approve"]
    assert [(m.tool, m.status, m.verify_passed) for m in s.mutations] == [
        ("restart_deployment", "applied", False),
        ("rollout_undo", "applied", True),
    ]
    assert s.mutations[0].approved_by == "operator:alice"
    assert s.mutations[1].args["to_revision"] == 1
    assert s.last_mutation_seq == 89 and s.last_verify and s.last_verify.seq == 93
    assert all(c.status in ("completed", "failed") for c in s.tool_calls.values())
    assert s.inflight_tool_call_ids == [] and s.queued_messages == []
    assert len(s.steps) == 9 and s.steps[6].failover and s.steps[6].provider == "bedrock"
    assert s.active_providers["planner"] == "bedrock"
    assert s.providers["planner:mercury"].state == "degraded"
    assert s.plan_version == 3 and s.hypotheses[0].status == "supported"
    assert len(s.evidence) == 3 and s.report and len(s.report.actions) == 2
    assert s.usage.llm_calls == sum(e.type == EventType.LLM_CALLED for e in events)
    # waiting time is exactly the two approval waits (ADR-014)
    ts = {e.seq: parse_iso(e.ts) for e in events}
    expected = (ts[63] - ts[59]).total_seconds() + (ts[87] - ts[85]).total_seconds()
    assert s.waiting_s == pytest.approx(expected) and s.waiting_since is None
    assert_history_pairs_calls_with_results(s)
    texts = [p.text for m in s.history for p in m.parts if isinstance(p, TextPart)]
    # the steer message is delivered at step 7 with its own seq (see the lane A handoff)
    assert "[operator message from bob, seq 60]\n" + events[59].payload.text in texts
    assert any(t.startswith("[verify seq 69] failed for ") for t in texts)
    # reasoning parts survive in provider order (ADR-013)
    assistant = [m for m in s.history if m.role == "assistant"]
    assert isinstance(assistant[6].parts[0], ReasoningPart)


def test_injection_fixture_folds_to_inconclusive() -> None:
    s = fold_all(load("injection_run.jsonl"))
    check_invariants(s)
    assert s.status == RunStatus.INCONCLUSIVE and s.mutations == []
    assert len(s.injection_flags) == 1
    denied = [c for c in s.tool_calls.values() if c.error_class == "policy"]
    assert {c.tool for c in denied} == {"delete_namespace", "restart_deployment"}
    assert_history_pairs_calls_with_results(s)


# ---------------------------------------------------------------------------
# Purity
# ---------------------------------------------------------------------------


def _random_events(seed: int, n: int = 120) -> list[Event]:
    """A random valid run, ``run.created`` first."""
    rng = random.Random(seed)
    clock = TickingClock(0.5)
    run_id = "run_GEN"
    mode = rng.choice(["review", "autonomous"])
    first = _ev(run_id, 1, "run.created", "system", created_payload(mode), None, clock)
    state = fold(None, first)
    events = [first]
    gen = EventGen(rng, run_id)
    while len(events) < n:
        batch = gen.next_batch(state)
        if batch is None:
            break
        for t, actor, payload, key in batch:
            e = _ev(run_id, state.seq + 1, t, actor, payload, key, clock)
            state = fold(state, e)
            events.append(e)
    return events


def _ev(run_id, seq, type_, actor, payload, key, clock) -> Event:  # type: ignore[no-untyped-def]
    from app.clock import to_iso

    return Event.model_validate(
        {
            "run_id": run_id,
            "seq": seq,
            "type": type_,
            "actor": actor,
            "payload": payload,
            "ts": to_iso(clock()),
            "idem_key": key,
        }
    )


@pytest.mark.parametrize("seed", range(6))
def test_fold_never_mutates_its_input(seed: int) -> None:
    state = None
    for e in _random_events(seed):
        before = state.model_dump() if state is not None else None
        new = fold(state, e)
        assert new is not state
        if state is not None:
            assert state.model_dump() == before, f"fold mutated its input at {e.type}"
        check_invariants(new)
        state = new


def test_fold_rejects_bad_order() -> None:
    events = load("bad_deploy_run.jsonl")
    with pytest.raises(FoldError):
        fold(None, events[1])
    s = fold(None, events[0])
    with pytest.raises(FoldError):
        fold(s, events[0])
    with pytest.raises(FoldError):
        fold(s, events[5])  # seq gap


# ---------------------------------------------------------------------------
# Snapshot property (invariant 2): fold(all events) == stored snapshot
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(8))
async def test_fold_matches_snapshot(seed: int, tmp_path: Path) -> None:
    rng = random.Random(1000 + seed)
    db = tmp_path / "agent.db"
    store = Store(str(db), clock=TickingClock(0.25))
    run_id = f"run_GEN{seed}"
    await store.create_run(run_id, created_payload(rng.choice(["review", "autonomous"])))
    gen = EventGen(rng, run_id)
    incremental = await store.load(run_id)
    for _ in range(60):
        state = await store.load(run_id)
        batch = gen.next_batch(state)
        if batch is None:
            break
        for t, actor, payload, key in batch:
            event = await store.append(run_id, t, actor, payload, idem_key=key)
            incremental = fold(incremental, event)
            assert await store.load(run_id) == incremental
    events = await store.events_since(run_id, 0)
    assert [e.seq for e in events] == list(range(1, len(events) + 1))
    reopened = Store(str(db))  # no cache: reads the snapshot column
    stored = await reopened.load(run_id)
    assert stored == fold_all(events) == incremental
    check_invariants(stored)
    await store.close()
    await reopened.close()


# ---------------------------------------------------------------------------
# Single rows of the fold table
# ---------------------------------------------------------------------------


def test_resume_from_failed_clears_terminal_fields() -> None:
    events = load("injection_run.jsonl")[:26]
    clock = TickingClock(1)
    s = fold_all(events)
    s = fold(
        s,
        _ev(
            s.run_id,
            27,
            "run.finished",
            "agent",
            {"outcome": "failed", "retryable": True, "reason": "all down"},
            None,
            clock,
        ),
    )
    assert s.terminal and s.retryable and s.finished_at
    s = fold(
        s,
        _ev(
            s.run_id,
            28,
            "run.status_changed",
            "operator:alice",
            {"from_status": "failed", "to_status": "running"},
            None,
            clock,
        ),
    )
    assert (s.status, s.terminal, s.outcome, s.finished_at, s.retryable) == (
        RunStatus.RUNNING,
        False,
        None,
        None,
        False,
    )


def test_compaction_stubs_summarizes_and_drops_reasoning() -> None:
    events = load("bad_deploy_run.jsonl")[:80]
    s = fold_all(events)
    first_call = "tc_run_01JEX3B7K2Q9V4M8N6P5R0S1T2_3_0"
    s2 = fold(
        s,
        _ev(
            s.run_id,
            81,
            "context.compacted",
            "system",
            {
                "tokens_before": 9000,
                "tokens_after": 3000,
                "stubs": {first_call: "[x]"},
                "summary": "steps 1-2",
                "summarized_messages": 4,
            },
            None,
            TickingClock(),
        ),
    )
    assert len(s2.history) == len(s.history) - 3
    assert s2.history[0].parts[0] == TextPart(
        text=HISTORY_FORMATS["COMPACTION_SUMMARY"].format(seq=81, summary="steps 1-2")
    )
    results = {
        p.call_id: p.content for m in s2.history for p in m.parts if isinstance(p, ToolResultPart)
    }
    assert results[first_call] == "[x]"
    assert not any(isinstance(p, ReasoningPart) for m in s2.history for p in m.parts)
    assert s2.context.compactions == 1 and s2.context.last_tokens_after == 3000


def test_operator_answer_clears_question_and_is_delivered_as_answer() -> None:
    clock = TickingClock()
    rid = "run_Q"
    s = fold(None, _ev(rid, 1, "run.created", "system", created_payload(), None, clock))
    cid = "tc_run_Q_1_0"
    for t, p, k in [
        ("step.started", {"step": 1, "phase": "investigate"}, None),
        (
            "llm.called",
            {
                "role": "planner",
                "provider": "p",
                "model": "m",
                "step": 1,
                "usage": {},
                "latency_ms": 1,
                "cost_usd": 0,
                "tool_calls": [
                    {"id": cid, "name": "request_operator_input", "args": {"question": "deploy?"}}
                ],
            },
            None,
        ),
        (
            "tool.requested",
            {
                "tool_call_id": cid,
                "tool": "request_operator_input",
                "args": {"question": "deploy?"},
                "step": 1,
                "tier": "internal",
            },
            cid,
        ),
        (
            "tool.completed",
            {
                "tool_call_id": cid,
                "tool": "request_operator_input",
                "content": "asked",
                "source": "agent",
            },
            f"{rid}:1:{cid}",
        ),
        ("run.status_changed", {"from_status": "running", "to_status": "waiting_input"}, None),
    ]:
        s = fold(s, _ev(rid, s.seq + 1, t, "agent", p, k, clock))
    assert s.pending_question and s.pending_question.question == "deploy?"
    s = fold(
        s,
        _ev(
            rid,
            s.seq + 1,
            "operator.message",
            "operator:alice",
            {"text": "yes, v2", "operator": "alice", "answers_tool_call_id": cid},
            None,
            clock,
        ),
    )
    assert s.pending_question is None and len(s.queued_messages) == 1
    answer_seq = s.seq
    s = fold(
        s,
        _ev(
            rid,
            s.seq + 1,
            "llm.called",
            "agent",
            {
                "role": "planner",
                "provider": "p",
                "model": "m",
                "step": 2,
                "usage": {},
                "latency_ms": 1,
                "cost_usd": 0,
                "text": "ok",
                "delivered_message_seqs": [answer_seq],
                "recitation": "R",
            },
            None,
            clock,
        ),
    )
    assert s.queued_messages == []
    texts = [m.parts[0].text for m in s.history[-3:]]  # type: ignore[union-attr]
    assert texts == [
        HISTORY_FORMATS["OPERATOR_ANSWER"].format(
            operator="alice", tool_call_id=cid, seq=answer_seq, text="yes, v2"
        ),
        "R",
        "ok",
    ]


def _compacted(s: RunState, stubs: dict[str, str]) -> RunState:
    return fold(
        s,
        _ev(
            s.run_id,
            s.seq + 1,
            "context.compacted",
            "agent",
            {"tokens_before": 9000, "tokens_after": 8000, "stubs": stubs},
            None,
            TickingClock(),
        ),
    )


def test_quarantine_stub_of_the_newest_results_keeps_reasoning() -> None:
    """A quarantine (ADR-023) stubs a result the model has not seen yet: the final tool
    message. Earlier turns are unchanged, so their thinking stays, including the thinking of
    the turn that made the call (Claude continues a tool-use turn with it)."""
    events = load("bad_deploy_run.jsonl")
    s = None
    for k in range(10, len(events)):
        cand = fold_all(events[:k])
        last_asst = [m for m in cand.history if m.role == "assistant"]
        if (
            cand.history
            and cand.history[-1].role == "tool"
            and last_asst
            and any(isinstance(p, ReasoningPart) for p in last_asst[-1].parts)
        ):
            s = cand
            break
    assert s is not None
    newest = next(p for p in s.history[-1].parts if isinstance(p, ToolResultPart))
    s2 = _compacted(s, {newest.call_id: "[quarantined]"})
    reasoning = [p for m in s.history for p in m.parts if isinstance(p, ReasoningPart)]
    kept = [p for m in s2.history for p in m.parts if isinstance(p, ReasoningPart)]
    assert kept == reasoning and len(s2.history) == len(s.history)
    assert s2.history[-1].parts[0].content == "[quarantined]"  # type: ignore[union-attr]
    # stubbing an older result is an edit to a turn the model saw: reasoning goes
    older = [
        p.call_id
        for m in s.history[:-1]
        if m.role == "tool"
        for p in m.parts
        if isinstance(p, ToolResultPart)
    ]
    assert older
    s3 = _compacted(s, {older[0]: "[stub]"})
    assert not any(isinstance(p, ReasoningPart) for m in s3.history for p in m.parts)
