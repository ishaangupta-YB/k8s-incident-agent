"""What each Claude model on Bedrock accepts, keyed by model family.

Every row was checked live on ``bedrock-runtime`` (us-east-1) on 2026-12-09 through
``anthropic.AsyncAnthropicBedrock``, under both the SDK's API version (``2026-10-21``) and
``bedrock-2023-05-31``; the results were the same under both. See
``docs/reference/llm-contracts.md``, "Claude on Bedrock: live matrix", and ADR-020.

- ``efforts``: the ``output_config.effort`` levels the model accepts. Empty means the field is
  a 400 ("This model does not support the effort parameter."), so it is not sent.
- ``thinking``: ``"adaptive"`` sends ``thinking={"type": "adaptive"}``. On 4.6 models an
  omitted ``thinking`` means no thinking at all. ``"omit"`` sends nothing: on Haiku 4.5 and
  Opus 4.5 adaptive is a 400, and manual ``budget_tokens`` thinking is not worth the cost for
  the judge and summarizer. On 5.x models omitting it already runs adaptive.
- ``forced_tool_choice``: ``tool_choice={"type": "any"}`` is accepted. It is used for a
  required tool call only when thinking is off, because a forced call skips thinking.
- ``retires``: retirement date for a deprecated model, logged once when a provider is built.

Unknown families (the 5.x profiles this account cannot invoke, or anything newer) keep the
shape lane C built for Claude 5.5: effort sent, no ``thinking`` field, no forced tool choice.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.llm.pricing import normalize_model

ThinkingMode = Literal["adaptive", "omit"]


@dataclass(frozen=True)
class ModelCaps:
    efforts: frozenset[str]
    thinking: ThinkingMode = "omit"
    forced_tool_choice: bool = False
    retires: str | None = None


_LOW_TO_HIGH = frozenset({"low", "medium", "high"})
_LOW_TO_MAX = frozenset({"low", "medium", "high", "max"})

CAPS: dict[str, ModelCaps] = {
    "claude-haiku-4-5": ModelCaps(efforts=frozenset(), forced_tool_choice=True),
    "claude-sonnet-4-6": ModelCaps(
        efforts=_LOW_TO_MAX, thinking="adaptive", forced_tool_choice=True
    ),
    "claude-opus-4-6": ModelCaps(efforts=_LOW_TO_MAX, thinking="adaptive", forced_tool_choice=True),
    "claude-opus-4-5": ModelCaps(
        efforts=_LOW_TO_HIGH, forced_tool_choice=True, retires="2027-01-22"
    ),
}

DEFAULT_CAPS = ModelCaps(efforts=_LOW_TO_HIGH)


def model_family(model: str) -> str:
    """``global.anthropic.claude-haiku-4-5-20251001-v1:0`` -> ``claude-haiku-4-5``."""
    return normalize_model(model)[0]


def caps_for(model: str) -> ModelCaps:
    return CAPS.get(model_family(model), DEFAULT_CAPS)
