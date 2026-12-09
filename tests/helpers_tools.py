"""Shared builders for lane B tests (policy, registry, sim, verify).

Builds ``RunState`` values directly from the contract models so the policy and guard tests do
not depend on ``fold`` (lane A). Also an in-memory ``BlobStore``.
"""

from __future__ import annotations

from typing import Any

from app.contracts.common import Alert, RunMode, TargetRef
from app.contracts.events import (
    ApprovalDecidedPayload,
    ApprovalRecord,
    ApprovalRequestedPayload,
    MutationRecord,
    ProposedAction,
    ProviderChains,
    RunState,
    ToolCallRecord,
    ToolCallStatus,
)
from app.contracts.tools import (
    DryRun,
    PolicyDecision,
    PolicyDecisionKind,
    RestartsStableFor,
    Tier,
)
from app.ids import new_blob_id
from app.tools.defs import is_mutating, tier_of

TS = "2026-12-09T10:00:00.000Z"
API = TargetRef(namespace="demo", name="api")


def make_state(
    *,
    mode: RunMode = RunMode.REVIEW,
    step: int = 1,
    tool_calls: list[ToolCallRecord] | None = None,
    mutations: list[MutationRecord] | None = None,
    approvals: list[ApprovalRecord] | None = None,
    pending_approval: ApprovalRecord | None = None,
) -> RunState:
    return RunState(
        run_id="run_TEST",
        created_at=TS,
        updated_at=TS,
        started_at=TS,
        agent_version="av_test",
        mode=mode,
        step=step,
        alert=Alert(name="KubePodCrashLooping", namespace="demo", target=API),
        alert_fingerprint="fp_test",
        provider_chains=ProviderChains(planner=["scripted:x"], summarizer=[], judge=[]),
        tool_calls={c.id: c for c in tool_calls or []},
        mutations=mutations or [],
        approvals=approvals or [],
        pending_approval=pending_approval,
    )


def call_record(
    id_: str,
    tool: str,
    args: dict[str, Any] | None = None,
    *,
    step: int = 1,
    policy: PolicyDecisionKind | None = "allow",
    status: ToolCallStatus = "completed",
    approval_id: str | None = None,
) -> ToolCallRecord:
    tier = tier_of(tool)
    return ToolCallRecord(
        id=id_,
        step=step,
        tool=tool,
        args=args if args is not None else {"ns": "demo", "name": "api"},
        tier=tier,
        mutating=is_mutating(tool),
        status=status,
        requested_seq=1,
        policy=PolicyDecision(kind=policy, tier=tier) if policy else None,
        approval_id=approval_id,
    )


def mutation_record(
    tool_call_id: str, tool: str = "rollout_undo", *, status: str = "applied"
) -> MutationRecord:
    return MutationRecord(
        tool_call_id=tool_call_id,
        tool=tool,
        args={"ns": "demo", "name": "api"},
        idem_key=f"run_TEST:1:{tool_call_id}",
        target=API,
        status=status,  # type: ignore[arg-type]
        started_seq=2,
    )


def dry_run(*targets: TargetRef, pods: int = 3) -> DryRun:
    tg = list(targets) or [API]
    return DryRun(
        diff="-  image: a\n+  image: b",
        blast_radius=f"{len(tg)} deployment(s)",
        targets=tg,
        pods_affected=pods,
        resolved_args={"ns": tg[0].namespace, "name": tg[0].name},
    )


def approval_record(
    tool_call_id: str,
    *,
    approval_id: str = "ap_TEST",
    decision: str | None = "edit",
    tool: str = "rollout_undo",
) -> ApprovalRecord:
    request = ApprovalRequestedPayload(
        approval_id=approval_id,
        tool_call_id=tool_call_id,
        action=ProposedAction(tool=tool, args={"ns": "demo", "name": "api"}),
        target=API,
        tier=Tier.MUTATE_REVERSIBLE,
        dry_run=dry_run(),
        verify_criterion=RestartsStableFor(),
        rationale="test",
        expires_at=TS,
    )
    decided = None
    if decision is not None:
        decided = ApprovalDecidedPayload(
            approval_id=approval_id,
            tool_call_id=tool_call_id,
            decision=decision,  # type: ignore[arg-type]
            edited_tool="restart_deployment" if decision == "edit" else None,
            edited_args={"ns": "demo", "name": "api"} if decision == "edit" else None,
            operator="alice",
        )
    return ApprovalRecord(
        approval_id=approval_id,
        requested_seq=3,
        request=request,
        decided_seq=4 if decided else None,
        decision=decided,
    )


class MemoryBlobStore:
    """In-memory ``BlobStore`` (run-scoped)."""

    def __init__(self) -> None:
        self.blobs: dict[tuple[str, str], str] = {}

    async def put_blob(self, run_id: str, content: str) -> str:
        blob_id = new_blob_id()
        self.blobs[(run_id, blob_id)] = content
        return blob_id

    async def get_blob(self, run_id: str, blob_id: str) -> str | None:
        return self.blobs.get((run_id, blob_id))
