"""Shared setup for the P2 integration tests: real services (store, persisted SimCluster,
registry, policy, verifier, annotator) with the replay planner and the offline judge."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx

from app.config import load_settings
from app.contracts.events import EventType, RunState
from app.main import create_app
from app.services import Services, build_services

OP = "alice"
EDIT_TO_RESTART = {
    "decision": "edit",
    "operator": OP,
    "edited_tool": "restart_deployment",
    "edited_args": {"ns": "demo", "name": "api"},
    "reason": "Try the lower-risk restart first.",
}


def settings_for(tmp: Path, **env: str) -> Any:
    base = {
        "REPLAY": "1",
        "DB_PATH": str(tmp / "agent.db"),
        "SIM_STATE_PATH": str(tmp / "sim.pkl"),
        "REPLAY_PATH": str(tmp / "no-recording.jsonl"),
        "DEBOUNCE_S": "0",
        "APPROVAL_CHECK_S": "3600",
        "LOG_LEVEL": "WARNING",
    }
    return load_settings({**base, **env})


def services_for(tmp: Path, **env: str) -> Services:
    return build_services(settings_for(tmp, **env))


@contextlib.asynccontextmanager
async def api_client(services: Services) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(services.settings, services)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client


async def wait_until(services: Services, run_id: str, pred: Any, timeout_s: float = 30) -> RunState:
    """Poll the stored state until ``pred(state)`` holds (drives run in background tasks)."""
    deadline = asyncio.get_running_loop().time() + timeout_s
    while True:
        st = await services.store.load(run_id)
        if pred(st):
            return st
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"timeout; status={st.status} seq={st.seq}")
        await asyncio.sleep(0.02)


def waiting_approval(st: RunState) -> bool:
    return st.pending_approval is not None


async def start_demo_run(client: httpx.AsyncClient) -> str:
    r = await client.post("/api/sim/faults", json={"fault": "bad_deploy_oom", "operator": OP})
    assert r.status_code == 200, r.text
    return r.json()["run"]["run_id"]


async def events_of(services: Services, run_id: str, type_: EventType) -> list[Any]:
    return [e for e in await services.store.events_since(run_id, 0) if e.type == type_]
