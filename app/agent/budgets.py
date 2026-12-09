"""Minimal budgets: steps, dollars, wall clock (invariant 13, E17). P4 lane E finishes them.

Wall clock excludes time spent paused or waiting for the operator (ADR-014), so a suspended
run is never ended for wall clock while it waits.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.clock import parse_iso
from app.contracts.common import BudgetName
from app.contracts.events import RunState

WARN_AT = 0.8


@dataclass(frozen=True)
class BudgetStatus:
    budget: BudgetName
    used: float
    limit: float

    @property
    def ratio(self) -> float:
        return self.used / self.limit

    def describe(self) -> str:
        return f"budget {self.budget} {self.used:g}/{self.limit:g}"


def wall_clock_used(state: RunState, now: datetime) -> float:
    used = (now - parse_iso(state.started_at)).total_seconds() - state.waiting_s
    if state.waiting_since is not None:
        used -= (now - parse_iso(state.waiting_since)).total_seconds()
    return max(0.0, used)


def usage(state: RunState, now: datetime) -> list[BudgetStatus]:
    b = state.budgets
    return [
        BudgetStatus("steps", float(state.step), float(b.max_steps)),
        BudgetStatus("cost_usd", round(state.usage.cost_usd, 6), b.max_cost_usd),
        BudgetStatus("wall_clock_s", round(wall_clock_used(state, now), 3), b.max_wall_clock_s),
    ]


def exceeded(state: RunState, now: datetime, *, starting_step: bool) -> BudgetStatus | None:
    """The first budget at or over 100%. The step budget only blocks *starting* a step, so a
    step already under way (for example resumed after an approval) can finish."""
    for s in usage(state, now):
        if s.budget == "steps" and not starting_step:
            continue
        if s.ratio >= 1.0:
            return s
    return None


def warnings_due(state: RunState, now: datetime) -> list[BudgetStatus]:
    """Budgets at 80% or more that have no ``budget.warning`` yet."""
    return [
        s for s in usage(state, now) if s.ratio >= WARN_AT and s.budget not in state.budget_warnings
    ]
