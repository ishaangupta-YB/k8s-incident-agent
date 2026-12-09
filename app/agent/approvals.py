"""Approval requests and decisions, and the judge's ``evidence_supports`` question.

Order for a mutation proposal (ADR-015): dry run and inverse, then the judge, then policy,
then ``approval.requested``. An operator edit re-validates and re-runs policy on the edited
action (E25); reject and expiry end the call with an error result (E4, E26).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from app.agent import actions
from app.agent.deps import Run
from app.clock import to_iso
from app.contracts.api import APPROVAL_TTL_S
from app.contracts.common import HypothesisStatus, RunPhase, RunStatus
from app.contracts.events import EventType, RunState, ToolCallRecord
from app.contracts.llm import (
    LLMError,
    NoulAnswer,
    NoulQ,
    ProviderChainExhausted,
    TextPart,
    ToolCallPart,
    ToolResultPart,
)
from app.contracts.tools import PolicyDecision, Tier, ToolError, ToolErrorClass
from app.ids import new_approval_id


async def request_approval(
    run: Run,
    call: ToolCallRecord,
    decision: PolicyDecision,
    prep: actions.Prep | None,
    confidence: float | None,
    calibrated: bool | None,
) -> bool:
    if prep is None:
        prep = await actions.prepare(
            run, call.tool, run.deps.registry.validate(call.tool, call.args)
        )
    st = run.state
    supported = [h for h in st.hypotheses if h.status == HypothesisStatus.SUPPORTED]
    hyp = supported[0] if supported else None
    ap = new_approval_id()
    expires = to_iso(run.deps.clock() + timedelta(seconds=APPROVAL_TTL_S))
    await run.phase(RunPhase.PROPOSE, f"{call.tool} proposed")
    await run.emit(
        EventType.APPROVAL_REQUESTED,
        {
            "approval_id": ap,
            "tool_call_id": call.id,
            "action": {"tool": call.tool, "args": call.args},
            "target": prep.dry_run.targets[0],
            "tier": decision.tier or Tier.MUTATE_REVERSIBLE,
            "policy_reasons": decision.reasons,
            "dry_run": prep.dry_run,
            "inverse": prep.inverse,
            "verify_criterion": actions.default_criterion(run, call.tool),
            "rationale": _rationale(st, call.id),
            "evidence_seqs": hyp.evidence_seqs if hyp else [],
            "hypothesis_id": hyp.id if hyp else None,
            "support_probability": confidence,
            "calibrated": bool(calibrated),
            "target_snapshot": prep.snapshot,
            "expires_at": expires,
        },
        idem_key=ap,
    )
    await run.status(RunStatus.WAITING_APPROVAL, f"approval {ap} for {call.tool}")
    return True


async def settle_approval(run: Run, call: ToolCallRecord) -> bool:
    st = run.state
    if st.pending_approval is not None and st.pending_approval.request.tool_call_id == call.id:
        await run.status(RunStatus.WAITING_APPROVAL, "waiting for approval")
        return True
    await settle_decision(run, call)
    return False


async def settle_decision(run: Run, call: ToolCallRecord) -> None:
    """After ``approval.decided``: reject or expiry ends the call with an error result;
    an edit re-validates and re-runs policy on the edited action (E25)."""
    d = actions.decision_for(run, call)
    if d is None or call.status != "awaiting_approval":
        return
    if d.decision == "reject":
        cls = ToolErrorClass.EXPIRED if d.expired else ToolErrorClass.REJECTED
        why = d.reason or ("approval expired" if d.expired else "rejected by operator")
        await actions.fail(run, call, cls, f"{why} (operator {d.operator})")
        await run.phase(RunPhase.INVESTIGATE, "action not approved")
        return
    if d.decision != "edit" or d.edited_args is None:
        return
    tool = d.edited_tool or call.tool
    try:
        args = run.deps.registry.validate(tool, d.edited_args)
    except ToolError as exc:
        await actions.fail(run, call, ToolErrorClass.INVALID_ARGS, exc.message, tool=tool)
        return
    prep = await actions.prepare(run, tool, args)
    decision = run.deps.policy(
        tool, d.edited_args, run.state.mode, run.state, None, False,
        tool_call_id=call.id, dry_run=prep.dry_run, has_inverse=prep.inverse is not None,
    )  # fmt: skip
    await run.emit(
        EventType.POLICY_DECIDED,
        {
            "tool_call_id": call.id,
            "tool": tool,
            "decision": decision,
            "mode": run.state.mode,
            "approval_id": d.approval_id,
            "edited": True,
        },
        actor="policy",
    )
    if decision.kind == "deny":
        reason = "; ".join(decision.reasons) or "edited action denied by policy"
        await actions.fail(run, call, ToolErrorClass.POLICY, reason, actor="policy", tool=tool)
        await run.phase(RunPhase.INVESTIGATE, "edited action denied")


# -- judge -----------------------------------------------------------------------------


async def evidence_supports(run: Run, call: ToolCallRecord) -> tuple[float | None, bool | None]:
    st = run.state
    supported = [h for h in st.hypotheses if h.status == HypothesisStatus.SUPPORTED]
    hyp = supported[0] if supported else (st.hypotheses[0] if st.hypotheses else None)
    state: dict[str, Any] = {
        "hypothesis": hyp.text if hyp else "(no hypothesis recorded)",
        "proposed_action": {"tool": call.tool, "args": call.args},
        "evidence": _evidence_text(st, hyp.evidence_seqs if hyp else []),
    }
    q = {
        "evidence_supports": NoulQ(
            instructions=(
                "Does the evidence support the hypothesis, so that the proposed action is "
                "likely to fix the incident?"
            )
        )
    }
    try:
        res = await run.deps.judge.decide(state, q)
    except (ProviderChainExhausted, LLMError):
        return None, False  # no support probability: policy keeps a human in the loop
    await run.failovers(res.failovers, st.step)
    await run.emit(
        EventType.LLM_CALLED,
        {
            "role": "judge",
            "provider": res.provider,
            "model": res.model,
            "step": st.step,
            "usage": res.usage,
            "latency_ms": res.latency_ms,
            "cost_usd": res.cost_usd,
            "purpose": "evidence_supports",
        },
    )
    ans = res.answers.get("evidence_supports")
    if not isinstance(ans, NoulAnswer):
        return None, res.calibrated
    return ans.probability, res.calibrated


def _rationale(state: RunState, call_id: str) -> str:
    for m in reversed(state.history):
        if m.role == "assistant" and any(
            isinstance(p, ToolCallPart) and p.id == call_id for p in m.parts
        ):
            text = "".join(p.text for p in m.parts if isinstance(p, TextPart)).strip()
            return text or "(the model gave no rationale)"
    return "(the model gave no rationale)"


def _evidence_text(state: RunState, seqs: list[int]) -> list[str]:
    out = []
    for m in state.history:
        for p in m.parts:
            if isinstance(p, ToolResultPart) and any(
                p.content.startswith(f'<tool_result seq="{s}"') for s in seqs
            ):
                out.append(p.content[:4000])
    return out
