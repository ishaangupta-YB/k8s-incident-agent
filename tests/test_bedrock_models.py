"""Per-model request shapes for Claude on Bedrock (no AWS, no network).

The capability table is what the account's models accepted live on 2026-12-09
(``docs/reference/llm-contracts.md``, "Claude on Bedrock: live matrix").
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from app.config import (
    DEFAULT_HAIKU_PROFILE,
    DEFAULT_SONNET_PROFILE,
    load_settings,
)
from app.contracts.llm import LLMRequest, Message, TextPart, ToolSpec
from app.llm.bedrock import BedrockProvider
from app.llm.bedrock_models import DEFAULT_CAPS, caps_for, model_family

HAIKU_45 = "global.anthropic.claude-haiku-4-5-20251001-v1:0"
SONNET_46 = "global.anthropic.claude-sonnet-4-6"
OPUS_46 = "us.anthropic.claude-opus-4-6-v1"
OPUS_45 = "global.anthropic.claude-opus-4-5-20251101-v1:0"
SONNET_55 = "global.anthropic.claude-sonnet-5-5"
TOOL = ToolSpec(
    name="submit",
    description="Submit",
    json_schema={"type": "object", "properties": {"a": {"type": "string"}}},
)


def req(**kw: Any) -> LLMRequest:
    return LLMRequest(
        role=kw.pop("role", "planner"),
        system="sys",
        messages=[Message(role="user", parts=[TextPart(text="go")])],
        tools=[TOOL],
        **kw,
    )


def kwargs(model: str, request: LLMRequest, **kw: Any) -> dict[str, Any]:
    return BedrockProvider(model=model, client=object(), **kw).build_kwargs(request)


@pytest.mark.parametrize(
    ("model", "family"),
    [
        (HAIKU_45, "claude-haiku-4-5"),
        ("us.anthropic.claude-haiku-4-5-20251001-v1:0", "claude-haiku-4-5"),
        (SONNET_46, "claude-sonnet-4-6"),
        (OPUS_46, "claude-opus-4-6"),
        (OPUS_45, "claude-opus-4-5"),
        (SONNET_55, "claude-sonnet-5-5"),
        ("claude-sonnet-4-6", "claude-sonnet-4-6"),
    ],
)
def test_model_family_strips_geo_vendor_date_and_version(model: str, family: str) -> None:
    assert model_family(model) == family


def test_unknown_models_keep_the_5x_shape() -> None:
    assert caps_for(SONNET_55) is DEFAULT_CAPS
    assert caps_for("global.anthropic.claude-opus-9-9") is DEFAULT_CAPS


def test_haiku_45_sends_no_effort_no_thinking_and_forces_required_tool() -> None:
    sent = kwargs(HAIKU_45, req(effort="low", tool_choice="required", role="judge"))
    assert "output_config" not in sent  # 400: "This model does not support the effort parameter."
    assert "thinking" not in sent  # adaptive is a 400; manual budget is not wanted for the judge
    assert sent["tool_choice"] == {"type": "any"}

    assert kwargs(HAIKU_45, req())["tool_choice"] == {"type": "auto"}
    assert kwargs(HAIKU_45, req(tool_choice="none"))["tool_choice"] == {"type": "none"}


@pytest.mark.parametrize("model", [SONNET_46, OPUS_46])
def test_46_models_get_adaptive_thinking_and_effort(model: str) -> None:
    sent = kwargs(model, req(effort="instant", tool_choice="required"))
    assert sent["thinking"] == {"type": "adaptive"}  # omitted means no thinking on 4.6
    assert sent["output_config"] == {"effort": "low"}
    # Thinking stays on, so a required call is auto plus the adapter's check.
    assert sent["tool_choice"] == {"type": "auto"}
    for banned in ("temperature", "top_p", "top_k"):
        assert banned not in sent


def test_opus_45_effort_without_thinking() -> None:
    sent = kwargs(OPUS_45, req(effort="high", tool_choice="required"))
    assert sent["output_config"] == {"effort": "high"}
    assert "thinking" not in sent
    assert sent["tool_choice"] == {"type": "any"}


def test_5x_default_shape_is_unchanged() -> None:
    sent = kwargs(SONNET_55, req(effort="medium", tool_choice="required"))
    assert sent["output_config"] == {"effort": "medium"}
    assert "thinking" not in sent
    assert sent["tool_choice"] == {"type": "auto"}


def test_entry_effort_still_overrides_request_effort() -> None:
    assert kwargs(SONNET_46, req(effort="low"), effort="high")["output_config"] == {
        "effort": "high"
    }


def test_deprecated_model_logs_its_retirement_date(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="app.llm.bedrock")
    BedrockProvider(model=OPUS_45, client=object())
    BedrockProvider(model=SONNET_46, client=object())
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "retires=2027-01-22" in warnings[0] and "claude-opus-4-5" in warnings[0]


def test_default_chains_use_profiles_this_account_can_invoke() -> None:
    assert DEFAULT_SONNET_PROFILE == SONNET_46
    assert DEFAULT_HAIKU_PROFILE == HAIKU_45
    s = load_settings({})
    assert str(s.planner_chain[-1]) == f"bedrock:{SONNET_46}"
    assert str(s.summarizer_chain[-1]) == f"bedrock:{HAIKU_45}"
    assert str(s.judge_chain[-1]) == f"bedrock:{HAIKU_45}"
    for entry in (*s.planner_chain, *s.summarizer_chain, *s.judge_chain):
        if entry.provider == "bedrock":
            assert caps_for(entry.model) is not DEFAULT_CAPS, entry


def test_env_example_chains_parse_and_use_known_bedrock_profiles() -> None:
    """Copying .env.example to .env must give a server that starts (no placeholders) and whose
    Bedrock entries all have a verified capability row."""
    from pathlib import Path

    from app.config import parse_chain

    env = Path(__file__).resolve().parent.parent / ".env.example"
    chains = {
        k: v
        for k, _, v in (line.partition("=") for line in env.read_text().splitlines())
        if k.endswith("_CHAIN")
    }
    assert set(chains) == {"PLANNER_CHAIN", "SUMMARIZER_CHAIN", "JUDGE_CHAIN"}
    for name, spec in chains.items():
        bedrock = [e for e in parse_chain(spec) if e.provider == "bedrock"]
        assert bedrock, name
        assert all(caps_for(e.model) is not DEFAULT_CAPS for e in bedrock), name
    assert chains["PLANNER_CHAIN"].endswith(SONNET_46)
    assert chains["JUDGE_CHAIN"].endswith(HAIKU_45)
