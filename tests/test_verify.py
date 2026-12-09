"""Code-based verify with polling (``app/verify.py``) against a scripted fake backend.

The SimCluster end-to-end checks (right fix passes, wrong fix fails) live in
``tests/test_sim_faults.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.contracts.common import TargetRef
from app.contracts.tools import (
    CheckResult,
    ErrorRateBelow,
    PodsReady,
    RestartsStableFor,
    Verifier,
)
from app.verify import CodeVerifier

API = TargetRef(namespace="demo", name="api")


class TimelineBackend:
    """Minimal backend: ``check`` reads a function of simulated time; ``wait`` advances it."""

    name = "timeline"

    def __init__(self, at: Callable[[float], dict[str, Any]]) -> None:
        self.t = 0.0
        self.at = at
        self.checks = 0

    async def check(self, criterion: Any, target: TargetRef) -> CheckResult:
        self.checks += 1
        obs = self.at(self.t)
        return CheckResult(passed=obs.pop("passed"), observed=obs, message=obs.get("msg", ""))

    async def wait(self, seconds: float) -> None:
        assert seconds > 0
        self.t += seconds


async def test_pods_ready_polls_until_ready() -> None:
    backend = TimelineBackend(lambda t: {"passed": t >= 25, "ready_replicas": 3 if t >= 25 else 1})
    result = await CodeVerifier(backend, poll_s=10).verify(PodsReady(), API, timeout_s=120)
    assert result.passed
    assert backend.t == 30
    assert result.observed["elapsed_s"] == 30


async def test_pods_ready_times_out() -> None:
    backend = TimelineBackend(lambda t: {"passed": False, "msg": "1/3 ready"})
    result = await CodeVerifier(backend, poll_s=10).verify(PodsReady(), API, timeout_s=45)
    assert not result.passed
    assert backend.t == 45
    assert "timed out after 45s" in result.message
    assert "1/3 ready" in result.message


async def test_restarts_stable_requires_whole_window() -> None:
    """A rise late in the window still fails: the count must stay flat for all of it."""
    backend = TimelineBackend(
        lambda t: {"passed": True, "restart_count": 0 if t < 55 else 1, "ready_replicas": 3}
    )
    result = await CodeVerifier(backend, poll_s=10).verify(
        RestartsStableFor(seconds=60), API, timeout_s=120
    )
    assert not result.passed
    assert result.observed["restart_count_start"] == 0
    assert result.observed["restart_count_end"] == 1
    assert "rose 0 -> 1" in result.message


async def test_restarts_stable_passes_after_full_window() -> None:
    backend = TimelineBackend(lambda t: {"passed": True, "restart_count": 2})
    result = await CodeVerifier(backend, poll_s=10).verify(
        RestartsStableFor(seconds=60), API, timeout_s=120
    )
    assert result.passed
    assert backend.t == 60  # waited the whole window, not just one poll
    assert result.observed["window_s"] == 60
    assert "flat at 2 for 60s" in result.message


async def test_restarts_stable_fails_early_on_rise() -> None:
    backend = TimelineBackend(lambda t: {"passed": False, "restart_count": int(t // 12)})
    result = await CodeVerifier(backend, poll_s=10).verify(
        RestartsStableFor(seconds=60), API, timeout_s=120
    )
    assert not result.passed
    assert backend.t == 20  # stopped at the first poll that saw the rise


async def test_restarts_flat_but_not_ready_fails() -> None:
    """ImagePullBackOff never restarts; a flat count alone is not a pass."""
    backend = TimelineBackend(
        lambda t: {"passed": False, "restart_count": 0, "msg": "0/3 updated pods ready"}
    )
    result = await CodeVerifier(backend, poll_s=10).verify(
        RestartsStableFor(seconds=30), API, timeout_s=120
    )
    assert not result.passed
    assert "not healthy" in result.message


async def test_restarts_window_longer_than_timeout_fails() -> None:
    backend = TimelineBackend(lambda t: {"passed": True, "restart_count": 0})
    result = await CodeVerifier(backend).verify(RestartsStableFor(seconds=300), API, timeout_s=60)
    assert not result.passed
    assert backend.t == 0


async def test_restarts_missing_count_fails() -> None:
    backend = TimelineBackend(lambda t: {"passed": True})
    result = await CodeVerifier(backend).verify(RestartsStableFor(seconds=30), API)
    assert not result.passed


async def test_error_rate_below_polls() -> None:
    backend = TimelineBackend(lambda t: {"passed": t >= 10, "error_rate": 0.5 if t < 10 else 0.01})
    result = await CodeVerifier(backend, poll_s=10).verify(ErrorRateBelow(), API, timeout_s=60)
    assert result.passed
    assert result.observed["polls"] == 2


def test_code_verifier_matches_protocol() -> None:
    assert isinstance(CodeVerifier(TimelineBackend(lambda t: {"passed": True})), Verifier)
