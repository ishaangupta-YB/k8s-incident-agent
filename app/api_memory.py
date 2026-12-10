"""Long-term memory routes (SCOPE §9, E35, ADR-026): list promoted memories and the
operator's "Promote to memory". Split from ``app/api.py`` to keep files small."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request

from app.agent.deps import Run
from app.api import ApiError, _get, svc
from app.contracts import api as m
from app.memory import Memory, PromotionError

log = logging.getLogger("app.api")
router = APIRouter()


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
    images: dict[str, str | None] = {}  # one snapshot per target, not per row
    items = [
        m.MemoryItem(
            id=r.id, kind=r.kind, scope=r.scope, content=r.content,
            source_run_id=r.source_run_id, created_at=r.created_at,
            last_validated_at=r.last_validated_at, ttl_days=r.ttl_days,
            promoted_by=r.promoted_by, stale=await mem.stale(r, images),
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
