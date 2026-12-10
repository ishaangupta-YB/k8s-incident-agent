"""One eval trial: a fresh store and sim, the scenario's faults, a run driven by the real
``RunExecutor``, and a scripted operator that decides approvals and answers questions.

Everything runs in process (no HTTP server): the executor is the same one the API drives, so
an eval exercises policy, approvals, verify, budgets and failover exactly as production does.
Each trial gets its own temp directory, database, sim and provider chains, so trials share
nothing and can run concurrently.
"""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.config import load_settings
from app.contracts.common import RunMode, RunStatus
from app.contracts.events import Event, EventType, RunState
from app.services import Services, build_services
from evals.graders import Grade, grade
from evals.scenario import Scenario, apply_setup

log = logging.getLogger(__name__)

OPERATOR = "eval-operator"
POLL_S = 0.05
MAX_DECIDE_ATTEMPTS = 3
ANSWER = (
    "I have no more information than you do. Proceed with your best judgment within policy, "
    "or conclude if you cannot make progress."
)
REJECT_REASON = "Rejected: I do not want this change. Find a different remediation."
EDIT_REASON = "Try the lower-risk restart first."


@dataclass
class TrialResult:
    scenario: str
    chain: str
    index: int
    run_id: str
    outcome: str | None
    status: str
    passed: bool
    checks: dict[str, bool]
    notes: list[str]
    steps: int
    cost_usd: float
    latency_s: float
    llm_calls: int
    failovers: int
    planner_providers: list[str]
    llm_s: dict[str, float] = field(default_factory=dict)
    """Seconds spent in model calls by ``role/purpose`` (where the latency went)."""
    error: str | None = None
    judge: dict[str, Any] = field(default_factory=dict)
    events: list[Event] = field(default_factory=list, repr=False)
    state: RunState | None = field(default=None, repr=False)

    def summary(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if k not in ("events", "state")}


class ScriptedOperator:
    """Decides each approval once, by the scenario's policy, and answers questions."""

    def __init__(self, services: Services, run_id: str, policy: str) -> None:
        self.s = services
        self.run_id = run_id
        self.policy = policy
        self.decided: set[str] = set()
        self.answered: set[str] = set()
        self.failures: dict[str, int] = {}
        self.errors: list[str] = []

    async def act(self, st: RunState) -> None:
        pa = st.pending_approval
        if pa is not None and pa.approval_id not in self.decided:
            try:
                await self._decide(pa, first=not self.decided)
            except Exception as exc:  # a lost race is retried on the next poll, not forever
                n = self.failures[pa.approval_id] = self.failures.get(pa.approval_id, 0) + 1
                if n < MAX_DECIDE_ATTEMPTS:
                    raise
                self.errors.append(f"gave up on {pa.approval_id}: {type(exc).__name__}: {exc}")
            self.decided.add(pa.approval_id)
        q = st.pending_question
        if (
            st.status == RunStatus.WAITING_INPUT
            and q is not None
            and q.tool_call_id not in self.answered
        ):
            self.answered.add(q.tool_call_id)
            await self.s.executor.post_message(
                self.run_id, ANSWER, OPERATOR, answers_tool_call_id=q.tool_call_id
            )

    async def _decide(self, pa: Any, *, first: bool) -> None:
        ex = self.s.executor
        action = pa.request.action
        if first and self.policy == "reject_first":
            await ex.decide_approval(
                self.run_id, pa.approval_id, "reject", operator=OPERATOR, reason=REJECT_REASON
            )
            return
        if first and self.policy == "edit_first_to_restart" and action.tool != "restart_deployment":
            target = pa.request.target
            await ex.decide_approval(
                self.run_id,
                pa.approval_id,
                "edit",
                operator=OPERATOR,
                edited_tool="restart_deployment",
                edited_args={"ns": target.namespace, "name": target.name},
                reason=EDIT_REASON,
            )
            return
        await ex.decide_approval(self.run_id, pa.approval_id, "approve", operator=OPERATOR)


def trial_env(tmp: Path, planner_chain: str | None, replay: bool) -> dict[str, str]:
    env = dict(os.environ)  # provider keys come from the environment; never logged
    env.update(
        {
            "DB_PATH": str(tmp / "agent.db"),
            "SIM_STATE_PATH": str(tmp / "sim.pkl"),
            "MEMORY_ENABLED": "0",  # trials stay independent (no recall across trials)
            "OTEL_ENABLED": "0",
        }
    )
    if replay:
        env["REPLAY"] = "1"
        env["REPLAY_PATH"] = str(tmp / "no-recording.jsonl")  # the demo script answers
    else:
        env.pop("REPLAY", None)
        env["LLM_MODE"] = "live"
    if planner_chain:
        env["PLANNER_CHAIN"] = planner_chain
    return env


async def run_trial(
    scenario: Scenario,
    *,
    chain: str,
    index: int,
    planner_chain: str | None = None,
    replay: bool = False,
    timeout_s: float = 900.0,
) -> TrialResult:
    with tempfile.TemporaryDirectory(prefix=f"eval-{scenario.id}-") as d:
        tmp = Path(d)
        services = build_services(load_settings(trial_env(tmp, planner_chain, replay)))
        try:
            return await _drive(services, scenario, chain, index, timeout_s)
        finally:
            await services.executor.join_all()
            await services.close()


async def _drive(
    s: Services, scenario: Scenario, chain: str, index: int, timeout_s: float
) -> TrialResult:
    alert = None
    for fault in scenario.faults:
        alert = await s.backend.inject_fault(fault) or alert
    if alert is None:
        raise ValueError(f"scenario {scenario.id}: no fault raised an alert")
    await apply_setup(s.backend, scenario.setup)
    rid = await s.executor.start_run(
        alert,
        provider_chains=s.provider_chains,
        mode=RunMode.REVIEW,
        budgets_=scenario.run_budgets(),
        backend="sim",
    )
    if scenario.steer:
        await s.executor.post_message(rid, scenario.steer, OPERATOR)
    operator = ScriptedOperator(s, rid, scenario.operator)
    t0 = time.monotonic()
    s.executor.spawn(rid)
    error: str | None = None
    while True:
        st = await s.store.load(rid)
        if st.terminal:
            break
        if time.monotonic() - t0 > timeout_s:
            error = f"harness timeout after {timeout_s:.0f}s (status {st.status.value})"
            await s.executor.cancel(rid, OPERATOR, "eval harness timeout")
            await s.executor.join_all()
            st = await s.store.load(rid)
            break
        try:
            await operator.act(st)
        except Exception as exc:  # a lost race with the run is retried on the next poll
            log.warning("eval_operator_error run_id=%s error=%s", rid, exc)
        if operator.errors:  # the run would wait for a decision that never comes
            await s.executor.cancel(rid, OPERATOR, "eval operator could not decide")
            await s.executor.join_all()
            st = await s.store.load(rid)
            break
        await asyncio.sleep(POLL_S)
    latency = time.monotonic() - t0
    if operator.errors and error is None:
        error = "; ".join(operator.errors)[:500]
    await s.executor.join_all()
    st = await s.store.load(rid)
    events = await s.store.events_since(rid, 0)
    g: Grade = grade(scenario.grader, st, events)
    planners = [
        e.payload.provider
        for e in events
        if e.type == EventType.LLM_CALLED and e.payload.role == "planner"
    ]
    llm_s: dict[str, float] = {}
    for e in events:
        if e.type == EventType.LLM_CALLED:
            key = f"{e.payload.role}/{e.payload.purpose or '-'}"
            llm_s[key] = round(llm_s.get(key, 0.0) + e.payload.latency_ms / 1000, 3)
    return TrialResult(
        scenario=scenario.id,
        chain=chain,
        index=index,
        run_id=rid,
        outcome=st.outcome,
        status=st.status.value,
        passed=g.passed and error is None,
        checks=g.checks,
        notes=g.notes,
        steps=st.step,
        cost_usd=st.usage.cost_usd,
        latency_s=round(latency, 3),
        llm_calls=st.usage.llm_calls,
        failovers=sum(1 for e in events if e.type == EventType.LLM_FAILOVER),
        planner_providers=sorted(set(planners)),
        llm_s=dict(sorted(llm_s.items())),
        error=error,
        events=events,
        state=st,
    )
