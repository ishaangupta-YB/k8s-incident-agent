"""HTTP request and response models for every route in SCOPE section 9.

Errors always use ``ErrorResponse``: ``{"error": {"code", "message"}}``. Every mutating route
takes an ``operator`` name for the audit trail. There is no auth (out of scope).

SSE (``GET /api/runs/{id}/events``): each frame is ``id: <seq>``, ``event: <type>``,
``data: <Event JSON>``. The client resumes with ``Last-Event-ID: <seq>`` and receives only
events with a greater seq. The server sends a comment heartbeat every ``SSE_HEARTBEAT_S``.

Frozen after Phase 0. Change only through the contract change process in CLAUDE.md.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field

from app.contracts.common import (
    Alert,
    Budgets,
    Contract,
    NonNegInt,
    OperatorName,
    Outcome,
    RunMode,
    RunPhase,
    RunStatus,
    UtcTimestamp,
)
from app.contracts.events import ApprovalDecision, Event, MemoryKind, RunState
from app.contracts.llm import ProviderHealth
from app.contracts.tools import FaultName, PolicyDecision, Tier, VerifyCriterion

SSE_HEARTBEAT_S = 15
APPROVAL_TTL_S = 600  # E4: default reject after 10 minutes
ALERT_DEBOUNCE_S = 30  # E7: an alert must hold this long before a run starts


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

ErrorCode = Literal[
    "invalid_request",  # 400 / 422
    "not_found",  # 404
    "conflict",  # 409: already decided, expired, duplicate event
    "invalid_state",  # 409: e.g. resume on a terminal non-retryable run
    "disabled",  # 403: demo control off
    "rate_limited",  # 429 (PUBLIC_DEMO)
    "internal",  # 500
]


class ErrorBody(Contract):
    code: ErrorCode
    message: str


class ErrorResponse(Contract):
    error: ErrorBody


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


class CreateRunRequest(Contract):
    """``POST /api/runs``. A manual start skips debounce; dedupe still applies."""

    alert: Alert
    mode: RunMode = RunMode.REVIEW
    budgets: Budgets | None = None
    operator: OperatorName | None = None


class CreateRunResponse(Contract):
    """``created`` -> 201; ``existing`` (active run with the same fingerprint) -> 200;
    ``debouncing`` (webhook alerts only) -> 202 with no run yet."""

    result: Literal["created", "existing", "debouncing"]
    run_id: str | None = None
    alert_fingerprint: str
    debounce_until: UtcTimestamp | None = None


class AlertmanagerAlert(Contract):
    """One alert in an Alertmanager webhook. Field names are Alertmanager's wire names."""

    model_config = Contract.model_config | {"extra": "ignore"}

    status: Literal["firing", "resolved"] = "firing"
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    startsAt: str | None = None
    endsAt: str | None = None
    generatorURL: str | None = None
    fingerprint: str | None = None


class AlertmanagerWebhook(Contract):
    """``POST /api/incidents``: Alertmanager webhook v4 shape. Unknown top-level keys are
    tolerated, since Alertmanager versions add fields."""

    model_config = Contract.model_config | {"extra": "ignore"}

    version: str = "4"
    status: Literal["firing", "resolved"] = "firing"
    receiver: str | None = None
    groupKey: str | None = None
    alerts: list[AlertmanagerAlert] = Field(min_length=1)


class IncidentsResponse(Contract):
    runs: list[CreateRunResponse]


class RunSummary(Contract):
    run_id: str
    status: RunStatus
    phase: RunPhase
    mode: RunMode
    alert_name: str
    target: str | None = None
    created_at: UtcTimestamp
    updated_at: UtcTimestamp
    outcome: Outcome | None = None
    step: NonNegInt = 0
    cost_usd: float = 0.0
    pending_approval_id: str | None = None


class RunListResponse(Contract):
    runs: list[RunSummary]


class RunDetailResponse(Contract):
    """``GET /api/runs/{id}``: the snapshot. ``state.seq`` is the SSE resume point."""

    state: RunState


class ControlRequest(Contract):
    """``POST /api/runs/{id}/pause|resume|cancel``. Cooperative and idempotent."""

    operator: OperatorName
    reason: str | None = None


class ControlResponse(Contract):
    run_id: str
    status: RunStatus
    pause_requested: bool
    cancel_requested: bool
    changed: bool
    """False when the request was a no-op (idempotent repeat)."""


class ApprovalDecisionRequest(Contract):
    """``POST /api/runs/{id}/approvals/{approval_id}``. Edited tool/args re-run schema and
    policy (E25). 409 if already decided or expired (E3, E4)."""

    decision: ApprovalDecision
    operator: OperatorName
    edited_tool: str | None = None
    edited_args: dict[str, Any] | None = None
    verify_criterion: VerifyCriterion | None = None
    reason: str | None = None


class ApprovalDecisionResponse(Contract):
    approval_id: str
    decision: ApprovalDecision
    status: RunStatus
    policy: PolicyDecision | None = None
    """Result of re-running policy on edited args; ``deny`` turns the edit into a reject."""


class MessageRequest(Contract):
    text: Annotated[str, Field(min_length=1, max_length=4000)]
    operator: OperatorName
    answers_tool_call_id: str | None = None
    """Set when answering the run's ``pending_question``."""


class MessageResponse(Contract):
    seq: int
    queued: bool = True


class ModeChangeRequest(Contract):
    mode: RunMode
    operator: OperatorName
    reason: str | None = None


class ModeChangeResponse(Contract):
    run_id: str
    mode: RunMode
    changed: bool


class AuditResponse(Contract):
    """``GET /api/runs/{id}/audit``: the full event log as a JSON download."""

    run_id: str
    agent_version: str
    exported_at: UtcTimestamp
    events: list[Event]


# ---------------------------------------------------------------------------
# Registry, policy, providers
# ---------------------------------------------------------------------------


class ToolInfo(Contract):
    name: str
    description: str
    tier: Tier
    json_schema: dict[str, Any]
    untrusted_output: bool
    has_dry_run: bool
    has_inverse: bool
    default_verify: VerifyCriterion | None = None
    guards: list[str] = Field(default_factory=list)


class ToolsResponse(Contract):
    tools: list[ToolInfo]


class PolicyRow(Contract):
    mode: RunMode
    tier: Tier
    decision: str
    """e.g. ``allow``, ``approve``, ``deny``, or the Autonomous conditional text."""


class PolicyTableResponse(Contract):
    rows: list[PolicyRow]
    always: list[str]
    protected_namespaces: list[str]
    max_mutations_per_run: int
    autonomous_min_support: float


class ProvidersResponse(Contract):
    chains: dict[str, list[ProviderHealth]]
    """role -> providers in chain order."""


class SimulateOutageRequest(Contract):
    operator: OperatorName
    enabled: bool = True


class SimulateOutageResponse(Contract):
    provider: str
    enabled: bool
    affected_roles: list[str]


# ---------------------------------------------------------------------------
# Sim, blobs, memory, health
# ---------------------------------------------------------------------------


class FaultInjectRequest(Contract):
    fault: FaultName
    operator: OperatorName
    start_run: bool = True
    mode: RunMode = RunMode.REVIEW


class FaultInjectResponse(Contract):
    fault: FaultName
    alert: Alert | None = None
    """``None`` for toggles that raise no alert by themselves."""
    run: CreateRunResponse | None = None


class BlobResponse(Contract):
    id: str
    run_id: str
    content: str
    total_lines: NonNegInt


class MemoryItem(Contract):
    id: str
    kind: MemoryKind
    scope: str
    content: str
    source_run_id: str | None = None
    created_at: UtcTimestamp
    last_validated_at: UtcTimestamp
    ttl_days: int
    promoted_by: str
    stale: bool = False


class MemoryListResponse(Contract):
    memories: list[MemoryItem]


class MemoryPromoteRequest(Contract):
    """``POST /api/runs/{id}/memory/promote`` (extra): the report card's "Promote to memory"
    button (SCOPE section 13). Promotion never happens automatically from model output (E35)."""

    proposal_id: str
    operator: OperatorName


class MemoryPromoteResponse(Contract):
    memory_id: str
    proposal_id: str


class HealthResponse(Contract):
    status: Literal["ok"] = "ok"
    version: str
    contract_version: str
    backend: str
    llm_mode: str
