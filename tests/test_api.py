"""P2 API tests (SCOPE §9, E3, E4, E7, E31 to E33). No network: ASGI transport, replay planner,
offline judge, persisted SimCluster in tmp_path."""

from __future__ import annotations

import asyncio
import socket
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import uvicorn

from app.api import Debouncer
from app.clock import utc_now
from app.contracts.common import Alert, TargetRef
from app.contracts.events import EventType
from app.main import create_app
from tests.p2_helpers import (
    EDIT_TO_RESTART,
    OP,
    api_client,
    events_of,
    services_for,
    start_demo_run,
    wait_until,
    waiting_approval,
)

ALERT = Alert(
    name="KubePodCrashLooping",
    namespace="demo",
    target=TargetRef(kind="deployment", namespace="demo", name="api"),
    severity="critical",
    summary="api crash looping",
).model_dump(mode="json")


async def test_health_tools_policy_providers(tmp_path: Path) -> None:
    s = services_for(tmp_path)
    async with api_client(s) as c:
        assert (await c.get("/healthz")).json()["llm_mode"] == "replay"
        tools = {t["name"]: t for t in (await c.get("/api/tools")).json()["tools"]}
        assert tools["rollout_undo"]["tier"] == "mutate_reversible"
        assert tools["get_logs"]["untrusted_output"] is True
        assert (await c.get("/api/policy")).json()["protected_namespaces"]
        chains = (await c.get("/api/providers")).json()["chains"]
        assert set(chains) == {"planner", "judge"}
        r = await c.get("/api/runs/run_missing")
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
        r = await c.post("/api/runs", json={"alert": {"namespace": "demo"}})
        assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_request"


async def test_alert_dedupe(tmp_path: Path) -> None:
    """E7: an active run with the same fingerprint is returned, not duplicated."""
    s = services_for(tmp_path)
    async with api_client(s) as c:
        r1 = await c.post("/api/runs", json={"alert": ALERT, "operator": OP})
        r2 = await c.post("/api/runs", json={"alert": ALERT, "operator": OP})
        assert (r1.status_code, r1.json()["result"]) == (201, "created")
        assert (r2.status_code, r2.json()["result"]) == (200, "existing")
        assert r1.json()["run_id"] == r2.json()["run_id"]
        assert len((await c.get("/api/runs")).json()["runs"]) == 1


AM_HOOK = {
    "alerts": [
        {
            "labels": {
                "alertname": "KubePodCrashLooping",
                "namespace": "demo",
                "deployment": "api",
            },
            "annotations": {"summary": "api crash looping"},
            "fingerprint": "f00d",
        }
    ]
}


async def test_debounce(tmp_path: Path) -> None:
    """E7: a webhook alert must hold for 30 s before a run starts."""
    now = [datetime(2026, 12, 9, 10, 0, 0, tzinfo=utc_now().tzinfo)]
    s = services_for(tmp_path, DEBOUNCE_S="30")
    async with api_client(s) as c:
        c._transport.app.state.debouncer = Debouncer(30, clock=lambda: now[0])  # type: ignore[attr-defined]
        r = (await c.post("/api/incidents", json=AM_HOOK)).json()["runs"][0]
        assert r["result"] == "debouncing" and r["alert_fingerprint"] == "am_f00d"
        until = r["debounce_until"]
        now[0] += timedelta(seconds=10)
        r = (await c.post("/api/incidents", json=AM_HOOK)).json()["runs"][0]
        assert r["result"] == "debouncing" and r["debounce_until"] == until
        assert (await c.get("/api/runs")).json()["runs"] == []
        now[0] += timedelta(seconds=21)
        r = (await c.post("/api/incidents", json=AM_HOOK)).json()["runs"][0]
        assert r["result"] == "created"


async def test_manual_start_skips_debounce(tmp_path: Path) -> None:
    """E7 / contract: ``POST /api/runs`` is a manual start and skips debounce."""
    s = services_for(tmp_path, DEBOUNCE_S="30")
    async with api_client(s) as c:
        r = await c.post("/api/runs", json={"alert": ALERT, "operator": OP})
        assert (r.status_code, r.json()["result"]) == (201, "created")


async def test_cooldown_after_run_ends(tmp_path: Path) -> None:
    """E7: after a run for a fingerprint ends, the same webhook alert is held off."""
    now = [utc_now()]
    s = services_for(tmp_path)
    async with api_client(s) as c:
        c._transport.app.state.debouncer = Debouncer(0, clock=lambda: now[0], cooldown_s=300)  # type: ignore[attr-defined]
        rid = (await c.post("/api/incidents", json=AM_HOOK)).json()["runs"][0]["run_id"]
        await c.post(f"/api/runs/{rid}/cancel", json={"operator": OP})
        st = await wait_until(s, rid, lambda x: x.terminal)
        r = (await c.post("/api/incidents", json=AM_HOOK)).json()["runs"][0]
        assert r["result"] == "debouncing"
        assert r["debounce_until"] > st.finished_at
        now[0] += timedelta(seconds=301)
        r = (await c.post("/api/incidents", json=AM_HOOK)).json()["runs"][0]
        assert r["result"] == "created" and r["run_id"] != rid


async def test_duplicate_approval_409_through_the_api(tmp_path: Path) -> None:
    """E3: a second decision on the same approval is a 409."""
    s = services_for(tmp_path)
    async with api_client(s) as c:
        rid = await start_demo_run(c)
        st = await wait_until(s, rid, waiting_approval)
        ap = st.pending_approval.approval_id  # type: ignore[union-attr]
        url = f"/api/runs/{rid}/approvals/{ap}"
        first = await c.post(url, json={"decision": "reject", "operator": OP, "reason": "no"})
        second = await c.post(url, json={"decision": "approve", "operator": "bob"})
        assert first.status_code == 200
        assert second.status_code == 409 and second.json()["error"]["code"] == "conflict"
        assert "already decided (reject) by alice" in second.json()["error"]["message"]
        await s.executor.cancel(rid, OP)


async def test_approval_expiry_rejects(tmp_path: Path) -> None:
    """E4: an expired approval is a default reject, never a default approve."""
    s = services_for(tmp_path)
    s.executor.deps.clock = lambda: utc_now() - timedelta(minutes=11)
    async with api_client(s) as c:
        rid = await start_demo_run(c)
        st = await wait_until(s, rid, waiting_approval)
        ap = st.pending_approval.approval_id  # type: ignore[union-attr]
        r = await c.post(
            f"/api/runs/{rid}/approvals/{ap}", json={"decision": "approve", "operator": OP}
        )
        assert r.status_code == 409 and "expired" in r.json()["error"]["message"]
        decided = await events_of(s, rid, EventType.APPROVAL_DECIDED)
        assert [(e.payload.decision, e.payload.expired, e.actor) for e in decided] == [
            ("reject", True, "system")
        ]
        failed = await events_of(s, rid, EventType.TOOL_FAILED)
        assert failed[-1].payload.error_class.value == "expired"
        await s.executor.cancel(rid, OP)


async def test_steer_queued(tmp_path: Path) -> None:
    """E32: a steer message during an approval wait is queued and delivered on resume."""
    s = services_for(tmp_path)
    async with api_client(s) as c:
        rid = await start_demo_run(c)
        st = await wait_until(s, rid, waiting_approval)
        r = await c.post(
            f"/api/runs/{rid}/messages", json={"text": "check redis too", "operator": OP}
        )
        assert r.status_code == 200 and r.json()["queued"] is True
        seq = r.json()["seq"]
        st = await s.store.load(rid)
        assert [q.seq for q in st.queued_messages] == [seq]
        ap = st.pending_approval.approval_id  # type: ignore[union-attr]
        await c.post(f"/api/runs/{rid}/approvals/{ap}", json=EDIT_TO_RESTART)
        st = await wait_until(s, rid, lambda x: not x.queued_messages)
        planner = [
            e
            for e in await events_of(s, rid, EventType.LLM_CALLED)
            if e.payload.role == "planner" and e.payload.delivered_message_seqs
        ]
        assert planner and planner[0].payload.delivered_message_seqs == [seq]
        await s.executor.cancel(rid, OP)


async def test_mode_switch_audited(tmp_path: Path) -> None:
    """E33: a mode change is an audited event and affects the next policy decision only."""
    s = services_for(tmp_path)
    async with api_client(s) as c:
        rid = await start_demo_run(c)
        await wait_until(s, rid, waiting_approval)
        body = {"mode": "read_only", "operator": OP, "reason": "freeze"}
        r = await c.put(f"/api/runs/{rid}/mode", json=body)
        assert r.json() == {"run_id": rid, "mode": "read_only", "changed": True}
        assert (await c.put(f"/api/runs/{rid}/mode", json=body)).json()["changed"] is False
        [e] = await events_of(s, rid, EventType.RUN_MODE_CHANGED)
        assert e.actor == f"operator:{OP}" and e.payload.reason == "freeze"
        st = await s.store.load(rid)
        assert st.mode.value == "read_only"
        before = [p.payload.mode.value for p in await events_of(s, rid, EventType.POLICY_DECIDED)]
        assert set(before) == {"review"}  # earlier decisions are not rewritten
        audit = await c.get(f"/api/runs/{rid}/audit")
        assert "attachment" in audit.headers["content-disposition"]
        assert audit.json()["events"][-1]["type"] == "run.mode_changed"
        await s.executor.cancel(rid, OP)


async def test_controls_pause_resume_cancel(tmp_path: Path) -> None:
    s = services_for(tmp_path)
    async with api_client(s) as c:
        rid = await start_demo_run(c)
        await wait_until(s, rid, waiting_approval)
        r = await c.post(f"/api/runs/{rid}/cancel", json={"operator": OP})
        assert r.status_code == 200 and r.json()["changed"] is True
        st = await wait_until(s, rid, lambda x: x.terminal)
        assert st.status.value == "cancelled"
        r = await c.post(f"/api/runs/{rid}/pause", json={"operator": OP})
        assert r.status_code == 409 and r.json()["error"]["code"] == "invalid_state"


async def test_simulate_outage_and_blob_scope(tmp_path: Path) -> None:
    s = services_for(tmp_path)
    async with api_client(s) as c:
        r = await c.post("/api/providers/replay/simulate_outage", json={"operator": OP})
        assert r.json()["affected_roles"] == ["planner"]
        health = (await c.get("/api/providers")).json()["chains"]["planner"]
        assert health[0]["state"] == "simulated_outage"
        assert (
            await c.post("/api/providers/nope/simulate_outage", json={"operator": OP})
        ).status_code == 404
        await c.post(
            "/api/providers/replay/simulate_outage", json={"operator": OP, "enabled": False}
        )
        await s.store.create_run(
            "run_A", {"alert": ALERT, "alert_fingerprint": "fp", "agent_version": "v",
                      "provider_chains": s.provider_chains, "backend": "sim"},
        )  # fmt: skip
        blob = await s.store.put_blob("run_A", "line1\nline2")
        assert (await c.get(f"/api/runs/run_A/blobs/{blob}")).json()["total_lines"] == 2
        await s.store.create_run(
            "run_B", {"alert": ALERT, "alert_fingerprint": "fp2", "agent_version": "v",
                      "provider_chains": s.provider_chains, "backend": "sim"},
        )  # fmt: skip
        assert (await c.get(f"/api/runs/run_B/blobs/{blob}")).status_code == 404


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def test_sse_replay(tmp_path: Path) -> None:
    """E31: the stream replays every event after Last-Event-ID in order, then tails."""
    s = services_for(tmp_path)
    app = create_app(s.settings, s)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning", lifespan="on"))
    task = asyncio.create_task(server.serve())
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10) as c:
            for _ in range(100):
                if server.started:
                    break
                await asyncio.sleep(0.05)
            rid = await start_demo_run(c)
            st = await wait_until(s, rid, waiting_approval)
            start = st.seq - 10
            seen: list[int] = []
            headers = {"Last-Event-ID": str(start)}
            async with c.stream("GET", f"/api/runs/{rid}/events", headers=headers) as resp:
                assert resp.headers["content-type"].startswith("text/event-stream")
                async for line in resp.aiter_lines():
                    if line.startswith("id: "):
                        seen.append(int(line[4:]))
                        if seen[-1] == st.seq:
                            # tail: a decision appends new events, which must arrive live
                            ap = st.pending_approval.approval_id  # type: ignore[union-attr]
                            await c.post(
                                f"/api/runs/{rid}/approvals/{ap}",
                                json={"decision": "reject", "operator": OP, "reason": "no"},
                            )
                        if len(seen) >= 13:
                            break
            assert seen == list(range(start + 1, start + 14))
            await s.executor.cancel(rid, OP)
    finally:
        server.should_exit = True
        await task


async def test_memory_list_and_promote(tmp_path: Path) -> None:
    """Lane H: a verified replay resolution promotes itself; a second promote is 409, an
    unknown proposal 404, and GET /api/memory lists the episode."""
    s = services_for(tmp_path)
    async with api_client(s) as c:
        assert (await c.get("/api/memory")).json() == {"memories": []}
        run_id = await start_demo_run(c)
        while True:
            st = await wait_until(s, run_id, lambda x: x.terminal or x.pending_approval)
            if st.terminal:
                break
            pa = st.pending_approval
            assert pa is not None
            r = await c.post(
                f"/api/runs/{run_id}/approvals/{pa.approval_id}",
                json={"decision": "approve", "operator": OP},
            )
            assert r.status_code == 200, r.text
            await wait_until(s, run_id, lambda x, a=pa.approval_id: (
                x.pending_approval is None or x.pending_approval.approval_id != a))  # fmt: skip
        assert st.status == "resolved", st.status_reason
        (proposal,) = st.memory_proposals
        assert proposal.promoted_memory_id is not None
        items = (await c.get("/api/memory")).json()["memories"]
        assert [i["id"] for i in items] == [proposal.promoted_memory_id]
        assert items[0]["promoted_by"] == "verified_resolution" and items[0]["stale"] is False
        r = await c.post(
            f"/api/runs/{run_id}/memory/promote",
            json={"proposal_id": proposal.proposal_id, "operator": OP},
        )
        assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"
        r = await c.post(
            f"/api/runs/{run_id}/memory/promote", json={"proposal_id": "mp_x", "operator": OP}
        )
        assert r.status_code == 404
