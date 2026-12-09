"""Shared primitives for every contract module.

Import direction inside ``app/contracts``: common <- llm <- tools <- events <- api.
This module imports nothing from the other contract modules.

Frozen after Phase 0. Change only through the contract change process in CLAUDE.md.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class Contract(BaseModel):
    """Base for every contract model: immutable, unknown fields rejected."""

    model_config = ConfigDict(extra="forbid", frozen=True)


# ---------------------------------------------------------------------------
# Scalars
# ---------------------------------------------------------------------------

UtcTimestamp = Annotated[
    str,
    StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$"),
]
"""UTC ISO 8601 with a ``Z`` suffix, e.g. ``2026-12-09T10:00:00.000Z`` (CLAUDE.md conventions)."""

Probability = Annotated[float, Field(ge=0.0, le=1.0)]
NonNegInt = Annotated[int, Field(ge=0)]
Seq = Annotated[int, Field(ge=1)]
"""An event sequence number inside one run. Starts at 1, contiguous."""

Actor = Annotated[str, StringConstraints(pattern=r"^(agent|policy|system|operator:\S.*)$")]
"""Who appended an event: ``agent``, ``policy``, ``system`` or ``operator:<name>``."""

OperatorName = Annotated[str, StringConstraints(min_length=1, max_length=64)]


# ---------------------------------------------------------------------------
# Run lifecycle (SCOPE section 6)
# ---------------------------------------------------------------------------


class RunMode(StrEnum):
    READ_ONLY = "read_only"
    REVIEW = "review"
    AUTONOMOUS = "autonomous"


class RunPhase(StrEnum):
    INVESTIGATE = "investigate"
    PROPOSE = "propose"
    EXECUTE = "execute"
    VERIFY = "verify"
    REPORT = "report"


class RunStatus(StrEnum):
    # control states
    RUNNING = "running"
    PAUSED = "paused"
    WAITING_APPROVAL = "waiting_approval"
    WAITING_INPUT = "waiting_input"
    # terminal states (entered only through run.finished)
    RESOLVED = "resolved"
    INCONCLUSIVE = "inconclusive"
    ESCALATED = "escalated"
    FAILED = "failed"
    CANCELLED = "cancelled"
    BUDGET_EXCEEDED = "budget_exceeded"


ActiveStatus = Literal["running", "paused", "waiting_approval", "waiting_input"]
"""Non-terminal statuses. ``run.status_changed`` may only move *to* one of these."""

Outcome = Literal["resolved", "inconclusive", "escalated", "failed", "cancelled", "budget_exceeded"]
"""Terminal statuses. ``run.finished.outcome`` is one of these."""

TERMINAL_STATUSES: frozenset[RunStatus] = frozenset(
    {
        RunStatus.RESOLVED,
        RunStatus.INCONCLUSIVE,
        RunStatus.ESCALATED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
        RunStatus.BUDGET_EXCEEDED,
    }
)

ModelRole = Literal["planner", "summarizer", "judge"]


# ---------------------------------------------------------------------------
# Incident vocabulary (SCOPE section 11, judge questions)
# ---------------------------------------------------------------------------


class IncidentCategory(StrEnum):
    BAD_ROLLOUT = "bad_rollout"
    CONFIG_ERROR = "config_error"
    DEPENDENCY_DOWN = "dependency_down"
    RESOURCE_EXHAUSTION = "resource_exhaustion"
    IMAGE_PULL = "image_pull"
    UNKNOWN = "unknown"


class Severity(StrEnum):
    """Ordered levels for the judge ``score`` question: index 0, 1, 2."""

    DEGRADED = "degraded"
    PARTIAL_OUTAGE = "partial_outage"
    FULL_OUTAGE = "full_outage"


class HypothesisStatus(StrEnum):
    OPEN = "open"
    SUPPORTED = "supported"
    REFUTED = "refuted"


class Hypothesis(Contract):
    """One root-cause hypothesis. ``plan.updated`` always carries the full list."""

    id: Annotated[str, StringConstraints(pattern=r"^h[0-9]+$")]
    text: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    status: HypothesisStatus = HypothesisStatus.OPEN
    confidence: Probability = 0.5
    """Model-stated. Not calibrated. The judge's support probability is separate."""
    evidence_seqs: list[Seq] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Targets, alerts, budgets
# ---------------------------------------------------------------------------


class TargetRef(Contract):
    """A Kubernetes object the agent reasons about or mutates."""

    kind: Literal["deployment"] = "deployment"
    namespace: str
    name: str

    @property
    def key(self) -> str:
        """Lock and display key, e.g. ``deployment:demo/api`` (SCOPE section 7)."""
        return f"{self.kind}:{self.namespace}/{self.name}"


class Alert(Contract):
    """Normalised alert. ``POST /api/runs`` takes it directly; ``/api/incidents`` maps
    Alertmanager payloads onto it. Annotations are untrusted text (E18)."""

    name: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    namespace: str
    target: TargetRef | None = None
    severity: str = "warning"
    summary: str = ""
    description: str | None = None
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    starts_at: UtcTimestamp | None = None
    source: Literal["manual", "alertmanager", "sim", "eval"] = "manual"


class Budgets(Contract):
    """Per-run limits (SCOPE section 15). Exceeding one ends the run ``budget_exceeded``."""

    max_steps: Annotated[int, Field(ge=1, le=500)] = 30
    max_cost_usd: Annotated[float, Field(gt=0, le=100)] = 0.50
    max_wall_clock_s: Annotated[int, Field(ge=10, le=86_400)] = 600


BudgetName = Literal["steps", "cost_usd", "wall_clock_s"]
