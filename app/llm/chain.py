"""``ProviderChainImpl``: ordered providers for one role with retry, circuit breaker,
repair-then-failover and failover notices (SCOPE section 11, ``docs/reference/llm-contracts.md``).

The rules and the per-provider state machine live in :mod:`app.llm.resilience`, shared with
the judge chain. This module adds what is specific to chat models: tool-call validation
against ``req.tools`` and the repair prompt.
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
    LLMError,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    Message,
    ProviderHealth,
    TextPart,
)
from app.llm.resilience import FailoverEngine, Slot
from app.llm.validate import validate_response

REPAIR_TEMPLATE = (
    "Your previous reply could not be used: {error}\n"
    "Reply again. Call only the tools listed, and give each call arguments that are a JSON "
    "object matching that tool's input schema."
)


def repair_request(req: LLMRequest, error: LLMError) -> LLMRequest:
    """The same request plus one user message carrying the validation error. System prompt
    and tools stay byte-identical (invariant 10)."""
    note = Message(role="user", parts=[TextPart(text=REPAIR_TEMPLATE.format(error=error.message))])
    return req.model_copy(update={"messages": [*req.messages, note]})


class ProviderChainImpl:
    """Implements the ``ProviderChain`` Protocol. Raises ``ProviderChainExhausted``
    (``retryable=True``) when every provider failed."""

    def __init__(
        self,
        role: ModelRole,
        providers: Sequence[LLMProvider],
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        rng: Callable[[], float] = random.random,
        now: Callable[[], datetime] = utc_now,
        **limits: Any,
    ) -> None:
        self.role = role
        self.name = f"{role}_chain"
        self.providers = list(providers)
        self._engine = FailoverEngine(
            role, self.providers, sleep=sleep, clock=clock, rng=rng, now=now, **limits
        )

    @property
    def model(self) -> str:
        return str(getattr(self.providers[0], "model", ""))

    def __repr__(self) -> str:
        return (
            f"ProviderChainImpl(role={self.role!r}, providers={[p.name for p in self.providers]})"
        )

    def health(self) -> list[ProviderHealth]:
        return self._engine.health()

    def simulate_outage(self, provider: str, enabled: bool = True) -> None:
        self._engine.simulate_outage(provider, enabled)

    async def complete(self, req: LLMRequest) -> LLMResponse:
        async def call(slot: Slot, repair: LLMError | None) -> LLMResponse:
            sent = req if repair is None else repair_request(req, repair)
            resp: LLMResponse = await slot.target.complete(sent)
            validate_response(resp, req)
            return resp

        resp, failovers = await self._engine.run(call)
        if not failovers:
            return resp
        return resp.model_copy(update={"failovers": [*failovers, *resp.failovers]})
