"""Lightweight tool-argument validation (no jsonschema dependency)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel, Field

from app.contracts.llm import (
    LLMError,
    LLMRequest,
    LLMResponse,
    Message,
    TextPart,
    ToolCallPart,
    ToolSpec,
    Usage,
)
from app.llm.validate import check, validate_response


class Target(BaseModel):
    namespace: str
    name: str


class ScaleArgs(BaseModel):
    target: Target
    replicas: int = Field(ge=0)
    reason: str | None = None
    mode: str = Field(default="safe", json_schema_extra={"enum": ["safe", "fast"]})


SCHEMA = ScaleArgs.model_json_schema()


def errors(value: Any, schema: dict[str, Any] = SCHEMA) -> list[str]:
    return check(value, schema, schema)


def test_pydantic_schema_accepts_valid_args() -> None:
    assert errors({"target": {"namespace": "demo", "name": "api"}, "replicas": 2}) == []
    assert errors({"target": {"namespace": "d", "name": "a"}, "replicas": 2.0}) == []
    assert errors({"target": {"namespace": "d", "name": "a"}, "replicas": 1, "reason": None}) == []


def test_missing_required_and_wrong_types() -> None:
    problems = errors({"replicas": "two"})
    assert any("missing required field 'target'" in p for p in problems)
    assert any("replicas" in p and "expected integer" in p for p in problems)
    assert errors({"target": {"namespace": "d"}, "replicas": 1}) == [
        "target: missing required field 'name'"
    ]
    assert errors({"target": {"namespace": "d", "name": "a"}, "replicas": True})


def test_enum_any_of_and_additional_properties() -> None:
    assert errors({"target": {"namespace": "d", "name": "a"}, "replicas": 1, "mode": "yolo"}) == [
        "mode: must be one of ['safe', 'fast']"
    ]
    assert errors({"target": {"namespace": "d", "name": "a"}, "replicas": 1, "reason": 3})
    closed = {
        "type": "object",
        "properties": {"a": {"type": "string"}},
        "additionalProperties": False,
    }
    assert errors({"a": "x", "b": 1}, closed) == ["arguments: unexpected field 'b'"]
    arr = {"type": "array", "items": {"type": "string"}}
    assert errors(["a", 1], arr) == ["[1]: expected string, got int"]


def _resp(calls: list[ToolCallPart]) -> LLMResponse:
    return LLMResponse(
        tool_calls=calls,
        stop_reason="tool_use",
        usage=Usage(),
        provider="p",
        model="m",
        latency_ms=0,
        cost_usd=0.0,
    )


def test_validate_response() -> None:
    req = LLMRequest(
        role="planner",
        system="s",
        messages=[Message(role="user", parts=[TextPart(text="x")])],
        tools=[ToolSpec(name="scale", description="d", json_schema=SCHEMA)],
    )
    good = ToolCallPart(
        id="a_0", name="scale", args={"target": {"namespace": "d", "name": "a"}, "replicas": 1}
    )
    validate_response(_resp([good]), req)
    validate_response(_resp([ToolCallPart(id="a_1", name="rm_rf", args={"x": 1})]), req)
    with pytest.raises(LLMError) as ei:
        validate_response(_resp([ToolCallPart(id="a_2", name="scale", args={})]), req)
    assert ei.value.kind.value == "invalid_output"
    assert "scale: arguments: missing required field 'target'" in ei.value.message
