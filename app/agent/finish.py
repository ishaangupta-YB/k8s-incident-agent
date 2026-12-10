"""Ending a run: close everything open, then append ``run.finished`` (convention 6).

Cancel never auto-reverts (invariant 14): a mutation that ran is reported "applied, not
reverted" in ``run.finished.actions`` (E29).
"""

from __future__ import annotations

import logging

from app.agent.actions import fail
from app.agent.deps import Run
from app.contracts.common import Outcome
from app.contracts.events import ActionTaken, EventType
from app.contracts.tools import ConcludeArgs, ToolErrorClass

OPEN = ("requested", "awaiting_approval", "approved", "running")
MEMORY_OUTCOMES = ("resolved", "escalated")
"""Outcomes that propose an episode (ADR-026). Inconclusive and failed runs teach nothing
reliable."""
log = logging.getLogger(__name__)


def actions_taken(run: Run) -> list[ActionTaken]:
    return [
        ActionTaken(
            tool_call_id=m.tool_call_id,
            tool=m.tool,
            args=m.args,
            approval_id=m.approval_id,
            approved_by=m.approved_by,
            applied=m.status != "failed",
            reverted=False,
            verify_passed=m.verify_passed,
        )
        for m in run.state.mutations
    ]


def summary(
    outcome: Outcome, reason: str | None, actions: list[ActionTaken], conclude: ConcludeArgs | None
) -> str:
    lines = [f"## {outcome.replace('_', ' ').capitalize()}"]
    if reason:
        lines.append(f"\n**Why it ended.** {reason}")
    if conclude is not None:
        lines.append(f"\n**Root cause.** {conclude.root_cause}")
        if conclude.summary:
            lines.append(f"\n{conclude.summary}")
    if actions:
        lines.append("\n**Actions.**")
        for i, a in enumerate(actions, 1):
            state = "applied, not reverted" if a.applied else "not applied"
            verify = {True: "verify passed", False: "verify failed", None: "not verified"}
            by = f", approved by {a.approved_by}" if a.approved_by else ""
            lines.append(f"{i}. `{a.tool}` {state}{by}; {verify[a.verify_passed]}.")
    else:
        lines.append("\nNo mutations were applied.")
    return "\n".join(lines)


async def finish_run(
    run: Run,
    outcome: Outcome,
    *,
    reason: str | None,
    conclude: ConcludeArgs | None = None,
    retryable: bool = False,
    actor: str = "agent",
) -> None:
    if run.state.terminal:
        return
    pa = run.state.pending_approval
    if pa is not None:
        await run.emit(
            EventType.APPROVAL_DECIDED,
            {
                "approval_id": pa.approval_id,
                "tool_call_id": pa.request.tool_call_id,
                "decision": "reject",
                "reason": f"run ended ({outcome}) before a decision",
                "operator": "system",
            },
            actor="system",
            idem_key=pa.approval_id,
        )
    for call in list(run.state.tool_calls.values()):
        if call.status in OPEN:
            note = "interrupted; outcome unknown" if call.status == "running" else "never ran"
            await fail(
                run,
                call,
                ToolErrorClass.CANCELLED,
                f"run ended ({outcome}) before this call finished: {note}",
            )
    if run.deps.memory is not None and conclude is not None and outcome in MEMORY_OUTCOMES:
        try:
            await run.deps.memory.propose(run, outcome, conclude.root_cause)
        except Exception as exc:  # memory is an extra: it never blocks the finish
            log.warning("memory_propose_failed run_id=%s error=%s", run.run_id, exc)
        await run.refresh()
    actions = actions_taken(run)
    await run.emit(
        EventType.RUN_FINISHED,
        {
            "outcome": outcome,
            "root_cause": conclude.root_cause if conclude else None,
            "category": conclude.category if conclude else None,
            "confidence": conclude.confidence if conclude else None,
            "summary": summary(outcome, reason, actions, conclude),
            "evidence_seqs": conclude.evidence_seqs if conclude else [],
            "actions": actions,
            "retryable": retryable,
            "reason": reason,
        },
        actor=actor,
    )
    await run.deps.store.release_locks(run.run_id)
