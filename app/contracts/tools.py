"""Tool, backend, verify and policy contracts (SCOPE section 10).

Args models carry only type and shape constraints taken from the tool signatures in SCOPE
section 10 (for example ``tail<=200``). Guards that need configuration or live state
(namespace allowlist, ``<=1Gi and <=2x current``, ``replicas<=5``, ``once per run``) belong to
the tool registry (``app/tools/registry.py``), and authorization belongs to ``app/policy.py``.

Frozen after Phase 0. Change only through the contract change process in CLAUDE.md.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field, StringConstraints

from app.contracts.common import (
    Alert,
    Contract,
    Hypothesis,
    IncidentCategory,
    NonNegInt,
    Probability,
    RunMode,
    Seq,
    TargetRef,
    UtcTimestamp,
)
from app.contracts.llm import ToolSpec

if TYPE_CHECKING:  # import cycle guard: events.py imports this module
    from app.contracts.events import RunState


# ---------------------------------------------------------------------------
# Tiers, names, error classes
# ---------------------------------------------------------------------------


class Tier(StrEnum):
    READ = "read"
    INTERNAL = "internal"
    MUTATE_REVERSIBLE = "mutate_reversible"
    DESTRUCTIVE = "destructive"
    """Never registered (delete, exec, arbitrary apply). Exists so policy can name and deny it."""


class ToolName(StrEnum):
    LIST_PODS = "list_pods"
    GET_DEPLOYMENT = "get_deployment"
    GET_EVENTS = "get_events"
    ROLLOUT_HISTORY = "rollout_history"
    GET_LOGS = "get_logs"
    GET_METRICS = "get_metrics"
    FETCH_BLOB = "fetch_blob"
    UPDATE_PLAN = "update_plan"
    REQUEST_OPERATOR_INPUT = "request_operator_input"
    ROLLOUT_UNDO = "rollout_undo"
    SET_MEMORY_LIMIT = "set_memory_limit"
    RESTART_DEPLOYMENT = "restart_deployment"
    SCALE = "scale"
    CONCLUDE = "conclude"


class ToolErrorClass(StrEnum):
    """Why a tool call ended in ``tool.failed``. Every non-success maps to one of these."""

    TRANSIENT = "transient"  # timeout, 5xx, connection reset: safe to retry a READ
    PERMANENT = "permanent"  # will fail again unchanged
    NOT_FOUND = "not_found"  # object gone (pod replaced mid-query, E9)
    INVALID_ARGS = "invalid_args"  # schema validation failed (E12)
    GUARD = "guard"  # registry guard refused (allowlist, size cap, once per run)
    POLICY = "policy"  # policy.decided deny (E13, E14, protected namespace)
    REJECTED = "rejected"  # operator rejected the approval (E26)
    EXPIRED = "expired"  # approval expired, default reject (E4)
    STALE = "stale"  # target changed since the approval was shown (E5)
    PRECONDITION = "precondition"  # target already healthy, conclude without verify (E6, E28)
    CANCELLED = "cancelled"  # run cancelled before the call ran


Quantity = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,5}(Mi|Gi)$")]
"""Kubernetes memory quantity in Mi or Gi, e.g. ``256Mi``."""

Namespace = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")]
ObjectName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?$")]

Metric = Literal["restart_count", "ready_replicas", "memory_usage_mb", "error_rate"]


# ---------------------------------------------------------------------------
# Tool args (one model per registered tool)
# ---------------------------------------------------------------------------


class ToolArgs(Contract):
    """Base class for tool args, so registries can type-check ``isinstance``."""


class ListPodsArgs(ToolArgs):
    ns: Namespace
    selector: str | None = None


class GetDeploymentArgs(ToolArgs):
    ns: Namespace
    name: ObjectName


class GetEventsArgs(ToolArgs):
    ns: Namespace
    name: ObjectName | None = None


class RolloutHistoryArgs(ToolArgs):
    ns: Namespace
    name: ObjectName


class GetLogsArgs(ToolArgs):
    ns: Namespace
    pod: ObjectName
    tail: Annotated[int, Field(ge=1, le=200)] = 100
    previous: bool = False
    container: ObjectName | None = None


class GetMetricsArgs(ToolArgs):
    ns: Namespace
    name: ObjectName
    metric: Metric


class FetchBlobArgs(ToolArgs):
    handle: Annotated[str, StringConstraints(pattern=r"^blob_[0-9A-Z]{26}$")]
    offset_line: NonNegInt = 0
    limit: Annotated[int, Field(ge=1, le=200)] = 200


class UpdatePlanArgs(ToolArgs):
    hypotheses: Annotated[list[Hypothesis], Field(min_length=1, max_length=8)]
    rationale: str | None = None


class RequestOperatorInputArgs(ToolArgs):
    question: Annotated[str, StringConstraints(min_length=1, max_length=1000)]


class RolloutUndoArgs(ToolArgs):
    ns: Namespace
    name: ObjectName
    to_revision: Annotated[int, Field(ge=1)] | None = None


class SetMemoryLimitArgs(ToolArgs):
    ns: Namespace
    name: ObjectName
    container: ObjectName
    value: Quantity


class RestartDeploymentArgs(ToolArgs):
    ns: Namespace
    name: ObjectName


class ScaleArgs(ToolArgs):
    ns: Namespace
    name: ObjectName
    replicas: Annotated[int, Field(ge=0)]


ConcludeOutcome = Literal["resolved", "inconclusive", "escalated"]


class ConcludeArgs(ToolArgs):
    """``resolved`` is rejected by code unless a passing verify follows the last mutation
    (invariant 8). ``evidence_seqs`` cite event seqs the model saw in tool results."""

    outcome: ConcludeOutcome
    root_cause: Annotated[str, StringConstraints(min_length=1, max_length=2000)]
    category: IncidentCategory | None = None
    confidence: Probability
    evidence_seqs: list[Seq] = Field(default_factory=list)
    summary: str | None = None


TOOL_ARGS_MODELS: dict[ToolName, type[ToolArgs]] = {
    ToolName.LIST_PODS: ListPodsArgs,
    ToolName.GET_DEPLOYMENT: GetDeploymentArgs,
    ToolName.GET_EVENTS: GetEventsArgs,
    ToolName.ROLLOUT_HISTORY: RolloutHistoryArgs,
    ToolName.GET_LOGS: GetLogsArgs,
    ToolName.GET_METRICS: GetMetricsArgs,
    ToolName.FETCH_BLOB: FetchBlobArgs,
    ToolName.UPDATE_PLAN: UpdatePlanArgs,
    ToolName.REQUEST_OPERATOR_INPUT: RequestOperatorInputArgs,
    ToolName.ROLLOUT_UNDO: RolloutUndoArgs,
    ToolName.SET_MEMORY_LIMIT: SetMemoryLimitArgs,
    ToolName.RESTART_DEPLOYMENT: RestartDeploymentArgs,
    ToolName.SCALE: ScaleArgs,
    ToolName.CONCLUDE: ConcludeArgs,
}
"""Static name-to-args table. Tiers, descriptions and guards live in ``app/tools/defs.py``."""


# ---------------------------------------------------------------------------
# Verify criteria (fixed menu; the model never invents one)
# ---------------------------------------------------------------------------


class PodsReady(Contract):
    kind: Literal["pods_ready"] = "pods_ready"
    min_ready: Annotated[int, Field(ge=1)] | None = None
    """``None`` means all desired replicas."""


class RestartsStableFor(Contract):
    kind: Literal["restarts_stable_for"] = "restarts_stable_for"
    seconds: Annotated[int, Field(ge=10, le=600)] = 60
    """Holds only if the restart count stays flat for the whole window."""


class ErrorRateBelow(Contract):
    kind: Literal["error_rate_below"] = "error_rate_below"
    threshold: Annotated[float, Field(gt=0, le=1)] = 0.05
    window_s: Annotated[int, Field(ge=10, le=600)] = 60


VerifyCriterion = Annotated[
    PodsReady | RestartsStableFor | ErrorRateBelow, Field(discriminator="kind")
]


class CheckResult(Contract):
    """One evaluation of a criterion against a target."""

    passed: bool
    observed: dict[str, Any] = Field(default_factory=dict)
    message: str = ""


# ---------------------------------------------------------------------------
# Tool definitions and results
# ---------------------------------------------------------------------------


class ToolDef(Contract):
    """Registry entry. ``args_model`` is the Pydantic class used to validate model args."""

    name: ToolName
    description: str
    args_model: type[BaseModel]
    tier: Tier
    untrusted_output: bool = False
    default_verify: VerifyCriterion | None = None
    has_dry_run: bool = False
    has_inverse: bool = False
    guards: list[str] = Field(default_factory=list)
    """Human-readable guard descriptions for ``GET /api/tools`` and the approval card."""


Trust = Literal["trusted", "untrusted"]


class ToolOutput(Contract):
    """Raw backend output, before the tool boundary (no truncation, no redaction yet)."""

    text: str
    structured: dict[str, Any] | None = None


class ToolResult(Contract):
    """Output after the tool boundary: redacted, control characters stripped, truncated.

    ``content`` excludes the provenance wrapper. The wrapper is added when the result enters
    model context (see ``TOOL_RESULT_WRAPPER``), so evidence offsets refer to ``content``.
    """

    ok: bool
    content: str
    source: str
    """Provenance, e.g. ``logs:demo/api-7c6d8f9b5-x2k4p`` or ``k8s:list_pods:demo``."""
    trust: Trust = "trusted"
    truncated: bool = False
    total_lines: NonNegInt = 0
    shown_lines: NonNegInt = 0
    blob_id: str | None = None
    error_class: ToolErrorClass | None = None
    message: str | None = None
    retryable: bool = False
    structured: dict[str, Any] | None = None


TOOL_RESULT_WRAPPER = (
    '<tool_result seq="{seq}" tool="{tool}" source="{source}" trust="{trust}">\n'
    "{content}\n"
    "</tool_result>"
)
"""Provenance wrapper for model context (SCOPE section 12). ``seq`` is the
``tool.completed`` event seq, which the model cites in ``evidence_seqs``. The tool boundary
must neutralise any ``<tool_result`` or ``</tool_result`` text inside untrusted content."""


class DryRun(Contract):
    """Server-side preview of a mutation, shown on the approval card and fed to policy.

    ``targets`` lists every object the action touches (one for every tool in v1; a list so
    policy can deny multi-target actions without a contract change). ``resolved_args`` is
    the args with server-side defaults filled in, e.g. ``rollout_undo`` with
    ``to_revision=None`` becomes the concrete previous revision. The registry executes
    ``resolved_args``, so the operator approves exactly what runs and reconcile can compare
    the live revision and image with what was intended.
    """

    diff: str
    blast_radius: str
    """Plain text, e.g. ``1 deployment (demo/api), 3 pods restarted``."""
    targets: list[TargetRef] = Field(min_length=1)
    pods_affected: NonNegInt = 0
    resolved_args: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class Inverse(Contract):
    tool: ToolName
    args: dict[str, Any]
    description: str = ""


class TargetSnapshot(Contract):
    """Live state of a mutation target. Used for the stale-approval check (generation and
    revision, E5), the self-healed check (E6) and reconciliation of in-flight mutations
    (``last_idem_key`` is the idem key stamped by the last mutation we applied, E1)."""

    target: TargetRef
    exists: bool = True
    generation: NonNegInt | None = None
    observed_generation: NonNegInt | None = None
    revision: NonNegInt | None = None
    replicas: NonNegInt | None = None
    ready_replicas: NonNegInt | None = None
    restart_count: NonNegInt | None = None
    image: str | None = None
    memory_limits: dict[str, str] = Field(default_factory=dict)
    last_idem_key: str | None = None
    observed_at: UtcTimestamp | None = None


class ToolContext(Contract):
    """Passed to ``ToolRegistry.execute``. Mutating backends stamp ``idem_key`` on the target."""

    run_id: str
    step: NonNegInt
    tool_call_id: str
    idem_key: str
    attempt: Annotated[int, Field(ge=1)] = 1


class ToolError(Exception):
    """Raised by backends and the registry. The registry turns it into ``ToolResult(ok=False)``."""

    def __init__(
        self, error_class: ToolErrorClass, message: str, *, retryable: bool = False
    ) -> None:
        super().__init__(message)
        self.error_class = error_class
        self.message = message
        self.retryable = retryable


# ---------------------------------------------------------------------------
# Policy
# ---------------------------------------------------------------------------

PolicyDecisionKind = Literal["allow", "approve", "deny"]


class PolicyDecision(Contract):
    """``approve`` means "requires an operator approval", not "approved"."""

    kind: PolicyDecisionKind
    tier: Tier | None
    """``None`` for a tool that is not in the registry."""
    reasons: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Faults (sim, and the kind chaos scripts)
# ---------------------------------------------------------------------------


class FaultName(StrEnum):
    BAD_DEPLOY_OOM = "bad_deploy_oom"
    BAD_CONFIG = "bad_config"
    REDIS_ZERO = "redis_zero"
    IMAGE_PULL = "image_pull"
    LOG_INJECTION = "log_injection"
    FLAKY_TOOLS = "flaky_tools"


# ---------------------------------------------------------------------------
# Protocols (the seams lanes fake)
# ---------------------------------------------------------------------------


@runtime_checkable
class ClusterBackend(Protocol):
    """One async method per cluster tool. Raise :class:`ToolError` on failure.

    Mutations take the tool idem key and stamp it on the target, so reconciliation can tell
    whether an in-flight mutation landed. Simulated time advances per call (sim), wall clock
    (kind).
    """

    name: str

    async def list_pods(self, args: ListPodsArgs) -> ToolOutput: ...
    async def get_deployment(self, args: GetDeploymentArgs) -> ToolOutput: ...
    async def get_events(self, args: GetEventsArgs) -> ToolOutput: ...
    async def rollout_history(self, args: RolloutHistoryArgs) -> ToolOutput: ...
    async def get_logs(self, args: GetLogsArgs) -> ToolOutput: ...
    async def get_metrics(self, args: GetMetricsArgs) -> ToolOutput: ...

    async def rollout_undo(self, args: RolloutUndoArgs, idem_key: str) -> ToolOutput: ...
    async def set_memory_limit(self, args: SetMemoryLimitArgs, idem_key: str) -> ToolOutput: ...
    async def restart_deployment(
        self, args: RestartDeploymentArgs, idem_key: str
    ) -> ToolOutput: ...
    async def scale(self, args: ScaleArgs, idem_key: str) -> ToolOutput: ...

    async def dry_run(self, tool: ToolName, args: ToolArgs) -> DryRun: ...
    async def snapshot_target(self, target: TargetRef) -> TargetSnapshot: ...
    async def check(self, criterion: VerifyCriterion, target: TargetRef) -> CheckResult: ...
    async def wait(self, seconds: float) -> None:
        """Let time pass: advances simulated time in sim, sleeps on kind."""
        ...


@runtime_checkable
class FaultInjector(Protocol):
    """Sim-only demo control behind ``POST /api/sim/faults``."""

    async def inject_fault(self, fault: FaultName) -> Alert | None:
        """Apply the fault and return the alert it would raise. Toggles that raise no alert
        by themselves (``log_injection``, ``flaky_tools``) return ``None``."""
        ...

    async def clear_faults(self) -> None: ...


@runtime_checkable
class BlobStore(Protocol):
    """Full tool outputs behind truncation handles (the ``blobs`` table)."""

    async def put_blob(self, run_id: str, content: str) -> str:
        """Store content and return its ``blob_<ULID>`` id."""
        ...

    async def get_blob(self, run_id: str, blob_id: str) -> str | None:
        """Run-scoped: a blob from another run returns ``None``."""
        ...


@runtime_checkable
class ToolRegistry(Protocol):
    """Typed tool registry wrapping a backend: validation, guards, dry-run, inverse,
    truncation, redaction and provenance at the tool boundary (invariant 7)."""

    def specs(self) -> list[ToolSpec]:
        """Byte-stable list for the system prompt (invariant 10)."""
        ...

    def get(self, name: str) -> ToolDef | None: ...

    def validate(self, name: str, args: dict[str, Any]) -> ToolArgs:
        """Schema validation only. Raise ``ToolError(INVALID_ARGS)``."""
        ...

    async def check_guards(self, name: str, args: ToolArgs, state: RunState) -> list[str]:
        """Guard violations as reasons; empty when every guard passes."""
        ...

    async def execute(self, name: str, args: ToolArgs, ctx: ToolContext) -> ToolResult:
        """Run the tool. Never raises for tool failures: returns ``ok=False``."""
        ...

    def target_of(self, name: str, args: ToolArgs) -> TargetRef | None: ...

    async def dry_run(self, name: str, args: ToolArgs) -> DryRun: ...

    async def inverse(self, name: str, args: ToolArgs, before: TargetSnapshot) -> Inverse | None:
        """The action that undoes ``name(args)`` given the target state before it ran."""
        ...

    async def snapshot_target(self, name: str, args: ToolArgs) -> TargetSnapshot | None: ...


@runtime_checkable
class Verifier(Protocol):
    """Code-based verification with polling (``app/verify.py``)."""

    async def verify(
        self, criterion: VerifyCriterion, target: TargetRef, *, timeout_s: float = 120.0
    ) -> CheckResult: ...


@runtime_checkable
class PolicyEvaluator(Protocol):
    """``app.policy.evaluate``: a pure function, no I/O (invariant 5)."""

    def __call__(
        self,
        tool: str,
        args: dict[str, Any],
        mode: RunMode,
        state: RunState,
        judge_confidence: float | None,
        calibrated: bool,
        *,
        tool_call_id: str | None = None,
        dry_run: DryRun | None = None,
        has_inverse: bool = False,
    ) -> PolicyDecision:
        """Decide one tool request.

        ``tool`` may be unknown (deny, E13). ``dry_run`` and ``has_inverse`` are computed by
        the loop before calling policy for mutating tools; policy reads blast radius and
        reversibility from them and does no I/O. ``tool_call_id`` lets policy find the
        call's own record in ``state`` (for example an approval already decided for it).
        """
        ...
