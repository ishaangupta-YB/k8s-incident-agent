"""Canonical <-> OpenAI chat and canonical <-> Anthropic messages translation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.contracts.llm import (
    LLMError,
    LLMErrorKind,
    Message,
    ReasoningPart,
    TextPart,
    ToolCallPart,
    ToolResultPart,
    ToolSpec,
)
from app.llm import translate as tr

LIVE = Path(__file__).resolve().parent / "fixtures" / "live"
PREFIX = "tc_run_01JEX3B7K2Q9V4M8N6P5R0S1T2_3"
SONNET = "global.anthropic.claude-sonnet-5-5"

TOOLS = [
    ToolSpec(
        name="list_pods",
        description="List pods in a namespace",
        json_schema={
            "type": "object",
            "properties": {"ns": {"type": "string"}},
            "required": ["ns"],
        },
    ),
    ToolSpec(
        name="get_logs",
        description="Get logs",
        json_schema={
            "type": "object",
            "properties": {"pod": {"type": "string"}, "tail": {"type": "integer"}},
            "required": ["pod"],
        },
    ),
]


def mercury_two_call_message() -> dict[str, Any]:
    """An OpenAI chat assistant message shaped like the live fixture, with two tool calls."""
    live = json.loads((LIVE / "mercury_chat_tool_call.json").read_text())
    msg = dict(live["response"]["choices"][0]["message"])
    first = msg["tool_calls"][0]
    second = {
        "index": 1,
        "id": "call_b0000000000000002",
        "type": "function",
        "function": {"name": "get_logs", "arguments": '{"pod": "api-7c6d8f9b5-x2k4p"}'},
    }
    msg["tool_calls"] = [first, second]
    msg["content"] = "Checking pods and logs."
    return msg


def history_with_mercury_turn() -> list[Message]:
    parts = tr.parts_from_openai(mercury_two_call_message(), PREFIX, model="mercury-3")
    return [
        Message(role="user", parts=[TextPart(text="Alert: api crash looping in demo")]),
        Message(role="assistant", parts=parts),
        Message(
            role="tool",
            parts=[
                ToolResultPart(call_id=f"{PREFIX}_0", content="api-7c6d8f9b5-x2k4p 0/1 CrashLoop"),
                ToolResultPart(call_id=f"{PREFIX}_1", content="denied by policy", is_error=True),
            ],
        ),
        Message(role="user", parts=[TextPart(text="Operator: focus on the api deployment")]),
    ]


def without_reasoning(
    messages: list[Message], keep: tuple[str, str] | None = None
) -> list[Message]:
    out = []
    for m in messages:
        parts = [
            p
            for p in m.parts
            if not isinstance(p, ReasoningPart) or (keep and (p.provider, p.model) == keep)
        ]
        if parts:
            out.append(Message(role=m.role, parts=parts))
    return out


def test_parts_from_openai_maps_ids_in_order_and_keeps_reasoning_first() -> None:
    parts = tr.parts_from_openai(mercury_two_call_message(), PREFIX, model="mercury-3")
    assert isinstance(parts[0], ReasoningPart)
    assert parts[0].provider == "mercury" and parts[0].model == "mercury-3"
    assert parts[0].data["reasoning_details"][0]["type"] == "reasoning.encrypted"
    assert parts[1] == TextPart(text="Checking pods and logs.")
    calls = [p for p in parts if isinstance(p, ToolCallPart)]
    assert [c.id for c in calls] == [f"{PREFIX}_0", f"{PREFIX}_1"]
    assert calls[0].args == {"ns": "demo"}
    assert calls[1].name == "get_logs"


def test_parts_from_openai_bad_json_is_invalid_output_with_raw_text() -> None:
    msg = mercury_two_call_message()
    msg["tool_calls"][1]["function"]["arguments"] = '{"pod": "api'
    with pytest.raises(LLMError) as ei:
        tr.parts_from_openai(msg, PREFIX, model="mercury-3")
    assert ei.value.kind is LLMErrorKind.INVALID_OUTPUT
    assert '{"pod": "api' in ei.value.message


def test_parts_from_openai_non_object_args_is_invalid_output() -> None:
    msg = mercury_two_call_message()
    msg["tool_calls"][0]["function"]["arguments"] = "[1, 2]"
    with pytest.raises(LLMError) as ei:
        tr.parts_from_openai(msg, PREFIX, model="mercury-3")
    assert ei.value.kind is LLMErrorKind.INVALID_OUTPUT


def test_history_roundtrip_both_adapters() -> None:
    history = history_with_mercury_turn()

    # canonical -> OpenAI -> canonical. Reasoning never goes back to Mercury (NEEDS_INPUT D3).
    oa = tr.to_openai_messages("You are the planner.", history)
    assert oa[0] == {"role": "system", "content": "You are the planner."}
    assert all("reasoning_details" not in m for m in oa)
    assistant = oa[2]
    assert [c["id"] for c in assistant["tool_calls"]] == [f"{PREFIX}_0", f"{PREFIX}_1"]
    assert json.loads(assistant["tool_calls"][0]["function"]["arguments"]) == {"ns": "demo"}
    assert [m["role"] for m in oa] == ["system", "user", "assistant", "tool", "tool", "user"]
    assert oa[3]["tool_call_id"] == f"{PREFIX}_0"
    system, back = tr.from_openai_messages(oa)
    assert system == "You are the planner."
    assert back == without_reasoning(history)

    # canonical -> Anthropic -> canonical. Mercury reasoning is skipped by the Bedrock adapter,
    # the tool results land in the user turn right after the assistant turn, merged with the
    # operator text that follows (strict alternation).
    an = tr.to_anthropic_messages(history, provider="bedrock", model=SONNET)
    assert [m["role"] for m in an] == ["user", "assistant", "user"]
    blocks = an[1]["content"]
    assert [b["type"] for b in blocks] == ["text", "tool_use", "tool_use"]
    assert [b["id"] for b in blocks[1:]] == [f"{PREFIX}_0", f"{PREFIX}_1"]
    results = an[2]["content"]
    assert [b["type"] for b in results] == ["tool_result", "tool_result", "text"]
    assert results[0]["tool_use_id"] == f"{PREFIX}_0"
    assert results[1] == {
        "type": "tool_result",
        "tool_use_id": f"{PREFIX}_1",
        "content": "denied by policy",
        "is_error": True,
    }
    assert tr.from_anthropic_messages(an, provider="bedrock", model=SONNET) == without_reasoning(
        history
    )


def test_bedrock_reasoning_roundtrips_in_place_only_for_same_model() -> None:
    thinking = {"type": "thinking", "thinking": "", "signature": "sig-abc"}
    content = [
        thinking,
        {"type": "text", "text": "Rolling back."},
        {"type": "tool_use", "id": "toolu_01", "name": "list_pods", "input": {"ns": "demo"}},
    ]
    parts = tr.parts_from_anthropic(content, "tc_r_4", provider="bedrock", model=SONNET)
    assert parts[0] == ReasoningPart(provider="bedrock", model=SONNET, data=thinking)
    assert parts[2] == ToolCallPart(id="tc_r_4_0", name="list_pods", args={"ns": "demo"})

    history = [
        *history_with_mercury_turn(),
        Message(role="assistant", parts=parts),
        Message(role="tool", parts=[ToolResultPart(call_id="tc_r_4_0", content="ok")]),
    ]
    same = tr.to_anthropic_messages(history, provider="bedrock", model=SONNET)
    assert same[3]["content"][0] == thinking  # unchanged and in place
    assert tr.from_anthropic_messages(same, provider="bedrock", model=SONNET) == without_reasoning(
        history, keep=("bedrock", SONNET)
    )

    other = tr.to_anthropic_messages(
        history, provider="bedrock", model="global.anthropic.claude-haiku-5-5"
    )
    assert all(b["type"] != "thinking" for m in other for b in m["content"])
    oa = tr.to_openai_messages("sys", history)
    assert all("thinking" not in json.dumps(m) for m in oa)


def test_anthropic_merges_consecutive_same_role_and_drops_empty_turns() -> None:
    history = [
        Message(role="user", parts=[TextPart(text="a")]),
        Message(role="user", parts=[TextPart(text="b")]),
        Message(role="assistant", parts=[ReasoningPart(provider="mercury", model="m", data={})]),
        Message(role="user", parts=[TextPart(text="c")]),
    ]
    out = tr.to_anthropic_messages(history, provider="bedrock", model=SONNET)
    assert out == [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "a"},
                {"type": "text", "text": "b"},
                {"type": "text", "text": "c"},
            ],
        }
    ]


def test_tools_and_system_cache_points() -> None:
    oa = tr.to_openai_tools(TOOLS)
    assert oa[0] == {
        "type": "function",
        "function": {
            "name": "list_pods",
            "description": "List pods in a namespace",
            "parameters": TOOLS[0].json_schema,
        },
    }
    an = tr.to_anthropic_tools(TOOLS)
    assert "cache_control" not in an[0]
    assert an[1]["cache_control"] == {"type": "ephemeral"}
    assert an[1]["input_schema"] == TOOLS[1].json_schema
    assert tr.to_anthropic_tools(TOOLS, strict={"get_logs"})[1]["strict"] is True
    assert tr.anthropic_system("sys") == [
        {"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}
    ]
    assert tr.anthropic_system("") == []


def test_stop_reason_maps() -> None:
    assert tr.openai_stop_reason("tool_calls") == "tool_use"
    assert tr.openai_stop_reason("stop") == "end_turn"
    assert tr.openai_stop_reason("length") == "max_tokens"
    assert tr.openai_stop_reason("content_filter") == "content_filter"
    assert tr.openai_stop_reason(None) == "other"
    assert tr.anthropic_stop_reason("refusal") == "refusal"
    assert tr.anthropic_stop_reason("tool_use") == "tool_use"
    assert tr.anthropic_stop_reason("model_context_window_exceeded") == "max_tokens"
    assert tr.anthropic_stop_reason("pause_turn") == "other"


def test_split_parts() -> None:
    parts = [
        ReasoningPart(provider="bedrock", model=SONNET, data={"type": "thinking"}),
        TextPart(text="a"),
        ToolCallPart(id="x_0", name="t", args={}),
        TextPart(text="b"),
    ]
    text, calls = tr.split_parts(parts)
    assert text == "ab"
    assert calls == [ToolCallPart(id="x_0", name="t", args={})]
    assert tr.split_parts([]) == (None, [])
