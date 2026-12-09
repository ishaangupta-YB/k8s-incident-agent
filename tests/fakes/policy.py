"""``fake_policy``: a ``PolicyEvaluator`` with the shape of SCOPE §10, small and configurable.

READ and INTERNAL allow; unknown tools deny; MUTATE denies in read_only, approves in review,
allows in autonomous only with calibrated support >= 0.8, a one-deployment blast radius and an
inverse. One mutation per turn: a second mutating call in the same step is denied. The loop
must use this injected function, never its own rules, so it records every call.
"""

from __future__ import annotations

from typing import Any

from app.contracts.common import RunMode
from app.contracts.events import RunState
from app.contracts.tools import DryRun, PolicyDecision, Tier
from tests.fakes.cluster import TIERS


class FakePolicy:
    def __init__(self, *, deny_tools: set[str] | None = None) -> None:
        self.deny_tools = deny_tools or set()
        self.calls: list[dict[str, Any]] = []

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
        self.calls.append(
            {
                "tool": tool,
                "tool_call_id": tool_call_id,
                "mode": mode,
                "seen_seq": state.seq,
                "judge_confidence": judge_confidence,
            }
        )
        tier = TIERS.get(tool)
        if tier is None:
            return PolicyDecision(kind="deny", tier=None, reasons=[f"unknown tool {tool}"])
        if tool in self.deny_tools:
            return PolicyDecision(kind="deny", tier=tier, reasons=[f"{tool} denied by test"])
        if tier != Tier.MUTATE_REVERSIBLE:
            return PolicyDecision(kind="allow", tier=tier, reasons=[f"{tier.value} tool"])
        if mode == RunMode.READ_ONLY:
            return PolicyDecision(kind="deny", tier=tier, reasons=["read_only mode"])
        me = state.tool_calls.get(tool_call_id or "")
        if me is not None:
            for other in state.tool_calls.values():
                if (
                    other.id != me.id
                    and other.step == me.step
                    and other.mutating
                    and other.policy is not None
                    and other.policy.kind != "deny"
                ):
                    return PolicyDecision(
                        kind="deny", tier=tier, reasons=["one mutation at a time"]
                    )
        if mode == RunMode.REVIEW:
            return PolicyDecision(
                kind="approve",
                tier=tier,
                reasons=["review mode: mutations require operator approval"],
            )
        ok = (
            calibrated
            and (judge_confidence or 0) >= 0.8
            and has_inverse
            and dry_run is not None
            and len(dry_run.targets) == 1
        )
        if ok:
            return PolicyDecision(kind="allow", tier=tier, reasons=["autonomous: criteria met"])
        return PolicyDecision(kind="approve", tier=tier, reasons=["autonomous: downgraded"])
