"""Mercury chat adapter against recorded live responses, via httpx.MockTransport (no network)."""

from __future__ import annotations

import json
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.contracts.llm import (
    LLMError,
    LLMErrorKind,
    LLMRequest,
    Message,
    ReasoningPart,
    TextPart,
    ToolSpec,
)
from app.llm.mercury import MercuryProvider, parse_usage
from app.llm.pricing import cost

LIVE = Path(__file__).resolve().parent / "fixtures" / "live"
LIST_PODS = ToolSpec(
    name="list_pods",
    description="List pods in a namespace",
    json_schema={"type": "object", "properties": {"ns": {"type": "string"}}, "required": ["ns"]},
)


def live(name: str) -> dict[str, Any]:
    return json.loads((LIVE / name).read_text())


def request(**kw: Any) -> LLMRequest:
    base: dict[str, Any] = {
        "role": "planner",
        "system": "",
        "messages": [Message(role="user", parts=[TextPart(text="List pods in namespace demo")])],
        "tools": [LIST_PODS],
        "call_id_prefix": "tc_run_X_1",
    }
    base.update(kw)
    return LLMRequest(**base)


def provider(
    handler: Callable[[httpx.Request], httpx.Response], **kw: Any
) -> tuple[MercuryProvider, list[dict[str, Any]]]:
    sent: list[dict[str, Any]] = []

    def wrapped(req: httpx.Request) -> httpx.Response:
        sent.append({"url": str(req.url), "body": json.loads(req.content), "headers": req.headers})
        return handler(req)

    client = httpx.AsyncClient(transport=httpx.MockTransport(wrapped))
    kw.setdefault("api_key", "test-key")
    return MercuryProvider(client=client, **kw), sent


def respond(status: int, body: dict[str, Any], headers: dict[str, str] | None = None):
    return lambda _req: httpx.Response(status, json=body, headers=headers)


async def test_tool_call_fixture_parses() -> None:
    fx = live("mercury_chat_tool_call.json")
    p, sent = provider(respond(200, fx["response"]), effort="medium")
    resp = await p.complete(request())

    body = sent[0]["body"]
    assert sent[0]["url"] == "https://api.inceptionlabs.ai/v1/chat/completions"
    assert sent[0]["headers"]["authorization"] == "Bearer test-key"
    assert body["messages"] == fx["request"]["messages"]
    assert body["tools"] == fx["request"]["tools"]
    assert body["reasoning_effort"] == "medium"
    assert "temperature" not in body and "top_p" not in body

    assert resp.stop_reason == "tool_use"
    assert [c.id for c in resp.tool_calls] == ["tc_run_X_1_0"]
    assert resp.tool_calls[0].args == {"ns": "demo"}
    assert isinstance(resp.parts[0], ReasoningPart)
    assert resp.parts[0].provider == "mercury"
    assert resp.usage.input_tokens == 266 and resp.usage.cached_tokens == 1
    assert resp.usage.reasoning_tokens == 23 and resp.usage.output_tokens == 66
    assert resp.request_id == fx["response"]["id"]
    assert resp.cost_usd == pytest.approx(cost(resp.usage, "mercury-3"))
    assert resp.cost_usd > 0


async def test_followup_fixture_matches_our_request_shape() -> None:
    """Our translation of the history reproduces the body Mercury accepted live."""
    from app.contracts.llm import ToolCallPart, ToolResultPart

    fx = live("mercury_chat_tool_result_followup.json")
    p, sent = provider(respond(200, fx["response"]))
    history = [
        Message(role="user", parts=[TextPart(text="List pods in namespace demo")]),
        Message(
            role="assistant",
            parts=[
                ReasoningPart(
                    provider="mercury", model="mercury-3", data={"reasoning_details": []}
                ),
                ToolCallPart(id="tc_run_X_1_0", name="list_pods", args={"ns": "demo"}),
            ],
        ),
        Message(
            role="tool",
            parts=[
                ToolResultPart(
                    call_id="tc_run_X_1_0",
                    content=fx["request"]["messages"][2]["content"],
                )
            ],
        ),
    ]
    resp = await p.complete(request(messages=history, effort="medium"))
    assert sent[0]["body"]["messages"] == fx["request"]["messages"]
    assert resp.stop_reason == "end_turn"
    assert resp.text and resp.text.startswith("Here are the pods")
    assert resp.tool_calls == []


async def test_effort_entry_overrides_request_and_default_is_explicit() -> None:
    fx = live("mercury_chat_tool_call.json")
    p, sent = provider(respond(200, fx["response"]), effort="instant")
    await p.complete(request(effort="high"))
    assert sent[0]["body"]["reasoning_effort"] == "instant"
    p2, sent2 = provider(respond(200, fx["response"]))
    await p2.complete(request())
    assert sent2[0]["body"]["reasoning_effort"] == "medium"
    await p2.complete(request(effort="low"))
    assert sent2[1]["body"]["reasoning_effort"] == "low"


def test_mercury_usage_both_shapes() -> None:
    nested = live("mercury_chat_long_tool_call_id.json")["response"]["usage"]
    u = parse_usage(nested)
    assert (u.input_tokens, u.output_tokens, u.cached_tokens, u.reasoning_tokens) == (
        374,
        198,
        186,
        24,
    )
    top_level = {
        "prompt_tokens": 374,
        "completion_tokens": 198,
        "total_tokens": 572,
        "cached_input_tokens": 186,
        "reasoning_tokens": 24,
    }
    assert parse_usage(top_level) == u
    assert parse_usage(None).input_tokens == 0


async def test_401_fixture_is_dead() -> None:
    fx = live("mercury_chat_401.json")
    p, _ = provider(respond(401, fx["response"]))
    with pytest.raises(LLMError) as ei:
        await p.complete(request())
    assert ei.value.kind is LLMErrorKind.DEAD
    assert ei.value.status == 401
    assert "test-key" not in ei.value.message
    assert "invalid_api_key" in ei.value.message


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (402, LLMErrorKind.DEAD),
        (403, LLMErrorKind.DEAD),
        (404, LLMErrorKind.DEAD),
        (400, LLMErrorKind.BAD_REQUEST),
        (422, LLMErrorKind.BAD_REQUEST),
        (429, LLMErrorKind.RETRYABLE),
        (500, LLMErrorKind.RETRYABLE),
        (503, LLMErrorKind.RETRYABLE),
    ],
)
async def test_status_classification(status: int, kind: LLMErrorKind) -> None:
    p, _ = provider(respond(status, {"error": {"type": "x", "message": "y"}}))
    with pytest.raises(LLMError) as ei:
        await p.complete(request())
    assert ei.value.kind is kind


async def test_retry_after_is_honoured() -> None:
    p, _ = provider(respond(429, {"error": {"type": "rate_limit"}}, {"Retry-After": "7"}))
    with pytest.raises(LLMError) as ei:
        await p.complete(request())
    assert ei.value.retry_after_s == 7.0


async def test_transport_errors() -> None:
    def timeout(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=req)

    def dns(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns", request=req) from socket.gaierror(-2, "Name unknown")

    def reset(req: httpx.Request) -> httpx.Response:
        raise httpx.RemoteProtocolError("reset", request=req)

    for handler, kind in ((timeout, "retryable"), (dns, "dead"), (reset, "retryable")):
        p, _ = provider(handler)
        with pytest.raises(LLMError) as ei:
            await p.complete(request())
        assert ei.value.kind.value == kind


async def test_no_key_is_dead_without_a_request() -> None:
    p, sent = provider(respond(200, {}), api_key=None)
    with pytest.raises(LLMError) as ei:
        await p.complete(request())
    assert ei.value.kind is LLMErrorKind.DEAD
    assert sent == []


async def test_bad_arguments_json_is_invalid_output() -> None:
    fx = live("mercury_chat_tool_call.json")["response"]
    fx["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = '{"ns": '
    p, _ = provider(respond(200, fx))
    with pytest.raises(LLMError) as ei:
        await p.complete(request())
    assert ei.value.kind is LLMErrorKind.INVALID_OUTPUT
    assert '{"ns": ' in ei.value.message


async def test_required_without_tool_call_is_invalid_output() -> None:
    fx = live("mercury_chat_tool_result_followup.json")["response"]
    p, sent = provider(respond(200, fx))
    with pytest.raises(LLMError) as ei:
        await p.complete(request(tool_choice="required"))
    assert ei.value.kind is LLMErrorKind.INVALID_OUTPUT
    assert sent[0]["body"]["tool_choice"] == "required"
