"""Judges: Mercury Decide (live fixtures via MockTransport), the Bedrock fallback judge (stub
provider), and the judge chain. No network."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import load_settings
from app.contracts.llm import (
    ChoiceAnswer,
    ChoiceQ,
    DecisionResult,
    ExtractAnswer,
    ExtractQ,
    FailoverReason,
    JudgeChain,
    LLMError,
    LLMErrorKind,
    LLMRequest,
    LLMResponse,
    NoulAnswer,
    NoulQ,
    ProviderChainExhausted,
    ScoreAnswer,
    ScoreQ,
    ToolCallPart,
    Usage,
)
from app.judge.bedrock_judge import TOOL_NAME, BedrockJudge, tool_schema
from app.judge.chain import JudgeChainImpl
from app.judge.decide import DecideJudge, image_data_url
from app.llm.factory import build_chain, build_judge_chain

LIVE = Path(__file__).resolve().parent / "fixtures" / "live"
LOG = (
    "Last State: Terminated Reason: OOMKilled exit code 137 after rollout v2 "
    "(ALLOC_MB=256, limit 128Mi)"
)
CATEGORIES = [
    "bad_rollout",
    "config_error",
    "dependency_down",
    "resource_exhaustion",
    "image_pull",
    "unknown",
]
TRIAGE: dict[str, Any] = {
    "cat": ChoiceQ(criteria=dict.fromkeys(CATEGORIES)),
    "sev": ScoreQ(criteria=["degraded", "partial outage", "full outage"]),
    "ok": NoulQ(instructions="Is this caused by the latest rollout?"),
}
SPANS = ExtractQ(
    criteria={
        "exit_reason": "why the container exited",
        "error_signature": "the error message or code",
    }
)


def live(name: str) -> dict[str, Any]:
    return json.loads((LIVE / name).read_text())


def decide_judge(handler: Any) -> tuple[DecideJudge, list[dict[str, Any]]]:
    sent: list[dict[str, Any]] = []

    def wrapped(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return handler(req)

    client = httpx.AsyncClient(transport=httpx.MockTransport(wrapped))
    return DecideJudge(api_key="k", client=client), sent


def by_body(req: httpx.Request) -> httpx.Response:
    """Answer each Decide call from the fixture whose questions match."""
    body = json.loads(req.content)
    for name in ("decide_choice_score_noul.json", "decide_extract_string_state.json"):
        fx = live(name)
        if set(fx["request"]["questions"]) == set(body["questions"]):
            return httpx.Response(200, json=fx["response"])
    return httpx.Response(504, json=live("decide_mixed_extract_object_state_504.json")["response"])


async def test_decide_parses_all_types() -> None:
    judge, sent = decide_judge(by_body)
    result = await judge.decide({"log": LOG}, TRIAGE)
    fx = live("decide_choice_score_noul.json")
    assert sent[0] == fx["request"]

    assert result.calibrated is True
    assert result.provider == "decide" and result.model == "mercury-decide"
    cat = result.answers["cat"]
    assert isinstance(cat, ChoiceAnswer)
    assert cat.choice == "resource_exhaustion"
    assert cat.probabilities["resource_exhaustion"] == pytest.approx(0.9673353370049252)
    assert cat.confidence == pytest.approx(0.9608024044059102)
    sev = result.answers["sev"]
    assert isinstance(sev, ScoreAnswer)
    assert sev.level == "partial outage"
    assert sev.score == pytest.approx(0.9160463985192182)
    assert set(sev.probabilities) == {"degraded", "partial outage", "full outage"}
    ok = result.answers["ok"]
    assert isinstance(ok, NoulAnswer)
    assert ok.probability == pytest.approx(0.9796676458410987)
    assert result.usage.input_tokens == 297
    assert result.cost_usd == pytest.approx(297 * 0.02 / 1e6)

    judge2, sent2 = decide_judge(by_body)
    spans = await judge2.decide(LOG, {"spans": SPANS})
    assert sent2[0] == live("decide_extract_string_state.json")["request"]
    ans = spans.answers["spans"]
    assert isinstance(ans, ExtractAnswer)
    exit_reason = ans.spans["exit_reason"][0]
    assert (exit_reason.text, exit_reason.start, exit_reason.end) == ("OOMKilled", 31, 40)
    assert LOG[exit_reason.start : exit_reason.end] == "OOMKilled"
    assert ans.not_stated["error_signature"] == pytest.approx(0.5702)


async def test_decide_sends_extract_alone_with_string_state() -> None:
    """Mixed questions on an object state become two calls; neither is the 504 shape."""
    judge, sent = decide_judge(by_body)
    questions = {**TRIAGE, "spans": SPANS.model_copy(update={"source": "log"})}
    result = await judge.decide({"log": LOG}, questions)
    assert len(sent) == 2
    assert sent[0]["state"] == {"log": LOG} and "spans" not in sent[0]["questions"]
    assert sent[1]["state"] == LOG and set(sent[1]["questions"]) == {"spans"}
    assert "source" not in sent[1]["questions"]["spans"]
    assert set(result.answers) == {"cat", "sev", "ok", "spans"}
    assert result.usage.input_tokens == 297 + 170


async def test_decide_extract_on_object_state_needs_source() -> None:
    judge, sent = decide_judge(by_body)
    with pytest.raises(LLMError) as ei:
        await judge.decide({"log": LOG}, {"spans": SPANS})
    assert ei.value.kind is LLMErrorKind.BAD_REQUEST
    assert sent == []


async def test_decide_errors_and_images() -> None:
    fx = live("decide_mixed_extract_object_state_504.json")
    judge, _ = decide_judge(lambda _r: httpx.Response(504, json=fx["response"]))
    with pytest.raises(LLMError) as ei:
        await judge.decide({"log": LOG}, TRIAGE)
    assert ei.value.kind is LLMErrorKind.RETRYABLE and "upstream_timeout" in ei.value.message

    judge2, sent = decide_judge(by_body)
    bad = {"log": LOG, "shot": {"type": "image", "url": "https://example.com/a.png"}}
    with pytest.raises(LLMError) as ei2:
        await judge2.decide(bad, TRIAGE)
    assert ei2.value.kind is LLMErrorKind.BAD_REQUEST
    assert sent == []
    good = {"log": LOG, "shot": {"type": "image", "url": image_data_url(b"\x89PNG")}}
    await judge2.decide(good, TRIAGE)
    assert len(sent) == 1

    with pytest.raises(LLMError) as ei3:
        await DecideJudge(api_key=None).decide(LOG, TRIAGE)
    assert ei3.value.kind is LLMErrorKind.DEAD


# ---------------------------------------------------------------------------
# Bedrock fallback judge
# ---------------------------------------------------------------------------


class StubLLM:
    def __init__(self, args: dict[str, Any] | None, name: str = "bedrock") -> None:
        self.name = name
        self.model = "global.anthropic.claude-haiku-5-5"
        self.args = args
        self.requests: list[LLMRequest] = []

    async def complete(self, req: LLMRequest) -> LLMResponse:
        self.requests.append(req)
        calls = (
            []
            if self.args is None
            else [ToolCallPart(id="judge_0", name=TOOL_NAME, args=self.args)]
        )
        return LLMResponse(
            tool_calls=calls,
            stop_reason="tool_use",
            usage=Usage(input_tokens=400, output_tokens=60),
            provider=self.name,
            model=self.model,
            latency_ms=12,
            cost_usd=0.00007,
        )


def haiku_answer() -> dict[str, Any]:
    return {
        "cat": {
            "choice": "resource_exhaustion",
            "probabilities": [
                {"label": "resource_exhaustion", "probability": 0.8},
                {"label": "bad_rollout", "probability": 0.2},
            ],
        },
        "sev": {
            "level": "partial outage",
            "probabilities": [
                {"label": "degraded", "probability": 0.2},
                {"label": "partial outage", "probability": 0.7},
                {"label": "full outage", "probability": 0.1},
            ],
        },
        "ok": {"probability": 0.9},
        "spans": {
            "spans": [
                {"field": "exit_reason", "text": "OOMKilled", "confidence": 0.9},
                {"field": "error_signature", "text": "exit code 137", "confidence": 0.8},
                {"field": "error_signature", "text": "segfault at 0x0", "confidence": 0.9},
            ],
            "not_stated": [
                {"field": "exit_reason", "probability": 0.05},
                {"field": "error_signature", "probability": 0.1},
            ],
        },
    }


async def test_bedrock_judge_marks_uncalibrated() -> None:
    llm = StubLLM(haiku_answer())
    judge = BedrockJudge(llm)
    questions = {**TRIAGE, "spans": SPANS.model_copy(update={"source": "log"})}
    result = await judge.decide({"log": LOG}, questions)

    assert result.calibrated is False
    assert result.provider == "bedrock"
    req = llm.requests[0]
    assert req.role == "judge"
    assert req.tool_choice == "required"  # sent as auto plus a check by the Bedrock adapter
    assert [t.name for t in req.tools] == [TOOL_NAME]
    assert req.tools[0].json_schema == tool_schema(questions)
    assert "untrusted" in req.system

    cat = result.answers["cat"]
    assert isinstance(cat, ChoiceAnswer) and cat.choice == "resource_exhaustion"
    assert cat.probabilities["image_pull"] == 0.0 and cat.confidence is None
    sev = result.answers["sev"]
    assert isinstance(sev, ScoreAnswer)
    assert sev.level == "partial outage" and sev.score == pytest.approx(0.9)
    spans = result.answers["spans"]
    assert isinstance(spans, ExtractAnswer)
    assert [(s.text, s.start, s.end) for s in spans.spans["exit_reason"]] == [("OOMKilled", 31, 40)]
    sig = spans.spans["error_signature"]
    assert [s.text for s in sig] == ["exit code 137"]  # the made-up span is dropped
    assert LOG[sig[0].start : sig[0].end] == "exit code 137"


def test_bedrock_judge_schema_is_strict_shaped() -> None:
    schema = tool_schema({**TRIAGE, "spans": SPANS})

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)
    assert "partial outage" not in schema["properties"]["sev"]["properties"]


async def test_bedrock_judge_requires_the_call_and_the_schema() -> None:
    with pytest.raises(LLMError) as ei:
        await BedrockJudge(StubLLM(None)).decide(LOG, TRIAGE)
    assert ei.value.kind is LLMErrorKind.INVALID_OUTPUT
    broken = haiku_answer()
    del broken["spans"]
    del broken["ok"]
    with pytest.raises(LLMError) as ei2:
        await BedrockJudge(StubLLM(broken)).decide(LOG, TRIAGE)
    assert ei2.value.kind is LLMErrorKind.INVALID_OUTPUT
    assert "missing required field 'ok'" in ei2.value.message


# ---------------------------------------------------------------------------
# Judge chain
# ---------------------------------------------------------------------------


async def no_sleep(_s: float) -> None:
    return None


async def test_judge_chain_fails_over_to_uncalibrated() -> None:
    fx = live("mercury_chat_401.json")
    decide, _ = decide_judge(lambda _r: httpx.Response(401, json=fx["response"]))
    triage_only = {k: v for k, v in haiku_answer().items() if k != "spans"}
    chain = JudgeChainImpl([decide, BedrockJudge(StubLLM(triage_only))], sleep=no_sleep)
    assert isinstance(chain, JudgeChain)
    result = await chain.decide(LOG, TRIAGE)
    assert result.calibrated is False
    assert [(n.from_provider, n.to_provider, n.reason) for n in result.failovers] == [
        ("decide", "bedrock", FailoverReason.DEAD)
    ]
    assert result.failovers[0].role == "judge"
    assert {h.name: h.state for h in chain.health()} == {"decide": "dead", "bedrock": "healthy"}


async def test_judge_chain_retries_invalid_once_then_exhausts() -> None:
    class Flaky:
        name = "decide"
        model = "mercury-decide"
        calls = 0

        async def decide(self, state: Any, questions: Any) -> DecisionResult:
            self.calls += 1
            raise LLMError(LLMErrorKind.INVALID_OUTPUT, "no answer for 'ok'")

    flaky = Flaky()
    chain = JudgeChainImpl([flaky, BedrockJudge(StubLLM(None))], sleep=no_sleep)
    with pytest.raises(ProviderChainExhausted) as ei:
        await chain.decide(LOG, TRIAGE)
    assert flaky.calls == 2
    assert ei.value.retryable is True
    assert [(n.from_provider, n.to_provider, n.reason) for n in ei.value.failovers] == [
        ("decide", "bedrock", FailoverReason.INVALID_OUTPUT),
        ("bedrock", None, FailoverReason.INVALID_OUTPUT),
    ]


def test_factory_builds_default_chains_without_credentials() -> None:
    settings = load_settings({})
    planner = build_chain("planner", settings)
    assert [(p.name, p.model) for p in planner.providers] == [
        ("mercury", "mercury-3"),
        ("bedrock", "global.anthropic.claude-sonnet-5-5"),
    ]
    assert build_chain("summarizer", settings).providers[0].effort == "instant"  # type: ignore[attr-defined]
    judges = build_judge_chain(settings)
    assert [j.name for j in judges.judges] == ["decide", "bedrock"]
    with pytest.raises(ValueError):
        build_chain("judge", settings)
