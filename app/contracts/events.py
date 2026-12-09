"""Event catalog, event envelope and RunState (SCOPE sections 6 to 8).

``events`` is append-only and is the source of truth. ``fold(events) -> RunState`` is the only
way state is derived, and the stored snapshot must always equal the fold (invariants 1 and 2).

Event conventions (the runtime and fold rely on these):

1. Every ``tool.requested`` ends in exactly one ``tool.completed`` or ``tool.failed``. Denial,
   rejection, expiry, stale approval, invalid args, guard refusals and self-healed skips are all
   ``tool.failed`` with an ``error_class``. That makes invariant 9 checkable from the log.
2. ``tool.started`` is appended before every READ or MUTATE execution (write-ahead,
   invariant 4). INTERNAL tools (``update_plan``, ``request_operator_input``, ``conclude``)
   skip it.
3. ``llm.called`` carries every tool call the model emitted, so a crash between ``llm.called``
   and ``tool.requested`` can be recovered without a new model call.
4. ``run.finished`` is the only event that enters a terminal status; ``run.status_changed``
   always moves to a non-terminal one. Resuming a ``failed`` + ``retryable`` run is
   ``run.status_changed(failed -> running)``.
5. Approval expiry is ``approval.decided(decision="reject", expired=True)`` by ``system``.
6. The ``events.idem_key`` column: ``tool.requested`` -> tool_call_id; ``tool.started`` ->
   ``<tool idem key>#<attempt>``; ``tool.completed`` / ``tool.failed`` -> tool idem key;
   ``approval.requested`` / ``approval.decided`` -> approval_id; otherwise null. The tool idem
   key is ``<run_id>:<step>:<tool_call_id>`` (see ``app/ids.py``).
7. When an approval was edited, the ``tool.completed`` content starts with
   ``[operator <name> edited this action to <tool>(<args>)]``.
8. History text that is not model output (operator messages, tool errors, verify notes,
   loop nudges, compaction summaries) is rendered with :data:`HISTORY_FORMATS`, so fold and
   any other reducer produce identical strings.
9. Naming: a field called ``operator`` holds the bare operator name (or ``system`` for an
   expiry). Fields ending in ``_by`` hold an actor string (``operator:<name>``, ``system``,
   ``verified_resolution``).
10. ``conclude(resolved)`` is accepted only when ``last_verify.passed`` and
    ``last_verify.seq > (last_mutation_seq or 0)`` (invariant 8). A self-healed incident
    with no mutation still needs a passing ``verify.result`` first; its ``mutation_call_id``
    is the conclude call's id.

Pydantic notes for reducers: ``model_copy(update=...)`` neither validates nor deep-copies,
so build new nested objects instead of mutating shared ones. ``Event.payload`` is
``SerializeAsAny[Payload]``; its JSON schema shows only the base ``Payload``, so the API
documents payloads per type instead.

Frozen after Phase 0. Change only through the contract change process in CLAUDE.md.
"""

from __future__ import annotations

from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Any, Final, Literal

from pydantic import Field, SerializeAsAny, model_validator

from app.contracts.common import (
    ActiveStatus,
    Actor,
    Alert,
    BudgetName,
    Budgets,
    Contract,
    Hypothesis,
    HypothesisStatus,
    IncidentCategory,
    ModelRole,
    NonNegInt,
    OperatorName,
    Outcome,
    Probability,
    RunMode,
    RunPhase,
    RunStatus,
    Seq,
    Severity,
    TargetRef,
    UtcTimestamp,
)
from app.contracts.llm import (
    AssistantPart,
    Effort,
    FailoverReason,
    Message,
    ProviderState,
    StopReason,
    ToolCallPart,
    Usage,
)
from app.contracts.tools import (
    DryRun,
    Inverse,
    PolicyDecision,
    TargetSnapshot,
    Tier,
    ToolErrorClass,
    Trust,
    VerifyCriterion,
)

__all__ = [  # re-exports so `from app.contracts.events import RunStatus` works (PHASES P0)
    "Hypothesis",
    "HypothesisStatus",
    "RunMode",
    "RunPhase",
    "RunStatus",
]


class EventType(StrEnum):
    RUN_CREATED = "run.created"
    RUN_STATUS_CHANGED = "run.status_changed"
    RUN_PHASE_CHANGED = "run.phase_changed"  # added in P0, see docs/decisions.md ADR-008
    RUN_MODE_CHANGED = "run.mode_changed"  # added in P0 (E33)
    RUN_CONTROL_REQUESTED = "run.control_requested"  # added in P0 (pause/resume/cancel audit)
    TRIAGE_DECIDED = "triage.decided"
    STEP_STARTED = "step.started"
    LLM_CALLED = "llm.called"
    LLM_FAILOVER = "llm.failover"
    PLAN_UPDATED = "plan.updated"
    TOOL_REQUESTED = "tool.requested"
    POLICY_DECIDED = "policy.decided"
    APPROVAL_REQUESTED = "approval.requested"
    APPROVAL_DECIDED = "approval.decided"
    TOOL_STARTED = "tool.started"
    TOOL_COMPLETED = "tool.completed"
    TOOL_FAILED = "tool.failed"
    EVIDENCE_EXTRACTED = "evidence.extracted"
    INJECTION_FLAGGED = "injection.flagged"
    VERIFY_STARTED = "verify.started"
    VERIFY_RESULT = "verify.result"
    OPERATOR_MESSAGE = "operator.message"
    CONTEXT_COMPACTED = "context.compacted"
    BUDGET_WARNING = "budget.warning"
    LOOP_DETECTED = "loop.detected"
    MEMORY_RECALLED = "memory.recalled"
    MEMORY_PROPOSED = "memory.proposed"
    MEMORY_PROMOTED = "memory.promoted"
    RUN_FINISHED = "run.finished"


HISTORY_FORMATS: Final = MappingProxyType(
    {
        "OPERATOR_MESSAGE": "[operator message from {operator}, seq {seq}]\n{text}",
        "OPERATOR_ANSWER": (
            "[operator answer from {operator} to {tool_call_id}, seq {seq}]\n{text}"
        ),
        "TOOL_ERROR": "error ({error_class}): {message}",
        "VERIFY_NOTE": (
            "[verify seq {seq}] {verdict} for {mutation_call_id} "
            "({criterion_kind} on {target}): {message}"
        ),
        "LOOP_NUDGE": (
            "[guard seq {seq}] loop detected ({reason}, {count}x {tool}). "
            "Do not repeat this call. Try a different hypothesis or conclude."
        ),
        "COMPACTION_SUMMARY": "[summary of earlier steps, seq {seq}]\n{summary}",
    }
)
"""Format strings for history text that is not model output (convention 8). ``verdict`` is
``passed`` or ``failed``; ``target`` is ``TargetRef.key``; ``tool`` is ``-`` when unknown."""


class Payload(Contract):
    """Base class of every event payload."""


# ---------------------------------------------------------------------------
# Run lifecycle
# ---------------------------------------------------------------------------


class ProviderChains(Contract):
    """Chain specs as configured, e.g. ``["mercury:mercury-3@medium", "bedrock:global..."]``."""

    planner: list[str]
    summarizer: list[str]
    judge: list[str]


class RunCreatedPayload(Payload):
    alert: Alert
    alert_fingerprint: str
    mode: RunMode = RunMode.REVIEW
    budgets: Budgets = Field(default_factory=Budgets)
    provider_chains: ProviderChains
    agent_version: str
    """Hash of system prompt, tool schemas and provider chains (SCOPE section 7)."""
    backend: str = "sim"


class RunStatusChangedPayload(Payload):
    from_status: RunStatus
    to_status: ActiveStatus
    reason: str | None = None


class RunPhaseChangedPayload(Payload):
    from_phase: RunPhase
    to_phase: RunPhase
    reason: str | None = None


class RunModeChangedPayload(Payload):
    from_mode: RunMode
    to_mode: RunMode
    operator: OperatorName
    reason: str | None = None


class RunControlRequestedPayload(Payload):
    """Operator asked to pause, resume or cancel. Pause and cancel take effect at the next
    step boundary; the resulting status change is a separate event."""

    action: Literal["pause", "resume", "cancel"]
    operator: OperatorName
    reason: str | None = None


class TriageDecidedPayload(Payload):
    category: IncidentCategory
    category_probs: dict[IncidentCategory, Probability]
    severity: Severity
    severity_score: Annotated[float, Field(ge=0, le=2)]
    """Probability-weighted level index: 0 degraded, 1 partial outage, 2 full outage."""
    severity_probs: dict[Severity, Probability] = Field(default_factory=dict)
    provider: str
    model: str
    calibrated: bool


class StepStartedPayload(Payload):
    step: Annotated[int, Field(ge=1)]
    phase: RunPhase


class LLMCalledPayload(Payload):
    """One completed model call, any role. Judge calls also appear here so the cost meter
    covers them; ``purpose`` says which judge question set or summarizer job it was."""

    role: ModelRole
    provider: str
    model: str
    effort: Effort | None = None
    step: NonNegInt
    usage: Usage
    latency_ms: NonNegInt
    cost_usd: Annotated[float, Field(ge=0)]
    stop_reason: StopReason | None = None
    purpose: str | None = None
    """e.g. ``plan``, ``triage``, ``log_spans``, ``evidence_supports``, ``compaction``."""
    text: str | None = None
    """Planner: the assistant text (rationale) shown on the step card."""
    tool_calls: list[ToolCallPart] = Field(default_factory=list)
    """Planner: every call the model emitted, in order (convention 3)."""
    parts: list[AssistantPart] = Field(default_factory=list)
    """Planner: ``LLMResponse.parts`` verbatim (provider order, reasoning included). Fold
    rebuilds the assistant history message from it; empty means ``[TextPart(text)] +
    tool_calls``."""
    delivered_message_seqs: list[Seq] = Field(default_factory=list)
    """``operator.message`` seqs included in this call's input; fold dequeues them."""
    recitation: str | None = None
    """Planner: the per-step state block sent as the last user message. Fold appends it to
    history (after delivered operator messages, before the assistant turn), so history stays
    append-only and equal to what the model saw (ADR-016)."""
    context_layers: dict[str, NonNegInt] = Field(default_factory=dict)
    """Token estimate per context layer for the UI context bar (lane F fills it)."""
    request_id: str | None = None


class LLMFailoverPayload(Payload):
    role: ModelRole
    from_provider: str
    to_provider: str | None
    reason: FailoverReason
    attempt: Annotated[int, Field(ge=1)] = 1
    status_code: int | None = None
    message: str | None = None
    step: NonNegInt | None = None


class PlanUpdatedPayload(Payload):
    """Full replacement of the hypothesis list."""

    hypotheses: list[Hypothesis]
    rationale: str | None = None
    tool_call_id: str | None = None


# ---------------------------------------------------------------------------
# Tool call lifecycle
# ---------------------------------------------------------------------------


class ToolRequestedPayload(Payload):
    tool_call_id: str
    tool: str
    """As the model named it. May be unregistered (then policy denies it, E13)."""
    args: dict[str, Any] = Field(default_factory=dict)
    step: NonNegInt
    tier: Tier | None = None
    mutating: bool = False


class PolicyDecidedPayload(Payload):
    tool_call_id: str
    tool: str
    decision: PolicyDecision
    mode: RunMode
    judge_confidence: Probability | None = None
    calibrated: bool | None = None
    approval_id: str | None = None
    edited: bool = False
    """True when this re-checks operator-edited args (E25)."""


class ProposedAction(Contract):
    tool: str
    args: dict[str, Any]


class ApprovalRequestedPayload(Payload):
    approval_id: str
    tool_call_id: str
    action: ProposedAction
    target: TargetRef
    tier: Tier
    policy_reasons: list[str] = Field(default_factory=list)
    dry_run: DryRun
    inverse: Inverse | None = None
    verify_criterion: VerifyCriterion
    rationale: str
    evidence_seqs: list[Seq] = Field(default_factory=list)
    hypothesis_id: str | None = None
    support_probability: Probability | None = None
    calibrated: bool = False
    target_snapshot: TargetSnapshot | None = None
    """Generation and revision shown to the operator; re-read before executing (E5)."""
    expires_at: UtcTimestamp


ApprovalDecision = Literal["approve", "edit", "reject"]


class ApprovalDecidedPayload(Payload):
    """``edit`` may change the tool as well as the args (demo: undo -> restart)."""

    approval_id: str
    tool_call_id: str
    decision: ApprovalDecision
    edited_tool: str | None = None
    edited_args: dict[str, Any] | None = None
    verify_criterion: VerifyCriterion | None = None
    """Operator override of the verify criterion."""
    reason: str | None = None
    operator: str
    """``operator:<name>`` actor's name, or ``system`` for expiry."""
    expired: bool = False

    @model_validator(mode="after")
    def _shape(self) -> ApprovalDecidedPayload:
        if self.decision == "edit" and self.edited_args is None:
            raise ValueError("decision 'edit' requires edited_args")
        if self.decision != "edit" and (self.edited_args is not None or self.edited_tool):
            raise ValueError("edited_tool/edited_args only allowed with decision 'edit'")
        if self.expired and self.decision != "reject":
            raise ValueError("an expired approval is always a reject (E4)")
        return self


class ToolStartedPayload(Payload):
    """Write-ahead record (invariant 4). ``tool``/``args`` are what actually runs, after any
    operator edit and with server-side defaults resolved (``DryRun.resolved_args``).

    For mutations, ``dry_run``, ``inverse`` and ``verify_criterion`` describe the action that
    actually runs, which after an edit differs from the one on the approval card. Fold
    copies them into the ``MutationRecord``; verify uses ``verify_criterion``.
    """

    tool_call_id: str
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    idem_key: str
    attempt: Annotated[int, Field(ge=1)] = 1
    mutating: bool = False
    approval_id: str | None = None
    target_before: TargetSnapshot | None = None
    dry_run: DryRun | None = None
    inverse: Inverse | None = None
    verify_criterion: VerifyCriterion | None = None


class ToolCompletedPayload(Payload):
    tool_call_id: str
    tool: str
    content: str
    """Sanitized and truncated output as the model sees it, without the provenance wrapper."""
    source: str
    trust: Trust = "trusted"
    truncated: bool = False
    total_lines: NonNegInt = 0
    shown_lines: NonNegInt = 0
    blob_id: str | None = None
    structured: dict[str, Any] | None = None
    attempts: Annotated[int, Field(ge=1)] = 1
    duration_ms: NonNegInt | None = None
    reconciled: bool = False
    """True when recovery confirmed an in-flight mutation landed instead of re-running it."""


class ToolFailedPayload(Payload):
    tool_call_id: str
    tool: str
    error_class: ToolErrorClass
    message: str
    retryable: bool = False
    attempts: NonNegInt = 0
    """0 when the call never ran (denied, rejected, expired, stale, invalid)."""
    duration_ms: NonNegInt | None = None


# ---------------------------------------------------------------------------
# Judge-derived annotations
# ---------------------------------------------------------------------------


class EvidenceExtractedPayload(Payload):
    """One highlighted span inside a ``tool.completed`` content string."""

    source_seq: Seq
    tool_call_id: str
    field: str
    """``error_signature``, ``exit_reason``, ``exception_type`` or ``config_key``."""
    text: str
    start: NonNegInt
    end: NonNegInt
    confidence: Probability
    hypothesis_id: str | None = None


class InjectionFlaggedPayload(Payload):
    """Display only. Never changes permissions (SCOPE section 11)."""

    source_seq: Seq
    tool_call_id: str
    probability: Probability
    excerpt: str
    provider: str
    calibrated: bool


# ---------------------------------------------------------------------------
# Verify
# ---------------------------------------------------------------------------


class VerifyStartedPayload(Payload):
    criterion: VerifyCriterion
    target: TargetRef
    mutation_call_id: str
    timeout_s: Annotated[float, Field(gt=0)] = 120.0


class VerifyResultPayload(Payload):
    criterion: VerifyCriterion
    target: TargetRef
    mutation_call_id: str
    passed: bool
    observed: dict[str, Any] = Field(default_factory=dict)
    message: str = ""
    duration_s: Annotated[float, Field(ge=0)] = 0.0


# ---------------------------------------------------------------------------
# Operator, context, guards, memory
# ---------------------------------------------------------------------------


class OperatorMessagePayload(Payload):
    """Steer, or the answer to ``request_operator_input``. Queued until delivered."""

    text: Annotated[str, Field(min_length=1, max_length=4000)]
    operator: OperatorName
    answers_tool_call_id: str | None = None
    """Set when this answers a ``request_operator_input`` call. Fold clears
    ``pending_question``; history uses ``OPERATOR_ANSWER`` instead of ``OPERATOR_MESSAGE``."""


class ContextCompactedPayload(Payload):
    """Applied by fold to ``RunState.history``: first replace the listed tool results with
    their stubs, then replace the first ``summarized_messages`` messages with one user
    message holding ``summary``."""

    tokens_before: NonNegInt
    tokens_after: NonNegInt
    cleared: list[str] = Field(default_factory=list)
    """Human-readable list of what was cleared, for the timeline."""
    stubs: dict[str, str] = Field(default_factory=dict)
    """tool_call_id -> stub text (e.g. ``[output elided: fetch_blob(handle=blob_...)]``)."""
    summary: str | None = None
    summarized_messages: NonNegInt = 0


class BudgetWarningPayload(Payload):
    budget: BudgetName
    used: Annotated[float, Field(ge=0)]
    limit: Annotated[float, Field(gt=0)]


class LoopDetectedPayload(Payload):
    call_hash: str
    count: Annotated[int, Field(ge=1)]
    tool: str | None = None
    reason: Literal["repeat", "denied_repeat", "no_new_evidence"]
    action: Literal["nudge", "stop"]


MemoryKind = Literal["episodic_incident", "procedural_runbook", "semantic_fact"]


class MemoryRef(Contract):
    id: str
    kind: MemoryKind
    scope: str
    content: str
    """Redacted. Shown to the model as data with provenance, never as instructions."""
    source_run_id: str | None = None
    age_days: Annotated[float, Field(ge=0)] = 0.0
    stale: bool = False


class MemoryRecalledPayload(Payload):
    memories: list[MemoryRef]


class MemoryProposedPayload(Payload):
    proposal_id: str
    kind: MemoryKind
    scope: str
    content: str
    ttl_days: Annotated[int, Field(ge=1, le=365)] = 90


class MemoryPromotedPayload(Payload):
    proposal_id: str
    memory_id: str
    promoted_by: str
    """``operator:<name>`` or ``verified_resolution`` (E35)."""


# ---------------------------------------------------------------------------
# Finish
# ---------------------------------------------------------------------------


class ActionTaken(Contract):
    tool_call_id: str
    tool: str
    args: dict[str, Any]
    approval_id: str | None = None
    approved_by: str | None = None
    applied: bool
    reverted: bool = False
    verify_passed: bool | None = None


class RunFinishedPayload(Payload):
    outcome: Outcome
    root_cause: str | None = None
    category: IncidentCategory | None = None
    confidence: Probability | None = None
    summary: str = ""
    """Markdown report for the report card."""
    evidence_seqs: list[Seq] = Field(default_factory=list)
    actions: list[ActionTaken] = Field(default_factory=list)
    retryable: bool = False
    reason: str | None = None
    """Why it ended this way, e.g. ``budget steps 30/30`` or ``all planner providers failed``."""


PAYLOAD_MODELS: dict[EventType, type[Payload]] = {
    EventType.RUN_CREATED: RunCreatedPayload,
    EventType.RUN_STATUS_CHANGED: RunStatusChangedPayload,
    EventType.RUN_PHASE_CHANGED: RunPhaseChangedPayload,
    EventType.RUN_MODE_CHANGED: RunModeChangedPayload,
    EventType.RUN_CONTROL_REQUESTED: RunControlRequestedPayload,
    EventType.TRIAGE_DECIDED: TriageDecidedPayload,
    EventType.STEP_STARTED: StepStartedPayload,
    EventType.LLM_CALLED: LLMCalledPayload,
    EventType.LLM_FAILOVER: LLMFailoverPayload,
    EventType.PLAN_UPDATED: PlanUpdatedPayload,
    EventType.TOOL_REQUESTED: ToolRequestedPayload,
    EventType.POLICY_DECIDED: PolicyDecidedPayload,
    EventType.APPROVAL_REQUESTED: ApprovalRequestedPayload,
    EventType.APPROVAL_DECIDED: ApprovalDecidedPayload,
    EventType.TOOL_STARTED: ToolStartedPayload,
    EventType.TOOL_COMPLETED: ToolCompletedPayload,
    EventType.TOOL_FAILED: ToolFailedPayload,
    EventType.EVIDENCE_EXTRACTED: EvidenceExtractedPayload,
    EventType.INJECTION_FLAGGED: InjectionFlaggedPayload,
    EventType.VERIFY_STARTED: VerifyStartedPayload,
    EventType.VERIFY_RESULT: VerifyResultPayload,
    EventType.OPERATOR_MESSAGE: OperatorMessagePayload,
    EventType.CONTEXT_COMPACTED: ContextCompactedPayload,
    EventType.BUDGET_WARNING: BudgetWarningPayload,
    EventType.LOOP_DETECTED: LoopDetectedPayload,
    EventType.MEMORY_RECALLED: MemoryRecalledPayload,
    EventType.MEMORY_PROPOSED: MemoryProposedPayload,
    EventType.MEMORY_PROMOTED: MemoryPromotedPayload,
    EventType.RUN_FINISHED: RunFinishedPayload,
}


class Event(Contract):
    """One row of the ``events`` table. ``payload`` is parsed into the model for ``type``."""

    run_id: str
    seq: Seq
    type: EventType
    actor: Actor
    payload: SerializeAsAny[Payload]
    ts: UtcTimestamp
    idem_key: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _parse_payload(cls, data: Any) -> Any:
        if isinstance(data, dict) and isinstance(data.get("payload"), dict):
            try:
                model = PAYLOAD_MODELS[EventType(data.get("type"))]
            except (ValueError, KeyError):
                return data  # field validation reports the bad type
            return {**data, "payload": model.model_validate(data["payload"])}
        return data

    @model_validator(mode="after")
    def _payload_matches_type(self) -> Event:
        expected = PAYLOAD_MODELS[self.type]
        if type(self.payload) is not expected:
            raise ValueError(
                f"payload for {self.type.value} must be {expected.__name__}, "
                f"got {type(self.payload).__name__}"
            )
        return self


# ---------------------------------------------------------------------------
# RunState: the folded view. Everything the loop, policy and UI need.
# ---------------------------------------------------------------------------


class TriageResult(Contract):
    category: IncidentCategory
    category_probs: dict[IncidentCategory, Probability]
    severity: Severity
    severity_score: float
    severity_probs: dict[Severity, Probability] = Field(default_factory=dict)
    provider: str
    model: str
    calibrated: bool
    seq: Seq


class StepRecord(Contract):
    step: Annotated[int, Field(ge=1)]
    phase: RunPhase
    started_seq: Seq
    provider: str | None = None
    model: str | None = None
    usage: Usage = Field(default_factory=Usage)
    cost_usd: float = 0.0
    latency_ms: NonNegInt = 0
    failover: bool = False
    tool_call_ids: list[str] = Field(default_factory=list)


ToolCallStatus = Literal[
    "requested", "awaiting_approval", "approved", "running", "completed", "failed"
]
"""``approved``: an approval was decided approve/edit (or an edited re-check allowed it) and
the call has not started yet. A crash in that window resumes by executing, not re-asking."""


class ToolCallRecord(Contract):
    id: str
    step: NonNegInt
    tool: str
    args: dict[str, Any]
    tier: Tier | None = None
    mutating: bool = False
    status: ToolCallStatus = "requested"
    requested_seq: Seq
    policy: PolicyDecision | None = None
    approval_id: str | None = None
    executed_tool: str | None = None
    executed_args: dict[str, Any] | None = None
    idem_key: str | None = None
    attempts: NonNegInt = 0
    result_seq: Seq | None = None
    error_class: ToolErrorClass | None = None
    message: str | None = None
    blob_id: str | None = None
    truncated: bool = False
    reconciled: bool = False


class ApprovalRecord(Contract):
    approval_id: str
    requested_seq: Seq
    request: ApprovalRequestedPayload
    decided_seq: Seq | None = None
    decision: ApprovalDecidedPayload | None = None


MutationStatus = Literal["started", "applied", "failed"]


class MutationRecord(Contract):
    tool_call_id: str
    tool: str
    args: dict[str, Any]
    idem_key: str
    target: TargetRef | None = None
    approval_id: str | None = None
    approved_by: str | None = None
    status: MutationStatus = "started"
    started_seq: Seq
    finished_seq: Seq | None = None
    reconciled: bool = False
    inverse: Inverse | None = None
    verify_criterion: VerifyCriterion | None = None
    verify_passed: bool | None = None


class VerifyRecord(Contract):
    criterion: VerifyCriterion
    target: TargetRef
    mutation_call_id: str
    passed: bool
    observed: dict[str, Any] = Field(default_factory=dict)
    message: str = ""
    seq: Seq


class EvidenceSpan(Contract):
    seq: Seq
    source_seq: Seq
    tool_call_id: str
    field: str
    text: str
    start: NonNegInt
    end: NonNegInt
    confidence: Probability
    hypothesis_id: str | None = None


class InjectionFlag(Contract):
    seq: Seq
    source_seq: Seq
    tool_call_id: str
    probability: Probability
    excerpt: str
    provider: str
    calibrated: bool


class QueuedMessage(Contract):
    seq: Seq
    text: str
    operator: str
    ts: UtcTimestamp
    answers_tool_call_id: str | None = None


class PendingQuestion(Contract):
    tool_call_id: str
    question: str
    asked_seq: Seq


class ProviderUsage(Contract):
    calls: NonNegInt = 0
    input_tokens: NonNegInt = 0
    output_tokens: NonNegInt = 0
    cached_tokens: NonNegInt = 0
    reasoning_tokens: NonNegInt = 0
    cost_usd: float = 0.0
    latency_ms: NonNegInt = 0


class UsageTotals(Contract):
    llm_calls: NonNegInt = 0
    input_tokens: NonNegInt = 0
    output_tokens: NonNegInt = 0
    cached_tokens: NonNegInt = 0
    reasoning_tokens: NonNegInt = 0
    cache_write_tokens: NonNegInt = 0
    cost_usd: float = 0.0
    by_provider: dict[str, ProviderUsage] = Field(default_factory=dict)
    by_role: dict[str, ProviderUsage] = Field(default_factory=dict)


class ProviderStatus(Contract):
    """Run-level view of one provider, folded from ``llm.called`` and ``llm.failover``."""

    role: ModelRole
    provider: str
    model: str | None = None
    state: ProviderState = "healthy"
    last_error: str | None = None
    last_seq: Seq | None = None


class ContextStats(Contract):
    compactions: NonNegInt = 0
    last_tokens_before: NonNegInt | None = None
    last_tokens_after: NonNegInt | None = None
    last_layers: dict[str, NonNegInt] = Field(default_factory=dict)


class MemoryProposal(Contract):
    proposal_id: str
    kind: MemoryKind
    scope: str
    content: str
    ttl_days: int
    seq: Seq
    promoted_memory_id: str | None = None


class RunReport(Contract):
    root_cause: str | None = None
    category: IncidentCategory | None = None
    confidence: Probability | None = None
    summary: str = ""
    evidence_seqs: list[Seq] = Field(default_factory=list)
    actions: list[ActionTaken] = Field(default_factory=list)
    reason: str | None = None


class RunState(Contract):
    """Folded state of one run. Snapshot, API response and UI model share this shape.

    ``fold`` builds it with ``model_copy(update=...)``, never by mutation (invariant 2).
    """

    schema_version: Literal[1] = 1

    # identity
    run_id: str
    seq: NonNegInt = 0
    """Seq of the last folded event."""
    created_at: UtcTimestamp
    updated_at: UtcTimestamp
    agent_version: str
    backend: str = "sim"

    # control
    status: RunStatus = RunStatus.RUNNING
    phase: RunPhase = RunPhase.INVESTIGATE
    mode: RunMode = RunMode.REVIEW
    terminal: bool = False
    """Always ``status in TERMINAL_STATUSES``. Stored so the UI and SQL need no lookup."""
    status_reason: str | None = None
    retryable: bool = False
    pause_requested: bool = False
    cancel_requested: bool = False
    waiting_since: UtcTimestamp | None = None
    """Set when status enters paused or a waiting status; cleared when it leaves."""
    waiting_s: Annotated[float, Field(ge=0)] = 0.0
    """Total seconds spent paused or waiting for the operator. The wall-clock budget counts
    ``now - started_at - waiting_s`` (minus the open wait, if any), so operator think time
    never ends a run as ``budget_exceeded``."""

    # incident
    alert: Alert
    alert_fingerprint: str
    triage: TriageResult | None = None

    # config
    budgets: Budgets = Field(default_factory=Budgets)
    provider_chains: ProviderChains

    # progress
    step: NonNegInt = 0
    steps: list[StepRecord] = Field(default_factory=list)

    # reasoning
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    plan_version: NonNegInt = 0
    history: list[Message] = Field(default_factory=list)
    """Canonical transcript the context builder sends (after compaction), append-only between
    compactions. The system prompt and the incident brief (first user message, built from
    ``alert`` and ``triage``) are rebuilt each step and not stored. Each step's recitation is
    stored (ADR-016)."""
    queued_messages: list[QueuedMessage] = Field(default_factory=list)

    # tools
    tool_calls: dict[str, ToolCallRecord] = Field(default_factory=dict)
    """Keyed by tool_call_id, in request order."""
    inflight_tool_call_ids: list[str] = Field(default_factory=list)
    """Started but neither completed nor failed: what ``reconcile_inflight`` checks."""

    # approvals
    pending_approval: ApprovalRecord | None = None
    approvals: list[ApprovalRecord] = Field(default_factory=list)
    """Decided approvals, oldest first."""

    # mutations and verify
    mutations: list[MutationRecord] = Field(default_factory=list)
    last_mutation_seq: Seq | None = None
    last_verify: VerifyRecord | None = None
    remediation_attempts: NonNegInt = 0
    """Number of ``verify.result`` events (each follows one applied mutation)."""
    verify_failures: NonNegInt = 0

    # evidence
    evidence: list[EvidenceSpan] = Field(default_factory=list)
    injection_flags: list[InjectionFlag] = Field(default_factory=list)

    # meter
    usage: UsageTotals = Field(default_factory=UsageTotals)
    budget_warnings: list[BudgetName] = Field(default_factory=list)
    providers: dict[str, ProviderStatus] = Field(default_factory=dict)
    """Keyed by ``<role>:<provider>``."""
    active_providers: dict[str, str] = Field(default_factory=dict)
    """role -> provider that served the latest call."""

    # guards
    loop_trips: NonNegInt = 0
    context: ContextStats = Field(default_factory=ContextStats)

    # waiting for the operator
    pending_question: PendingQuestion | None = None

    # memory (extra)
    recalled_memories: list[MemoryRef] = Field(default_factory=list)
    memory_proposals: list[MemoryProposal] = Field(default_factory=list)
    promoted_memory_ids: list[str] = Field(default_factory=list)

    # result
    outcome: Outcome | None = None
    report: RunReport | None = None
    started_at: UtcTimestamp
    finished_at: UtcTimestamp | None = None
