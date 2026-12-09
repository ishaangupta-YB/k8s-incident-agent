"""ScriptedLLM, RecordingLLM, ScriptedJudge and RecordingJudge (no network)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.contracts.llm import (
    DecisionResult,
    FailoverNotice,
    FailoverReason,
    LLMError,
    LLMErrorKind,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    Message,
    NoulAnswer,
    NoulQ,
    ProviderChain,
    ProviderChainExhausted,
    TextPart,
    ToolCallPart,
    Usage,
)
from app.llm.scripted import RecordingJudge, RecordingLLM, ScriptedJudge, ScriptedLLM


def req(role: str = "planner", prefix: str = "tc_run_A_1") -> LLMRequest:
    return LLMRequest(
        role=role,  # type: ignore[arg-type]
        system="s",
        messages=[Message(role="user", parts=[TextPart(text="go")])],
        call_id_prefix=prefix,
    )


def resp(text: str = "ok", calls: list[ToolCallPart] | None = None) -> LLMResponse:
    return LLMResponse(
        text=text,
        tool_calls=calls or [],
        stop_reason="tool_use" if calls else "end_turn",
        usage=Usage(input_tokens=1, output_tokens=1),
        provider="mercury",
        model="mercury-3",
        latency_ms=5,
        cost_usd=0.0001,
    )


def decision(p: float) -> DecisionResult:
    return DecisionResult(
        answers={"ok": NoulAnswer(probability=p)},
        provider="decide",
        model="mercury-decide",
        calibrated=True,
        usage=Usage(input_tokens=10),
        latency_ms=1,
        cost_usd=0.0,
    )


async def test_list_script_in_order_then_dead() -> None:
    s = ScriptedLLM([resp("a"), LLMError(LLMErrorKind.RETRYABLE, "x"), resp("b")])
    assert isinstance(s, LLMProvider) and isinstance(s, ProviderChain)
    assert (await s.complete(req())).text == "a"
    with pytest.raises(LLMError):
        await s.complete(req())
    assert (await s.complete(req("summarizer"))).text == "b"
    with pytest.raises(LLMError) as ei:
        await s.complete(req())
    assert ei.value.kind is LLMErrorKind.DEAD
    assert len(s.requests) == 4


async def test_per_role_and_callables() -> None:
    s = ScriptedLLM(
        {"planner": [resp("p0"), lambda r: resp(f"p1:{r.role}")], "summarizer": [resp("s0")]}
    )
    assert (await s.complete(req("summarizer"))).text == "s0"
    assert (await s.complete(req())).text == "p0"
    assert (await s.complete(req())).text == "p1:planner"


async def test_call_ids_remapped_to_request_prefix() -> None:
    old = [ToolCallPart(id="tc_run_OLD_1_0", name="a"), ToolCallPart(id="tc_run_OLD_1_1", name="b")]
    s = ScriptedLLM([resp("t", old)])
    out = await s.complete(req(prefix="tc_run_NEW_4"))
    assert [c.id for c in out.tool_calls] == ["tc_run_NEW_4_0", "tc_run_NEW_4_1"]


async def test_record_then_replay_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "run.jsonl"
    exhausted = ProviderChainExhausted(
        "planner",
        [LLMError(LLMErrorKind.DEAD, "401", provider="mercury", status=401)],
        [
            FailoverNotice(
                role="planner",
                from_provider="mercury",
                to_provider=None,
                reason=FailoverReason.DEAD,
            )
        ],
    )
    call = [ToolCallPart(id="tc_run_A_1_0", name="list_pods", args={"ns": "demo"})]
    live = ScriptedLLM(
        {"planner": [resp("t", call), exhausted], "summarizer": [resp("sum")]}, name="mercury"
    )
    rec = RecordingLLM(live, path)
    await rec.complete(req())
    await rec.complete(req("summarizer"))
    with pytest.raises(ProviderChainExhausted):
        await rec.complete(req())
    lines = path.read_text().splitlines()
    assert len(lines) == 3
    assert all('"hash": "sha256:' in line for line in lines)

    replay = ScriptedLLM.from_jsonl(path)
    first = await replay.complete(req(prefix="tc_run_B_1"))
    assert first.tool_calls[0].id == "tc_run_B_1_0"
    assert first.tool_calls[0].args == {"ns": "demo"}
    assert (await replay.complete(req("summarizer"))).text == "sum"
    with pytest.raises(ProviderChainExhausted) as ei:
        await replay.complete(req())
    assert ei.value.retryable and ei.value.errors[0].status == 401
    with pytest.raises(LLMError) as ei2:
        await replay.complete(req())
    assert ei2.value.kind is LLMErrorKind.DEAD


async def test_judge_script_record_replay(tmp_path: Path) -> None:
    path = tmp_path / "run.jsonl"
    q = {"ok": NoulQ(instructions="rollout?")}
    live = ScriptedJudge([decision(0.9), LLMError(LLMErrorKind.RETRYABLE, "504", status=504)])
    rec = RecordingJudge(live, path)
    assert (await rec.decide("log", q)).answers["ok"] == NoulAnswer(probability=0.9)
    with pytest.raises(LLMError):
        await rec.decide({"log": "x"}, q)

    replay = ScriptedJudge.from_jsonl(path)
    assert (await replay.decide("anything", q)).calibrated is True
    with pytest.raises(LLMError) as ei:
        await replay.decide("anything", q)
    assert ei.value.status == 504
    with pytest.raises(LLMError) as ei2:
        await replay.decide("anything", q)
    assert ei2.value.kind is LLMErrorKind.DEAD


async def test_simulate_outage_on_scripted() -> None:
    s = ScriptedLLM([resp()], name="replay")
    s.simulate_outage("replay")
    assert s.health()[0].state == "simulated_outage"
    with pytest.raises(LLMError):
        await s.complete(req())
    s.simulate_outage("replay", enabled=False)
    assert (await s.complete(req())).text == "ok"
