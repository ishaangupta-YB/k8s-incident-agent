"""HTTP routes (SCOPE §9) and the SSE stream.

Every route uses the models in ``app/contracts/api.py``. Errors use the envelope
``{"error": {"code", "message"}}``. Every mutating route takes an ``operator`` name and the
runtime records it on the event it appends (the audit trail). No auth in scope.

SSE: ``GET /api/runs/{id}/events`` replays every event after ``Last-Event-ID`` (or
``?last_event_id=``; the header wins), then tails new events. Tailing is fed by the store's
append listeners (``EventHub``), and sse-starlette sends a ``: ping`` comment every
``SSE_HEARTBEAT_S`` seconds so proxies keep the connection open (E31).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections import defaultdict
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import JSONResponse
from sse_starlette.sse import EventSourceResponse, ServerSentEvent

from app import policy
from app.agent.deps import Run
from app.clock import parse_iso, to_iso, utc_now
from app.contracts import api as m
from app.contracts.common import Alert, RunMode, TargetRef
from app.contracts.events import Event, RunState
from app.contracts.tools import ToolError
from app.memory import Memory, PromotionError
from app.runtime import ApprovalNotFound, InvalidState, alert_fingerprint
from app.services import Services
from app.store import DuplicateEvent, RunNotFound

log = logging.getLogger(__name__)
router = APIRouter()


class ApiError(Exception):
    def __init__(self, status: int, code: m.ErrorCode, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def error_response(status: int, code: str, message: str) -> JSONResponse:
    body = {"error": {"code": code, "message": message}}
    return JSONResponse(status_code=status, content=body)


def svc(request: Request) -> Services:
    return request.app.state.services


# ---------------------------------------------------------------------------
# Event hub (SSE tail) and alert debounce
# ---------------------------------------------------------------------------


class EventHub:
    """Wakes SSE streams when the store commits an event for their run."""

    def __init__(self) -> None:
        self._waiters: dict[str, set[asyncio.Event]] = defaultdict(set)

    def on_event(self, e: Event) -> None:
        for flag in list(self._waiters.get(e.run_id, ())):
            flag.set()

    def watch(self, run_id: str) -> asyncio.Event:
        flag = asyncio.Event()
        self._waiters[run_id].add(flag)
        return flag

    def unwatch(self, run_id: str, flag: asyncio.Event) -> None:
        self._waiters[run_id].discard(flag)
        if not self._waiters[run_id]:
            self._waiters.pop(run_id, None)


class Debouncer:
    """E7: an alert must hold ``window_s`` before a run starts. The first post of a
    fingerprint opens the window; a post after it closes starts the run. A window older than
    ``stale_s`` starts over (the alert stopped firing in between). ``cooldown_s`` holds a
    fingerprint off for that long after its last run finished (see ``cooldown_until``)."""

    def __init__(
        self,
        window_s: float,
        stale_s: float = 600.0,
        clock: Callable[[], datetime] = utc_now,
        cooldown_s: float = 0.0,
    ) -> None:
        self.window_s = window_s
        self.stale_s = stale_s
        self.cooldown_s = cooldown_s
        self.clock = clock
        self._first: dict[str, datetime] = {}

    def check(self, fingerprint: str) -> str | None:
        """``None`` when the run may start, else the ``debounce_until`` timestamp."""
        if self.window_s <= 0:
            return None
        now = self.clock()
        first = self._first.get(fingerprint)
        if first is None or (now - first).total_seconds() > self.stale_s:
            self._first[fingerprint] = now
            return to_iso(now + timedelta(seconds=self.window_s))
        if (now - first).total_seconds() < self.window_s:
            return to_iso(first + timedelta(seconds=self.window_s))
        self._first.pop(fingerprint, None)
        return None

    def cooldown_until(self, finished_at: str | None) -> str | None:
        """``None`` when the cooldown after ``finished_at`` is over, else its end."""
        if finished_at is None or self.cooldown_s <= 0:
            return None
        end = parse_iso(finished_at) + timedelta(seconds=self.cooldown_s)
        return to_iso(end) if self.clock() < end else None


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


async def _get(s: Services, run_id: str) -> RunState:
    try:
        return await s.store.load(run_id)
    except RunNotFound as exc:
        raise ApiError(404, "not_found", f"run {run_id} not found") from exc


async def start_run(
    request: Request,
    alert: Alert,
    mode: RunMode,
    budgets: Any = None,
    *,
    fingerprint: str | None = None,
    debounce: bool = True,
) -> m.CreateRunResponse:
    s = svc(request)
    fp = fingerprint or alert_fingerprint(alert)
    existing = await s.store.active_run_for_fingerprint(fp)
    if existing is not None:
        return m.CreateRunResponse(result="existing", run_id=existing, alert_fingerprint=fp)
    if debounce:
        deb: Debouncer = request.app.state.debouncer
        until = deb.cooldown_until(await s.store.last_finished_for_fingerprint(fp))
        if until is not None:
            return m.CreateRunResponse(
                result="debouncing", alert_fingerprint=fp, debounce_until=until
            )
        until = deb.check(fp)
        if until is not None:
            return m.CreateRunResponse(
                result="debouncing", alert_fingerprint=fp, debounce_until=until
            )
    run_id = await s.executor.start_run(
        alert,
        provider_chains=s.provider_chains,
        mode=mode,
        budgets_=budgets,
        fingerprint=fp,
        backend=s.settings.backend,
    )
    s.executor.spawn(run_id)
    log.info("run_started run_id=%s fingerprint=%s mode=%s", run_id, fp, mode.value)
    return m.CreateRunResponse(result="created", run_id=run_id, alert_fingerprint=fp)


@router.post("/api/runs", response_model=m.CreateRunResponse)
async def create_run(body: m.CreateRunRequest, request: Request) -> JSONResponse:
    # A manual start skips debounce and cooldown; dedupe still applies (contract).
    res = await start_run(request, body.alert, body.mode, body.budgets, debounce=False)
    status = {"created": 201, "existing": 200, "debouncing": 202}[res.result]
    return JSONResponse(status_code=status, content=res.model_dump(mode="json"))


def _iso_or_none(value: str | None) -> str | None:
    try:
        return to_iso(parse_iso(value)) if value else None
    except ValueError:
        return None


def _from_alertmanager(a: m.AlertmanagerAlert) -> Alert:
    labels = dict(a.labels)
    ns = labels.get("namespace", "default")
    name = labels.get("deployment") or labels.get("service")
    return Alert(
        name=labels.get("alertname", "alert"),
        namespace=ns,
        target=TargetRef(kind="deployment", namespace=ns, name=name) if name else None,
        severity=labels.get("severity", "warning"),
        summary=a.annotations.get("summary", ""),
        description=a.annotations.get("description"),
        labels=labels,
        annotations=dict(a.annotations),
        starts_at=_iso_or_none(a.startsAt),
        source="alertmanager",
    )


@router.post("/api/incidents", response_model=m.IncidentsResponse)
async def incidents(body: m.AlertmanagerWebhook, request: Request) -> m.IncidentsResponse:
    runs = []
    for a in body.alerts:
        if a.status != "firing":
            continue
        alert = _from_alertmanager(a)
        fp = f"am_{a.fingerprint}" if a.fingerprint else None
        runs.append(await start_run(request, alert, RunMode.REVIEW, fingerprint=fp))
    return m.IncidentsResponse(runs=runs)


def summary(st: RunState) -> m.RunSummary:
    return m.RunSummary(
        run_id=st.run_id,
        status=st.status,
        phase=st.phase,
        mode=st.mode,
        alert_name=st.alert.name,
        target=st.alert.target.key if st.alert.target else None,
        created_at=st.created_at,
        updated_at=st.updated_at,
        outcome=st.outcome,
        step=st.step,
        cost_usd=st.usage.cost_usd,
        pending_approval_id=st.pending_approval.approval_id if st.pending_approval else None,
    )


@router.get("/api/runs", response_model=m.RunListResponse)
async def list_runs(request: Request, limit: int = Query(100, ge=1, le=500)) -> m.RunListResponse:
    return m.RunListResponse(runs=[summary(s) for s in await svc(request).store.list_runs(limit)])


@router.get("/api/runs/{run_id}", response_model=m.RunDetailResponse)
async def get_run(run_id: str, request: Request) -> m.RunDetailResponse:
    return m.RunDetailResponse(state=await _get(svc(request), run_id))


@router.get("/api/runs/{run_id}/events")
async def stream_events(
    run_id: str,
    request: Request,
    last_event_id: int | None = Query(None, ge=0),
    last_event_id_header: str | None = Header(None, alias="Last-Event-ID"),
) -> EventSourceResponse:
    s = svc(request)
    await _get(s, run_id)
    start = last_event_id or 0
    if last_event_id_header and last_event_id_header.strip().isdigit():
        start = int(last_event_id_header.strip())
    hub: EventHub = request.app.state.hub

    async def frames() -> AsyncIterator[ServerSentEvent]:
        last = start
        flag = hub.watch(run_id)
        try:
            while True:
                flag.clear()
                for e in await s.store.events_since(run_id, last):
                    last = e.seq
                    yield ServerSentEvent(
                        data=e.model_dump_json(), event=e.type.value, id=str(e.seq)
                    )
                if await request.is_disconnected():
                    return
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(flag.wait(), timeout=1.0)
        finally:
            hub.unwatch(run_id, flag)

    return EventSourceResponse(frames(), ping=m.SSE_HEARTBEAT_S)


async def _control(request: Request, run_id: str, action: str, body: m.ControlRequest) -> Any:
    s = svc(request)
    await _get(s, run_id)
    ex = s.executor
    try:
        fn = {"pause": ex.pause, "resume": ex.resume, "cancel": ex.cancel}[action]
        changed = await fn(run_id, body.operator, body.reason)
    except InvalidState as exc:
        raise ApiError(409, "invalid_state", str(exc)) from exc
    st = await s.store.load(run_id)
    return m.ControlResponse(
        run_id=run_id,
        status=st.status,
        pause_requested=st.pause_requested,
        cancel_requested=st.cancel_requested,
        changed=changed,
    )


@router.post("/api/runs/{run_id}/pause", response_model=m.ControlResponse)
async def pause(run_id: str, body: m.ControlRequest, request: Request) -> Any:
    return await _control(request, run_id, "pause", body)


@router.post("/api/runs/{run_id}/resume", response_model=m.ControlResponse)
async def resume(run_id: str, body: m.ControlRequest, request: Request) -> Any:
    return await _control(request, run_id, "resume", body)


@router.post("/api/runs/{run_id}/cancel", response_model=m.ControlResponse)
async def cancel(run_id: str, body: m.ControlRequest, request: Request) -> Any:
    return await _control(request, run_id, "cancel", body)


@router.post(
    "/api/runs/{run_id}/approvals/{approval_id}", response_model=m.ApprovalDecisionResponse
)
async def decide(
    run_id: str, approval_id: str, body: m.ApprovalDecisionRequest, request: Request
) -> m.ApprovalDecisionResponse:
    s = svc(request)
    st = await _get(s, run_id)
    done = next((a for a in st.approvals if a.approval_id == approval_id and a.decision), None)
    if done is not None and done.decision is not None:
        d = done.decision
        how = "expired" if d.expired else f"already decided ({d.decision}) by {d.operator}"
        raise ApiError(409, "conflict", f"approval {approval_id} {how}")
    pa = st.pending_approval
    current = pa is not None and pa.approval_id == approval_id
    if current and pa is not None and parse_iso(pa.request.expires_at) <= utc_now():
        await s.executor.expire_approval(run_id, approval_id)
        raise ApiError(409, "conflict", f"approval {approval_id} expired")
    if body.decision == "edit" and body.edited_args is None:
        raise ApiError(400, "invalid_request", "edit needs edited_args")
    try:
        new = await s.executor.decide_approval(
            run_id,
            approval_id,
            body.decision,
            operator=body.operator,
            edited_tool=body.edited_tool,
            edited_args=body.edited_args,
            verify_criterion=body.verify_criterion,
            reason=body.reason,
        )
    except DuplicateEvent as exc:
        raise ApiError(409, "conflict", f"approval {approval_id} already decided") from exc
    except ApprovalNotFound as exc:
        raise ApiError(404, "not_found", f"approval {approval_id} not found") from exc
    except ToolError as exc:
        raise ApiError(400, "invalid_request", f"edited action is invalid: {exc.message}") from exc
    call = new.tool_calls.get(pa.request.tool_call_id) if pa else None
    return m.ApprovalDecisionResponse(
        approval_id=approval_id,
        decision=body.decision,
        status=new.status,
        policy=call.policy if call is not None and body.decision == "edit" else None,
    )


@router.post("/api/runs/{run_id}/messages", response_model=m.MessageResponse)
async def message(run_id: str, body: m.MessageRequest, request: Request) -> m.MessageResponse:
    s = svc(request)
    await _get(s, run_id)
    try:
        st = await s.executor.post_message(
            run_id, body.text, body.operator, body.answers_tool_call_id
        )
    except InvalidState as exc:
        raise ApiError(409, "invalid_state", str(exc)) from exc
    seq = max((q.seq for q in st.queued_messages), default=st.seq)
    return m.MessageResponse(seq=seq, queued=any(q.seq == seq for q in st.queued_messages))


@router.put("/api/runs/{run_id}/mode", response_model=m.ModeChangeResponse)
async def set_mode(run_id: str, body: m.ModeChangeRequest, request: Request) -> Any:
    s = svc(request)
    st = await _get(s, run_id)
    if st.terminal:
        raise ApiError(409, "invalid_state", f"run {run_id} is {st.status.value}")
    changed = await s.executor.set_mode(run_id, body.mode, body.operator, body.reason)
    return m.ModeChangeResponse(run_id=run_id, mode=body.mode, changed=changed)


@router.get("/api/runs/{run_id}/audit", response_model=m.AuditResponse)
async def audit(run_id: str, request: Request) -> JSONResponse:
    s = svc(request)
    st = await _get(s, run_id)
    body = m.AuditResponse(
        run_id=run_id,
        agent_version=st.agent_version,
        exported_at=to_iso(utc_now()),
        events=await s.store.events_since(run_id, 0),
    )
    return JSONResponse(
        content=json.loads(body.model_dump_json()),
        headers={"Content-Disposition": f'attachment; filename="{run_id}-audit.json"'},
    )


@router.get("/api/runs/{run_id}/blobs/{blob_id}", response_model=m.BlobResponse)
async def blob(run_id: str, blob_id: str, request: Request) -> m.BlobResponse:
    s = svc(request)
    await _get(s, run_id)
    content = await s.store.get_blob(run_id, blob_id)
    if content is None:
        raise ApiError(404, "not_found", f"blob {blob_id} not found in run {run_id}")
    lines = content.count("\n") + (0 if content.endswith("\n") or not content else 1)
    return m.BlobResponse(id=blob_id, run_id=run_id, content=content, total_lines=lines)


# ---------------------------------------------------------------------------
# Registry, policy, providers, sim, memory
# ---------------------------------------------------------------------------


@router.get("/api/tools", response_model=m.ToolsResponse)
async def tools(request: Request) -> m.ToolsResponse:
    reg = svc(request).registry
    out = []
    for spec in reg.specs():
        d = reg.get(spec.name)
        if d is None:
            continue
        out.append(
            m.ToolInfo(
                name=d.name,
                description=d.description,
                tier=d.tier,
                json_schema=spec.json_schema,
                untrusted_output=d.untrusted_output,
                has_dry_run=d.has_dry_run,
                has_inverse=d.has_inverse,
                default_verify=d.default_verify,
                guards=d.guards,
            )
        )
    return m.ToolsResponse(tools=out)


@router.get("/api/policy", response_model=m.PolicyTableResponse)
async def policy_table() -> m.PolicyTableResponse:
    return policy.policy_table()


@router.get("/api/providers", response_model=m.ProvidersResponse)
async def providers(request: Request) -> m.ProvidersResponse:
    s = svc(request)
    return m.ProvidersResponse(chains={role: chain.health() for role, chain in s.chains().items()})


def _demo_controls(request: Request) -> None:
    if not svc(request).settings.demo_controls:
        raise ApiError(403, "disabled", "demo controls are off (DEMO_CONTROLS=0)")


@router.post("/api/providers/{name}/simulate_outage", response_model=m.SimulateOutageResponse)
async def simulate_outage(
    name: str, body: m.SimulateOutageRequest, request: Request
) -> m.SimulateOutageResponse:
    _demo_controls(request)
    roles = []
    for role, chain in svc(request).chains().items():
        if any(h.name == name for h in chain.health()):
            chain.simulate_outage(name, body.enabled)
            roles.append(role)
    if not roles:
        raise ApiError(404, "not_found", f"no provider named {name!r}")
    log.info(
        "simulate_outage provider=%s enabled=%s operator=%s", name, body.enabled, body.operator
    )
    return m.SimulateOutageResponse(provider=name, enabled=body.enabled, affected_roles=roles)


@router.post("/api/sim/faults", response_model=m.FaultInjectResponse)
async def inject_fault(body: m.FaultInjectRequest, request: Request) -> m.FaultInjectResponse:
    _demo_controls(request)
    s = svc(request)
    if s.settings.backend != "sim":
        raise ApiError(409, "invalid_state", "fault injection is for BACKEND=sim; use make chaos-*")
    alert = await s.backend.inject_fault(body.fault)
    run = None
    if alert is not None and body.start_run:
        # An operator-injected fault is a deliberate alert: it skips the debounce window.
        run = await start_run(request, alert, body.mode, debounce=False)
    log.info("fault_injected fault=%s operator=%s", body.fault.value, body.operator)
    return m.FaultInjectResponse(fault=body.fault, alert=alert, run=run)


def _memory(request: Request) -> Memory:
    mem = svc(request).executor.deps.memory
    if mem is None:
        raise ApiError(409, "invalid_state", "long-term memory is off (MEMORY_ENABLED=0)")
    return mem  # type: ignore[no-any-return]


@router.get("/api/memory", response_model=m.MemoryListResponse)
async def memory(request: Request) -> m.MemoryListResponse:
    mem = svc(request).executor.deps.memory
    if mem is None:
        return m.MemoryListResponse(memories=[])
    now = mem.store.clock()
    items = [
        m.MemoryItem(
            id=r.id, kind=r.kind, scope=r.scope, content=r.content,
            source_run_id=r.source_run_id, created_at=r.created_at,
            last_validated_at=r.last_validated_at, ttl_days=r.ttl_days,
            promoted_by=r.promoted_by, stale=await mem.stale(r),
        )
        for r in await mem.store.list()
        if not r.expired(now)
    ]  # fmt: skip
    return m.MemoryListResponse(memories=items)


@router.post("/api/runs/{run_id}/memory/promote", response_model=m.MemoryPromoteResponse)
async def promote(
    run_id: str, body: m.MemoryPromoteRequest, request: Request
) -> m.MemoryPromoteResponse:
    """E35: the operator's "Promote to memory". 404 for an unknown proposal, 409 when it is
    already promoted (by an operator or a verified resolution)."""
    s = svc(request)
    mem = _memory(request)
    state = await _get(s, run_id)
    try:
        memory_id = await mem.promote(
            Run(s.executor.deps, state), body.proposal_id, f"operator:{body.operator}"
        )
    except PromotionError as exc:
        status = 404 if exc.code == "not_found" else 409
        code = "not_found" if exc.code == "not_found" else "conflict"
        raise ApiError(status, code, exc.message) from exc
    log.info("memory_promoted run_id=%s memory_id=%s operator=%s", run_id, memory_id, body.operator)
    return m.MemoryPromoteResponse(memory_id=memory_id, proposal_id=body.proposal_id)


@router.get("/healthz", response_model=m.HealthResponse)
async def healthz(request: Request) -> m.HealthResponse:
    from app.contracts import CONTRACT_VERSION

    s = svc(request)
    return m.HealthResponse(
        version=request.app.version,
        contract_version=CONTRACT_VERSION,
        backend=s.settings.backend,
        llm_mode=s.settings.llm_mode,
    )
