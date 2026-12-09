"""Policy engine (SCOPE section 10, ADR-015). Pure: no I/O, no clock, no randomness.

``evaluate`` matches the ``PolicyEvaluator`` Protocol. A static floor table (mode x tier) sets
the starting decision. Escalators then run in order and can only *raise* it
(allow < approve < deny). The combiner takes the maximum, so even a buggy escalator that
proposes ``allow`` cannot lower a decision. ``tests/test_policy.py`` has the meta-tests.

The model never sees or changes this code path (invariant 5). Everything policy needs comes in
as arguments: the loop computes the dry run and the inverse before it calls policy.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final

from app.contracts.api import PolicyRow, PolicyTableResponse
from app.contracts.common import RunMode
from app.contracts.events import RunState
from app.contracts.tools import DryRun, PolicyDecision, PolicyDecisionKind, Tier
from app.tools.defs import TOOL_DEFS

PROTECTED_NAMESPACES: Final = ("kube-system", "monitoring", "prod")
MAX_MUTATIONS_PER_RUN: Final = 3
AUTONOMOUS_MIN_SUPPORT: Final = 0.8

RANK: Final[Mapping[PolicyDecisionKind, int]] = MappingProxyType(
    {"allow": 0, "approve": 1, "deny": 2}
)

_MUTATING_TIERS: Final = (Tier.MUTATE_REVERSIBLE, Tier.DESTRUCTIVE)
_OPEN_CALL_STATUSES: Final = ("awaiting_approval", "approved")

REASON_READ: Final = "read tool: allowed in every mode"
REASON_INTERNAL: Final = "internal tool"
REASON_REVIEW: Final = "review mode: mutations require operator approval"
REASON_READ_ONLY: Final = "read_only mode: mutations are denied"
REASON_AUTONOMOUS: Final = "autonomous mode: allowed only if every autonomous condition holds"
REASON_DESTRUCTIVE: Final = "destructive tools are never allowed"
REASON_ONE_PER_TURN: Final = "one mutation at a time"
REASON_MAX_PER_RUN: Final = f"at most {MAX_MUTATIONS_PER_RUN} mutations per run"
REASON_EDITED: Final = "edited args re-checked: operator approval stands, policy re-run"


def lookup_tier(tool: str) -> Tier | None:
    """Tier of a registered tool, ``None`` when the tool is not registered."""
    d = TOOL_DEFS.get(tool)
    return d.tier if d else None


# ---------------------------------------------------------------------------
# Input
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PolicyInput:
    """Everything one decision depends on. Built once per call; escalators only read it."""

    tool: str
    args: Mapping[str, Any]
    mode: RunMode
    state: RunState
    judge_confidence: float | None
    calibrated: bool
    tool_call_id: str | None
    dry_run: DryRun | None
    has_inverse: bool
    tier: Tier | None

    @property
    def mutating(self) -> bool:
        return self.tier in _MUTATING_TIERS

    @classmethod
    def build(
        cls,
        tool: str,
        args: Mapping[str, Any],
        mode: RunMode,
        state: RunState,
        judge_confidence: float | None,
        calibrated: bool,
        *,
        tool_call_id: str | None = None,
        dry_run: DryRun | None = None,
        has_inverse: bool = False,
    ) -> PolicyInput:
        return cls(
            tool=tool,
            args=MappingProxyType(dict(args)),
            mode=RunMode(mode),
            state=state,
            judge_confidence=judge_confidence,
            calibrated=calibrated,
            tool_call_id=tool_call_id,
            dry_run=dry_run,
            has_inverse=has_inverse,
            tier=lookup_tier(tool),
        )


# ---------------------------------------------------------------------------
# Floor table
# ---------------------------------------------------------------------------


def floor_decision(mode: RunMode, tier: Tier) -> tuple[PolicyDecisionKind, str]:
    """Static floor (SCOPE section 10 mode table). Autonomous mutations start at ``allow``;
    the autonomous conditions are escalators that raise it to ``approve``."""
    if tier is Tier.READ:
        return "allow", REASON_READ
    if tier is Tier.INTERNAL:
        return "allow", REASON_INTERNAL
    if tier is Tier.DESTRUCTIVE:
        return "deny", REASON_DESTRUCTIVE
    if mode is RunMode.READ_ONLY:
        return "deny", REASON_READ_ONLY
    if mode is RunMode.REVIEW:
        return "approve", REASON_REVIEW
    return "allow", REASON_AUTONOMOUS


# ---------------------------------------------------------------------------
# State queries (pure)
# ---------------------------------------------------------------------------


def is_edited_recheck(state: RunState, tool_call_id: str | None) -> bool:
    """True when ``tool_call_id`` already has a decided approval: this is the re-check of an
    operator-edited action (E25)."""
    if tool_call_id is None:
        return False
    records = [*state.approvals]
    if state.pending_approval is not None:
        records.append(state.pending_approval)
    return any(a.request.tool_call_id == tool_call_id and a.decision is not None for a in records)


def mutations_this_turn(state: RunState, exclude: str | None) -> int:
    """Mutating calls of the current step whose policy decision exists and was not deny."""
    return sum(
        1
        for c in state.tool_calls.values()
        if c.step == state.step
        and c.id != exclude
        and (c.mutating or lookup_tier(c.tool) in _MUTATING_TIERS)
        and c.policy is not None
        and c.policy.kind != "deny"
    )


def mutations_this_run(state: RunState, exclude: str | None) -> int:
    """Mutations started or applied, plus mutating calls awaiting approval (or approved but
    not started yet). Counted once per tool call id."""
    ids = {m.tool_call_id for m in state.mutations if m.status in ("started", "applied")}
    ids |= {
        c.id
        for c in state.tool_calls.values()
        if c.status in _OPEN_CALL_STATUSES
        and (c.mutating or lookup_tier(c.tool) in _MUTATING_TIERS)
    }
    ids.discard(exclude or "")
    return len(ids)


def target_namespaces(inp: PolicyInput) -> list[str]:
    found: list[str] = []
    ns = inp.args.get("ns")
    if isinstance(ns, str):
        found.append(ns)
    if inp.dry_run is not None:
        found.extend(t.namespace for t in inp.dry_run.targets)
    return found


# ---------------------------------------------------------------------------
# Escalators: each returns None or a raise to ("approve" | "deny", reason)
# ---------------------------------------------------------------------------

Raise = tuple[PolicyDecisionKind, str]
Escalator = Callable[[PolicyInput], Raise | None]


def _protected_namespace(inp: PolicyInput) -> Raise | None:
    for ns in target_namespaces(inp):
        if ns in PROTECTED_NAMESPACES:
            return "deny", f"namespace '{ns}' is protected"
    return None


def _one_mutation_per_turn(inp: PolicyInput) -> Raise | None:
    if inp.mutating and mutations_this_turn(inp.state, inp.tool_call_id) >= 1:
        return "deny", REASON_ONE_PER_TURN
    return None


def _max_mutations_per_run(inp: PolicyInput) -> Raise | None:
    if inp.mutating and mutations_this_run(inp.state, inp.tool_call_id) >= MAX_MUTATIONS_PER_RUN:
        return "deny", REASON_MAX_PER_RUN
    return None


def _autonomous(inp: PolicyInput) -> bool:
    return inp.mode is RunMode.AUTONOMOUS and inp.tier is Tier.MUTATE_REVERSIBLE


def _calibrated_judge(inp: PolicyInput) -> Raise | None:
    if _autonomous(inp) and inp.judge_confidence is not None and not inp.calibrated:
        return "approve", "judge confidence is uncalibrated (fallback judge): approval required"
    return None


def _support_probability(inp: PolicyInput) -> Raise | None:
    if not _autonomous(inp):
        return None
    p = inp.judge_confidence
    if p is None:
        return "approve", "no judge support probability: approval required"
    if p < AUTONOMOUS_MIN_SUPPORT:
        return "approve", (
            f"support probability {p:.2f} < {AUTONOMOUS_MIN_SUPPORT:.2f}: approval required"
        )
    return None


def _blast_radius(inp: PolicyInput) -> Raise | None:
    if not _autonomous(inp):
        return None
    if inp.dry_run is None:
        return "approve", "no dry run, blast radius unknown: approval required"
    targets = inp.dry_run.targets
    if len(targets) != 1 or targets[0].kind != "deployment":
        return "approve", (
            f"blast radius is {len(targets)} objects, not one deployment: approval required"
        )
    return None


def _inverse(inp: PolicyInput) -> Raise | None:
    if _autonomous(inp) and not inp.has_inverse:
        return "approve", "no inverse action: approval required"
    return None


def _edited_recheck(inp: PolicyInput) -> Raise | None:
    """An edited re-check returns approve or deny, never allow (and never asks again: the
    loop treats ``approve`` on a re-check as the operator's approval standing)."""
    if is_edited_recheck(inp.state, inp.tool_call_id):
        return "approve", REASON_EDITED
    return None


ESCALATORS: tuple[tuple[str, Escalator], ...] = (
    ("protected_namespace", _protected_namespace),
    ("one_mutation_per_turn", _one_mutation_per_turn),
    ("max_mutations_per_run", _max_mutations_per_run),
    ("calibrated_judge", _calibrated_judge),
    ("support_probability", _support_probability),
    ("blast_radius", _blast_radius),
    ("inverse", _inverse),
    ("edited_recheck", _edited_recheck),
)


# ---------------------------------------------------------------------------
# Evaluate
# ---------------------------------------------------------------------------

TraceStep = tuple[str, PolicyDecisionKind]


def evaluate_trace(
    tool: str,
    args: Mapping[str, Any],
    mode: RunMode,
    state: RunState,
    judge_confidence: float | None,
    calibrated: bool,
    *,
    tool_call_id: str | None = None,
    dry_run: DryRun | None = None,
    has_inverse: bool = False,
) -> tuple[PolicyDecision, list[TraceStep]]:
    """``evaluate`` plus the decision after each stage (floor, then every escalator)."""
    inp = PolicyInput.build(
        tool,
        args,
        mode,
        state,
        judge_confidence,
        calibrated,
        tool_call_id=tool_call_id,
        dry_run=dry_run,
        has_inverse=has_inverse,
    )
    if inp.tier is None:
        decision = PolicyDecision(
            kind="deny", tier=None, reasons=[f"tool '{tool}' is not registered"]
        )
        return decision, [("unregistered", "deny")]

    kind, floor_reason = floor_decision(inp.mode, inp.tier)
    trace: list[TraceStep] = [("floor", kind)]
    raised: dict[PolicyDecisionKind, list[str]] = {"allow": [], "approve": [], "deny": []}
    raised[kind].append(floor_reason)
    for name, escalator in ESCALATORS:
        out = escalator(inp)
        if out is not None:
            proposed, reason = out
            if RANK[proposed] >= RANK[kind]:
                raised[proposed].append(reason)
            kind = max(kind, proposed, key=RANK.__getitem__)  # never lower
        trace.append((name, kind))

    if kind == "deny":
        reasons = raised["deny"]
    else:
        reasons = [floor_reason, *(r for r in raised["approve"] if r != floor_reason)]
        if kind == "allow" and inp.tool == "conclude" and _verified(inp.state):
            reasons.append("passing verify after last mutation")
    return PolicyDecision(kind=kind, tier=inp.tier, reasons=reasons), trace


def _verified(state: RunState) -> bool:
    v = state.last_verify
    return v is not None and v.passed and v.seq > (state.last_mutation_seq or 0)


def evaluate(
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
    """Decide one tool request (``PolicyEvaluator``). Pure."""
    decision, _ = evaluate_trace(
        tool,
        args,
        mode,
        state,
        judge_confidence,
        calibrated,
        tool_call_id=tool_call_id,
        dry_run=dry_run,
        has_inverse=has_inverse,
    )
    return decision


# ---------------------------------------------------------------------------
# GET /api/policy
# ---------------------------------------------------------------------------

_AUTONOMOUS_TEXT: Final = (
    f"allow only if calibrated support probability >= {AUTONOMOUS_MIN_SUPPORT} and blast "
    "radius is one deployment and an inverse exists and the namespace is not protected; "
    "otherwise approve"
)

ALWAYS_RULES: Final = (
    f"protected namespaces ({', '.join(PROTECTED_NAMESPACES)}) are denied",
    f"at most one mutation per model turn: extra mutating calls are denied '{REASON_ONE_PER_TURN}'",
    f"at most {MAX_MUTATIONS_PER_RUN} mutations per run",
    "a tool not in the registry is denied",
    "destructive tools (delete, exec, arbitrary apply) are never registered and are denied",
    "if the judge is the uncalibrated fallback, Autonomous downgrades to approve",
    "operator-edited actions are re-checked: approve or deny, never allow without the operator",
)


def policy_table() -> PolicyTableResponse:
    rows: list[PolicyRow] = []
    for mode in RunMode:
        for tier in Tier:
            kind, _ = floor_decision(mode, tier)
            text = (
                _AUTONOMOUS_TEXT
                if mode is RunMode.AUTONOMOUS and tier is Tier.MUTATE_REVERSIBLE
                else kind
            )
            rows.append(PolicyRow(mode=mode, tier=tier, decision=text))
    return PolicyTableResponse(
        rows=rows,
        always=list(ALWAYS_RULES),
        protected_namespaces=list(PROTECTED_NAMESPACES),
        max_mutations_per_run=MAX_MUTATIONS_PER_RUN,
        autonomous_min_support=AUTONOMOUS_MIN_SUPPORT,
    )
