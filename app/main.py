"""ASGI entry point (PHASES P2 tasks 2, 3 and 6).

``create_app()`` builds the services once in the lifespan, runs startup recovery (E38), and
starts one maintenance task that expires approvals (E4, every ``approval_check_s``) and
re-drives runs whose lease expired while this process was up (a crashed peer). When
``web/dist`` exists it is served at ``/``, so ``make sim`` is one process.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import ApiError, Debouncer, EventHub, error_response, router
from app.api_memory import router as memory_router
from app.clock import parse_iso, utc_now
from app.config import Settings, load_settings
from app.contracts.common import RunStatus
from app.otel import OtelExporter
from app.services import Services, build_services

log = logging.getLogger("app")
WEB_DIST = Path(__file__).resolve().parent.parent / "web" / "dist"


async def maintenance(services: Services, every_s: float) -> None:
    """Expire approvals past ``expires_at`` and recover runs with expired leases."""
    ex = services.executor
    tick = 0
    while True:
        await asyncio.sleep(every_s)
        tick += 1
        try:
            for st in await services.store.list_runs(500):
                pa = st.pending_approval
                if (
                    st.status == RunStatus.WAITING_APPROVAL
                    and pa is not None
                    and parse_iso(pa.request.expires_at) <= utc_now()
                ):
                    log.info("approval_expired run_id=%s approval_id=%s", st.run_id, pa.approval_id)
                    with contextlib.suppress(Exception):
                        await ex.expire_approval(st.run_id, pa.approval_id)
            if tick % 2 == 0:
                await ex.recover_on_startup()
        except Exception:
            log.exception("maintenance_failed")


def create_app(settings: Settings | None = None, services: Services | None = None) -> FastAPI:
    cfg = settings or (services.settings if services else load_settings())
    logging.basicConfig(
        level=cfg.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        s = services or build_services(cfg)
        app.state.services = s
        app.state.hub = EventHub()
        app.state.debouncer = Debouncer(cfg.debounce_s, cooldown_s=cfg.cooldown_s)
        s.store.add_listener(app.state.hub.on_event)
        exporter = None
        if cfg.otel_enabled:
            exporter = OtelExporter(
                s.store, cfg.otel_endpoint, capture_content=cfg.otel_capture_content
            )
            s.store.add_listener(exporter.on_event)
            log.info("otel_enabled endpoint=%s", cfg.otel_endpoint)
        recovered = await s.executor.recover_on_startup()
        log.info("startup_recovery runs=%d", len(recovered))
        task = asyncio.create_task(maintenance(s, cfg.approval_check_s), name="maintenance")
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            s.store.remove_listener(app.state.hub.on_event)
            if exporter is not None:
                s.store.remove_listener(exporter.on_event)
                await exporter.drain()
            for t in list(s.executor._tasks.values()):
                t.cancel()
            if services is None:
                await s.close()

    app = FastAPI(title="k8s-incident-agent", version="0.2.0", lifespan=lifespan)

    @app.exception_handler(ApiError)
    async def api_error(_: Request, exc: ApiError) -> JSONResponse:
        return error_response(exc.status, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(x) for x in first.get("loc", ()))
        return error_response(422, "invalid_request", f"{where}: {first.get('msg', 'invalid')}")

    @app.exception_handler(Exception)
    async def internal(_: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled_error")
        return error_response(500, "internal", type(exc).__name__)

    app.include_router(router)
    app.include_router(memory_router)

    if WEB_DIST.is_dir():
        app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets", check_dir=False), "assets")

        @app.get("/", include_in_schema=False)
        async def index() -> FileResponse:
            return FileResponse(WEB_DIST / "index.html")

        @app.get("/{path:path}", include_in_schema=False)
        async def static(path: str) -> FileResponse:
            if path.startswith("api/"):
                raise ApiError(404, "not_found", f"no route /{path}")
            f = (WEB_DIST / path).resolve()
            if not f.is_relative_to(WEB_DIST) or not f.is_file():
                return FileResponse(WEB_DIST / "index.html")  # hash routing: one page
            return FileResponse(f)

    return app


app = create_app()
