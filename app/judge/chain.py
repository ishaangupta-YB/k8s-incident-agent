"""``JudgeChainImpl``: Mercury Decide, then the Bedrock judge, with the same retry, circuit
breaker and failover rules as the provider chain (:mod:`app.llm.resilience`).

An ``invalid_output`` answer gets one plain retry on the same judge (there is no conversation
to append a repair note to), then the chain moves on. Failovers come back on
``DecisionResult.failovers``; the caller appends ``llm.failover(role=judge)`` for each.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Any

from app.clock import utc_now
from app.contracts.common import ModelRole
from app.contracts.llm import (
    DecisionResult,
    Judge,
    JudgeState,
    LLMError,
    ProviderHealth,
    Question,
)
from app.llm.resilience import FailoverEngine, Slot


class JudgeChainImpl:
    """Implements the ``JudgeChain`` Protocol. Raises ``ProviderChainExhausted``
    (``retryable=True``) when every judge failed."""

    def __init__(
        self,
        judges: Sequence[Judge],
        *,
        role: ModelRole = "judge",
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        rng: Callable[[], float] = random.random,
        now: Callable[[], datetime] = utc_now,
        **limits: Any,
    ) -> None:
        self.role = role
        self.name = f"{role}_chain"
        self.judges = list(judges)
        self._engine = FailoverEngine(
            role, self.judges, sleep=sleep, clock=clock, rng=rng, now=now, **limits
        )

    def __repr__(self) -> str:
        return f"JudgeChainImpl(judges={[j.name for j in self.judges]})"

    def health(self) -> list[ProviderHealth]:
        return self._engine.health()

    def simulate_outage(self, provider: str, enabled: bool = True) -> None:
        self._engine.simulate_outage(provider, enabled)

    async def decide(self, state: JudgeState, questions: dict[str, Question]) -> DecisionResult:
        async def call(slot: Slot, _repair: LLMError | None) -> DecisionResult:
            return await slot.target.decide(state, questions)

        result, failovers = await self._engine.run(call)
        if not failovers:
            return result
        return result.model_copy(update={"failovers": [*failovers, *result.failovers]})
