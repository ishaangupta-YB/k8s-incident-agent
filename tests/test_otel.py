"""P4 lane H: OTel GenAI traces as a projection of the event log (ADR-027). No network."""

from __future__ import annotations

from pathlib import Path

import httpx

from app.contracts.common import RunMode
from app.contracts.events import EventType
from app.otel import OtelExporter, build_spans, encode_run, trace_id
from app.otel_proto import STATUS_ERROR, STATUS_OK, any_value, decode
from tests.fakes.harness import make_env
from tests.fakes.llm import call, conclude, resp
from tests.fakes.policy import FakePolicy

UNDO = call("rollout_undo", ns="demo", name="api")


async def _run(tmp_path: Path):  # type: ignore[no-untyped-def]
    env = make_env(
        tmp_path,
        [resp(call("list_pods", ns="demo"), call("scale", ns="demo", name="x", replicas=1)),
         resp(UNDO), resp(conclude("resolved"))],
        policy=FakePolicy(deny_tools={"scale"}),
    )  # fmt: skip
    run_id = await env.start(RunMode.AUTONOMOUS)
    await env.executor.drive(run_id)
    return env, run_id, await env.events(run_id)


async def test_spans_mirror_the_event_log(tmp_path: Path) -> None:
    _, run_id, events = await _run(tmp_path)
    spans = build_spans(events, capture_content=True)
    root, rest = spans[0], spans[1:]
    assert root.name == "invoke_agent k8s-incident-agent" and root.parent_span_id == b""
    assert root.attributes["app.outcome"] == "resolved" and root.status_code == STATUS_OK
    assert all(s.trace_id == trace_id(run_id) and s.parent_span_id == root.span_id for s in rest)
    chats = [s for s in rest if s.name.startswith("chat ")]
    assert len(chats) == sum(e.type == EventType.LLM_CALLED for e in events)
    assert chats[0].attributes["gen_ai.usage.input_tokens"] == 1000
    assert chats[0].end_ns - chats[0].start_ns == 5 * 1_000_000  # latency_ms
    tools = {s.name: s for s in rest if s.name.startswith("execute_tool ")}
    # the denied scale never started, so it has no span; the denial is a root event
    assert set(tools) == {"execute_tool list_pods", "execute_tool rollout_undo"}
    assert tools["execute_tool rollout_undo"].status_code == STATUS_OK
    assert "input.value" in tools["execute_tool list_pods"].attributes
    names = [e.name for e in root.events]
    assert "policy.decided" in names and "verify.result" in names
    denial = next(e for e in root.events if e.attributes.get("app.decision") == "deny")
    assert denial.attributes["app.tool"] == "scale"
    # without the flag, no content is captured
    assert not any("input.value" in s.attributes for s in build_spans(events))


async def test_encoding_round_trips_through_a_wire_decoder(tmp_path: Path) -> None:
    _, run_id, events = await _run(tmp_path)
    body = encode_run(events)
    (rs,) = decode(body)  # ExportTraceServiceRequest.resource_spans
    assert rs[0] == 1
    fields = decode(rs[2])
    resource = decode(next(v for n, _, v in fields if n == 1))
    keys = {decode(kv)[0][2].decode() for _, _, kv in resource}
    assert {"service.name", "openinference.project.name"} <= keys
    scope_spans = decode(next(v for n, _, v in fields if n == 2))
    spans = [decode(v) for n, _, v in scope_spans if n == 2]
    assert len(spans) == len(build_spans(events))
    first = {n: v for n, _, v in spans[0]}
    assert first[1] == trace_id(run_id) and len(first[2]) == 8
    assert first[5] == b"invoke_agent k8s-incident-agent"
    assert first[8] >= first[7] > 1_700_000_000 * 10**9  # fixed64 unix nanos
    assert decode(any_value(-1)) == [(3, 0, 2**64 - 1)]  # int64 two's complement


async def test_failed_tool_and_failed_run_have_error_status(tmp_path: Path) -> None:
    env = make_env(tmp_path, [resp(UNDO), resp(conclude("resolved")), resp(conclude())])
    env.backend.healthy_after = set()
    run_id = await env.start(RunMode.AUTONOMOUS)
    await env.executor.drive(run_id)
    spans = build_spans(await env.events(run_id))
    assert spans[0].status_code == STATUS_ERROR and spans[0].attributes["app.outcome"]


async def test_exporter_posts_protobuf_on_run_finished(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200)

    env = make_env(tmp_path, [resp(UNDO), resp(conclude("resolved"))])
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    exporter = OtelExporter(env.store, "http://collector/v1/traces", client=client)
    env.store.add_listener(exporter.on_event)
    run_id = await env.start(RunMode.AUTONOMOUS)
    await env.executor.drive(run_id)
    await exporter.drain()
    assert len(seen) == 1
    assert seen[0].headers["content-type"] == "application/x-protobuf"
    assert seen[0].content == encode_run(await env.events(run_id))


async def test_export_failure_never_raises(tmp_path: Path) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    env, run_id, _ = await _run(tmp_path)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    exporter = OtelExporter(env.store, "http://collector/v1/traces", client=client)
    assert await exporter.export_run(run_id) is False


async def test_promotion_after_finish_re_exports_and_unfinished_runs_are_skipped(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    seen: list[httpx.Request] = []
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(200))
    )
    env, run_id, _ = await _run(tmp_path)
    exporter = OtelExporter(env.store, "http://collector/v1/traces", client=client)
    exporter.on_event(SimpleNamespace(type=EventType.MEMORY_PROMOTED, run_id=run_id))  # type: ignore[arg-type]
    await exporter.drain()
    assert len(seen) == 1  # an operator's late promotion reaches the trace
    other = await env.start()  # created, never driven: no run.finished
    assert await exporter.export_run(other) is False
    assert len(seen) == 1
