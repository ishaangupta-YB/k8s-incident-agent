"""Build live provider and judge chains from ``Settings`` chain specs.

``PLANNER_CHAIN=mercury:mercury-3@medium,bedrock:global.anthropic.claude-sonnet-5-5`` becomes
``ProviderChainImpl("planner", [MercuryProvider, BedrockProvider])``. Building never calls a
provider and never imports ``anthropic`` (the Bedrock client is created on first use), so it is
safe without credentials. Replay mode uses :mod:`app.llm.scripted` instead (P2 wiring).
"""

from __future__ import annotations

from app.config import ChainEntry, Settings
from app.contracts.common import ModelRole
from app.contracts.llm import Judge, LLMProvider
from app.judge.bedrock_judge import TOOL_NAME, BedrockJudge
from app.judge.chain import JudgeChainImpl
from app.judge.decide import DecideJudge
from app.llm.bedrock import BedrockProvider
from app.llm.chain import ProviderChainImpl
from app.llm.mercury import MercuryProvider


def _names(entries: tuple[ChainEntry, ...]) -> list[str]:
    """Provider kind as the name (``mercury``, ``bedrock``, ``decide``), unless it repeats."""
    kinds = [e.provider for e in entries]
    return [
        e.provider if kinds.count(e.provider) == 1 else f"{e.provider}:{e.model}" for e in entries
    ]


def build_provider(entry: ChainEntry, settings: Settings, name: str | None = None) -> LLMProvider:
    if entry.provider == "mercury":
        return MercuryProvider(
            model=entry.model,
            api_key=settings.inception_api_key,
            base_url=settings.inception_base_url,
            effort=entry.effort,
            name=name or "mercury",
        )
    if entry.provider == "bedrock":
        return BedrockProvider(
            model=entry.model,
            aws_region=settings.aws_region,
            aws_profile=settings.aws_profile,
            effort=entry.effort,
            name=name or "bedrock",
        )
    raise ValueError(f"unknown chat provider {entry.provider!r} in chain entry {entry}")


def build_judge(entry: ChainEntry, settings: Settings, name: str | None = None) -> Judge:
    if entry.provider == "decide":
        return DecideJudge(
            api_key=settings.inception_api_key,
            model=entry.model,
            base_url=settings.inception_base_url,
            name=name or "decide",
        )
    if entry.provider == "bedrock":
        provider = BedrockProvider(
            model=entry.model,
            aws_region=settings.aws_region,
            aws_profile=settings.aws_profile,
            effort=entry.effort,
            name=name or "bedrock",
            strict_tools={TOOL_NAME},
        )
        return BedrockJudge(provider)
    raise ValueError(f"unknown judge provider {entry.provider!r} in chain entry {entry}")


def build_chain(role: ModelRole, settings: Settings) -> ProviderChainImpl:
    if role == "judge":
        raise ValueError("use build_judge_chain for the judge role")
    entries = settings.planner_chain if role == "planner" else settings.summarizer_chain
    names = _names(entries)
    return ProviderChainImpl(
        role, [build_provider(e, settings, n) for e, n in zip(entries, names, strict=True)]
    )


def build_judge_chain(settings: Settings) -> JudgeChainImpl:
    entries = settings.judge_chain
    names = _names(entries)
    return JudgeChainImpl(
        [build_judge(e, settings, n) for e, n in zip(entries, names, strict=True)]
    )
