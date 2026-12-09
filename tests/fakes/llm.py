"""FakeLLM (``LLMProvider``) and FakeJudge (``Judge``)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.contracts.llm import (
    DecisionResult,
    FailoverNotice,
    LLMRequest,
    LLMResponse,
    NoulAnswer,
    Question,
    ToolCallPart,
    Usage,
)

Script = list[LLMResponse | Exception | Callable[[LLMRequest], LLMResponse]]


def call(tool: str, /, **args: Any) -> ToolCallPart:
    return ToolCallPart(id="placeholder", name=tool, args=args)


def resp(
    *calls: ToolCallPart, text: str | None = None, failovers: list[FailoverNotice] | None = None
) -> LLMResponse:
    return LLMResponse(
        text=text,
        tool_calls=list(calls),
        stop_reason="tool_use" if calls else "end_turn",
        usage=Usage(input_tokens=1000, output_tokens=100),
        provider="fake",
        model="fake-planner",
        latency_ms=5,
        cost_usd=0.001,
        failovers=failovers or [],
    )


def conclude(outcome: str = "inconclusive", **kw: Any) -> ToolCallPart:
    return call(
        "conclude",
        outcome=outcome,
        root_cause=kw.pop("root_cause", "test"),
        confidence=kw.pop("confidence", 0.5),
        **kw,
    )


class FakeLLM:
    """Pops scripted responses in order. The script list may be shared between two FakeLLMs
    to model a restart that continues the same conversation. Tool call ids are rewritten to
    ``<call_id_prefix>_<n>`` as a real adapter does."""

    name = "fake"

    def __init__(self, script: Script, *, default: LLMResponse | None = None) -> None:
        self.script = script
        self.default = default
        self.requests: list[LLMRequest] = []

    async def complete(self, req: LLMRequest) -> LLMResponse:
        self.requests.append(req)
        if not self.script:
            if self.default is None:
                raise AssertionError("FakeLLM script exhausted")
            item: Any = self.default
        else:
            item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        r: LLMResponse = item(req) if callable(item) else item
        calls = [
            c.model_copy(update={"id": f"{req.call_id_prefix}_{n}"})
            for n, c in enumerate(r.tool_calls)
        ]
        return r.model_copy(update={"tool_calls": calls})


class FakeJudge:
    name = "fake-judge"

    def __init__(
        self, probability: float = 0.9, *, calibrated: bool = True, error: Exception | None = None
    ) -> None:
        self.probability = probability
        self.calibrated = calibrated
        self.error = error
        self.calls: list[dict[str, Question]] = []

    async def decide(self, state: Any, questions: dict[str, Question]) -> DecisionResult:
        self.calls.append(questions)
        if self.error is not None:
            raise self.error
        return DecisionResult(
            answers={k: NoulAnswer(probability=self.probability) for k in questions},
            provider="fake-judge",
            model="fake-decide",
            calibrated=self.calibrated,
            usage=Usage(input_tokens=200),
            latency_ms=2,
            cost_usd=0.0001,
        )
