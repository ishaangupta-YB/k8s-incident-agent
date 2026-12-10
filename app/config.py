"""Settings from the environment. Stdlib only, no pydantic-settings (CLAUDE.md: ask before deps).

``load_settings()`` reads ``os.environ`` by default. Tests pass a dict. Secrets are read but
never logged or rendered: ``Settings.__repr__`` hides them.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

LLMMode = Literal["live", "replay", "record"]
Backend = Literal["sim", "kind"]
EFFORTS = ("instant", "low", "medium", "high")

# Bedrock inference profiles this AWS account can invoke, confirmed by live calls on
# 2026-12-09 (docs/NEEDS_INPUT.md F1, ADR-020). The 5.x profiles are listed in the account but
# answer AccessDenied. `global.` has no regional premium. Override with *_CHAIN env vars.
DEFAULT_SONNET_PROFILE = "global.anthropic.claude-sonnet-4-6"
DEFAULT_HAIKU_PROFILE = "global.anthropic.claude-haiku-4-5-20251001-v1:0"
DEFAULT_PLANNER_CHAIN = f"mercury:mercury-3@medium,bedrock:{DEFAULT_SONNET_PROFILE}"
DEFAULT_SUMMARIZER_CHAIN = f"mercury:mercury-3@instant,bedrock:{DEFAULT_HAIKU_PROFILE}"
DEFAULT_JUDGE_CHAIN = f"decide:mercury-decide,bedrock:{DEFAULT_HAIKU_PROFILE}"


@dataclass(frozen=True)
class ChainEntry:
    """One provider in a chain: ``provider:model[@effort]``."""

    provider: str
    model: str
    effort: str | None = None

    def __str__(self) -> str:
        return f"{self.provider}:{self.model}" + (f"@{self.effort}" if self.effort else "")


def parse_chain(spec: str) -> tuple[ChainEntry, ...]:
    """Parse ``mercury:mercury-3@medium,bedrock:global.anthropic.claude-sonnet-5-5``."""
    entries: list[ChainEntry] = []
    for raw in spec.split(","):
        item = raw.strip()
        if not item:
            continue
        provider, sep, rest = item.partition(":")
        if not sep or not provider or not rest:
            raise ValueError(f"bad chain entry {item!r}: expected provider:model[@effort]")
        model, _, effort = rest.partition("@")
        if effort and effort not in EFFORTS:
            raise ValueError(f"bad effort {effort!r} in {item!r}: expected one of {EFFORTS}")
        if "<" in model:
            raise ValueError(f"unfilled placeholder in chain entry {item!r}")
        entries.append(ChainEntry(provider=provider, model=model, effort=effort or None))
    if not entries:
        raise ValueError("empty provider chain")
    return tuple(entries)


def _flag(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    llm_mode: LLMMode = "live"
    planner_chain: tuple[ChainEntry, ...] = field(
        default_factory=lambda: parse_chain(DEFAULT_PLANNER_CHAIN)
    )
    summarizer_chain: tuple[ChainEntry, ...] = field(
        default_factory=lambda: parse_chain(DEFAULT_SUMMARIZER_CHAIN)
    )
    judge_chain: tuple[ChainEntry, ...] = field(
        default_factory=lambda: parse_chain(DEFAULT_JUDGE_CHAIN)
    )
    inception_api_key: str | None = field(default=None, repr=False)
    inception_base_url: str = "https://api.inceptionlabs.ai/v1"
    aws_region: str = "us-east-1"
    aws_profile: str | None = None
    backend: Backend = "sim"
    db_path: str = "data/agent.db"
    sim_seed: int = 7
    log_level: str = "INFO"
    agent_kubeconfig: str = ".kube/agent.kubeconfig"
    demo_controls: bool = True
    public_demo: bool = False
    otel_enabled: bool = False
    otel_endpoint: str = "http://127.0.0.1:6006/v1/traces"
    otel_capture_content: bool = False
    sim_state_path: str = "data/sim.pkl"
    replay_path: str = "tests/fixtures/replay/bad_deploy.jsonl"
    debounce_s: float = 30.0
    cooldown_s: float = 300.0
    approval_check_s: float = 5.0
    memory_enabled: bool = True
    context_history_tokens: int = 40_000
    """Soft cap of the working-history layer (SCOPE §12); compaction keeps it under."""


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    e = os.environ if env is None else env

    def get(name: str) -> str | None:
        value = e.get(name)
        return value.strip() if value and value.strip() else None

    mode = (get("LLM_MODE") or "live").lower()
    if _flag(get("REPLAY")):
        mode = "replay"
    if mode not in ("live", "replay", "record"):
        raise ValueError(f"LLM_MODE must be live, replay or record, got {mode!r}")
    backend = (get("BACKEND") or "sim").lower()
    if backend not in ("sim", "kind"):
        raise ValueError(f"BACKEND must be sim or kind, got {backend!r}")
    public_demo = _flag(get("PUBLIC_DEMO"))

    return Settings(
        llm_mode=mode,  # type: ignore[arg-type]
        planner_chain=parse_chain(get("PLANNER_CHAIN") or DEFAULT_PLANNER_CHAIN),
        summarizer_chain=parse_chain(get("SUMMARIZER_CHAIN") or DEFAULT_SUMMARIZER_CHAIN),
        judge_chain=parse_chain(get("JUDGE_CHAIN") or DEFAULT_JUDGE_CHAIN),
        # The deployment environment provides the Mercury key as API_KEY; INCEPTION_API_KEY wins.
        inception_api_key=get("INCEPTION_API_KEY") or get("API_KEY"),
        inception_base_url=get("INCEPTION_BASE_URL") or "https://api.inceptionlabs.ai/v1",
        aws_region=get("AWS_REGION") or "us-east-1",
        aws_profile=get("AWS_PROFILE"),
        backend=backend,  # type: ignore[arg-type]
        db_path=get("DB_PATH") or "data/agent.db",
        sim_seed=int(get("SIM_SEED") or 7),
        log_level=(get("LOG_LEVEL") or "INFO").upper(),
        agent_kubeconfig=get("AGENT_KUBECONFIG") or ".kube/agent.kubeconfig",
        demo_controls=_flag(get("DEMO_CONTROLS") or "1"),
        public_demo=public_demo,
        otel_enabled=_flag(get("OTEL_ENABLED")),
        otel_endpoint=get("OTEL_EXPORTER_OTLP_ENDPOINT") or "http://127.0.0.1:6006/v1/traces",
        otel_capture_content=_flag(get("OTEL_CAPTURE_CONTENT")),
        sim_state_path=get("SIM_STATE_PATH") or "data/sim.pkl",
        replay_path=get("REPLAY_PATH") or "tests/fixtures/replay/bad_deploy.jsonl",
        debounce_s=float(get("DEBOUNCE_S") or 30),
        cooldown_s=float(get("COOLDOWN_S") or 300),
        approval_check_s=float(get("APPROVAL_CHECK_S") or 5),
        memory_enabled=_flag(get("MEMORY_ENABLED") or "1"),
        context_history_tokens=int(get("CONTEXT_HISTORY_TOKENS") or 40_000),
    )
