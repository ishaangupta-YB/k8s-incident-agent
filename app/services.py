"""Process wiring (PHASES P2 task 2): build every long-lived component once.

Chains are built once per process so dead-marking and circuit breakers are shared by every
run (lane C handoff). The backend is ``SimCluster`` (persisted, so a ``kill -9`` keeps the
cluster) or ``KindBackend`` (kubectl as the agent ServiceAccount; needs ``make up``).
``LLM_MODE`` picks the planner:

- ``live``: the configured provider chain (Mercury, then Bedrock).
- ``record``: the live chain wrapped in ``RecordingLLM`` (and the judge in ``RecordingJudge``),
  appending to ``settings.replay_path``.
- ``replay``: no keys. The recording at ``settings.replay_path`` when it exists, otherwise the
  deterministic demo script; the judge is the offline rule-based judge.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app import policy
from app.agent.compaction import ContextBudget
from app.agent.deps import AgentDeps
from app.agent.judging import Annotator
from app.config import Settings
from app.contracts.events import ProviderChains
from app.contracts.llm import (
    LLMError,
    LLMErrorKind,
    LLMRequest,
    LLMResponse,
    ProviderHealth,
)
from app.judge.offline import OfflineJudge
from app.llm import demo_script
from app.llm.scripted import RecordingJudge, RecordingLLM, load_recordings, remap_call_ids
from app.memory import Memory, MemoryStore
from app.runtime import RunExecutor
from app.store import Store
from app.tools.registry import Registry
from app.verify import CodeVerifier

log = logging.getLogger(__name__)


class ReplayPlanner:
    """Planner for ``REPLAY=1``. A recorded run answers by step (``step N`` gets the Nth
    planner response), so a restarted process continues where the run left off. It answers
    only while the run follows the recorded story (``demo_script.story_signature`` of the
    request equals the recorded one); otherwise, and with no recording, the deterministic
    demo script answers from the request history."""

    name = "replay"
    model = "replay"
    role = "planner"

    def __init__(self, recording: str | Path | None = None) -> None:
        self._responses: list[LLMResponse] = []
        self._signatures: list[list[str]] = []
        if recording is not None and Path(recording).exists():
            lines = load_recordings(recording, "llm").get("planner", [])
            for line in lines:
                if "response" in line:
                    req = LLMRequest.model_validate(line["request"])
                    self._signatures.append(demo_script.story_signature(req))
                    self._responses.append(LLMResponse.model_validate(line["response"]))
        self.model = "recording" if self._responses else "demo-script"
        self._down = False

    async def complete(self, req: LLMRequest) -> LLMResponse:
        if self._down:
            raise LLMError(LLMErrorKind.DEAD, "simulated outage", provider=self.name)
        index = req.step - 1
        if 0 <= index < len(self._responses) and self._signatures[
            index
        ] == demo_script.story_signature(req):
            return remap_call_ids(self._responses[index], req.call_id_prefix)
        return demo_script.respond(req)

    def health(self) -> list[ProviderHealth]:
        state: Any = "simulated_outage" if self._down else "healthy"
        return [ProviderHealth(name=self.name, role="planner", model=self.model, state=state)]

    def simulate_outage(self, provider: str, enabled: bool = True) -> None:
        if provider == self.name:
            self._down = enabled


@dataclass
class Services:
    settings: Settings
    store: Store
    backend: Any
    registry: Registry
    planner: Any
    judge: Any
    executor: RunExecutor
    provider_chains: ProviderChains

    def chains(self) -> dict[str, Any]:
        out = {"planner": self.planner, "judge": self.judge}
        summarizer = self.executor.deps.summarizer
        if summarizer is not None:
            out["summarizer"] = summarizer
        return out

    async def close(self) -> None:
        mem = self.executor.deps.memory
        if mem is not None:
            await mem.store.close()
        await self.store.close()


def _backend(settings: Settings) -> Any:
    if settings.backend == "kind":
        from app.tools.backends.kind import KindBackend

        if not Path(settings.agent_kubeconfig).is_file():
            raise RuntimeError(
                f"BACKEND=kind needs the agent kubeconfig at {settings.agent_kubeconfig}: "
                "run make up (or set AGENT_KUBECONFIG)"
            )
        return KindBackend(settings.agent_kubeconfig)
    from app.tools.backends.sim_persist import PersistentSim

    return PersistentSim(settings.sim_state_path, seed=settings.sim_seed)


def _summarizer(settings: Settings) -> Any:
    """The summarizer chain for compaction. Replay has none: compaction then uses the
    code-built summary, so no keys are needed (ADR-025)."""
    if settings.llm_mode == "replay":
        return None
    from app.llm.factory import build_chain

    return build_chain("summarizer", settings)


def _providers(settings: Settings) -> tuple[Any, Any, ProviderChains]:
    if settings.llm_mode == "replay":
        planner = ReplayPlanner(settings.replay_path)
        judge = OfflineJudge()
        chains = ProviderChains(
            planner=[f"replay:{planner.model}"], summarizer=["code:summary-v1"],
            judge=["offline:rules-v1"],
        )  # fmt: skip
        return planner, judge, chains
    from app.llm.factory import build_chain, build_judge_chain

    planner: Any = build_chain("planner", settings)
    judge: Any = build_judge_chain(settings)
    if settings.llm_mode == "record":
        planner = RecordingLLM(planner, settings.replay_path)
        judge = RecordingJudge(judge, settings.replay_path)
    chains = ProviderChains(
        planner=[str(e) for e in settings.planner_chain],
        summarizer=[str(e) for e in settings.summarizer_chain],
        judge=[str(e) for e in settings.judge_chain],
    )
    return planner, judge, chains


def build_services(settings: Settings) -> Services:
    Path(settings.db_path).parent.mkdir(parents=True, exist_ok=True)
    store = Store(settings.db_path)
    backend = _backend(settings)
    registry = Registry(backend, store)
    planner, judge, chains = _providers(settings)
    deps = AgentDeps(
        store=store,
        planner=planner,
        judge=judge,
        registry=registry,
        policy=policy.evaluate,
        verifier=CodeVerifier(backend),
        annotator=Annotator(judge),
        precheck=True,
        summarizer=_summarizer(settings),
        context_budget=ContextBudget(history_soft_cap=settings.context_history_tokens),
        memory=Memory(MemoryStore(settings.db_path), backend) if settings.memory_enabled else None,
    )
    executor = RunExecutor(deps)
    log.info(
        "services_built llm_mode=%s backend=%s db=%s",
        settings.llm_mode, settings.backend, settings.db_path,
    )  # fmt: skip
    return Services(settings, store, backend, registry, planner, judge, executor, chains)
