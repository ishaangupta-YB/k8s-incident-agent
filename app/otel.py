"""OpenTelemetry GenAI traces from the event log (SCOPE §15, PHASES P4 lane H, ADR-027). Extra.

A trace is one more projection of the ``events`` table (SCOPE §5): when a run finishes, the
exporter reads the run's events and sends one trace over OTLP/HTTP (protobuf) to Phoenix or any
OTLP collector. Nothing is instrumented inline, so tracing cannot change what a run does, and
any finished run can be exported again later (``scripts/otel_export.py``).

Spans (GenAI semantic conventions are at Development status, so ``app.*`` fills the gaps;
OpenInference attributes make Phoenix show the right span kinds):

- ``invoke_agent k8s-incident-agent``: root, ``run.created`` to ``run.finished``. Span events
  for failovers, policy denials, approvals, injection flags, loop trips, budget warnings,
  verify results and compactions.
- ``chat {model}``: one per ``llm.called`` (planner, summarizer and judge), ending at the
  event, starting ``latency_ms`` earlier. Tokens, cost, provider, role, purpose.
- ``execute_tool {tool}``: one per tool call, first ``tool.started`` to its ``tool.completed``
  or ``tool.failed``. Error status on failure. Arguments and results only with
  ``OTEL_CAPTURE_CONTENT=1`` (already redacted at the tool boundary; arguments redacted again).

Turned on by ``OTEL_ENABLED=1``; the endpoint is ``OTEL_EXPORTER_OTLP_ENDPOINT`` (default
Phoenix at ``http://127.0.0.1:6006/v1/traces``). An export failure is logged and never
affects a run.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from typing import Any

import httpx

from app.clock import parse_iso
from app.contracts.events import Event, EventType
from app.otel_proto import (
    SPAN_KIND_CLIENT,
    SPAN_KIND_INTERNAL,
    STATUS_ERROR,
    STATUS_OK,
    Span,
    SpanEvent,
    export_request,
)
from app.redact import redact_obj

log = logging.getLogger(__name__)

SERVICE = "k8s-incident-agent"
SCOPE_VERSION = "1.0.0"
MAX_CONTENT_CHARS = 4000

PROVIDER_NAMES = {"mercury": "inception", "decide": "inception", "bedrock": "aws.bedrock"}
ROOT_EVENTS = {
    EventType.LLM_FAILOVER: ("role", "from_provider", "to_provider", "reason"),
    EventType.POLICY_DECIDED: ("tool", "mode"),
    EventType.APPROVAL_REQUESTED: ("approval_id",),
    EventType.APPROVAL_DECIDED: ("approval_id", "decision", "operator"),
    EventType.INJECTION_FLAGGED: ("tool_call_id", "probability"),
    EventType.LOOP_DETECTED: ("reason", "count", "action"),
    EventType.BUDGET_WARNING: ("budget", "used", "limit"),
    EventType.VERIFY_RESULT: ("passed", "message"),
    EventType.CONTEXT_COMPACTED: ("tokens_before", "tokens_after"),
    EventType.RUN_STATUS_CHANGED: ("from_status", "to_status", "reason"),
    EventType.MEMORY_PROMOTED: ("memory_id", "promoted_by"),
}


def ns(ts: str) -> int:
    return int(parse_iso(ts).timestamp() * 1_000_000_000)


def trace_id(run_id: str) -> bytes:
    return hashlib.sha256(f"trace:{run_id}".encode()).digest()[:16]


def span_id(run_id: str, key: str) -> bytes:
    return hashlib.sha256(f"span:{run_id}:{key}".encode()).digest()[:8]


def _provider_kind(provider: str) -> str:
    return PROVIDER_NAMES.get(provider.split(":", 1)[0], provider)


def _clip(v: Any) -> str:
    text = v if isinstance(v, str) else json.dumps(v, sort_keys=True, default=str)
    return text[:MAX_CONTENT_CHARS]


def _value(v: Any) -> Any:
    if v is None or isinstance(v, bool | int | float | str):
        return v
    return getattr(v, "value", None) or json.dumps(v, default=str, sort_keys=True)


def build_spans(events: list[Event], *, capture_content: bool = False) -> list[Span]:
    """The trace of one run. Needs ``run.created``; uses the last event as the end if the run
    has not finished."""
    if not events or events[0].type != EventType.RUN_CREATED:
        return []
    run_id = events[0].run_id
    tid = trace_id(run_id)
    root_id = span_id(run_id, "root")
    created = events[0].payload
    finished = next((e for e in reversed(events) if e.type == EventType.RUN_FINISHED), None)
    end_ns = ns((finished or events[-1]).ts)
    root = Span(
        trace_id=tid,
        span_id=root_id,
        name=f"invoke_agent {SERVICE}",
        start_ns=ns(events[0].ts),
        end_ns=end_ns,
        attributes={
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": SERVICE,
            "gen_ai.agent.id": created.agent_version,
            "openinference.span.kind": "AGENT",
            "session.id": run_id,
            "app.run_id": run_id,
            "app.alert.name": created.alert.name,
            "app.alert.target": created.alert.target.key if created.alert.target else None,
            "app.mode": _value(created.mode),
            "app.backend": created.backend,
        },
    )
    spans: list[Span] = [root]
    tools: dict[str, Span] = {}
    cost = 0.0
    for e in events:
        p = e.payload
        if e.type == EventType.LLM_CALLED:
            cost += p.cost_usd
            end = ns(e.ts)
            attrs: dict[str, Any] = {
                "gen_ai.operation.name": "chat",
                "gen_ai.provider.name": _provider_kind(p.provider),
                "gen_ai.request.model": p.model,
                "gen_ai.response.model": p.model,
                "gen_ai.usage.input_tokens": p.usage.input_tokens,
                "gen_ai.usage.output_tokens": p.usage.output_tokens,
                "openinference.span.kind": "LLM",
                "llm.model_name": p.model,
                "llm.token_count.prompt": p.usage.input_tokens,
                "llm.token_count.completion": p.usage.output_tokens,
                "llm.token_count.total": p.usage.input_tokens + p.usage.output_tokens,
                "app.role": _value(p.role),
                "app.provider": p.provider,
                "app.purpose": p.purpose,
                "app.step": p.step,
                "app.cost_usd": round(p.cost_usd, 8),
                "app.cached_tokens": p.usage.cached_tokens,
                "app.reasoning_tokens": p.usage.reasoning_tokens,
                "app.stop_reason": _value(p.stop_reason),
            }
            if capture_content and p.text:
                attrs["output.value"] = _clip(p.text)
            spans.append(
                Span(tid, span_id(run_id, f"llm:{e.seq}"), f"chat {p.model}",
                     end - p.latency_ms * 1_000_000, end, root_id, SPAN_KIND_CLIENT, attrs)
            )  # fmt: skip
        elif e.type == EventType.TOOL_STARTED and p.tool_call_id not in tools:
            attrs = {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": p.tool,
                "gen_ai.tool.call.id": p.tool_call_id,
                "openinference.span.kind": "TOOL",
                "tool.name": p.tool,
                "app.idem_key": p.idem_key,
            }
            if capture_content:
                attrs["input.value"] = _clip(redact_obj(p.args))
            span = Span(tid, span_id(run_id, f"tool:{p.tool_call_id}"), f"execute_tool {p.tool}",
                        ns(e.ts), ns(e.ts), root_id, SPAN_KIND_INTERNAL, attrs)  # fmt: skip
            tools[p.tool_call_id] = span
            spans.append(span)
        elif e.type in (EventType.TOOL_COMPLETED, EventType.TOOL_FAILED):
            span = tools.get(p.tool_call_id)
            if span is None:
                continue  # failed before it started (policy, guard, invalid args): no span
            span.end_ns = ns(e.ts)
            span.attributes["app.attempts"] = p.attempts
            if e.type == EventType.TOOL_FAILED:
                span.status_code = STATUS_ERROR
                span.status_message = f"{_value(p.error_class)}: {p.message}"[:500]
                span.attributes["error.type"] = _value(p.error_class)
            else:
                span.status_code = STATUS_OK
                span.attributes["app.reconciled"] = p.reconciled
                if capture_content:
                    span.attributes["output.value"] = _clip(p.content)
        if e.type in ROOT_EVENTS:
            fields = {f"app.{k}": _value(getattr(p, k, None)) for k in ROOT_EVENTS[e.type]}
            if e.type == EventType.POLICY_DECIDED:
                fields["app.decision"] = p.decision.kind
            root.events.append(SpanEvent(e.type.value, ns(e.ts), {"app.seq": e.seq, **fields}))
    root.attributes["app.cost_usd"] = round(cost, 8)
    if finished is not None:
        f = finished.payload
        root.attributes["app.outcome"] = _value(f.outcome)
        root.attributes["app.reason"] = f.reason
        root.status_code = STATUS_OK if f.outcome == "resolved" else STATUS_ERROR
        if f.outcome != "resolved":
            root.status_message = f"{_value(f.outcome)}: {f.reason or ''}"[:500]
    return spans


def encode_run(events: list[Event], *, capture_content: bool = False) -> bytes:
    resource = {
        "service.name": SERVICE,
        "service.version": SCOPE_VERSION,
        "openinference.project.name": SERVICE,
    }
    spans = build_spans(events, capture_content=capture_content)
    return export_request(resource, "app.otel", SCOPE_VERSION, spans)


class OtelExporter:
    """Sends one trace per finished run. Attach with ``store.add_listener(exporter.on_event)``
    (listeners run on the event loop and must not block, so the export is a task)."""

    def __init__(
        self,
        store: Any,
        endpoint: str,
        *,
        capture_content: bool = False,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = 10.0,
    ) -> None:
        self.store = store
        self.endpoint = endpoint
        self.capture_content = capture_content
        self._client = client
        self.timeout_s = timeout_s
        self._tasks: set[asyncio.Task[None]] = set()

    def on_event(self, e: Event) -> None:
        # run.finished, and a promotion after it (an operator's "Promote to memory"); the
        # trace id is stable, so a re-export replaces the trace with the longer one
        if e.type not in (EventType.RUN_FINISHED, EventType.MEMORY_PROMOTED):
            return
        task = asyncio.get_running_loop().create_task(self.export_run(e.run_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def export_run(self, run_id: str) -> bool:
        try:
            events = await self.store.events_since(run_id, 0)
            if not any(e.type == EventType.RUN_FINISHED for e in events):
                return False  # an automatic promotion comes before run.finished
            body = encode_run(events, capture_content=self.capture_content)
            client = self._client or httpx.AsyncClient(timeout=self.timeout_s)
            try:
                r = await client.post(
                    self.endpoint,
                    content=body,
                    headers={"content-type": "application/x-protobuf"},
                )
            finally:
                if self._client is None:
                    await client.aclose()
            if r.status_code >= 300:
                log.warning("otel_export_failed run_id=%s status=%s", run_id, r.status_code)
                return False
            log.info("otel_exported run_id=%s events=%d bytes=%d", run_id, len(events), len(body))
            return True
        except Exception as exc:  # tracing never affects a run
            log.warning("otel_export_failed run_id=%s error=%s", run_id, type(exc).__name__)
            return False

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
