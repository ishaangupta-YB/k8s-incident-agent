"""Bedrock Claude adapter with a stubbed client (no AWS, no network)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import anthropic
import httpx
import httpx2
import pytest

from app.contracts.llm import (
    LLMError,
    LLMErrorKind,
    LLMRequest,
    Message,
    ReasoningPart,
    TextPart,
    ToolResultPart,
    ToolSpec,
)
from app.llm.bedrock import BedrockProvider, classify_exception, parse_usage
from app.llm.mercury import MercuryProvider
from app.llm.pricing import cost

SONNET = "global.anthropic.claude-sonnet-5-5"
LIVE = Path(__file__).resolve().parent / "fixtures" / "live"
TOOLS = [
    ToolSpec(
        name="list_pods",
        description="List pods",
        json_schema={"type": "object", "properties": {"ns": {"type": "string"}}},
    ),
    ToolSpec(
        name="get_logs",
        description="Get logs",
        json_schema={"type": "object", "properties": {"pod": {"type": "string"}}},
    ),
]
THINKING = {"type": "thinking", "thinking": "", "signature": "EqQBCkgIBhABGAIiQ"}


class StubMessages:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(copy.deepcopy(kwargs))
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class StubClient:
    def __init__(self, responses: list[Any]) -> None:
        self.messages = StubMessages(responses)


def message(content: list[dict[str, Any]], stop: str = "tool_use", **extra: Any) -> dict[str, Any]:
    return {
        "id": "msg_01",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-5",
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {
            "input_tokens": 100,
            "output_tokens": 40,
            "cache_read_input_tokens": 1000,
            "cache_creation_input_tokens": 200,
            "output_tokens_details": {"thinking_tokens": 12},
        },
        **extra,
    }


def api_error(status: int, headers: dict[str, str] | None = None) -> anthropic.APIStatusError:
    req = httpx2.Request("POST", "https://bedrock-runtime.us-east-1.amazonaws.com/model/x/invoke")
    resp = httpx2.Response(status, request=req, headers=headers or {})
    cls = {
        400: anthropic.BadRequestError,
        401: anthropic.AuthenticationError,
        403: anthropic.PermissionDeniedError,
        404: anthropic.NotFoundError,
        429: anthropic.RateLimitError,
        500: anthropic.InternalServerError,
        529: anthropic.OverloadedError,
    }[status]
    return cls(f"status {status}", response=resp, body=None)


def req(messages: list[Message] | None = None, **kw: Any) -> LLMRequest:
    return LLMRequest(
        role="planner",
        system="You are the planner.",
        messages=messages or [Message(role="user", parts=[TextPart(text="go")])],
        tools=TOOLS,
        call_id_prefix=kw.pop("call_id_prefix", "tc_r_2"),
        **kw,
    )


def bedrock(responses: list[Any], **kw: Any) -> tuple[BedrockProvider, StubMessages]:
    client = StubClient(responses)
    return BedrockProvider(model=SONNET, client=client, **kw), client.messages


async def test_request_shape_and_response_parts() -> None:
    content = [
        THINKING,
        {"type": "text", "text": "Checking."},
        {"type": "tool_use", "id": "toolu_A", "name": "list_pods", "input": {"ns": "demo"}},
        {"type": "tool_use", "id": "toolu_B", "name": "get_logs", "input": {"pod": "api"}},
    ]
    p, stub = bedrock([message(content)])
    resp = await p.complete(req(effort="instant", tool_choice="required"))

    sent = stub.calls[0]
    assert sent["model"] == SONNET
    assert sent["system"] == [
        {"type": "text", "text": "You are the planner.", "cache_control": {"type": "ephemeral"}}
    ]
    assert sent["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in sent["tools"][0]
    assert sent["tool_choice"] == {"type": "auto"}
    assert sent["output_config"] == {"effort": "low"}
    for banned in ("temperature", "top_p", "top_k", "thinking", "cache_control"):
        assert banned not in sent

    assert resp.parts[0] == ReasoningPart(provider="bedrock", model=SONNET, data=THINKING)
    assert [c.id for c in resp.tool_calls] == ["tc_r_2_0", "tc_r_2_1"]
    assert resp.text == "Checking."
    assert resp.stop_reason == "tool_use"
    assert resp.usage.input_tokens == 1300
    assert resp.usage.cached_tokens == 1000
    assert resp.usage.cache_write_tokens == 200
    assert resp.usage.reasoning_tokens == 12
    assert resp.cost_usd == pytest.approx(cost(resp.usage, SONNET))
    assert resp.request_id == "msg_01"


async def test_effort_defaults_and_entry_override() -> None:
    p, stub = bedrock([message([{"type": "text", "text": "a"}], "end_turn")] * 2, effort="high")
    await p.complete(req(effort="low"))
    assert stub.calls[0]["output_config"] == {"effort": "high"}
    p2, stub2 = bedrock([message([{"type": "text", "text": "a"}], "end_turn")])
    await p2.complete(req())
    assert stub2.calls[0]["output_config"] == {"effort": "medium"}


async def test_required_without_tool_call_is_invalid_output() -> None:
    p, _ = bedrock([message([{"type": "text", "text": "no tools"}], "end_turn")])
    with pytest.raises(LLMError) as ei:
        await p.complete(req(tool_choice="required"))
    assert ei.value.kind is LLMErrorKind.INVALID_OUTPUT


async def test_refusal_is_bad_request() -> None:
    p, _ = bedrock([message([], "refusal", stop_details={"type": "refusal", "category": "cyber"})])
    with pytest.raises(LLMError) as ei:
        await p.complete(req())
    assert ei.value.kind is LLMErrorKind.BAD_REQUEST
    assert "cyber" in ei.value.message


async def test_400_with_reasoning_strips_and_retries_once() -> None:
    history = [
        Message(role="user", parts=[TextPart(text="go")]),
        Message(
            role="assistant",
            parts=[
                ReasoningPart(provider="bedrock", model=SONNET, data=THINKING),
                TextPart(text="ok"),
            ],
        ),
        Message(role="user", parts=[TextPart(text="continue")]),
    ]
    p, stub = bedrock([api_error(400), message([{"type": "text", "text": "done"}], "end_turn")])
    resp = await p.complete(req(history))
    assert resp.text == "done"
    assert stub.calls[0]["messages"][1]["content"][0] == THINKING
    assert all(b["type"] != "thinking" for m in stub.calls[1]["messages"] for b in m["content"])

    p2, stub2 = bedrock([api_error(400), api_error(400)])
    with pytest.raises(LLMError) as ei:
        await p2.complete(req(history))
    assert ei.value.kind is LLMErrorKind.BAD_REQUEST
    assert len(stub2.calls) == 2

    p3, stub3 = bedrock([api_error(400)])
    with pytest.raises(LLMError):
        await p3.complete(req())
    assert len(stub3.calls) == 1  # nothing to strip: no retry


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (400, "bad_request"),
        (401, "dead"),
        (403, "dead"),
        (404, "dead"),
        (429, "retryable"),
        (500, "retryable"),
        (529, "retryable"),
    ],
)
async def test_exception_classification(status: int, kind: str) -> None:
    p, _ = bedrock([api_error(status)])
    with pytest.raises(LLMError) as ei:
        await p.complete(req())
    assert ei.value.kind.value == kind
    assert ei.value.status == status


def test_other_exceptions() -> None:
    r = httpx2.Request("POST", "https://x")
    assert classify_exception(anthropic.APITimeoutError(r), provider="b").kind.value == "retryable"
    conn = anthropic.APIConnectionError(request=r)
    assert classify_exception(conn, provider="b").kind.value == "retryable"
    err = classify_exception(api_error(429, {"retry-after": "3"}), provider="b")
    assert err.retry_after_s == 3.0

    class NoCredentialsError(Exception):
        pass

    assert classify_exception(NoCredentialsError(), provider="b").kind.value == "dead"


def test_usage_without_cache_fields() -> None:
    u = parse_usage({"input_tokens": 5, "output_tokens": 7})
    assert (u.input_tokens, u.output_tokens, u.cached_tokens, u.cache_write_tokens) == (5, 7, 0, 0)


async def test_mercury_two_calls_then_bedrock_continues() -> None:
    """End to end over both adapters: Mercury emits two tool calls (with reasoning), one result
    is an error, Bedrock continues the same history, then Mercury takes the turn back."""
    live = json.loads((LIVE / "mercury_chat_tool_call.json").read_text())["response"]
    msg = live["choices"][0]["message"]
    msg["tool_calls"].append(
        {
            "index": 1,
            "id": "call_second",
            "type": "function",
            "function": {"name": "get_logs", "arguments": '{"pod": "api"}'},
        }
    )
    mercury_sent: list[dict[str, Any]] = []

    def handler(r: httpx.Request) -> httpx.Response:
        mercury_sent.append(json.loads(r.content))
        return httpx.Response(200, json=live)

    mercury = MercuryProvider(
        api_key="k", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    first = await mercury.complete(req(call_id_prefix="tc_run_X_1"))
    assert [c.id for c in first.tool_calls] == ["tc_run_X_1_0", "tc_run_X_1_1"]

    history = [
        Message(role="user", parts=[TextPart(text="go")]),
        Message(role="assistant", parts=list(first.parts)),
        Message(
            role="tool",
            parts=[
                ToolResultPart(call_id="tc_run_X_1_0", content="api 0/1 CrashLoopBackOff"),
                ToolResultPart(call_id="tc_run_X_1_1", content="denied by policy", is_error=True),
            ],
        ),
    ]
    p, stub = bedrock(
        [
            message(
                [
                    THINKING,
                    {"type": "tool_use", "id": "toolu_Z", "name": "list_pods", "input": {}},
                ]
            )
        ]
    )
    second = await p.complete(req(history, call_id_prefix="tc_run_X_2"))
    sent = stub.calls[0]["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    assert [b["type"] for b in sent[1]["content"]] == [
        "tool_use",
        "tool_use",
    ]  # no Mercury reasoning
    assert [b["id"] for b in sent[1]["content"]] == ["tc_run_X_1_0", "tc_run_X_1_1"]
    assert [b["tool_use_id"] for b in sent[2]["content"]] == ["tc_run_X_1_0", "tc_run_X_1_1"]
    assert sent[2]["content"][1]["is_error"] is True

    history += [
        Message(role="assistant", parts=list(second.parts)),
        Message(role="tool", parts=[ToolResultPart(call_id="tc_run_X_2_0", content="ok")]),
    ]
    await mercury.complete(req(history, call_id_prefix="tc_run_X_3"))
    back = mercury_sent[-1]["messages"]
    assert "thinking" not in json.dumps(back) and "reasoning_details" not in json.dumps(back)
    assert back[-2]["tool_calls"][0]["id"] == "tc_run_X_2_0"
    assert back[-3]["content"].startswith("[tool error] ")
