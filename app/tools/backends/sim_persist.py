"""A SimCluster that survives a process restart (the ``kill -9`` demo, SCOPE §3 step 5).

A real cluster outlives the agent process. The in-memory sim would not: after a restart it
would come back healthy, without the injected fault. ``PersistentSim`` saves the whole sim
(``pickle``, about 30 KB) after every backend call and loads it at startup, so the restarted
agent sees the same pods, revisions and idem annotations it left behind.

A mutation that ran but was not saved before the kill is lost with the process, exactly like a
request a real API server never committed: ``reconcile_inflight`` then finds no idem key on
the target and retries once with the same key (E1).

The file is written by this process only and read back by it; it is local state, never
input from outside (pickle is not safe for untrusted data).
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import os
import pickle
from pathlib import Path
from typing import Any

from app.tools.backends.sim import SimCluster

log = logging.getLogger(__name__)


class PersistentSim:
    """Delegates to a ``SimCluster`` and saves it after every awaited call."""

    def __init__(self, path: str | Path, seed: int = 7) -> None:
        self._path = Path(path)
        self._lock = asyncio.Lock()
        self._sim = self._load(seed)

    @property
    def sim(self) -> SimCluster:
        return self._sim

    def _load(self, seed: int) -> SimCluster:
        if self._path.exists():
            try:
                with self._path.open("rb") as fh:
                    sim = pickle.load(fh)  # our own state file, see the module docstring
                if isinstance(sim, SimCluster) and sim.seed == seed:
                    log.info("sim_loaded path=%s", self._path)
                    return sim
            except Exception as exc:  # a corrupt file means a fresh cluster, not a crash
                log.warning("sim_load_failed path=%s error=%s", self._path, exc)
        return SimCluster(seed)

    def _save_sync(self, blob: bytes) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        with tmp.open("wb") as fh:
            fh.write(blob)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self._path)

    async def save(self) -> None:
        await asyncio.to_thread(self._save_sync, pickle.dumps(self._sim))

    async def reset(self) -> None:
        """Start from a healthy cluster again (tests and ``make sim`` with a fresh DB)."""
        self._sim = SimCluster(self._sim.seed)
        await self.save()

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._sim, name)
        if not inspect.iscoroutinefunction(attr):
            return attr

        @functools.wraps(attr)
        async def call(*args: Any, **kwargs: Any) -> Any:
            async with self._lock:  # one sim operation at a time, saved in order
                try:
                    return await attr(*args, **kwargs)
                finally:
                    await self.save()

        return call
