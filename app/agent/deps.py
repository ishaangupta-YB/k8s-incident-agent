"""Injected dependencies of the loop and a small per-run event emitter.

Everything the loop touches comes in through ``AgentDeps`` as a contract Protocol, so lane A
tests with fakes and P2 swaps in the real chain, judge, registry, policy and verifier.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from app.clock import utc_now
from app.contracts.common import RunPhase, RunStatus
from app.contracts.events import Event, EventType, Payload, RunState
from app.contracts.llm import FailoverNotice, Judge, LLMProvider
from app.contracts.tools import PolicyEvaluator, ToolRegistry, Verifier
from app.store import Store

if TYPE_CHECKING:
    from app.agent.compaction import ContextBudget
    from app.agent.judging import Annotator


@dataclass
class AgentDeps:
    store: Store
    planner: LLMProvider
    judge: Judge
    registry: ToolRegistry
    policy: PolicyEvaluator
    verifier: Verifier
    clock: Callable[[], datetime] = utc_now
    sleep: Callable[[float], Awaitable[None]] = field(default=asyncio.sleep)
    verify_timeout_s: float = 120.0
    read_attempts: int = 3
    """E10: a READ with a transient error is tried this many times in total."""
    retry_base_s: float = 0.2
    annotator: Annotator | None = None
    """Triage at run start and judge annotations after untrusted output (P2). ``None`` keeps
    the loop free of those display-only judge calls, as the lane A tests expect."""
    precheck: bool = False
    """E5 stale-approval and E6 self-healed checks before an approved mutation runs (P2)."""
    summarizer: LLMProvider | None = None
    """Summarizer chain for compaction (P4 lane F). ``None`` uses the code-built summary."""
    context_budget: ContextBudget | None = None
    """Working-history budget; ``None`` means the SCOPE §12 defaults."""
    memory: Any = None
    """``app.memory.Memory`` (P4 lane H): recall at run start, propose at run end. ``None``
    turns long-term memory off."""


class Run:
    """Appends events for one run and keeps ``state`` equal to the stored snapshot."""

    def __init__(self, deps: AgentDeps, state: RunState) -> None:
        self.deps = deps
        self.state = state

    @property
    def run_id(self) -> str:
        return self.state.run_id

    async def emit(
        self,
        type_: EventType,
        payload: Payload | dict[str, Any],
        *,
        actor: str = "agent",
        idem_key: str | None = None,
    ) -> Event:
        e = await self.deps.store.append(self.run_id, type_, actor, payload, idem_key=idem_key)
        self.state = await self.deps.store.load(self.run_id)
        return e

    async def refresh(self) -> RunState:
        self.state = await self.deps.store.load(self.run_id)
        return self.state

    async def phase(self, to: RunPhase, reason: str | None = None) -> None:
        if self.state.phase != to:
            await self.emit(
                EventType.RUN_PHASE_CHANGED,
                {"from_phase": self.state.phase, "to_phase": to, "reason": reason},
                actor="system",
            )

    async def status(self, to: RunStatus, reason: str | None = None, actor: str = "system") -> None:
        if self.state.status != to:
            await self.emit(
                EventType.RUN_STATUS_CHANGED,
                {"from_status": self.state.status, "to_status": to, "reason": reason},
                actor=actor,
            )

    async def failovers(self, notices: list[FailoverNotice], step: int | None) -> None:
        for f in notices:
            await self.emit(
                EventType.LLM_FAILOVER,
                {**f.model_dump(), "step": step},
                actor="system",
            )
