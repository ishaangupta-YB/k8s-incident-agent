"""Canonical messages <-> OpenAI chat (Mercury) and Anthropic messages (Bedrock Claude).

Pure functions, no I/O. The mapping follows ``docs/reference/llm-contracts.md`` ("Adapter
mapping"). Our tool call IDs go out unchanged; incoming provider IDs become
``f"{call_id_prefix}_{n}"`` in emission order.

ReasoningPart rules (ADR-013): Mercury ``reasoning_details`` are kept but never sent back
(NEEDS_INPUT D3). Anthropic ``thinking`` / ``redacted_thinking`` blocks are sent back unchanged
and in place, but only to the same provider and model; every other adapter skips them.

The ``from_*_messages`` functions invert the request direction. The adapters do not need them;
they exist for tests, recordings and debugging.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Sequence
from typing import Any

from app.contracts.llm import (
    AssistantPart,
    LLMError,
    LLMErrorKind,
    Message,
    Part,
    ReasoningPart,
    StopReason,
    TextPart,
    ToolCallPart,
    ToolResultPart,
    ToolSpec,
)

MERCURY = "mercury"
BEDROCK = "bedrock"

ERROR_MARKER = "[tool error] "
"""OpenAI ``role: tool`` messages have no error flag, so an error result is sent with this
prefix. ``from_openai_messages`` strips it again."""

EPHEMERAL = {"type": "ephemeral"}
_RAW_LIMIT = 2000


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def split_parts(parts: Sequence[AssistantPart]) -> tuple[str | None, list[ToolCallPart]]:
    """Return ``(text, tool_calls)`` as ``LLMResponse`` expects them for ``parts``."""
    text = "".join(p.text for p in parts if isinstance(p, TextPart))
    calls = [p for p in parts if isinstance(p, ToolCallPart)]
    return (text or None), calls


def _invalid(provider: str, message: str) -> LLMError:
    return LLMError(LLMErrorKind.INVALID_OUTPUT, message, provider=provider)


def parse_args(name: str, raw: Any, *, provider: str) -> dict[str, Any]:
    """Parse a tool call's ``arguments`` JSON string into a dict, or raise INVALID_OUTPUT.

    The error message carries the raw text (truncated) so the chain's repair prompt can show
    the model what it sent.
    """
    if isinstance(raw, dict):
        return raw
    if raw is None or raw == "":
        return {}
    if not isinstance(raw, str):
        raise _invalid(provider, f"tool call {name!r}: arguments must be a JSON object string")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise _invalid(
            provider,
            f"tool call {name!r}: arguments are not valid JSON ({exc.msg} at char {exc.pos}). "
            f"Raw arguments: {raw[:_RAW_LIMIT]}",
        ) from exc
    if not isinstance(value, dict):
        raise _invalid(
            provider,
            f"tool call {name!r}: arguments must be a JSON object, got "
            f"{type(value).__name__}. Raw arguments: {raw[:_RAW_LIMIT]}",
        )
    return value


# ---------------------------------------------------------------------------
# OpenAI chat (Mercury)
# ---------------------------------------------------------------------------


def to_openai_tools(tools: Sequence[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.json_schema,
            },
        }
        for t in tools
    ]


def to_openai_messages(system: str, messages: Sequence[Message]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if system:
        out.append({"role": "system", "content": system})
    for m in messages:
        if m.role == "user":
            out.append({"role": "user", "content": "".join(_texts(m.parts))})
        elif m.role == "assistant":
            text = "".join(_texts(m.parts))
            calls = [p for p in m.parts if isinstance(p, ToolCallPart)]
            if not text and not calls:
                continue  # reasoning-only turn: nothing to send
            msg: dict[str, Any] = {"role": "assistant", "content": text or None}
            if calls:
                msg["tool_calls"] = [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {"name": c.name, "arguments": json.dumps(c.args)},
                    }
                    for c in calls
                ]
            out.append(msg)
        else:
            for p in m.parts:
                assert isinstance(p, ToolResultPart)
                content = ERROR_MARKER + p.content if p.is_error else p.content
                out.append({"role": "tool", "tool_call_id": p.call_id, "content": content})
    return out


def parts_from_openai(
    message: dict[str, Any], call_id_prefix: str, *, model: str, provider: str = MERCURY
) -> list[AssistantPart]:
    """Parse an OpenAI chat assistant message into ordered canonical parts.

    Order: reasoning (if any), text (if any), tool calls in emission order.
    """
    parts: list[AssistantPart] = []
    details = message.get("reasoning_details")
    if details:
        parts.append(
            ReasoningPart(provider=MERCURY, model=model, data={"reasoning_details": details})
        )
    content = message.get("content")
    if isinstance(content, str) and content:
        parts.append(TextPart(text=content))
    for n, call in enumerate(message.get("tool_calls") or []):
        fn = call.get("function") or {}
        name = str(fn.get("name") or "")
        if not name:
            raise _invalid(provider, f"tool call #{n} has no function name")
        args = parse_args(name, fn.get("arguments"), provider=provider)
        parts.append(ToolCallPart(id=f"{call_id_prefix}_{n}", name=name, args=args))
    return parts


def from_openai_messages(messages: Sequence[dict[str, Any]]) -> tuple[str, list[Message]]:
    """Inverse of :func:`to_openai_messages` (provider IDs are kept as they are)."""
    system = ""
    out: list[Message] = []
    for m in messages:
        role = m["role"]
        if role == "system":
            system = m["content"]
        elif role == "user":
            out.append(Message(role="user", parts=[TextPart(text=m["content"])]))
        elif role == "assistant":
            parts: list[Part] = []
            if m.get("content"):
                parts.append(TextPart(text=m["content"]))
            for c in m.get("tool_calls") or []:
                fn = c["function"]
                args = parse_args(fn["name"], fn.get("arguments"), provider=MERCURY)
                parts.append(ToolCallPart(id=c["id"], name=fn["name"], args=args))
            out.append(Message(role="assistant", parts=parts))
        elif role == "tool":
            content: str = m["content"]
            is_error = content.startswith(ERROR_MARKER)
            if is_error:
                content = content[len(ERROR_MARKER) :]
            result = ToolResultPart(call_id=m["tool_call_id"], content=content, is_error=is_error)
            if out and out[-1].role == "tool":
                out[-1] = Message(role="tool", parts=[*out[-1].parts, result])
            else:
                out.append(Message(role="tool", parts=[result]))
    return system, out


_OPENAI_STOP: dict[str, StopReason] = {
    "tool_calls": "tool_use",
    "function_call": "tool_use",
    "stop": "end_turn",
    "length": "max_tokens",
    "content_filter": "content_filter",
}


def openai_stop_reason(finish_reason: str | None) -> StopReason:
    return _OPENAI_STOP.get(finish_reason or "", "other")


# ---------------------------------------------------------------------------
# Anthropic messages (Bedrock Claude)
# ---------------------------------------------------------------------------


def anthropic_system(system: str) -> list[dict[str, Any]]:
    """System prompt as one cached text block. Empty text blocks are rejected, so none."""
    if not system:
        return []
    return [{"type": "text", "text": system, "cache_control": dict(EPHEMERAL)}]


def to_anthropic_tools(
    tools: Sequence[ToolSpec], *, strict: Collection[str] = ()
) -> list[dict[str, Any]]:
    """Tools with an explicit cache point on the last one (no top-level cache_control on
    ``bedrock-runtime``). ``strict`` names tools sent with ``strict: true``."""
    out: list[dict[str, Any]] = []
    for t in tools:
        tool: dict[str, Any] = {
            "name": t.name,
            "description": t.description,
            "input_schema": t.json_schema,
        }
        if t.name in strict:
            tool["strict"] = True
        out.append(tool)
    if out:
        out[-1]["cache_control"] = dict(EPHEMERAL)
    return out


def _texts(parts: Sequence[Part]) -> list[str]:
    return [p.text for p in parts if isinstance(p, TextPart)]


def _anthropic_blocks(m: Message, provider: str, model: str) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for p in m.parts:
        if isinstance(p, TextPart):
            if p.text:
                blocks.append({"type": "text", "text": p.text})
        elif isinstance(p, ToolCallPart):
            blocks.append({"type": "tool_use", "id": p.id, "name": p.name, "input": p.args})
        elif isinstance(p, ToolResultPart):
            blocks.append(
                {
                    "type": "tool_result",
                    "tool_use_id": p.call_id,
                    "content": p.content,
                    "is_error": p.is_error,
                }
            )
        elif p.provider == provider and p.model == model:
            blocks.append(dict(p.data))
    return blocks


def to_anthropic_messages(
    messages: Sequence[Message], *, provider: str = BEDROCK, model: str
) -> list[dict[str, Any]]:
    """Canonical history to Anthropic messages.

    ``tool`` messages become user turns. Consecutive same-role turns are merged (strict
    alternation), so tool results sit in the user turn right after the assistant turn that
    made the calls, followed by any operator text. Turns left empty after skipping foreign
    reasoning are dropped before merging.
    """
    out: list[dict[str, Any]] = []
    for m in messages:
        role = "assistant" if m.role == "assistant" else "user"
        blocks = _anthropic_blocks(m, provider, model)
        if not blocks:
            continue
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": blocks})
    return out


def has_reasoning(messages: Sequence[dict[str, Any]]) -> bool:
    return any(
        b.get("type") in ("thinking", "redacted_thinking") for m in messages for b in m["content"]
    )


def strip_reasoning(messages: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop every thinking block (used after a history-mismatch 400)."""
    out: list[dict[str, Any]] = []
    for m in messages:
        blocks = [b for b in m["content"] if b.get("type") not in ("thinking", "redacted_thinking")]
        if not blocks:
            continue
        if out and out[-1]["role"] == m["role"]:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": m["role"], "content": blocks})
    return out


def parts_from_anthropic(
    content: Sequence[dict[str, Any]],
    call_id_prefix: str,
    *,
    provider: str = BEDROCK,
    model: str,
) -> list[AssistantPart]:
    """Parse Anthropic response content blocks into canonical parts, in provider order."""
    parts: list[AssistantPart] = []
    n = 0
    for block in content:
        kind = block.get("type")
        if kind == "text":
            if block.get("text"):
                parts.append(TextPart(text=block["text"]))
        elif kind == "tool_use":
            name = str(block.get("name") or "")
            args = parse_args(name, block.get("input"), provider=provider)
            parts.append(ToolCallPart(id=f"{call_id_prefix}_{n}", name=name, args=args))
            n += 1
        elif kind in ("thinking", "redacted_thinking"):
            parts.append(ReasoningPart(provider=provider, model=model, data=dict(block)))
    return parts


def from_anthropic_messages(
    messages: Sequence[dict[str, Any]], *, provider: str = BEDROCK, model: str
) -> list[Message]:
    """Inverse of :func:`to_anthropic_messages`. A user turn splits into a ``tool`` message
    and a ``user`` message per run of same-kind blocks."""
    out: list[Message] = []
    for m in messages:
        if m["role"] == "assistant":
            parts: list[Part] = []
            for b in m["content"]:
                if b["type"] == "text":
                    parts.append(TextPart(text=b["text"]))
                elif b["type"] == "tool_use":
                    parts.append(ToolCallPart(id=b["id"], name=b["name"], args=b["input"]))
                elif b["type"] in ("thinking", "redacted_thinking"):
                    parts.append(ReasoningPart(provider=provider, model=model, data=dict(b)))
            out.append(Message(role="assistant", parts=parts))
            continue
        for b in m["content"]:
            if b["type"] == "tool_result":
                role, part = (
                    "tool",
                    ToolResultPart(
                        call_id=b["tool_use_id"],
                        content=b["content"],
                        is_error=bool(b.get("is_error", False)),
                    ),
                )
            else:
                role, part = "user", TextPart(text=b["text"])
            if out and out[-1].role == role:
                out[-1] = Message(role=role, parts=[*out[-1].parts, part])
            else:
                out.append(Message(role=role, parts=[part]))
    return out


_ANTHROPIC_STOP: dict[str, StopReason] = {
    "end_turn": "end_turn",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "model_context_window_exceeded": "max_tokens",
    "stop_sequence": "stop_sequence",
    "refusal": "refusal",
}


def anthropic_stop_reason(stop_reason: str | None) -> StopReason:
    return _ANTHROPIC_STOP.get(stop_reason or "", "other")
