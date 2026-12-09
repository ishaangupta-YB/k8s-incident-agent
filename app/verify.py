"""Code-based verification (SCOPE section 10, invariant 8).

``CodeVerifier`` implements the ``Verifier`` Protocol. It polls ``backend.check`` with
``backend.wait`` between polls. Time is counted from the waits, so it is simulated time on the
sim backend and wall clock on kind. No model is involved.

- ``pods_ready`` and ``error_rate_below``: poll until the check passes or the timeout.
- ``restarts_stable_for(seconds)``: the restart count must stay flat for the **whole** window.
  Any change fails at once. At the end of the window the target must also be healthy (the
  backend's point-in-time ``passed``), so pods that never start (ImagePullBackOff) do not pass
  just because they never restart.
"""

from __future__ import annotations

import logging
from typing import Any, Protocol

from app.contracts.common import TargetRef
from app.contracts.tools import CheckResult, RestartsStableFor, VerifyCriterion

log = logging.getLogger(__name__)


class _CheckBackend(Protocol):
    async def check(self, criterion: VerifyCriterion, target: TargetRef) -> CheckResult: ...
    async def wait(self, seconds: float) -> None: ...


def _fmt_s(seconds: float) -> str:
    return f"{seconds:g}s"


class CodeVerifier:
    """``Verifier`` over any backend with ``check`` and ``wait`` (``ClusterBackend``)."""

    def __init__(self, backend: _CheckBackend, *, poll_s: float = 10.0) -> None:
        if poll_s <= 0:
            raise ValueError("poll_s must be positive")
        self._backend = backend
        self._poll_s = poll_s

    async def verify(
        self, criterion: VerifyCriterion, target: TargetRef, *, timeout_s: float = 120.0
    ) -> CheckResult:
        if isinstance(criterion, RestartsStableFor):
            result = await self._restarts_stable(criterion, target, timeout_s)
        else:
            result = await self._poll_until_passed(criterion, target, timeout_s)
        log.info(
            "verify criterion=%s target=%s passed=%s",
            criterion.kind,
            target.key,
            result.passed,
        )
        return result

    async def _poll_until_passed(
        self, criterion: VerifyCriterion, target: TargetRef, timeout_s: float
    ) -> CheckResult:
        elapsed = 0.0
        polls = 0
        while True:
            result = await self._backend.check(criterion, target)
            polls += 1
            observed = {**result.observed, "elapsed_s": elapsed, "polls": polls}
            if result.passed:
                return CheckResult(passed=True, observed=observed, message=result.message)
            if elapsed >= timeout_s:
                message = f"timed out after {_fmt_s(timeout_s)}: {result.message}".rstrip(": ")
                return CheckResult(passed=False, observed=observed, message=message)
            step = min(self._poll_s, timeout_s - elapsed)
            await self._backend.wait(step)
            elapsed += step

    async def _restarts_stable(
        self, criterion: RestartsStableFor, target: TargetRef, timeout_s: float
    ) -> CheckResult:
        window = float(criterion.seconds)
        if window > timeout_s:
            return CheckResult(
                passed=False,
                observed={"window_s": criterion.seconds, "timeout_s": timeout_s},
                message=f"window {_fmt_s(window)} is longer than the timeout {_fmt_s(timeout_s)}",
            )
        first = await self._backend.check(criterion, target)
        start = first.observed.get("restart_count")
        if not isinstance(start, int):
            return CheckResult(
                passed=False,
                observed=dict(first.observed),
                message="backend did not report restart_count",
            )

        elapsed = 0.0
        polls = 1
        last = first
        while elapsed < window:
            step = min(self._poll_s, window - elapsed)
            await self._backend.wait(step)
            elapsed += step
            last = await self._backend.check(criterion, target)
            polls += 1
            count = last.observed.get("restart_count")
            if count != start:
                verb = "rose" if isinstance(count, int) and count > start else "changed"
                return self._window_result(
                    False,
                    last,
                    start,
                    count,
                    criterion.seconds,
                    elapsed,
                    polls,
                    f"restart count {verb} {start} -> {count} within {_fmt_s(elapsed)}",
                )

        if last.passed:
            message = f"restart count flat at {start} for {_fmt_s(window)}"
            if last.message:
                message += f"; {last.message}"
        else:
            message = (
                f"restart count flat at {start} for {_fmt_s(window)} but target not healthy: "
                f"{last.message}"
            ).rstrip(": ")
        return self._window_result(
            last.passed, last, start, start, criterion.seconds, elapsed, polls, message
        )

    @staticmethod
    def _window_result(
        passed: bool,
        last: CheckResult,
        start: int,
        end: Any,
        window_s: int,
        elapsed: float,
        polls: int,
        message: str,
    ) -> CheckResult:
        observed = {
            **last.observed,
            "restart_count_start": start,
            "restart_count_end": end,
            "window_s": window_s,
            "elapsed_s": elapsed,
            "polls": polls,
        }
        return CheckResult(passed=passed, observed=observed, message=message)
