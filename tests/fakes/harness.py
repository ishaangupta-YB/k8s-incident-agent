"""Wires the real store, loop and executor to the fakes. One ``Env`` is one process; two Envs
on the same database file and backend model a restart."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.agent.deps import AgentDeps
from app.contracts.common import Alert, Budgets, RunMode, TargetRef
from app.contracts.events import Event, ProviderChains, RunState
from app.contracts.llm import ToolCallPart, ToolResultPart
from app.fold import fold_all
from app.runtime import RunExecutor
from app.store import Store
from tests.fakes.clock import FakeClock
from tests.fakes.cluster import FakeBackend, FakeRegistry, FakeVerifier
from tests.fakes.llm import FakeJudge, FakeLLM, Script
from tests.fakes.policy import FakePolicy

ALERT = Alert(
    name="KubePodCrashLooping",
    namespace="demo",
    target=TargetRef(namespace="demo", name="api"),
    severity="critical",
    summary="api pods crash looping",
)
CHAINS = ProviderChains(planner=["fake:p"], summarizer=["fake:s"], judge=["fake:j"])


async def _no_sleep(_: float) -> None:
    return None


@dataclass
class Env:
    store: Store
    llm: FakeLLM
    judge: FakeJudge
    backend: FakeBackend
    registry: FakeRegistry
    policy: FakePolicy
    verifier: FakeVerifier
    clock: FakeClock
    executor: RunExecutor

    async def start(self, mode: RunMode = RunMode.REVIEW, budgets: Budgets | None = None) -> str:
        return await self.executor.start_run(
            ALERT, provider_chains=CHAINS, mode=mode, budgets_=budgets
        )

    async def events(self, run_id: str) -> list[Event]:
        return await self.store.events_since(run_id, 0)

    async def types(self, run_id: str) -> list[str]:
        return [e.type.value for e in await self.events(run_id)]

    async def check(self, run_id: str) -> RunState:
        """Invariants 2 and 9 on the stored run, plus a fresh read of the snapshot column."""
        events = await self.events(run_id)
        state = await self.store.load(run_id)
        fresh = Store(self.store.path)
        assert await fresh.load(run_id) == fold_all(events) == state
        await fresh.close()
        requested = [e.payload.tool_call_id for e in events if e.type == "tool.requested"]
        ends = [
            e.payload.tool_call_id for e in events if e.type in ("tool.completed", "tool.failed")
        ]
        if state.terminal:
            assert sorted(requested) == sorted(ends), "a tool call has no terminal event"
        assert len(ends) == len(set(ends)), "a tool call has two terminal events"
        calls = {p.id for m in state.history for p in m.parts if isinstance(p, ToolCallPart)}
        results = {
            p.call_id for m in state.history for p in m.parts if isinstance(p, ToolResultPart)
        }
        if state.terminal:
            assert calls <= results
        return state


def make_env(
    tmp_path: Path,
    script: Script,
    *,
    backend: FakeBackend | None = None,
    clock: FakeClock | None = None,
    judge: FakeJudge | None = None,
    policy: FakePolicy | None = None,
    worker: str = "w1",
    db: str = "agent.db",
) -> Env:
    clock = clock or FakeClock()
    store = Store(str(tmp_path / db), clock=clock)
    backend = backend or FakeBackend()
    registry = FakeRegistry(backend)
    llm = FakeLLM(script)
    judge = judge or FakeJudge()
    policy = policy or FakePolicy()
    verifier = FakeVerifier(backend)
    deps = AgentDeps(
        store=store,
        planner=llm,
        judge=judge,
        registry=registry,
        policy=policy,
        verifier=verifier,
        clock=clock,
        sleep=_no_sleep,
    )
    executor = RunExecutor(deps, worker_id=worker)
    return Env(store, llm, judge, backend, registry, policy, verifier, clock, executor)
