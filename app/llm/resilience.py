"""Retry, dead-marking, circuit breaker and failover, shared by the LLM and judge chains.

State machine per provider slot (shown in full in the lane C handoff):

- ``closed`` (healthy, or degraded while ``consecutive_failures > 0``): calls go through.
  A retryable failure is retried up to ``max_retries`` times with full-jitter exponential
  backoff (``Retry-After`` honoured up to ``max_retry_after_s``; longer waits fail over at
  once). ``failure_threshold`` consecutive retryable failures open the circuit.
- ``open`` until ``open_until``: skipped with ``CIRCUIT_OPEN``.
- ``half_open`` after ``open_until``: exactly one caller probes with a single attempt. Success
  closes the circuit; a retryable failure reopens it for ``open_s``; any other answer means
  the service is reachable, so the circuit closes and the error is handled as usual.
- ``dead`` (401, 402, 403, 404, DNS, TLS): skipped for the life of the process.
- ``simulated_outage``: demo switch, skipped until switched off.

Per call: ``bad_request`` moves to the next provider once; ``invalid_output`` gets one repair
attempt on the same provider, then moves on. Every switch, including a skip, is recorded as a
``FailoverNotice`` from the slot left to the next slot considered (``None`` when none is left).
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from app.clock import to_iso, utc_now
from app.contracts.common import ModelRole
from app.contracts.llm import (
    FailoverNotice,
    FailoverReason,
    LLMError,
    LLMErrorKind,
    ProviderChainExhausted,
    ProviderHealth,
    ProviderState,
)

log = logging.getLogger(__name__)

_SKIP_KIND = {
    FailoverReason.DEAD: LLMErrorKind.DEAD,
    FailoverReason.CIRCUIT_OPEN: LLMErrorKind.RETRYABLE,
    FailoverReason.SIMULATED_OUTAGE: LLMErrorKind.RETRYABLE,
}


@dataclass
class Slot:
    """One provider (or judge) in a chain, with its process-level health."""

    name: str
    model: str
    target: Any
    consecutive_failures: int = 0
    dead: bool = False
    simulated: bool = False
    open_until: float | None = None
    probing: bool = False
    last_error: str | None = None


@dataclass
class _Pending:
    from_provider: str
    reason: FailoverReason
    attempt: int
    status: int | None
    message: str | None


Call = Callable[[Slot, LLMError | None], Awaitable[Any]]
"""``call(slot, repair)``: ``repair`` is the INVALID_OUTPUT error to fix, or None."""


class FailoverEngine:
    def __init__(
        self,
        role: ModelRole,
        targets: Sequence[Any],
        *,
        sleep: Callable[[float], Awaitable[None]],
        clock: Callable[[], float] = time.monotonic,
        rng: Callable[[], float] = random.random,
        now: Callable[[], datetime] = utc_now,
        max_retries: int = 2,
        base_delay_s: float = 0.5,
        max_delay_s: float = 8.0,
        max_retry_after_s: float = 30.0,
        failure_threshold: int = 3,
        open_s: float = 60.0,
    ) -> None:
        if not targets:
            raise ValueError(f"empty {role} chain")
        self.role = role
        self.slots = [
            Slot(name=t.name, model=str(getattr(t, "model", "")), target=t) for t in targets
        ]
        names = [s.name for s in self.slots]
        if len(set(names)) != len(names):
            raise ValueError(f"duplicate provider names in {role} chain: {names}")
        self._sleep = sleep
        self._clock = clock
        self._rng = rng
        self._now = now
        self.max_retries = max_retries
        self.base_delay_s = base_delay_s
        self.max_delay_s = max_delay_s
        self.max_retry_after_s = max_retry_after_s
        self.failure_threshold = failure_threshold
        self.open_s = open_s

    # -- demo control and health -------------------------------------------------------

    def _slot(self, name: str) -> Slot:
        for s in self.slots:
            if s.name == name:
                return s
        raise ValueError(f"unknown provider {name!r} in {self.role} chain")

    def simulate_outage(self, provider: str, enabled: bool = True) -> None:
        self._slot(provider).simulated = enabled
        log.info("simulate_outage role=%s provider=%s enabled=%s", self.role, provider, enabled)

    def _state(self, s: Slot) -> ProviderState:
        if s.simulated:
            return "simulated_outage"
        if s.dead:
            return "dead"
        if s.open_until is not None and self._clock() < s.open_until:
            return "circuit_open"
        if s.consecutive_failures or s.open_until is not None:
            return "degraded"
        return "healthy"

    def health(self) -> list[ProviderHealth]:
        out = []
        for s in self.slots:
            state = self._state(s)
            until = None
            if state == "circuit_open" and s.open_until is not None:
                remaining = s.open_until - self._clock()
                until = to_iso(self._now() + timedelta(seconds=remaining))
            out.append(
                ProviderHealth(
                    name=s.name,
                    role=self.role,
                    model=s.model,
                    state=state,
                    consecutive_failures=s.consecutive_failures,
                    last_error=s.last_error,
                    circuit_open_until=until,
                )
            )
        return out

    # -- breaker bookkeeping -----------------------------------------------------------

    def _skip_reason(self, s: Slot) -> FailoverReason | None:
        """Why ``s`` cannot take a call now; claims the half-open probe when it is due."""
        if s.simulated:
            return FailoverReason.SIMULATED_OUTAGE
        if s.dead:
            return FailoverReason.DEAD
        if s.open_until is not None:
            if self._clock() < s.open_until or s.probing:
                return FailoverReason.CIRCUIT_OPEN
            s.probing = True
        return None

    def _close(self, s: Slot) -> None:
        s.open_until = None
        s.probing = False

    def _retryable_failure(self, s: Slot) -> bool:
        """Count a retryable failure. Return True if the circuit is now open."""
        s.consecutive_failures += 1
        if s.probing or s.consecutive_failures >= self.failure_threshold:
            s.open_until = self._clock() + self.open_s
            s.probing = False
            log.info(
                "circuit_open role=%s provider=%s failures=%s",
                self.role,
                s.name,
                s.consecutive_failures,
            )
            return True
        return False

    def _backoff(self, attempt: int, retry_after: float | None) -> float | None:
        """Full-jitter delay before retry ``attempt + 1``; None means fail over now."""
        if retry_after is not None and retry_after > self.max_retry_after_s:
            return None
        cap = min(self.max_delay_s, self.base_delay_s * 2 ** (attempt - 1))
        delay = self._rng() * cap
        return max(delay, retry_after or 0.0)

    # -- the call ------------------------------------------------------------------------

    async def _try_slot(
        self, s: Slot, call: Call, errors: list[LLMError]
    ) -> tuple[bool, Any, _Pending | None]:
        attempt = 0
        repair: LLMError | None = None
        while True:
            attempt += 1
            try:
                result = await call(s, repair)
            except LLMError as exc:
                error = exc
            except Exception as exc:  # adapter bug or unexpected client error
                error = LLMError(
                    LLMErrorKind.RETRYABLE, f"unexpected {type(exc).__name__}", provider=s.name
                )
            else:
                s.consecutive_failures = 0
                self._close(s)
                return True, result, None
            if not error.provider:
                error.provider = s.name
            errors.append(error)
            s.last_error = f"{error.kind.value}: {error.message[:200]}"
            log.info(
                "llm_attempt_failed role=%s provider=%s attempt=%s kind=%s status=%s",
                self.role,
                s.name,
                attempt,
                error.kind.value,
                error.status,
            )
            reason: FailoverReason
            if error.kind is LLMErrorKind.DEAD:
                s.dead = True
                s.probing = False
                reason = FailoverReason.DEAD
            elif error.kind is LLMErrorKind.BAD_REQUEST:
                self._close(s)
                reason = FailoverReason.BAD_REQUEST
            elif error.kind is LLMErrorKind.INVALID_OUTPUT:
                self._close(s)
                if repair is None:
                    repair = error
                    continue
                reason = FailoverReason.INVALID_OUTPUT
            else:
                opened = self._retryable_failure(s)
                delay = None if opened else self._backoff(attempt, error.retry_after_s)
                if attempt <= self.max_retries and delay is not None:
                    await self._sleep(delay)
                    continue
                reason = FailoverReason.RETRIES_EXHAUSTED
            return False, None, _Pending(s.name, reason, attempt, error.status, error.message)

    async def run(self, call: Call) -> tuple[Any, list[FailoverNotice]]:
        failovers: list[FailoverNotice] = []
        errors: list[LLMError] = []
        pending: _Pending | None = None

        def flush(to: str | None) -> None:
            nonlocal pending
            if pending is None:
                return
            failovers.append(
                FailoverNotice(
                    role=self.role,
                    from_provider=pending.from_provider,
                    to_provider=to,
                    reason=pending.reason,
                    attempt=pending.attempt,
                    status_code=pending.status,
                    message=(pending.message or "")[:300] or None,
                )
            )
            pending = None

        for s in self.slots:
            flush(s.name)
            skip = self._skip_reason(s)
            if skip is not None:
                errors.append(LLMError(_SKIP_KIND[skip], f"skipped: {skip.value}", provider=s.name))
                pending = _Pending(s.name, skip, 1, None, f"skipped: {skip.value}")
                continue
            claimed_probe = s.probing
            try:
                done, result, pending = await self._try_slot(s, call, errors)
            finally:
                if claimed_probe:
                    s.probing = False  # never leave a probe claimed (cancellation included)
            if done:
                return result, failovers
        flush(None)
        raise ProviderChainExhausted(self.role, errors, failovers, retryable=True)
