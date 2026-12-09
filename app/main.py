"""ASGI entry point.

P0: a runnable skeleton with ``/healthz`` only. P2 wires config, store, provider chains, judge
chain, backend selection, executor, the routes in ``app/api.py`` and the built UI.
"""

from __future__ import annotations

from fastapi import FastAPI

from app.config import load_settings
from app.contracts import CONTRACT_VERSION
from app.contracts.api import HealthResponse

settings = load_settings()

app = FastAPI(title="k8s-incident-agent", version="0.0.0")


@app.get("/healthz", response_model=HealthResponse)
async def healthz() -> HealthResponse:
    return HealthResponse(
        status="ok",
        version=app.version,
        contract_version=CONTRACT_VERSION,
        backend=settings.backend,
        llm_mode=settings.llm_mode,
    )
