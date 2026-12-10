"""One reducer step at a time (docs/reference/architecture.md, "Data flow of one step").

``step(state)`` either continues unfinished work (calls of the current turn, an applied
mutation that still needs verify) or starts a new step: ``step.started``, one planner call,
``llm.called``, then ``tool.requested`` for every call. Calls are processed one by one in
request order, and state is reloaded after every event, so policy sees earlier calls of the
same turn (E14). Every decision is read back from the event log, so a crash anywhere in a step
resumes from the log without asking the model or the operator again.
"""

from __future__ import annotations

from typing import Any

from app.agent import actions, approvals
from app.agent.compaction import Compactor, ContextBudget
from app.agent.context import build_context
from app.agent.deps import AgentDeps, Run
from app.agent.finish import finish_run
from app.agent.prompts import build_system_prompt
from app.contracts.common import HypothesisStatus, RunPhase, RunStatus, TargetRef
from app.contracts.events import EventType, MutationRecord, RunState, ToolCallRecord
from app.contracts.llm import (
    LLMError,
    ProviderChainExhausted,
    ToolCallPart,
)
from app.contracts.tools import (
    ConcludeArgs,
    PodsReady,
    PolicyDecision,
    Tier,
    ToolArgs,
    ToolError,
    ToolErrorClass,
    UpdatePlanArgs,
)

INTERNAL = ("update_plan", "request_operator_input", "conclude")
OPEN = ("requested", "awaiting_approval", "approved", "running")


def can_resolve(state: RunState) -> bool:
    """Invariant 8 / E28: a passing verify after the last mutation."""
    lv = state.last_verify
    return lv is not None and lv.passed and lv.seq > (state.last_mutation_seq or 0)


def _last_assistant_calls(state: RunState) -> list[ToolCallPart]:
    for m in reversed(state.history):
        if m.role == "assistant":
            return [p for p in m.parts if isinstance(p, ToolCallPart)]
    return []


def _needs_verify(state: RunState) -> MutationRecord | None:
    return next(
        (m for m in state.mutations if m.status == "applied" and m.verify_passed is None), None
    )


class AgentLoop:
    def __init__(self, deps: AgentDeps) -> None:
        self.deps = deps
        self.tools = deps.registry.specs()
        self.system = build_system_prompt(self.tools)
        self.compactor = Compactor(deps.context_budget or ContextBudget(), deps.summarizer)

    # -- state queries ---------------------------------------------------------------------

    def has_pending_work(self, state: RunState) -> bool:
        requested = {c.id for c in _last_assistant_calls(state)}
        return (
            bool(requested - state.tool_calls.keys())
            or any(c.status in OPEN for c in state.tool_calls.values())
            or _needs_verify(state) is not None
        )

    # -- entry point -----------------------------------------------------------------------

    async def step(self, state: RunState) -> None:
        run = Run(self.deps, state)
        if self.has_pending_work(state):
            await self._continue(run)
        else:
            await self._new_step(run)

    async def _new_step(self, run: Run) -> None:
        st = run.state
        last = st.steps[-1] if st.steps else None
        if last is None or last.provider is not None or last.tool_call_ids:
            await run.emit(EventType.STEP_STARTED, {"step": st.step + 1, "phase": st.phase})
        # else: the step started but its model call never completed; reuse it
        await self.compactor.maybe_compact(run)
        st = run.state
        ctx = build_context(st, self.tools, self.system, self.deps.clock())
        try:
            resp = await self.deps.planner.complete(ctx.request)
        except ProviderChainExhausted as exc:  # E23
            await run.failovers(exc.failovers, st.step)
            await finish_run(
                run,
                "failed",
                reason=f"all {exc.role} providers failed",
                retryable=exc.retryable,
                actor="system",
            )
            return
        except LLMError as exc:
            await finish_run(
                run,
                "failed",
                reason=f"planner failed: {exc.message}",
                retryable=True,
                actor="system",
            )
            return
        await run.failovers(resp.failovers, st.step)
        await run.emit(
            EventType.LLM_CALLED,
            {
                "role": "planner",
                "provider": resp.provider,
                "model": resp.model,
                "effort": ctx.request.effort,
                "step": st.step,
                "usage": resp.usage,
                "latency_ms": resp.latency_ms,
                "cost_usd": resp.cost_usd,
                "stop_reason": resp.stop_reason,
                "purpose": "plan",
                "text": resp.text,
                "tool_calls": resp.tool_calls,
                "parts": resp.parts,
                "delivered_message_seqs": ctx.delivered_message_seqs,
                "recitation": ctx.recitation,
                "context_layers": ctx.layers,
                "request_id": resp.request_id,
            },
        )
        await self._continue(run)

    # -- processing the calls of a turn ----------------------------------------------------

    async def _request_missing(self, run: Run) -> None:
        """Convention 3: ``llm.called`` holds every call, so a crash before ``tool.requested``
        is recovered from history without a new model call."""
        for c in _last_assistant_calls(run.state):
            if c.id in run.state.tool_calls:
                continue
            d = self.deps.registry.get(c.name)
            tier = d.tier if d is not None else None
            await run.emit(
                EventType.TOOL_REQUESTED,
                {
                    "tool_call_id": c.id,
                    "tool": c.name,
                    "args": c.args,
                    "step": run.state.step,
                    "tier": tier,
                    "mutating": tier == Tier.MUTATE_REVERSIBLE,
                },
                idem_key=c.id,
            )

    async def _continue(self, run: Run) -> None:
        await self._request_missing(run)
        while True:
            st = run.state
            if st.terminal or st.status != RunStatus.RUNNING:
                return
            m = _needs_verify(st)
            if m is not None:
                if await actions.verify_mutation(run, m):
                    await finish_run(
                        run,
                        "escalated",
                        actor="system",
                        reason="2 remediation attempts without a passing verify",
                    )
                return  # a boundary: control is checked before the next call
            call = next((c for c in st.tool_calls.values() if c.status in OPEN), None)
            if call is None:
                return
            if await self._process(run, call):
                return
            ctl = await self.deps.store.control(run.run_id)
            if ctl.pause_requested or ctl.cancel_requested:
                return  # the boundary between calls; drive() applies it

    async def _process(self, run: Run, call: ToolCallRecord) -> bool:
        """Advance one call by one stage. Returns True when the run is suspended."""
        if call.status == "running":
            if call.mutating:
                await actions.reconcile_mutation(run, call)
            else:
                await actions.execute_read(
                    run,
                    call,
                    self.deps.registry.validate(call.tool, call.executed_args or call.args),
                )
            return False
        if call.status == "approved":
            await actions.execute_mutation(run, call)
            return False
        if call.status == "awaiting_approval":
            return await approvals.settle_approval(run, call)
        if call.policy is None:
            return await self._evaluate(run, call)
        return await self._act(run, call, call.policy, None, None, None)

    async def _evaluate(self, run: Run, call: ToolCallRecord) -> bool:
        deps, st = self.deps, run.state
        d = deps.registry.get(call.tool)
        args: ToolArgs | None = None
        if d is not None:  # unknown tools go straight to policy, which denies them (E13)
            try:
                args = deps.registry.validate(call.tool, call.args)
            except ToolError as exc:
                await actions.fail(run, call, ToolErrorClass.INVALID_ARGS, exc.message)
                return False
            reasons = await deps.registry.check_guards(call.tool, args, st)
            if reasons:
                await actions.fail(run, call, ToolErrorClass.GUARD, "; ".join(reasons))
                return False
        prep: actions.Prep | None = None
        confidence: float | None = None
        calibrated: bool | None = None
        if call.mutating and args is not None:
            prep = await actions.prepare(run, call.tool, args)
            confidence, calibrated = await approvals.evidence_supports(run, call)
        decision = deps.policy(
            call.tool, call.args, st.mode, run.state, confidence, bool(calibrated),
            tool_call_id=call.id,
            dry_run=prep.dry_run if prep else None,
            has_inverse=prep is not None and prep.inverse is not None,
        )  # fmt: skip
        await run.emit(
            EventType.POLICY_DECIDED,
            {
                "tool_call_id": call.id,
                "tool": call.tool,
                "decision": decision,
                "mode": st.mode,
                "judge_confidence": confidence,
                "calibrated": calibrated,
            },
            actor="policy",
        )
        return await self._act(
            run, run.state.tool_calls[call.id], decision, prep, confidence, calibrated
        )

    async def _act(
        self,
        run: Run,
        call: ToolCallRecord,
        decision: PolicyDecision,
        prep: actions.Prep | None,
        confidence: float | None,
        calibrated: bool | None,
    ) -> bool:
        if decision.kind == "deny":
            reason = "; ".join(decision.reasons) or "denied by policy"
            await actions.fail(run, call, ToolErrorClass.POLICY, reason, actor="policy")
            return False
        if call.tool not in INTERNAL and self.deps.registry.get(call.tool) is None:
            await actions.fail(run, call, ToolErrorClass.PERMANENT, "unknown tool")
            return False
        if call.mutating:
            if decision.kind == "approve":
                return await approvals.request_approval(
                    run, call, decision, prep, confidence, calibrated
                )
            await run.phase(RunPhase.PROPOSE, f"{call.tool} allowed by policy")
            await actions.execute_mutation(run, call)
            return False
        if decision.kind == "approve":
            await actions.fail(
                run,
                call,
                ToolErrorClass.POLICY,
                "approval is only supported for mutating tools",
                actor="policy",
            )
            return False
        if call.tool == "update_plan":
            await self._update_plan(run, call)
            return False
        if call.tool == "request_operator_input":
            await actions.complete(
                run,
                call,
                call.tool,
                _internal_result(call, "question sent to the operator; waiting for an answer"),
                attempts=1,
            )
            await run.status(RunStatus.WAITING_INPUT, "waiting for operator input")
            return True
        if call.tool == "conclude":
            await self._conclude(run, call)
            return False
        args = self.deps.registry.validate(call.tool, call.args)
        await actions.execute_read(run, call, args)
        return False

    async def settle_decision(self, run: Run, call: ToolCallRecord) -> None:
        await approvals.settle_decision(run, call)

    # -- internal tools --------------------------------------------------------------------

    async def _update_plan(self, run: Run, call: ToolCallRecord) -> None:
        args = self.deps.registry.validate(call.tool, call.args)
        assert isinstance(args, UpdatePlanArgs)
        await run.emit(
            EventType.PLAN_UPDATED,
            {"hypotheses": args.hypotheses, "rationale": args.rationale, "tool_call_id": call.id},
        )
        st = run.state
        text = f"plan updated (version {st.plan_version}, {len(args.hypotheses)} hypotheses)"
        await actions.complete(run, call, call.tool, _internal_result(call, text), attempts=1)
        supported = any(h.status == HypothesisStatus.SUPPORTED for h in args.hypotheses)
        if supported and st.phase == RunPhase.INVESTIGATE:
            await run.phase(RunPhase.PROPOSE, "a hypothesis is supported")
        elif not supported and st.phase == RunPhase.PROPOSE:
            await run.phase(RunPhase.INVESTIGATE, "no hypothesis is supported")

    async def _conclude(self, run: Run, call: ToolCallRecord) -> None:
        args = self.deps.registry.validate(call.tool, call.args)
        assert isinstance(args, ConcludeArgs)
        if args.outcome == "resolved" and not can_resolve(run.state):
            st = run.state
            target: TargetRef | None = st.alert.target
            if not st.mutations and target is not None:  # E6: self-healed, verify first
                await actions.verify(run, call.id, PodsReady(), target)
            if not can_resolve(run.state):
                await actions.fail(
                    run, call, ToolErrorClass.PRECONDITION,
                    "conclude(resolved) needs a passing verify after the last mutation; "
                    "investigate further or conclude inconclusive",
                )  # fmt: skip
                await run.phase(RunPhase.INVESTIGATE, "resolved claim rejected")
                return
        await actions.complete(
            run, call, call.tool, _internal_result(call, f"concluded: {args.outcome}"), attempts=1
        )
        await run.phase(RunPhase.REPORT, "concluded")
        await finish_run(
            run, args.outcome, reason=f"concluded by the agent ({args.outcome})", conclude=args
        )


def _internal_result(call: ToolCallRecord, text: str) -> Any:
    from app.contracts.tools import ToolResult

    return ToolResult(ok=True, content=text, source=f"agent:{call.tool}")
