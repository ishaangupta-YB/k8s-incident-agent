"""ProviderChainImpl: retry, dead-marking, circuit breaker, repair, failover (no network)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from app.contracts.llm import (
    FailoverNotice,
    FailoverReason,
    LLMError,
    LLMErrorKind,
    LLMRequest,
    LLMResponse,
    Message,
    ProviderChain,
    ProviderChainExhausted,
    TextPart,
    ToolCallPart,
    ToolSpec,
    Usage,
)
from app.llm.chain import ProviderChainImpl

GET_LOGS = ToolSpec(
    name="get_logs",
    description="Get logs",
    json_schema={
        "type": "object",
        "properties": {"pod": {"type": "string"}, "tail": {"type": "integer"}},
        "required": ["pod"],
        "additionalProperties": False,
    },
)

Item = LLMResponse | LLMError | Callable[[LLMRequest], LLMResponse]


def ok(
    provider: str, calls: list[ToolCallPart] | None = None, text: str | None = "ok"
) -> LLMResponse:
    return LLMResponse(
        text=text,
        tool_calls=calls or [],
        stop_reason="tool_use" if calls else "end_turn",
        usage=Usage(input_tokens=10, output_tokens=5),
        provider=provider,
        model=f"{provider}-model",
        latency_ms=3,
        cost_usd=0.0,
    )


def err(
    kind: LLMErrorKind, status: int | None = None, retry_after: float | None = None
) -> LLMError:
    return LLMError(kind, f"{kind.value} failure", status=status, retry_after_s=retry_after)


class Fake:
    def __init__(self, name: str, items: list[Item], *, repeat_last: bool = False) -> None:
        self.name = name
        self.model = f"{name}-model"
        self.items = list(items)
        self.repeat_last = repeat_last
        self.requests: list[LLMRequest] = []

    async def complete(self, req: LLMRequest) -> LLMResponse:
        self.requests.append(req)
        item = self.items[0] if self.repeat_last and len(self.items) == 1 else self.items.pop(0)
        if isinstance(item, LLMError):
            raise LLMError(
                item.kind,
                item.message,
                provider=self.name,
                status=item.status,
                retry_after_s=item.retry_after_s,
            )
        if callable(item):
            return item(req)
        return item


class Env:
    """Injected clock, sleep and RNG so tests run instantly and deterministically."""

    def __init__(self) -> None:
        self.t = 1000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


def chain(env: Env, *providers: Fake, **kw: Any) -> ProviderChainImpl:
    return ProviderChainImpl(
        "planner", list(providers), sleep=env.sleep, clock=env.clock, rng=lambda: 0.5, **kw
    )


def request(**kw: Any) -> LLMRequest:
    return LLMRequest(
        role="planner",
        system="sys",
        messages=[Message(role="user", parts=[TextPart(text="go")])],
        tools=[GET_LOGS],
        call_id_prefix="tc_r_1",
        **kw,
    )


def notice(frm: str, to: str | None, reason: FailoverReason, attempt: int = 1) -> tuple:
    return (frm, to, reason, attempt)


def summary(notices: list[FailoverNotice]) -> list[tuple]:
    return [(n.from_provider, n.to_provider, n.reason, n.attempt) for n in notices]


def test_implements_protocol() -> None:
    assert isinstance(chain(Env(), Fake("a", [])), ProviderChain)


async def test_retry_then_success_without_failover() -> None:
    env = Env()
    a = Fake("mercury", [err(LLMErrorKind.RETRYABLE, 503), ok("mercury")])
    resp = await chain(env, a, Fake("bedrock", [])).complete(request())
    assert resp.provider == "mercury"
    assert resp.failovers == []
    assert len(a.requests) == 2
    assert env.sleeps == [pytest.approx(0.25)]  # full jitter: rng 0.5 * base 0.5 * 2**0


async def test_retry_then_failover() -> None:
    env = Env()
    a = Fake("mercury", [err(LLMErrorKind.RETRYABLE, 429)] * 3)
    b = Fake("bedrock", [ok("bedrock")])
    resp = await chain(env, a, b).complete(request())
    assert resp.provider == "bedrock"
    assert len(a.requests) == 3  # one call plus two retries
    assert len(env.sleeps) == 2
    assert env.sleeps[1] > env.sleeps[0]  # exponential
    assert summary(resp.failovers) == [
        notice("mercury", "bedrock", FailoverReason.RETRIES_EXHAUSTED, 3)
    ]
    assert resp.failovers[0].status_code == 429
    assert resp.failovers[0].role == "planner"


async def test_retry_after_is_honoured_and_long_waits_fail_over() -> None:
    env = Env()
    a = Fake("mercury", [err(LLMErrorKind.RETRYABLE, 429, retry_after=4.0), ok("mercury")])
    await chain(env, a, Fake("bedrock", [])).complete(request())
    assert env.sleeps == [4.0]

    env2 = Env()
    a2 = Fake("mercury", [err(LLMErrorKind.RETRYABLE, 429, retry_after=600.0)])
    resp = await chain(env2, a2, Fake("bedrock", [ok("bedrock")])).complete(request())
    assert env2.sleeps == []
    assert resp.provider == "bedrock"
    assert summary(resp.failovers) == [
        notice("mercury", "bedrock", FailoverReason.RETRIES_EXHAUSTED, 1)
    ]


async def test_dead_provider_failover() -> None:
    env = Env()
    a = Fake("mercury", [err(LLMErrorKind.DEAD, 401)])
    b = Fake("bedrock", [ok("bedrock"), ok("bedrock")])
    c = chain(env, a, b)
    resp = await c.complete(request())
    assert resp.provider == "bedrock"
    assert env.sleeps == []
    assert summary(resp.failovers) == [notice("mercury", "bedrock", FailoverReason.DEAD)]

    # Dead for the process: never called again, the switch is still reported.
    resp2 = await c.complete(request())
    assert len(a.requests) == 1
    assert summary(resp2.failovers) == [notice("mercury", "bedrock", FailoverReason.DEAD)]
    health = {h.name: h for h in c.health()}
    assert health["mercury"].state == "dead"
    assert health["mercury"].last_error and "401" not in health["mercury"].model
    assert health["bedrock"].state == "healthy"


async def test_bad_request_moves_on_once_never_loops() -> None:
    env = Env()
    a = Fake("mercury", [err(LLMErrorKind.BAD_REQUEST, 400)])
    b = Fake("bedrock", [err(LLMErrorKind.BAD_REQUEST, 400)])
    with pytest.raises(ProviderChainExhausted) as ei:
        await chain(env, a, b).complete(request())
    assert len(a.requests) == len(b.requests) == 1
    assert env.sleeps == []
    assert summary(ei.value.failovers) == [
        notice("mercury", "bedrock", FailoverReason.BAD_REQUEST),
        notice("bedrock", None, FailoverReason.BAD_REQUEST),
    ]


async def test_circuit_breaker() -> None:
    env = Env()
    a = Fake("mercury", [err(LLMErrorKind.RETRYABLE, 503)], repeat_last=True)
    b = Fake("bedrock", [ok("bedrock")], repeat_last=True)
    c = chain(env, a, b)

    await c.complete(request())  # 3 consecutive failures: circuit opens
    assert len(a.requests) == 3
    h = c.health()[0]
    assert h.state == "circuit_open"
    assert h.consecutive_failures == 3
    assert h.circuit_open_until is not None

    env.t += 30  # still open: skipped without a call
    resp = await c.complete(request())
    assert len(a.requests) == 3
    assert summary(resp.failovers) == [notice("mercury", "bedrock", FailoverReason.CIRCUIT_OPEN)]

    env.t += 31  # half-open: one probe, no retries, reopens on failure
    await c.complete(request())
    assert len(a.requests) == 4
    assert c.health()[0].state == "circuit_open"

    env.t += 61  # probe succeeds: circuit closes
    a.items = [ok("mercury")]
    resp = await c.complete(request())
    assert resp.provider == "mercury"
    assert resp.failovers == []
    assert c.health()[0].state == "healthy"
    assert c.health()[0].consecutive_failures == 0


async def test_half_open_allows_a_single_probe() -> None:
    import asyncio

    env = Env()
    gate = asyncio.Event()

    class Slow(Fake):
        async def complete(self, req: LLMRequest) -> LLMResponse:
            self.requests.append(req)
            await gate.wait()
            return ok(self.name)

    a = Slow("mercury", [])
    b = Fake("bedrock", [ok("bedrock")], repeat_last=True)
    c = chain(env, a, b)
    c._engine.slots[0].open_until = env.t - 1  # circuit due for a probe
    first = asyncio.create_task(c.complete(request()))
    await asyncio.sleep(0)
    second = await c.complete(request())
    assert second.provider == "bedrock"
    assert summary(second.failovers) == [notice("mercury", "bedrock", FailoverReason.CIRCUIT_OPEN)]
    gate.set()
    assert (await first).provider == "mercury"
    assert len(a.requests) == 1


async def test_all_providers_down_resumable() -> None:
    env = Env()
    a = Fake("mercury", [err(LLMErrorKind.RETRYABLE, 500)] * 3)
    b = Fake("bedrock", [err(LLMErrorKind.DEAD, 403)])
    with pytest.raises(ProviderChainExhausted) as ei:
        await chain(env, a, b).complete(request())
    ex = ei.value
    assert ex.retryable is True
    assert ex.role == "planner"
    assert len(ex.errors) == 4
    assert summary(ex.failovers) == [
        notice("mercury", "bedrock", FailoverReason.RETRIES_EXHAUSTED, 3),
        notice("bedrock", None, FailoverReason.DEAD),
    ]


async def test_invalid_args_repair_then_failover() -> None:
    env = Env()
    bad = ok("mercury", [ToolCallPart(id="tc_r_1_0", name="get_logs", args={"tail": "x"})], None)
    a = Fake("mercury", [bad, bad])
    good = ok("bedrock", [ToolCallPart(id="tc_r_1_0", name="get_logs", args={"pod": "api"})], None)
    b = Fake("bedrock", [good])
    req = request()
    resp = await chain(env, a, b).complete(req)

    assert resp.provider == "bedrock"
    assert len(a.requests) == 2
    repair = a.requests[1].messages[-1]
    assert repair.role == "user"
    assert "pod" in repair.parts[0].text  # the validation error is shown to the model
    assert a.requests[1].messages[:-1] == req.messages
    assert a.requests[1].system == req.system and a.requests[1].tools == req.tools
    assert b.requests == [req]  # the next provider gets the original request
    assert summary(resp.failovers) == [
        notice("mercury", "bedrock", FailoverReason.INVALID_OUTPUT, 2)
    ]
    assert env.sleeps == []


async def test_invalid_output_from_adapter_repaired_on_same_provider() -> None:
    env = Env()
    a = Fake("mercury", [err(LLMErrorKind.INVALID_OUTPUT), ok("mercury")])
    resp = await chain(env, a, Fake("bedrock", [])).complete(request())
    assert resp.provider == "mercury"
    assert resp.failovers == []
    assert "invalid_output failure" in a.requests[1].messages[-1].parts[0].text


async def test_unknown_tool_passes_through() -> None:
    env = Env()
    call = ToolCallPart(id="tc_r_1_0", name="delete_namespace", args={"ns": "prod"})
    a = Fake("mercury", [ok("mercury", [call], None)])
    resp = await chain(env, a).complete(request())
    assert resp.tool_calls == [call]


async def test_required_without_tool_call_is_invalid() -> None:
    env = Env()
    a = Fake("mercury", [ok("mercury"), ok("mercury")])
    b = Fake(
        "bedrock", [ok("bedrock", [ToolCallPart(id="x_0", name="get_logs", args={"pod": "a"})])]
    )
    resp = await chain(env, a, b).complete(request(tool_choice="required"))
    assert resp.provider == "bedrock"
    assert summary(resp.failovers) == [
        notice("mercury", "bedrock", FailoverReason.INVALID_OUTPUT, 2)
    ]


async def test_simulate_outage() -> None:
    env = Env()
    a = Fake("mercury", [ok("mercury")])
    b = Fake("bedrock", [ok("bedrock")])
    c = chain(env, a, b)
    c.simulate_outage("mercury")
    assert c.health()[0].state == "simulated_outage"
    resp = await c.complete(request())
    assert resp.provider == "bedrock"
    assert a.requests == []
    assert summary(resp.failovers) == [
        notice("mercury", "bedrock", FailoverReason.SIMULATED_OUTAGE)
    ]
    c.simulate_outage("mercury", enabled=False)
    assert (await c.complete(request())).provider == "mercury"
    with pytest.raises(ValueError):
        c.simulate_outage("nope")


async def test_unexpected_exception_is_retryable() -> None:
    env = Env()

    def boom(_req: LLMRequest) -> LLMResponse:
        raise RuntimeError("bug")

    a = Fake("mercury", [boom, ok("mercury")])
    resp = await chain(env, a).complete(request())
    assert resp.provider == "mercury"
    assert len(env.sleeps) == 1


async def test_response_failovers_are_kept_after_ours() -> None:
    env = Env()
    inner = FailoverNotice(
        role="planner", from_provider="x", to_provider="y", reason=FailoverReason.DEAD
    )
    a = Fake("mercury", [err(LLMErrorKind.DEAD)])
    b = Fake("bedrock", [ok("bedrock").model_copy(update={"failovers": [inner]})])
    resp = await chain(env, a, b).complete(request())
    assert [n.from_provider for n in resp.failovers] == ["mercury", "x"]


def test_health_lists_every_provider() -> None:
    c = chain(Env(), Fake("mercury", []), Fake("bedrock", []))
    health = c.health()
    assert [(h.name, h.model, h.role, h.state) for h in health] == [
        ("mercury", "mercury-model", "planner", "healthy"),
        ("bedrock", "bedrock-model", "planner", "healthy"),
    ]
