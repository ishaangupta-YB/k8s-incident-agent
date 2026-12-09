"""A controllable UTC clock for store timestamps, leases and budgets."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now = self.now + timedelta(seconds=seconds)


class TickingClock(FakeClock):
    """Moves forward a fixed step on every read, so event timestamps are strictly ordered."""

    def __init__(self, step_s: float = 0.01, start: datetime | None = None) -> None:
        super().__init__(start)
        self.step_s = step_s

    def __call__(self) -> datetime:
        self.now = self.now + timedelta(seconds=self.step_s)
        return self.now
