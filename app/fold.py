"""Pure reducer: ``fold(state, event) -> RunState`` (invariant 2).

The spec is the "Fold semantics" table in ``docs/reference/events.md``; ``web/src/lib/fold.ts``
implements the same table. Every handler returns an update dict and ``fold`` applies it with
``model_copy(update=...)``. ``model_copy`` neither validates nor deep-copies, so handlers
always build new lists, dicts and models and never mutate anything reachable from the input.

One documented deviation: operator messages delivered at ``llm.called`` are rendered with the
seq of their own ``operator.message`` event, not the ``llm.called`` seq. The context builder
renders them before ``llm.called`` exists, and history must equal what the model saw (ADR-016).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from app.clock import parse_iso
from app.contracts.common import TERMINAL_STATUSES, RunStatus
from app.contracts.events import (
    HISTORY_FORMATS,
    ApprovalRecord,
    Event,
    EventType,
    EvidenceSpan,
    InjectionFlag,
    MemoryProposal,
    MutationRecord,
    PendingQuestion,
    ProviderStatus,
    ProviderUsage,
    QueuedMessage,
    RunReport,
    RunState,
    StepRecord,
    ToolCallRecord,
    TriageResult,
    UsageTotals,
    VerifyRecord,
)
from app.contracts.llm import (
    Message,
    ReasoningPart,
    TextPart,
    ToolResultPart,
    Usage,
)
from app.contracts.tools import TOOL_RESULT_WRAPPER

WAITING_STATUSES = frozenset(
    {RunStatus.PAUSED, RunStatus.WAITING_APPROVAL, RunStatus.WAITING_INPUT}
)
_FAILOVER_STATES = {s: s for s in ("dead", "circuit_open", "simulated_outage")}
"""``llm.failover.reason`` -> provider state; every other reason means ``degraded``."""


class FoldError(ValueError):
    """The event cannot follow the state (wrong run, seq gap, missing ``run.created``)."""


Update = dict[str, Any]


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


def fold(state: RunState | None, event: Event) -> RunState:
    """Return the state after ``event``. Never mutates ``state``."""
    if event.type == EventType.RUN_CREATED:
        if state is not None:
            raise FoldError("run.created must be the first event of a run")
        return _run_created(event)
    if state is None:
        raise FoldError(f"{event.type.value} before run.created")
    if event.run_id != state.run_id:
        raise FoldError(f"event of run {event.run_id} folded into {state.run_id}")
    if event.seq != state.seq + 1:
        raise FoldError(f"seq {event.seq} does not follow {state.seq}")
    update = _HANDLERS[event.type](state, event)
    return state.model_copy(update={**update, "seq": event.seq, "updated_at": event.ts})


def fold_all(events: Iterable[Event], state: RunState | None = None) -> RunState:
    for event in events:
        state = fold(state, event)
    if state is None:
        raise FoldError("no events to fold")
    return state


# ---------------------------------------------------------------------------
# Shared renderers (the context builder uses the same strings)
# ---------------------------------------------------------------------------


def render_queued_message(q: QueuedMessage) -> str:
    if q.answers_tool_call_id:
        return HISTORY_FORMATS["OPERATOR_ANSWER"].format(
            operator=q.operator, tool_call_id=q.answers_tool_call_id, seq=q.seq, text=q.text
        )
    return HISTORY_FORMATS["OPERATOR_MESSAGE"].format(operator=q.operator, seq=q.seq, text=q.text)


def _user(text: str) -> Message:
    return Message(role="user", parts=[TextPart(text=text)])


def _seconds(start: str, end: str) -> float:
    return max(0.0, (parse_iso(end) - parse_iso(start)).total_seconds())


def _with_call(s: RunState, call_id: str, **changes: Any) -> dict[str, ToolCallRecord]:
    rec = s.tool_calls.get(call_id)
    if rec is None:
        return s.tool_calls
    return {**s.tool_calls, call_id: rec.model_copy(update=changes)}


def _with_mutation(s: RunState, call_id: str, **changes: Any) -> list[MutationRecord]:
    return [m.model_copy(update=changes) if m.tool_call_id == call_id else m for m in s.mutations]


def _append_result(history: list[Message], part: ToolResultPart) -> list[Message]:
    """Results are grouped per assistant turn in one ``tool`` message."""
    if history and history[-1].role == "tool":
        last = history[-1]
        return [*history[:-1], Message(role="tool", parts=[*last.parts, part])]
    return [*history, Message(role="tool", parts=[part])]


def _close_wait(s: RunState, ts: str) -> Update:
    if s.waiting_since is None:
        return {}
    return {"waiting_s": s.waiting_s + _seconds(s.waiting_since, ts), "waiting_since": None}


def _add_usage(a: Usage, b: Usage) -> Usage:
    return Usage(
        input_tokens=a.input_tokens + b.input_tokens,
        output_tokens=a.output_tokens + b.output_tokens,
        cached_tokens=a.cached_tokens + b.cached_tokens,
        reasoning_tokens=a.reasoning_tokens + b.reasoning_tokens,
        cache_write_tokens=a.cache_write_tokens + b.cache_write_tokens,
    )


def _add_provider_usage(
    pu: ProviderUsage | None, u: Usage, cost: float, latency: int
) -> ProviderUsage:
    pu = pu or ProviderUsage()
    return ProviderUsage(
        calls=pu.calls + 1,
        input_tokens=pu.input_tokens + u.input_tokens,
        output_tokens=pu.output_tokens + u.output_tokens,
        cached_tokens=pu.cached_tokens + u.cached_tokens,
        reasoning_tokens=pu.reasoning_tokens + u.reasoning_tokens,
        cost_usd=pu.cost_usd + cost,
        latency_ms=pu.latency_ms + latency,
    )


# ---------------------------------------------------------------------------
# Handlers, one per event type
# ---------------------------------------------------------------------------


def _run_created(e: Event) -> RunState:
    p = e.payload
    return RunState(
        run_id=e.run_id,
        seq=e.seq,
        created_at=e.ts,
        updated_at=e.ts,
        started_at=e.ts,
        agent_version=p.agent_version,
        backend=p.backend,
        alert=p.alert,
        alert_fingerprint=p.alert_fingerprint,
        mode=p.mode,
        budgets=p.budgets,
        provider_chains=p.provider_chains,
    )


def _status_changed(s: RunState, e: Event) -> Update:
    p = e.payload
    to = RunStatus(p.to_status)
    frm = RunStatus(p.from_status)
    upd: Update = {"status": to, "status_reason": p.reason}
    if frm in TERMINAL_STATUSES:
        upd |= {"terminal": False, "outcome": None, "finished_at": None, "retryable": False}
    if to == RunStatus.PAUSED:
        upd["pause_requested"] = False
    if frm == RunStatus.WAITING_INPUT and to != RunStatus.WAITING_INPUT:
        upd["pending_question"] = None
    if to in WAITING_STATUSES and s.waiting_since is None:
        upd["waiting_since"] = e.ts
    if to == RunStatus.RUNNING:
        upd |= _close_wait(s, e.ts)
    return upd


def _phase_changed(s: RunState, e: Event) -> Update:
    return {"phase": e.payload.to_phase}


def _mode_changed(s: RunState, e: Event) -> Update:
    return {"mode": e.payload.to_mode}


def _control_requested(s: RunState, e: Event) -> Update:
    action = e.payload.action
    if action == "pause":
        return {"pause_requested": True}
    if action == "resume":
        return {"pause_requested": False}
    return {"cancel_requested": True}


def _triage(s: RunState, e: Event) -> Update:
    p = e.payload
    return {"triage": TriageResult(**p.model_dump(), seq=e.seq)}


def _step_started(s: RunState, e: Event) -> Update:
    p = e.payload
    rec = StepRecord(step=p.step, phase=p.phase, started_seq=e.seq)
    return {"step": p.step, "phase": p.phase, "steps": [*s.steps, rec]}


def _llm_called(s: RunState, e: Event) -> Update:
    p = e.payload
    u: Usage = p.usage
    t = s.usage
    usage = UsageTotals(
        llm_calls=t.llm_calls + 1,
        input_tokens=t.input_tokens + u.input_tokens,
        output_tokens=t.output_tokens + u.output_tokens,
        cached_tokens=t.cached_tokens + u.cached_tokens,
        reasoning_tokens=t.reasoning_tokens + u.reasoning_tokens,
        cache_write_tokens=t.cache_write_tokens + u.cache_write_tokens,
        cost_usd=t.cost_usd + p.cost_usd,
        by_provider={
            **t.by_provider,
            p.provider: _add_provider_usage(
                t.by_provider.get(p.provider), u, p.cost_usd, p.latency_ms
            ),
        },
        by_role={
            **t.by_role,
            p.role: _add_provider_usage(t.by_role.get(p.role), u, p.cost_usd, p.latency_ms),
        },
    )
    steps = []
    for rec in s.steps:
        if rec.step == p.step:
            changes: Update = {
                "usage": _add_usage(rec.usage, u),
                "cost_usd": rec.cost_usd + p.cost_usd,
                "latency_ms": rec.latency_ms + p.latency_ms,
            }
            if p.role == "planner":
                changes |= {"provider": p.provider, "model": p.model}
            rec = rec.model_copy(update=changes)
        steps.append(rec)
    key = f"{p.role}:{p.provider}"
    status = ProviderStatus(role=p.role, provider=p.provider, model=p.model, last_seq=e.seq)
    upd: Update = {
        "usage": usage,
        "steps": steps,
        "providers": {**s.providers, key: status},
        "active_providers": {**s.active_providers, p.role: p.provider},
    }
    if p.context_layers:
        upd["context"] = s.context.model_copy(update={"last_layers": dict(p.context_layers)})
    if p.role != "planner":
        return upd
    history = list(s.history)
    queued = list(s.queued_messages)
    for dseq in p.delivered_message_seqs:
        q = next((m for m in queued if m.seq == dseq), None)
        if q is None:
            continue
        queued = [m for m in queued if m.seq != dseq]
        history.append(_user(render_queued_message(q)))
    if p.recitation:
        history.append(_user(p.recitation))
    if p.parts:
        parts: list[Any] = list(p.parts)
    else:
        parts = ([TextPart(text=p.text)] if p.text else []) + list(p.tool_calls)
    if parts:
        history.append(Message(role="assistant", parts=parts))
    return upd | {"history": history, "queued_messages": queued}


def _llm_failover(s: RunState, e: Event) -> Update:
    p = e.payload
    key = f"{p.role}:{p.from_provider}"
    old = s.providers.get(key) or ProviderStatus(role=p.role, provider=p.from_provider)
    state = _FAILOVER_STATES.get(p.reason.value, "degraded")
    upd: Update = {
        "providers": {
            **s.providers,
            key: old.model_copy(update={"state": state, "last_error": p.message}),
        }
    }
    if p.role == "planner":
        step = p.step if p.step is not None else s.step
        if any(r.step == step for r in s.steps):
            upd["steps"] = [
                r.model_copy(update={"failover": True}) if r.step == step else r for r in s.steps
            ]
    return upd


def _plan_updated(s: RunState, e: Event) -> Update:
    return {"hypotheses": list(e.payload.hypotheses), "plan_version": s.plan_version + 1}


def _tool_requested(s: RunState, e: Event) -> Update:
    p = e.payload
    rec = ToolCallRecord(
        id=p.tool_call_id,
        step=p.step,
        tool=p.tool,
        args=p.args,
        tier=p.tier,
        mutating=p.mutating,
        status="requested",
        requested_seq=e.seq,
    )
    steps = [
        r.model_copy(update={"tool_call_ids": [*r.tool_call_ids, p.tool_call_id]})
        if r.step == p.step
        else r
        for r in s.steps
    ]
    return {"tool_calls": {**s.tool_calls, p.tool_call_id: rec}, "steps": steps}


def _policy_decided(s: RunState, e: Event) -> Update:
    p = e.payload
    changes: Update = {"policy": p.decision}
    if p.edited and p.decision.kind in ("allow", "approve"):
        changes["status"] = "approved"
    return {"tool_calls": _with_call(s, p.tool_call_id, **changes)}


def _approval_requested(s: RunState, e: Event) -> Update:
    p = e.payload
    return {
        "pending_approval": ApprovalRecord(
            approval_id=p.approval_id, requested_seq=e.seq, request=p
        ),
        "tool_calls": _with_call(
            s, p.tool_call_id, status="awaiting_approval", approval_id=p.approval_id
        ),
    }


def _approval_decided(s: RunState, e: Event) -> Update:
    p = e.payload
    upd: Update = {}
    pa = s.pending_approval
    if pa is not None and pa.approval_id == p.approval_id:
        decided = pa.model_copy(update={"decision": p, "decided_seq": e.seq})
        upd |= {"approvals": [*s.approvals, decided], "pending_approval": None}
    if p.decision == "approve":
        upd["tool_calls"] = _with_call(s, p.tool_call_id, status="approved")
    return upd


def _tool_started(s: RunState, e: Event) -> Update:
    p = e.payload
    upd: Update = {
        "tool_calls": _with_call(
            s,
            p.tool_call_id,
            status="running",
            executed_tool=p.tool,
            executed_args=p.args,
            idem_key=p.idem_key,
            attempts=p.attempt,
        )
    }
    if p.tool_call_id not in s.inflight_tool_call_ids:
        upd["inflight_tool_call_ids"] = [*s.inflight_tool_call_ids, p.tool_call_id]
    if p.mutating:
        if not any(m.tool_call_id == p.tool_call_id for m in s.mutations):
            approved_by = None
            for a in s.approvals:
                if a.approval_id == p.approval_id and a.decision is not None:
                    approved_by = f"operator:{a.decision.operator}"
            if p.target_before is not None:
                target = p.target_before.target
            else:
                target = p.dry_run.targets[0] if p.dry_run is not None else None
            rec = MutationRecord(
                tool_call_id=p.tool_call_id,
                tool=p.tool,
                args=p.args,
                idem_key=p.idem_key,
                target=target,
                approval_id=p.approval_id,
                approved_by=approved_by,
                status="started",
                started_seq=e.seq,
                inverse=p.inverse,
                verify_criterion=p.verify_criterion,
            )
            upd["mutations"] = [*s.mutations, rec]
        upd["last_mutation_seq"] = e.seq
    return upd


def _tool_completed(s: RunState, e: Event) -> Update:
    p = e.payload
    cid = p.tool_call_id
    upd: Update = {
        "tool_calls": _with_call(
            s,
            cid,
            status="completed",
            result_seq=e.seq,
            blob_id=p.blob_id,
            truncated=p.truncated,
            reconciled=p.reconciled,
        ),
        "inflight_tool_call_ids": [i for i in s.inflight_tool_call_ids if i != cid],
        "mutations": _with_mutation(
            s, cid, status="applied", finished_seq=e.seq, reconciled=p.reconciled
        ),
    }
    content = TOOL_RESULT_WRAPPER.format(
        seq=e.seq, tool=p.tool, source=p.source, trust=p.trust, content=p.content
    )
    upd["history"] = _append_result(s.history, ToolResultPart(call_id=cid, content=content))
    rec = s.tool_calls.get(cid)
    if p.tool == "request_operator_input" and rec is not None:
        question = str(rec.args.get("question", ""))
        upd["pending_question"] = PendingQuestion(
            tool_call_id=cid, question=question, asked_seq=e.seq
        )
    return upd


def _tool_failed(s: RunState, e: Event) -> Update:
    p = e.payload
    cid = p.tool_call_id
    text = HISTORY_FORMATS["TOOL_ERROR"].format(error_class=p.error_class.value, message=p.message)
    return {
        "tool_calls": _with_call(
            s,
            cid,
            status="failed",
            result_seq=e.seq,
            error_class=p.error_class,
            message=p.message,
        ),
        "inflight_tool_call_ids": [i for i in s.inflight_tool_call_ids if i != cid],
        "mutations": _with_mutation(s, cid, status="failed", finished_seq=e.seq),
        "history": _append_result(
            s.history, ToolResultPart(call_id=cid, content=text, is_error=True)
        ),
    }


def _evidence(s: RunState, e: Event) -> Update:
    span = EvidenceSpan(seq=e.seq, **e.payload.model_dump())
    return {"evidence": [*s.evidence, span]}


def _injection(s: RunState, e: Event) -> Update:
    flag = InjectionFlag(seq=e.seq, **e.payload.model_dump())
    return {"injection_flags": [*s.injection_flags, flag]}


def _no_change(s: RunState, e: Event) -> Update:
    return {}


def _verify_result(s: RunState, e: Event) -> Update:
    p = e.payload
    rec = VerifyRecord(
        criterion=p.criterion,
        target=p.target,
        mutation_call_id=p.mutation_call_id,
        passed=p.passed,
        observed=p.observed,
        message=p.message,
        seq=e.seq,
    )
    note = HISTORY_FORMATS["VERIFY_NOTE"].format(
        seq=e.seq,
        verdict="passed" if p.passed else "failed",
        mutation_call_id=p.mutation_call_id,
        criterion_kind=p.criterion.kind,
        target=p.target.key,
        message=p.message,
    )
    return {
        "last_verify": rec,
        "remediation_attempts": s.remediation_attempts + 1,
        "verify_failures": s.verify_failures + (0 if p.passed else 1),
        "mutations": _with_mutation(s, p.mutation_call_id, verify_passed=p.passed),
        "history": [*s.history, _user(note)],
    }


def _operator_message(s: RunState, e: Event) -> Update:
    p = e.payload
    q = QueuedMessage(
        seq=e.seq,
        text=p.text,
        operator=p.operator,
        ts=e.ts,
        answers_tool_call_id=p.answers_tool_call_id,
    )
    upd: Update = {"queued_messages": [*s.queued_messages, q]}
    pq = s.pending_question
    if pq is not None and p.answers_tool_call_id == pq.tool_call_id:
        upd["pending_question"] = None
    return upd


def _context_compacted(s: RunState, e: Event) -> Update:
    p = e.payload
    history: list[Message] = []
    for m in s.history:
        if m.role == "tool" and any(
            isinstance(x, ToolResultPart) and x.call_id in p.stubs for x in m.parts
        ):
            parts = [
                x.model_copy(update={"content": p.stubs[x.call_id]})
                if isinstance(x, ToolResultPart) and x.call_id in p.stubs
                else x
                for x in m.parts
            ]
            m = Message(role="tool", parts=parts)
        history.append(m)
    if p.summarized_messages > 0:
        summary = HISTORY_FORMATS["COMPACTION_SUMMARY"].format(seq=e.seq, summary=p.summary or "")
        history = [_user(summary), *history[p.summarized_messages :]]
    elif _only_unseen_results(s.history, p.stubs):
        # a quarantine stub (ADR-023) of results the model has not seen yet: earlier turns
        # are unchanged, so their reasoning stays valid and is kept
        return {"history": history, "context": _compaction_stats(s, p)}
    stripped: list[Message] = []
    for m in history:
        if m.role == "assistant" and any(isinstance(x, ReasoningPart) for x in m.parts):
            parts = [x for x in m.parts if not isinstance(x, ReasoningPart)]
            if not parts:
                continue
            m = Message(role="assistant", parts=parts)
        stripped.append(m)
    return {"history": stripped, "context": _compaction_stats(s, p)}


def _compaction_stats(s: RunState, p: Any) -> Any:
    return s.context.model_copy(
        update={
            "compactions": s.context.compactions + 1,
            "last_tokens_before": p.tokens_before,
            "last_tokens_after": p.tokens_after,
        }
    )


def _only_unseen_results(history: list[Message], stubs: dict[str, str]) -> bool:
    """True when every stubbed result is in the final ``tool`` message (answering the last
    assistant turn, not yet sent to the model). Regular compaction never stubs those
    (``keep_recent_results``), so only a quarantine matches."""
    if not stubs or not history or history[-1].role != "tool":
        return False
    newest = {x.call_id for x in history[-1].parts if isinstance(x, ToolResultPart)}
    return set(stubs) <= newest


def _budget_warning(s: RunState, e: Event) -> Update:
    budget = e.payload.budget
    if budget in s.budget_warnings:
        return {}
    return {"budget_warnings": [*s.budget_warnings, budget]}


def _loop_detected(s: RunState, e: Event) -> Update:
    p = e.payload
    upd: Update = {"loop_trips": s.loop_trips + 1}
    if p.action == "nudge":
        text = HISTORY_FORMATS["LOOP_NUDGE"].format(
            seq=e.seq, reason=p.reason, count=p.count, tool=p.tool or "-"
        )
        upd["history"] = [*s.history, _user(text)]
    return upd


def _memory_recalled(s: RunState, e: Event) -> Update:
    return {"recalled_memories": list(e.payload.memories)}


def _memory_proposed(s: RunState, e: Event) -> Update:
    proposal = MemoryProposal(seq=e.seq, **e.payload.model_dump())
    return {"memory_proposals": [*s.memory_proposals, proposal]}


def _memory_promoted(s: RunState, e: Event) -> Update:
    p = e.payload
    ids = s.promoted_memory_ids
    return {
        "promoted_memory_ids": ids if p.memory_id in ids else [*ids, p.memory_id],
        "memory_proposals": [
            m.model_copy(update={"promoted_memory_id": p.memory_id})
            if m.proposal_id == p.proposal_id
            else m
            for m in s.memory_proposals
        ],
    }


def _run_finished(s: RunState, e: Event) -> Update:
    p = e.payload
    report = RunReport(
        root_cause=p.root_cause,
        category=p.category,
        confidence=p.confidence,
        summary=p.summary,
        evidence_seqs=list(p.evidence_seqs),
        actions=list(p.actions),
        reason=p.reason,
    )
    return {
        "status": RunStatus(p.outcome),
        "terminal": True,
        "outcome": p.outcome,
        "report": report,
        "retryable": p.retryable,
        "status_reason": p.reason,
        "finished_at": e.ts,
        "pause_requested": False,
        "cancel_requested": False,
        **_close_wait(s, e.ts),
    }


_HANDLERS: dict[EventType, Callable[[RunState, Event], Update]] = {
    EventType.RUN_STATUS_CHANGED: _status_changed,
    EventType.RUN_PHASE_CHANGED: _phase_changed,
    EventType.RUN_MODE_CHANGED: _mode_changed,
    EventType.RUN_CONTROL_REQUESTED: _control_requested,
    EventType.TRIAGE_DECIDED: _triage,
    EventType.STEP_STARTED: _step_started,
    EventType.LLM_CALLED: _llm_called,
    EventType.LLM_FAILOVER: _llm_failover,
    EventType.PLAN_UPDATED: _plan_updated,
    EventType.TOOL_REQUESTED: _tool_requested,
    EventType.POLICY_DECIDED: _policy_decided,
    EventType.APPROVAL_REQUESTED: _approval_requested,
    EventType.APPROVAL_DECIDED: _approval_decided,
    EventType.TOOL_STARTED: _tool_started,
    EventType.TOOL_COMPLETED: _tool_completed,
    EventType.TOOL_FAILED: _tool_failed,
    EventType.EVIDENCE_EXTRACTED: _evidence,
    EventType.INJECTION_FLAGGED: _injection,
    EventType.VERIFY_STARTED: _no_change,
    EventType.VERIFY_RESULT: _verify_result,
    EventType.OPERATOR_MESSAGE: _operator_message,
    EventType.CONTEXT_COMPACTED: _context_compacted,
    EventType.BUDGET_WARNING: _budget_warning,
    EventType.LOOP_DETECTED: _loop_detected,
    EventType.MEMORY_RECALLED: _memory_recalled,
    EventType.MEMORY_PROPOSED: _memory_proposed,
    EventType.MEMORY_PROMOTED: _memory_promoted,
    EventType.RUN_FINISHED: _run_finished,
}
