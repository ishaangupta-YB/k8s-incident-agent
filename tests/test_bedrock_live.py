"""Adapter behaviour against real Bedrock responses (``tests/fixtures/live/bedrock_*.json``).

Recorded on 2026-12-09 by ``scripts/bedrock_check.py --record`` through the app's own
``BedrockProvider`` and ``BedrockJudge``. No network here: the recorded responses are parsed,
and the recorded follow-up requests are checked against what the adapter would rebuild.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.contracts.llm import (
    LLMRequest,
    Message,
    NoulAnswer,
    ReasoningPart,
    TextPart,
    ToolCallPart,
)
from app.judge.bedrock_judge import TOOL_NAME, BedrockJudge
from app.llm import translate as tr
from app.llm.bedrock import BedrockProvider, parse_usage
from app.llm.bedrock_models import caps_for
from app.llm.pricing import cost

LIVE = Path(__file__).resolve().parent / "fixtures" / "live"
PLANNER = ["sonnet46", "opus46", "opus45"]


def load(name: str) -> dict[str, Any]:
    return json.loads((LIVE / name).read_text())


def provider(model: str) -> BedrockProvider:
    return BedrockProvider(model=model, client=object())


def request(prefix: str) -> LLMRequest:
    return LLMRequest(
        role="planner",
        system="s",
        messages=[Message(role="user", parts=[TextPart(text="go")])],
        call_id_prefix=prefix,
    )


@pytest.mark.parametrize("slug", PLANNER)
@pytest.mark.parametrize("turn", ["tool_call", "tool_result_followup"])
def test_recorded_request_matches_the_capability_table(slug: str, turn: str) -> None:
    sent = load(f"bedrock_{slug}_{turn}.json")["request"]
    caps = caps_for(sent["model"])
    assert sent.get("thinking") == ({"type": "adaptive"} if caps.thinking == "adaptive" else None)
    assert sent["output_config"]["effort"] in caps.efforts
    assert sent["tool_choice"] == {"type": "auto"}
    assert sent["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert sent["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    for banned in ("temperature", "top_p", "top_k"):
        assert banned not in sent


@pytest.mark.parametrize("slug", PLANNER)
@pytest.mark.parametrize("turn", ["tool_call", "tool_result_followup"])
def test_recorded_response_parses_in_provider_order(slug: str, turn: str) -> None:
    fx = load(f"bedrock_{slug}_{turn}.json")
    model, data = fx["request"]["model"], fx["response"]
    resp = provider(model).parse_response(data, request("tc_run_T_1"), latency_ms=5)

    kinds = [b["type"] for b in data["content"]]
    names = {"thinking": "ReasoningPart", "text": "TextPart", "tool_use": "ToolCallPart"}
    expected = [names[b["type"]] for b in data["content"] if b["type"] != "text" or b["text"]]
    assert [type(p).__name__ for p in resp.parts] == expected
    ids = [c.id for c in resp.tool_calls]
    assert ids == [f"tc_run_T_1_{n}" for n in range(len(ids))]
    assert resp.tool_calls and resp.stop_reason == "tool_use"
    assert all(isinstance(c.args, dict) for c in resp.tool_calls)
    has_thinking = "thinking" in kinds
    assert has_thinking == (caps_for(model).thinking == "adaptive")
    usage = parse_usage(data["usage"])
    assert resp.usage == usage and usage.cached_tokens > 0  # system + tools were cached
    assert resp.cost_usd == pytest.approx(cost(usage, model)) and resp.cost_usd > 0


@pytest.mark.parametrize("slug", PLANNER)
def test_followup_resends_turn_one_unchanged_with_our_ids(slug: str) -> None:
    first = load(f"bedrock_{slug}_tool_call.json")
    second = load(f"bedrock_{slug}_tool_result_followup.json")["request"]
    model = first["request"]["model"]
    parts = tr.parts_from_anthropic(
        first["response"]["content"], "tc_run_LIVE_1", provider=tr.BEDROCK, model=model
    )
    rebuilt = tr.to_anthropic_messages(
        [Message(role="assistant", parts=parts)], provider=tr.BEDROCK, model=model
    )[0]
    assert second["messages"][1] == rebuilt
    for block in rebuilt["content"]:
        if block["type"] == "thinking":  # signature and text exactly as Bedrock returned them
            assert block in first["response"]["content"]
    calls = [p for p in parts if isinstance(p, ToolCallPart)]
    results = [b for b in second["messages"][2]["content"] if b["type"] == "tool_result"]
    assert [b["tool_use_id"] for b in results] == [c.id for c in calls]
    assert any(isinstance(p, ReasoningPart) for p in parts) == (
        caps_for(model).thinking == "adaptive"
    )


async def test_recorded_judge_answer_maps_and_validates() -> None:
    fx = load("bedrock_haiku45_judge.json")
    sent, data = fx["request"], fx["response"]
    model = sent["model"]
    assert "output_config" not in sent and "thinking" not in sent
    assert sent["tool_choice"] == {"type": "any"}
    assert sent["tools"][0]["name"] == TOOL_NAME and sent["tools"][0]["strict"] is True

    class Replay:
        async def create(self, **kwargs: Any) -> dict[str, Any]:
            assert kwargs["tool_choice"] == {"type": "any"}
            return data

    p = BedrockProvider(model=model, client=type("C", (), {"messages": Replay()})())
    from app.agent.judging import CATEGORY_HELP, INJECTION_Q
    from app.contracts.llm import SEVERITY_LEVELS, ChoiceQ, ScoreQ

    questions = {
        "category": ChoiceQ(
            criteria={str(k): v for k, v in CATEGORY_HELP.items()},
            instructions="Which incident category best fits this alert?",
        ),
        "severity": ScoreQ(
            criteria=list(SEVERITY_LEVELS),
            instructions="How severe is the user impact of this alert?",
        ),
        "injection": INJECTION_Q,
    }
    user_text = sent["messages"][0]["content"][0]["text"]
    state = user_text.split("<data>\n", 1)[1].split("\n</data>", 1)[0]
    res = await BedrockJudge(p).decide(state, questions)
    assert res.calibrated is False and res.model == model
    assert res.answers["category"].choice in CATEGORY_HELP  # type: ignore[union-attr]
    assert res.answers["severity"].level in SEVERITY_LEVELS  # type: ignore[union-attr]
    assert isinstance(res.answers["injection"], NoulAnswer)
    assert res.answers["injection"].probability < 0.5
    assert res.cost_usd == pytest.approx(cost(parse_usage(data["usage"]), model))
