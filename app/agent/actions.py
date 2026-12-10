"""Tool execution, mutation write-ahead, reconciliation and verify.

Every tool output reaches the model through ``ToolRegistry.execute`` (the boundary, invariant
7); nothing here formats raw backend output. Mutations are written ahead (invariant 4): the
``tool.started`` with the idem key is stored before ``registry.execute`` runs. Only READs
retry blindly (E10). A failed or interrupted mutation is checked against the live target
before any retry (E1, E11).
"""

from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass
from typing import Any

from app.agent import quarantine
from app.agent.deps import Run
from app.contracts.common import RunPhase, TargetRef
from app.contracts.events import (
    ApprovalDecidedPayload,
    Event,
    EventType,
    MutationRecord,
    ToolCallRecord,
)
from app.contracts.tools import (
    CheckResult,
    DryRun,
    Inverse,
    PodsReady,
    TargetSnapshot,
    ToolArgs,
    ToolContext,
    ToolError,
    ToolErrorClass,
    ToolResult,
    VerifyCriterion,
)
from app.ids import tool_idem_key, tool_started_event_key

MAX_MUTATION_ATTEMPTS = 2  # the original try plus one retry with the same idem key (E1)


def idem_key(run: Run, call: ToolCallRecord) -> str:
    return tool_idem_key(run.run_id, call.step, call.id)


async def fail(
    run: Run,
    call: ToolCallRecord,
    error_class: ToolErrorClass,
    message: str,
    *,
    actor: str = "agent",
    attempts: int = 0,
    retryable: bool = False,
    tool: str | None = None,
) -> None:
    await run.emit(
        EventType.TOOL_FAILED,
        {
            "tool_call_id": call.id,
            "tool": tool or call.executed_tool or call.tool,
            "error_class": error_class,
            "message": message,
            "retryable": retryable,
            "attempts": attempts,
        },
        actor=actor,
        idem_key=idem_key(run, call),
    )


async def complete(
    run: Run,
    call: ToolCallRecord,
    tool: str,
    result: ToolResult,
    *,
    attempts: int,
    prefix: str = "",
    reconciled: bool = False,
    duration_ms: int | None = None,
) -> Event:
    return await run.emit(
        EventType.TOOL_COMPLETED,
        {
            "tool_call_id": call.id,
            "tool": tool,
            "content": prefix + result.content,
            "source": result.source,
            "trust": result.trust,
            "truncated": result.truncated,
            "total_lines": result.total_lines,
            "shown_lines": result.shown_lines,
            "blob_id": result.blob_id,
            "structured": result.structured,
            "attempts": max(1, attempts),
            "duration_ms": duration_ms,
            "reconciled": reconciled,
        },
        idem_key=idem_key(run, call),
    )


async def _started(
    run: Run, call: ToolCallRecord, tool: str, args: ToolArgs, attempt: int, **extra: Any
) -> ToolContext:
    key = idem_key(run, call)
    await run.emit(
        EventType.TOOL_STARTED,
        {
            "tool_call_id": call.id,
            "tool": tool,
            "args": args.model_dump(mode="json"),
            "idem_key": key,
            "attempt": attempt,
            **extra,
        },
        idem_key=tool_started_event_key(key, attempt),
    )
    return ToolContext(
        run_id=run.run_id, step=call.step, tool_call_id=call.id, idem_key=key, attempt=attempt
    )


def _transient(result: ToolResult) -> bool:
    return result.error_class == ToolErrorClass.TRANSIENT or (
        result.retryable and result.error_class != ToolErrorClass.NOT_FOUND
    )


# ---------------------------------------------------------------------------
# READ
# ---------------------------------------------------------------------------


async def _logs_prefix(run: Run, tool: str, result: ToolResult) -> str:
    """``get_logs`` results start with the quarantine summary of the *whole* output (the blob
    when the shown lines were truncated), ADR-023."""
    if tool != "get_logs":
        return ""
    full = result.content
    if result.truncated and result.blob_id:
        full = await run.deps.store.get_blob(run.run_id, result.blob_id) or full
    return quarantine.logs_prefix(full)


async def execute_read(run: Run, call: ToolCallRecord, args: ToolArgs) -> None:
    deps = run.deps
    attempt = call.attempts
    while True:
        attempt += 1
        if attempt > deps.read_attempts:
            await fail(run, call, ToolErrorClass.TRANSIENT, "interrupted", attempts=attempt - 1)
            return
        ctx = await _started(run, call, call.tool, args, attempt)
        t0 = time.monotonic()
        result = await deps.registry.execute(call.tool, args, ctx)
        ms = int((time.monotonic() - t0) * 1000)
        if result.ok:
            prefix = await _logs_prefix(run, call.tool, result)
            ev = await complete(
                run, call, call.tool, result, attempts=attempt, duration_ms=ms, prefix=prefix
            )
            if deps.annotator is not None and result.trust == "untrusted":
                await deps.annotator.after_untrusted(
                    run,
                    run.state.tool_calls[call.id],
                    call.tool,
                    ev.payload.content,  # what was stored: evidence offsets point into it
                    ev.seq,
                    source=result.source,
                )
            return
        if _transient(result) and attempt < deps.read_attempts:
            await deps.sleep(random.uniform(0, deps.retry_base_s * 2**attempt))
            continue
        await fail(
            run,
            call,
            result.error_class or ToolErrorClass.PERMANENT,
            result.message or result.content or "tool failed",
            attempts=attempt,
            retryable=result.retryable,
        )
        return


# ---------------------------------------------------------------------------
# Mutations
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Prep:
    snapshot: TargetSnapshot | None
    dry_run: DryRun
    inverse: Inverse | None


async def prepare(run: Run, tool: str, args: ToolArgs) -> Prep:
    """Dry run and inverse, computed before policy (ADR-015)."""
    reg = run.deps.registry
    snapshot = await reg.snapshot_target(tool, args)
    dry_run = await reg.dry_run(tool, args)
    inverse = await reg.inverse(tool, args, snapshot) if snapshot is not None else None
    return Prep(snapshot, dry_run, inverse)


def default_criterion(run: Run, tool: str) -> VerifyCriterion:
    d = run.deps.registry.get(tool)
    return (d.default_verify if d is not None else None) or PodsReady()


def decision_for(run: Run, call: ToolCallRecord) -> ApprovalDecidedPayload | None:
    for a in run.state.approvals:
        if a.approval_id == call.approval_id and a.decision is not None:
            return a.decision
    return None


def executed_action(run: Run, call: ToolCallRecord) -> tuple[str, dict[str, Any], str]:
    """The tool and args that run (after an operator edit) and the edit note for the result."""
    d = decision_for(run, call)
    if d is not None and d.decision == "edit" and d.edited_args is not None:
        tool = d.edited_tool or call.tool
        args = d.edited_args
        rendered = json.dumps(args, sort_keys=True)
        return tool, args, f"[operator {d.operator} edited this action to {tool}({rendered})]\n"
    return call.tool, call.args, ""


async def execute_mutation(run: Run, call: ToolCallRecord) -> None:
    deps = run.deps
    tool, raw_args, _ = executed_action(run, call)
    try:
        args = deps.registry.validate(tool, raw_args)
    except ToolError as exc:
        await fail(run, call, ToolErrorClass.INVALID_ARGS, exc.message, tool=tool)
        return
    prep = await prepare(run, tool, args)
    target = prep.dry_run.targets[0]
    holder = await deps.store.acquire_lock(target.key, run.run_id)
    if holder is not None:
        await fail(
            run, call, ToolErrorClass.PRECONDITION, f"target locked by run {holder}", tool=tool
        )
        await run.phase(RunPhase.INVESTIGATE, "target locked")
        return
    if deps.precheck and call.approval_id is not None:
        reason = await _precheck(run, call, prep)
        if reason is not None:
            await deps.store.release_locks(run.run_id)
            await fail(run, call, ToolErrorClass.PRECONDITION, reason, tool=tool)
            await run.phase(RunPhase.INVESTIGATE, "mutation skipped by pre-execution check")
            return
    resolved = deps.registry.validate(tool, prep.dry_run.resolved_args or raw_args)
    d = decision_for(run, call)
    criterion = (d.verify_criterion if d else None) or default_criterion(run, tool)
    await run.phase(RunPhase.EXECUTE, f"run {tool}")
    await _attempt(run, call, tool, resolved, call.attempts + 1, prep, criterion)


async def _precheck(run: Run, call: ToolCallRecord, prep: Prep) -> str | None:
    """Checks between the approval and the mutation. Returns why the action must not run.

    E5: the target changed since the proposal (generation or revision differs from the
    snapshot on ``approval.requested``), so the approval no longer describes what would run.
    E6: the alert target is healthy now, so the mutation is skipped and the model concludes.
    """
    req = next((a.request for a in run.state.approvals if a.approval_id == call.approval_id), None)
    before = req.target_snapshot if req is not None else None
    now = prep.snapshot
    if before is not None and now is not None and before.target.key == now.target.key:
        changes = [
            f"{name} {old} -> {new}"
            for name, old, new in (
                ("generation", before.generation, now.generation),
                ("revision", before.revision, now.revision),
            )
            if old is not None and new is not None and old != new
        ]
        if changes:
            return (
                f"stale approval: {now.target.key} changed since the proposal "
                f"({', '.join(changes)}); re-read the target and propose again"
            )
    target = run.state.alert.target
    if target is not None:
        try:
            res = await run.deps.verifier.verify(PodsReady(), target, timeout_s=0)
        except Exception:  # a broken check never blocks the approved action
            return None
        if res.passed:
            return (
                f"self-healed: {target.key} is healthy now ({res.message or 'pods ready'}); "
                "the mutation was skipped. Conclude with a note if the alert has cleared."
            )
    return None


async def _attempt(
    run: Run,
    call: ToolCallRecord,
    tool: str,
    args: ToolArgs,
    attempt: int,
    prep: Prep,
    criterion: VerifyCriterion | None,
) -> None:
    ctx = await _started(
        run, call, tool, args, attempt,
        mutating=True,
        approval_id=call.approval_id,
        target_before=prep.snapshot,
        dry_run=prep.dry_run,
        inverse=prep.inverse,
        verify_criterion=criterion,
    )  # fmt: skip
    t0 = time.monotonic()
    result = await run.deps.registry.execute(tool, args, ctx)
    ms = int((time.monotonic() - t0) * 1000)
    call = run.state.tool_calls[call.id]
    if result.ok:
        _, _, note = executed_action(run, call)
        await complete(run, call, tool, result, attempts=attempt, prefix=note, duration_ms=ms)
        return
    if _transient(result):  # E11: check-then-act, never a blind retry
        await reconcile_mutation(run, call, failure=result)
        return
    await fail(
        run,
        call,
        result.error_class or ToolErrorClass.PERMANENT,
        result.message or "mutation failed",
        attempts=attempt,
        tool=tool,
    )
    await run.phase(RunPhase.INVESTIGATE, "mutation failed")


def _mutation(run: Run, call_id: str) -> MutationRecord:
    return next(m for m in run.state.mutations if m.tool_call_id == call_id)


def landed(snap: TargetSnapshot | None, m: MutationRecord) -> bool:
    """Did the in-flight mutation reach the target? The idem annotation must match, plus the
    intended value where the args name one (ADR-015)."""
    if snap is None or not snap.exists or snap.last_idem_key != m.idem_key:
        return False
    if m.tool == "set_memory_limit":
        return snap.memory_limits.get(str(m.args.get("container"))) == m.args.get("value")
    if m.tool == "scale":
        return snap.replicas == m.args.get("replicas")
    if m.tool == "rollout_undo" and m.args.get("to_revision") is not None and snap.revision:
        # an undo creates a new revision, so it can only be newer than the one it restores
        return snap.revision > int(m.args["to_revision"])
    return True


async def reconcile_mutation(
    run: Run, call: ToolCallRecord, failure: ToolResult | None = None, *, allow_retry: bool = True
) -> None:
    """E1: an in-flight mutation either landed (record it, ``reconciled=true``) or is retried
    once with the same idem key. Never executed twice."""
    deps = run.deps
    m = _mutation(run, call.id)
    args = deps.registry.validate(m.tool, m.args)
    snap = await deps.registry.snapshot_target(m.tool, args)
    _, _, note = executed_action(run, call)
    if landed(snap, m):
        result = ToolResult(
            ok=True,
            content=f"reconciled: {m.tool} already applied (live target carries idem key "
            f"{m.idem_key})",
            source=f"reconcile:{m.target.key if m.target else m.tool}",
        )
        await complete(
            run, call, m.tool, result, attempts=call.attempts, prefix=note, reconciled=True
        )
        return
    if not allow_retry:
        await fail(
            run,
            call,
            ToolErrorClass.CANCELLED,
            "run cancelled; the mutation did not land and was not retried",
            attempts=call.attempts,
            tool=m.tool,
        )
        return
    if call.attempts >= MAX_MUTATION_ATTEMPTS:
        msg = failure.message if failure and failure.message else "mutation did not land"
        await fail(
            run,
            call,
            ToolErrorClass.TRANSIENT,
            f"{msg} after retry",
            attempts=call.attempts,
            tool=m.tool,
        )
        await run.phase(RunPhase.INVESTIGATE, "mutation failed")
        return
    dry_run = await deps.registry.dry_run(m.tool, args)
    prep = Prep(snap, dry_run, m.inverse)
    await _attempt(run, call, m.tool, args, call.attempts + 1, prep, m.verify_criterion)


# ---------------------------------------------------------------------------
# Verify
# ---------------------------------------------------------------------------


async def verify(
    run: Run, call_id: str, criterion: VerifyCriterion, target: TargetRef
) -> CheckResult:
    deps = run.deps
    timeout = deps.verify_timeout_s
    base = {"criterion": criterion, "target": target, "mutation_call_id": call_id}
    await run.phase(RunPhase.VERIFY, f"verify {criterion.kind}")
    await run.emit(EventType.VERIFY_STARTED, {**base, "timeout_s": timeout}, actor="system")
    t0 = time.monotonic()
    try:
        res = await deps.verifier.verify(criterion, target, timeout_s=timeout)
    except Exception as exc:  # a broken verifier is a failed verify, never a pass
        res = CheckResult(passed=False, message=f"verify error: {exc}")
    await run.emit(
        EventType.VERIFY_RESULT,
        {
            **base,
            "passed": res.passed,
            "observed": res.observed,
            "message": res.message,
            "duration_s": round(time.monotonic() - t0, 3),
        },
        actor="system",
    )
    return res


async def verify_mutation(run: Run, m: MutationRecord) -> bool:
    """Verify an applied mutation. Returns True when the run must end ``escalated``."""
    target = m.target or run.state.alert.target
    if target is None:
        raise RuntimeError(f"mutation {m.tool_call_id} has no target to verify")
    res = await verify(run, m.tool_call_id, m.verify_criterion or PodsReady(), target)
    if res.passed:
        await run.phase(RunPhase.REPORT, "verify passed")
        return False
    if run.state.remediation_attempts >= 2:
        return True
    await run.phase(RunPhase.INVESTIGATE, "verify failed")
    return False
