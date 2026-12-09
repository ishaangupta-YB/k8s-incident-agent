"""P2 end-to-end tests with the real store, SimCluster, registry, policy, verifier and loop
(E5, E6, E21 and the SCOPE §3 demo, including a real ``kill -9`` of the server process)."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.contracts.events import EventType
from app.contracts.llm import LLMError, LLMErrorKind, LLMRequest, LLMResponse, ProviderHealth
from app.contracts.tools import CheckResult, PodsReady, RestartDeploymentArgs
from app.llm import demo_script
from app.llm.chain import ProviderChainImpl
from app.llm.scripted import ScriptedLLM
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

ROOT = Path(__file__).resolve().parent.parent


RECORDING = ROOT / "tests/fixtures/replay/bad_deploy.jsonl"


@pytest.mark.parametrize("recorded", [False, True], ids=["demo_script", "recording"])
async def test_demo_story_end_to_end(tmp_path: Path, recorded: bool) -> None:
    """Start, NotFound then re-list, approval edited to restart, verify fails, re-plan,
    approve the undo to the good revision, verify passes, resolved. Runs once with the
    deterministic demo script and once with the committed ``make record`` recording."""
    if recorded and not RECORDING.exists():
        pytest.skip("no recording; run make record")
    s = services_for(tmp_path, **({"REPLAY_PATH": str(RECORDING)} if recorded else {}))
    async with api_client(s) as c:
        rid = await start_demo_run(c)
        st = await wait_until(s, rid, waiting_approval)
        assert st.pending_approval.request.action.tool == "rollout_undo"  # type: ignore[union-attr]
        ap1 = st.pending_approval.approval_id  # type: ignore[union-attr]
        r = await c.post(f"/api/runs/{rid}/approvals/{ap1}", json=EDIT_TO_RESTART)
        assert r.status_code == 200 and r.json()["policy"]["kind"] == "approve"
        st = await wait_until(
            s,
            rid,
            lambda x: x.pending_approval is not None and x.pending_approval.approval_id != ap1,
        )
        assert st.last_verify is not None and st.last_verify.passed is False
        req = st.pending_approval.request  # type: ignore[union-attr]
        assert (req.action.tool, req.action.args.get("to_revision")) == ("rollout_undo", 1)
        await c.post(
            f"/api/runs/{rid}/approvals/{st.pending_approval.approval_id}",  # type: ignore[union-attr]
            json={"decision": "approve", "operator": OP},
        )
        st = await wait_until(s, rid, lambda x: x.terminal)
    assert (st.status.value, st.outcome) == ("resolved", "resolved")
    types = [e.type for e in await s.store.events_since(rid, 0)]
    models = [
        e.payload.model
        for e in await events_of(s, rid, EventType.LLM_CALLED)
        if e.payload.role == "planner"
    ]
    if recorded:  # every planner answer came from the recording
        assert "demo-script" not in models
    else:  # the recorded model run did not hit an evicted pod
        failed = await events_of(s, rid, EventType.TOOL_FAILED)
        assert failed[0].payload.error_class.value == "not_found"  # E9 then a re-list
    assert EventType.TRIAGE_DECIDED in types and EventType.EVIDENCE_EXTRACTED in types
    completed = {
        e.payload.tool: e.payload.content for e in await events_of(s, rid, EventType.TOOL_COMPLETED)
    }
    assert completed["restart_deployment"].startswith("[operator alice edited this action to")
    assert [v.payload.passed for v in await events_of(s, rid, EventType.VERIFY_RESULT)] == [
        False,
        True,
    ]
    assert st.remediation_attempts == 2 and len(st.approvals) == 2


async def test_recording_falls_back_when_the_operator_diverges(tmp_path: Path) -> None:
    """Recorded replay answers by step only while the run follows the recorded story. Here
    the operator approves the first undo (the recording edited it), so verify passes early
    and the demo script takes over and concludes."""
    if not RECORDING.exists():
        pytest.skip("no recording; run make record")
    s = services_for(tmp_path, REPLAY_PATH=str(RECORDING))
    async with api_client(s) as c:
        rid = await start_demo_run(c)
        st = await wait_until(s, rid, waiting_approval)
        await c.post(
            f"/api/runs/{rid}/approvals/{st.pending_approval.approval_id}",  # type: ignore[union-attr]
            json={"decision": "approve", "operator": OP},
        )
        st = await wait_until(s, rid, lambda x: x.terminal)
    assert (st.status.value, st.outcome) == ("resolved", "resolved")
    models = [
        e.payload.model
        for e in await events_of(s, rid, EventType.LLM_CALLED)
        if e.payload.role == "planner"
    ]
    assert models[0] != "demo-script" and models[-1] == "demo-script"


async def test_stale_approval_replans(tmp_path: Path) -> None:
    """E5: the target changed between proposal and approval, so the action does not run and
    the model re-plans with a new approval."""
    s = services_for(tmp_path)
    async with api_client(s) as c:
        rid = await start_demo_run(c)
        st = await wait_until(s, rid, waiting_approval)
        ap1 = st.pending_approval.approval_id  # type: ignore[union-attr]
        # someone else restarts the deployment meanwhile: a new revision
        await s.backend.restart_deployment(RestartDeploymentArgs(ns="demo", name="api"), "other")
        await c.post(
            f"/api/runs/{rid}/approvals/{ap1}", json={"decision": "approve", "operator": OP}
        )
        st = await wait_until(
            s,
            rid,
            lambda x: x.pending_approval is not None and x.pending_approval.approval_id != ap1,
        )
        await s.executor.cancel(rid, OP)
    failed = await events_of(s, rid, EventType.TOOL_FAILED)
    stale = [f for f in failed if "stale approval" in f.payload.message]
    assert len(stale) == 1 and stale[0].payload.error_class.value == "precondition"
    assert "revision 2 -> 3" in stale[0].payload.message
    assert not [m for m in st.mutations if m.tool_call_id == stale[0].payload.tool_call_id]


class HealedVerifier:
    """Reports the target healthy for the pre-execution check (one poll, timeout 0)."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    async def verify(self, criterion: Any, target: Any, *, timeout_s: float = 120.0) -> CheckResult:
        if isinstance(criterion, PodsReady):
            return CheckResult(passed=True, message="3/3 pods ready", observed={"ready": 3})
        return await self.inner.verify(criterion, target, timeout_s=timeout_s)


async def test_self_healed_skips_mutation(tmp_path: Path) -> None:
    """E6: the alert target is healthy when the approval lands, so the mutation is skipped
    and the run concludes with a note."""
    s = services_for(tmp_path)
    async with api_client(s) as c:
        rid = await start_demo_run(c)
        st = await wait_until(s, rid, waiting_approval)
        s.executor.deps.verifier = HealedVerifier(s.executor.deps.verifier)
        ap = st.pending_approval.approval_id  # type: ignore[union-attr]
        await c.post(
            f"/api/runs/{rid}/approvals/{ap}", json={"decision": "approve", "operator": OP}
        )
        st = await wait_until(s, rid, lambda x: x.terminal)
    assert st.mutations == []
    assert any(
        "self-healed" in f.payload.message for f in await events_of(s, rid, EventType.TOOL_FAILED)
    )
    assert st.outcome == "resolved" and st.last_verify is not None and st.last_verify.passed


class DeadProvider:
    name = "mercury"
    model = "mercury-3"

    async def complete(self, req: LLMRequest) -> LLMResponse:
        raise LLMError(LLMErrorKind.DEAD, "401 invalid api key", provider=self.name, status=401)

    def health(self) -> list[ProviderHealth]:
        return [ProviderHealth(name=self.name, role="planner", model=self.model, state="healthy")]


async def test_dead_provider_failover(tmp_path: Path) -> None:
    """E21 end to end: Mercury answers 401, the chain dead-marks it, the fallback plans, and
    every switch is an ``llm.failover`` event on the run."""
    s = services_for(tmp_path)

    def as_bedrock(req: LLMRequest) -> LLMResponse:
        return demo_script.respond(req).model_copy(update={"provider": "bedrock"})

    fallback = ScriptedLLM([as_bedrock] * 40, name="bedrock", model="claude-sonnet")
    chain = ProviderChainImpl("planner", [DeadProvider(), fallback])
    s.executor.deps.planner = chain
    s.executor.agent.deps.planner = chain
    async with api_client(s) as c:
        rid = await start_demo_run(c)
        st = await wait_until(s, rid, waiting_approval)
        await s.executor.cancel(rid, OP)
    failovers = await events_of(s, rid, EventType.LLM_FAILOVER)
    assert failovers[0].payload.from_provider == "mercury"
    assert failovers[0].payload.to_provider == "bedrock"
    assert failovers[0].payload.reason.value == "dead"
    planner_calls = [
        e for e in await events_of(s, rid, EventType.LLM_CALLED) if e.payload.role == "planner"
    ]
    assert {e.payload.provider for e in planner_calls} == {"bedrock"}
    assert st.providers["planner:mercury"].state == "dead"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _serve(tmp: Path, port: int) -> subprocess.Popen[bytes]:
    env = {
        **os.environ,
        "REPLAY": "1",
        "DB_PATH": str(tmp / "agent.db"),
        "SIM_STATE_PATH": str(tmp / "sim.pkl"),
        "REPLAY_PATH": str(tmp / "none.jsonl"),
        "LOG_LEVEL": "WARNING",
    }
    cmd = [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)]
    proc = subprocess.Popen(
        cmd, cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=0.5).status_code == 200:
                return proc
        except httpx.HTTPError:
            time.sleep(0.1)
    proc.kill()
    raise AssertionError("server did not start")


def _poll(base: str, rid: str, pred: Any, timeout_s: float = 30) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        st = httpx.get(f"{base}/api/runs/{rid}", timeout=5).json()["state"]
        if pred(st):
            return st
        time.sleep(0.1)
    raise AssertionError("timeout")


def test_kill9_pending_approval(tmp_path: Path) -> None:
    """The manual P2 check, automated: SIGKILL the server while an approval is pending,
    restart it on the same database and sim state, reconnect, decide, and resolve."""
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    proc = _serve(tmp_path, port)
    try:
        r = httpx.post(f"{base}/api/sim/faults", json={"fault": "bad_deploy_oom", "operator": OP})
        rid = r.json()["run"]["run_id"]
        st = _poll(base, rid, lambda x: x["pending_approval"] is not None)
        ap1, seq_before = st["pending_approval"]["approval_id"], st["seq"]
    finally:
        proc.send_signal(signal.SIGKILL)
        proc.wait(10)
    proc = _serve(tmp_path, port)
    try:
        st = httpx.get(f"{base}/api/runs/{rid}").json()["state"]
        assert (st["status"], st["pending_approval"]["approval_id"], st["seq"]) == (
            "waiting_approval", ap1, seq_before,
        )  # fmt: skip
        with httpx.stream(
            "GET", f"{base}/api/runs/{rid}/events", headers={"Last-Event-ID": str(seq_before - 3)},
            timeout=5,
        ) as resp:  # fmt: skip
            ids = []
            for line in resp.iter_lines():
                if line.startswith("id: "):
                    ids.append(int(line[4:]))
                if len(ids) == 3:
                    break
        assert ids == [seq_before - 2, seq_before - 1, seq_before]
        httpx.post(f"{base}/api/runs/{rid}/approvals/{ap1}", json=EDIT_TO_RESTART)
        st = _poll(
            base,
            rid,
            lambda x: (
                x["pending_approval"] is not None and x["pending_approval"]["approval_id"] != ap1
            ),
        )
        httpx.post(
            f"{base}/api/runs/{rid}/approvals/{st['pending_approval']['approval_id']}",
            json={"decision": "approve", "operator": OP},
        )
        st = _poll(base, rid, lambda x: x["terminal"])
        assert st["outcome"] == "resolved"
    finally:
        proc.send_signal(signal.SIGKILL)
        proc.wait(10)


BEDROCK_RECORDING = ROOT / "tests/fixtures/replay/bad_deploy_bedrock.jsonl"


async def test_bedrock_recording_replays_its_own_story(tmp_path: Path) -> None:
    """A live run with every role on Claude via Bedrock (Sonnet 4.6 planner with adaptive
    thinking, Haiku 4.5 judge), recorded on 2026-12-09. Sonnet raised the memory limit first;
    verify failed (still OOMKilled), it re-planned to roll back to revision 1, verify passed.
    Replaying it checks that recorded thinking blocks and tool calls survive the recording
    format and that every planner answer comes from the recording."""
    s = services_for(tmp_path, REPLAY_PATH=str(BEDROCK_RECORDING))
    proposals: list[tuple[str, dict[str, Any]]] = []
    async with api_client(s) as c:
        rid = await start_demo_run(c)
        seen: set[str] = set()
        for _ in range(2):
            st = await wait_until(
                s,
                rid,
                lambda x: (
                    x.terminal
                    or (
                        x.pending_approval is not None
                        and x.pending_approval.approval_id not in seen
                    )
                ),
            )
            assert st.pending_approval is not None, st.outcome
            action = st.pending_approval.request.action
            proposals.append((action.tool, dict(action.args)))
            seen.add(st.pending_approval.approval_id)
            r = await c.post(
                f"/api/runs/{rid}/approvals/{st.pending_approval.approval_id}",
                json={"decision": "approve", "operator": OP},
            )
            assert r.status_code == 200
        st = await wait_until(s, rid, lambda x: x.terminal)
    assert (st.status.value, st.outcome) == ("resolved", "resolved")
    assert proposals[0][0] == "set_memory_limit"
    assert proposals[1] == ("rollout_undo", {"ns": "demo", "name": "api", "to_revision": 1})
    assert [v.payload.passed for v in await events_of(s, rid, EventType.VERIFY_RESULT)] == [
        False,
        True,
    ]
    planner = [
        e.payload
        for e in await events_of(s, rid, EventType.LLM_CALLED)
        if e.payload.role == "planner"
    ]
    assert planner and {p.model for p in planner} == {"global.anthropic.claude-sonnet-4-6"}
    assert all(p.provider == "bedrock" and p.cost_usd > 0 for p in planner)
