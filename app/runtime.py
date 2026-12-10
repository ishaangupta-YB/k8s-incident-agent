"""RunExecutor: leases, ``drive()``, ``reconcile_inflight``, startup recovery, approvals and
lifecycle controls (SCOPE §5-6, PHASES P1 lane A pseudocode).

A waiting run holds no task and no lease: ``drive()`` returns when the run suspends for an
approval or operator input, and ``decide_approval()`` / ``post_message()`` re-drive it.
Control (pause, cancel) is checked at step boundaries and between the calls of a turn, never
in the middle of a tool. Cancel also cancels this process's drive task, then reconciles what
was in flight and reports it; it never reverts anything (invariant 14).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
from collections.abc import AsyncIterator
from typing import Any

from app.agent import actions, budgets, loop_detector
from app.agent.deps import AgentDeps, Run
from app.agent.finish import finish_run
from app.agent.loop import AgentLoop
from app.agent.prompts import agent_version
from app.contracts.common import Alert, Budgets, RunMode, RunStatus
from app.contracts.events import ApprovalDecision, EventType, ProviderChains, RunState
from app.contracts.tools import ToolErrorClass, VerifyCriterion
from app.ids import new_id, new_run_id
from app.store import DuplicateEvent

log = logging.getLogger(__name__)


class InvalidState(Exception):
    """The request does not fit the run's state (the API answers 409 ``invalid_state``)."""


class ApprovalNotFound(LookupError):
    pass


def alert_fingerprint(alert: Alert) -> str:
    key = "|".join([alert.name, alert.namespace, alert.target.key if alert.target else ""])
    return "fp_" + hashlib.sha256(key.encode()).hexdigest()[:16]


class RunExecutor:
    def __init__(
        self,
        deps: AgentDeps,
        *,
        worker_id: str | None = None,
        lease_ttl_s: float = 30.0,
        heartbeat_s: float = 10.0,
    ) -> None:
        self.deps = deps
        self.store = deps.store
        self.agent = AgentLoop(deps)
        self.worker_id = worker_id or new_id("wk")
        self.lease_ttl_s = lease_ttl_s
        self.heartbeat_s = heartbeat_s
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._again: set[str] = set()

    # -- creating runs ---------------------------------------------------------------------

    async def start_run(
        self,
        alert: Alert,
        *,
        provider_chains: ProviderChains,
        mode: RunMode = RunMode.REVIEW,
        budgets_: Budgets | None = None,
        fingerprint: str | None = None,
        backend: str = "sim",
        run_id: str | None = None,
    ) -> str:
        """Append ``run.created``. Dedupe and debounce are the API's job (P2)."""
        rid = run_id or new_run_id()
        version = agent_version(self.agent.system, self.agent.tools, provider_chains)
        await self.store.create_run(
            rid,
            {
                "alert": alert,
                "alert_fingerprint": fingerprint or alert_fingerprint(alert),
                "mode": mode,
                "budgets": budgets_ or Budgets(),
                "provider_chains": provider_chains,
                "agent_version": version,
                "backend": backend,
            },
        )
        return rid

    # -- leases ----------------------------------------------------------------------------

    @contextlib.asynccontextmanager
    async def _lease(self, run_id: str) -> AsyncIterator[bool]:
        if not await self.store.acquire_lease(run_id, self.worker_id, self.lease_ttl_s):
            yield False
            return

        async def beat() -> None:
            while True:
                await asyncio.sleep(self.heartbeat_s)
                if not await self.store.heartbeat(run_id, self.worker_id, self.lease_ttl_s):
                    log.warning("lease_lost run_id=%s worker=%s", run_id, self.worker_id)
                    return

        hb = asyncio.create_task(beat())
        try:
            yield True
        finally:
            hb.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await hb
            await self.store.release_lease(run_id, self.worker_id)

    # -- drive -----------------------------------------------------------------------------

    async def drive(self, run_id: str) -> RunState:
        """Advance the run until it is terminal or suspended. Holds the lease meanwhile."""
        async with self._lease(run_id) as held:
            if not held:
                return await self.store.load(run_id)
            run = Run(self.deps, await self.store.load(run_id))
            if run.state.terminal:
                return run.state
            run.state = await self.reconcile_inflight(run.state)
            if self.deps.annotator is not None and not run.state.steps:
                await self.deps.annotator.triage(run)
            if self.deps.memory is not None and not run.state.steps:
                await self._recall(run)
            while not run.state.terminal:
                if await self._boundary(run):
                    break
                await self.agent.step(run.state)
                await run.refresh()
            return run.state

    async def _boundary(self, run: Run) -> bool:
        """Checks at a step boundary. Returns True when ``drive`` must return."""
        ctl = await self.store.control(run.run_id)
        if ctl.cancel_requested:
            await self.reconcile_inflight(run.state)
            await run.refresh()
            await finish_run(run, "cancelled", reason="cancelled by the operator", actor="system")
            return True
        st = run.state
        if st.status == RunStatus.WAITING_APPROVAL and st.pending_approval is None:
            await run.status(RunStatus.RUNNING, "approval decided")  # crash after the decision
        if st.status == RunStatus.WAITING_INPUT and st.pending_question is None:
            await run.status(RunStatus.RUNNING, "operator answered")
        st = run.state
        if st.status != RunStatus.RUNNING:
            return True  # waiting for a decision, an answer or a resume: hold nothing
        if ctl.pause_requested:
            await run.status(RunStatus.PAUSED, "paused at a step boundary")
            return True
        now = self.deps.clock()
        pending = self.agent.has_pending_work(st)
        for w in budgets.warnings_due(st, now):
            await run.emit(
                EventType.BUDGET_WARNING,
                {"budget": w.budget, "used": w.used, "limit": w.limit},
                actor="system",
            )
        cap = budgets.exceeded(run.state, now, starting_step=not pending)
        if cap is not None:  # invariant 13
            await finish_run(run, "budget_exceeded", reason=cap.describe(), actor="system")
            return True
        trip = None if pending else loop_detector.check(run.state, await self._outputs(run))
        if trip is not None:
            await run.emit(
                EventType.LOOP_DETECTED,
                {
                    "call_hash": trip.call_hash,
                    "count": trip.count,
                    "tool": trip.tool,
                    "reason": trip.reason,
                    "action": trip.action,
                },
                actor="system",
            )
            if trip.action == "stop":
                await finish_run(
                    run,
                    "inconclusive",
                    actor="system",
                    reason=f"loop detected twice ({trip.reason}, {trip.tool})",
                )
                return True
        return False

    async def _recall(self, run: Run) -> None:
        try:
            await self.deps.memory.recall(run)
        except Exception as exc:  # memory is an extra: it never stops a run
            log.warning("memory_recall_failed run_id=%s error=%s", run.run_id, exc)
        await run.refresh()

    async def _outputs(self, run: Run) -> dict[str, str]:
        """tool_call_id -> output digest, from ``tool.completed`` events (history may be
        compacted; the event log is not)."""
        return {
            e.payload.tool_call_id: loop_detector.output_digest(e.payload.content)
            for e in await self.store.events_since(run.run_id, 0)
            if e.type == EventType.TOOL_COMPLETED
        }

    async def reconcile_inflight(self, state: RunState) -> RunState:
        """E1: give every ``tool.started`` without a terminal event one. A mutation that
        landed is recorded ``reconciled``; one that did not is retried once with the same idem
        key (unless the run is being cancelled). A READ is simply re-run."""
        run = Run(self.deps, state)
        cancelling = (await self.store.control(state.run_id)).cancel_requested
        for cid in list(state.inflight_tool_call_ids):
            call = run.state.tool_calls[cid]
            if call.status != "running":
                continue
            if call.mutating:
                await actions.reconcile_mutation(run, call, allow_retry=not cancelling)
            elif cancelling:
                await actions.fail(run, call, ToolErrorClass.CANCELLED, "run cancelled")
            else:
                args = self.deps.registry.validate(call.tool, call.executed_args or call.args)
                await actions.execute_read(run, call, args)
        return run.state

    # -- background tasks ------------------------------------------------------------------

    def spawn(self, run_id: str) -> asyncio.Task[None]:
        """Drive in the background. If a drive task is running, it drives once more after it
        finishes, so a decision that lands while it returns is never missed."""
        task = self._tasks.get(run_id)
        if task is not None and not task.done():
            self._again.add(run_id)
            return task

        async def go() -> None:
            while True:
                self._again.discard(run_id)
                await self.drive(run_id)
                if run_id not in self._again:
                    return

        task = asyncio.create_task(go(), name=f"drive:{run_id}")
        self._tasks[run_id] = task
        return task

    async def join(self, run_id: str) -> RunState:
        task = self._tasks.get(run_id)
        if task is not None:
            await task
        return await self.store.load(run_id)

    async def join_all(self) -> None:
        for run_id in list(self._tasks):
            await self.join(run_id)

    async def recover_on_startup(self) -> list[str]:
        """E38: re-drive runs whose lease is free or expired and that can make progress.
        A run waiting for an approval or an answer is left alone until one arrives (E2)."""
        driven = []
        for run_id in await self.store.recoverable_runs():
            s = await self.store.load(run_id)
            ready = (
                s.cancel_requested
                or s.status == RunStatus.RUNNING
                or (s.status == RunStatus.WAITING_APPROVAL and s.pending_approval is None)
                or (s.status == RunStatus.WAITING_INPUT and s.pending_question is None)
            )
            if ready:
                self.spawn(run_id)
                driven.append(run_id)
        return driven

    # -- operator actions ------------------------------------------------------------------

    async def decide_approval(
        self,
        run_id: str,
        approval_id: str,
        decision: ApprovalDecision,
        *,
        operator: str,
        edited_tool: str | None = None,
        edited_args: dict[str, Any] | None = None,
        verify_criterion: VerifyCriterion | None = None,
        reason: str | None = None,
        expired: bool = False,
    ) -> RunState:
        """Append ``approval.decided`` (a second decision raises ``DuplicateEvent``, E3),
        settle it (edit re-check, reject result) and re-drive the run."""
        state = await self.store.load(run_id)
        pa = state.pending_approval
        if pa is None or pa.approval_id != approval_id:
            if any(a.approval_id == approval_id for a in state.approvals):
                raise DuplicateEvent(run_id, EventType.APPROVAL_DECIDED.value, approval_id)
            raise ApprovalNotFound(approval_id)
        call_id = pa.request.tool_call_id
        if decision == "edit" and edited_args is not None:
            self.deps.registry.validate(edited_tool or pa.request.action.tool, edited_args)
        actor = "system" if expired else f"operator:{operator}"
        await self.store.append(
            run_id,
            EventType.APPROVAL_DECIDED,
            actor,
            {
                "approval_id": approval_id,
                "tool_call_id": call_id,
                "decision": decision,
                "edited_tool": edited_tool,
                "edited_args": edited_args,
                "verify_criterion": verify_criterion,
                "reason": reason,
                "operator": "system" if expired else operator,
                "expired": expired,
            },
            idem_key=approval_id,
        )
        run = Run(self.deps, await self.store.load(run_id))
        await self.agent.settle_decision(run, run.state.tool_calls[call_id])
        await run.status(RunStatus.RUNNING, f"approval {decision}", actor=actor)
        self.spawn(run_id)
        return run.state

    async def expire_approval(self, run_id: str, approval_id: str) -> RunState:
        """E4: default reject, never default approve."""
        return await self.decide_approval(
            run_id, approval_id, "reject", operator="system", expired=True,
            reason="approval expired",
        )  # fmt: skip

    async def pause(self, run_id: str, operator: str, reason: str | None = None) -> bool:
        s = await self.store.load(run_id)
        if s.terminal:
            raise InvalidState(f"run {run_id} is {s.status.value}")
        if s.pause_requested or s.status == RunStatus.PAUSED:
            return False
        await self.store.set_control(run_id, "pause", operator=operator, reason=reason)
        if (await self.store.lease_info(run_id))[0] is None:
            self.spawn(run_id)  # nobody is driving: apply it now
        return True

    async def resume(self, run_id: str, operator: str, reason: str | None = None) -> bool:
        s = await self.store.load(run_id)
        actor = f"operator:{operator}"
        if s.terminal:
            if not (s.status == RunStatus.FAILED and s.retryable):
                raise InvalidState(f"run {run_id} is {s.status.value} and cannot resume")
            await self.store.append(
                run_id, EventType.RUN_STATUS_CHANGED, actor,
                {"from_status": s.status, "to_status": "running", "reason": reason or "resume"},
            )  # fmt: skip
        elif s.status == RunStatus.PAUSED or s.pause_requested:
            await self.store.set_control(run_id, "resume", operator=operator, reason=reason)
            if s.status == RunStatus.PAUSED:
                await self.store.append(
                    run_id, EventType.RUN_STATUS_CHANGED, actor,
                    {"from_status": s.status, "to_status": "running", "reason": reason},
                )  # fmt: skip
        else:
            return False
        self.spawn(run_id)
        return True

    async def cancel(self, run_id: str, operator: str, reason: str | None = None) -> bool:
        s = await self.store.load(run_id)
        if s.terminal:
            return False
        if not s.cancel_requested:
            await self.store.set_control(run_id, "cancel", operator=operator, reason=reason)
        task = self._tasks.get(run_id)
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await self.drive(run_id)
        return True

    async def post_message(
        self,
        run_id: str,
        text: str,
        operator: str,
        answers_tool_call_id: str | None = None,
    ) -> RunState:
        """Steer (E32: queued and delivered at the next model call) or answer a question."""
        s = await self.store.load(run_id)
        if s.terminal:
            raise InvalidState(f"run {run_id} is {s.status.value}")
        actor = f"operator:{operator}"
        await self.store.append(
            run_id, EventType.OPERATOR_MESSAGE, actor,
            {"text": text, "operator": operator, "answers_tool_call_id": answers_tool_call_id},
        )  # fmt: skip
        run = Run(self.deps, await self.store.load(run_id))
        if run.state.status == RunStatus.WAITING_INPUT and run.state.pending_question is None:
            await run.status(RunStatus.RUNNING, "operator answered", actor=actor)
            self.spawn(run_id)
        return run.state

    async def set_mode(
        self, run_id: str, mode: RunMode, operator: str, reason: str | None = None
    ) -> bool:
        """E33: audited; affects the next policy decision only."""
        s = await self.store.load(run_id)
        if s.mode == mode:
            return False
        await self.store.append(
            run_id, EventType.RUN_MODE_CHANGED, f"operator:{operator}",
            {"from_mode": s.mode, "to_mode": mode, "operator": operator, "reason": reason},
        )  # fmt: skip
        return True
