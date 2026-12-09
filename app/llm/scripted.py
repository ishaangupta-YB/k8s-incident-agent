"""Scripted and recorded providers: tests and ``REPLAY=1`` run with no credentials.

- :class:`ScriptedLLM` answers from a list (any role, in order), a per-role mapping, or a
  recorded JSONL file keyed by ``(role, call index within that role)``. It never keys on a
  request hash: history holds seqs and timestamps that differ between recording and replay.
  Running out of answers raises ``LLMError(DEAD)`` so the chain shows the failure.
- :class:`RecordingLLM` wraps a live provider (normally a chain) and appends one JSONL line
  per call: ``{kind, role, index, hash, request, response | error}``. The hash is for
  diagnostics only.
- :class:`ScriptedJudge` and :class:`RecordingJudge` do the same for the judge.

Replayed tool call IDs are rewritten to the replaying request's ``call_id_prefix`` (the run ID
differs between recording and replay), keeping ``n`` in emission order.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from app.contracts.common import ModelRole
from app.contracts.llm import (
    DecisionResult,
    FailoverNotice,
    Judge,
    JudgeState,
    LLMError,
    LLMErrorKind,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    ProviderChainExhausted,
    ProviderHealth,
    Question,
    ToolCallPart,
)

LLMItem = LLMResponse | LLMError | ProviderChainExhausted | Callable[[LLMRequest], LLMResponse]
JudgeItem = (
    DecisionResult
    | LLMError
    | ProviderChainExhausted
    | Callable[[JudgeState, dict[str, Question]], DecisionResult]
)
ANY = "*"
_QUESTIONS = TypeAdapter(dict[str, Question])


# ---------------------------------------------------------------------------
# Serialisation of recorded lines
# ---------------------------------------------------------------------------


def request_hash(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(raw.encode()).hexdigest()[:16]


def error_to_json(exc: BaseException) -> dict[str, Any]:
    if isinstance(exc, ProviderChainExhausted):
        return {
            "type": "chain_exhausted",
            "role": exc.role,
            "retryable": exc.retryable,
            "errors": [error_to_json(e) for e in exc.errors],
            "failovers": [f.model_dump(mode="json") for f in exc.failovers],
        }
    assert isinstance(exc, LLMError)
    return {
        "type": "llm_error",
        "kind": exc.kind.value,
        "message": exc.message,
        "provider": exc.provider,
        "status": exc.status,
        "retry_after_s": exc.retry_after_s,
    }


def error_from_json(data: dict[str, Any]) -> LLMError | ProviderChainExhausted:
    if data.get("type") == "chain_exhausted":
        errors = [error_from_json(e) for e in data.get("errors", [])]
        return ProviderChainExhausted(
            data["role"],
            [e for e in errors if isinstance(e, LLMError)],
            [FailoverNotice.model_validate(f) for f in data.get("failovers", [])],
            retryable=bool(data.get("retryable", True)),
        )
    return LLMError(
        LLMErrorKind(data["kind"]),
        data.get("message", ""),
        provider=data.get("provider", ""),
        status=data.get("status"),
        retry_after_s=data.get("retry_after_s"),
    )


def load_recordings(path: str | Path, kind: str) -> dict[str, list[dict[str, Any]]]:
    """Read a recording file: ``{role: [line, ...]}`` ordered by index, for one ``kind``."""
    by_role: dict[str, list[dict[str, Any]]] = {}
    for raw in Path(path).read_text().splitlines():
        if not raw.strip():
            continue
        line = json.loads(raw)
        if line.get("kind") == kind:
            by_role.setdefault(line["role"], []).append(line)
    for lines in by_role.values():
        lines.sort(key=lambda line: line["index"])
    return by_role


def remap_call_ids(resp: LLMResponse, prefix: str) -> LLMResponse:
    """Rewrite tool call IDs to ``<prefix>_<n>`` in emission order, in ``parts`` too."""
    if not resp.tool_calls:
        return resp
    new_ids = {c.id: f"{prefix}_{n}" for n, c in enumerate(resp.tool_calls)}
    if all(k == v for k, v in new_ids.items()):
        return resp

    def fix(c: ToolCallPart) -> ToolCallPart:
        return c.model_copy(update={"id": new_ids[c.id]})

    calls = [fix(c) for c in resp.tool_calls]
    parts = [fix(p) if isinstance(p, ToolCallPart) else p for p in resp.parts]
    return resp.model_copy(update={"tool_calls": calls, "parts": parts})


class _Queues:
    """Answers per role (``ANY`` for a plain list), served by call index within the role."""

    def __init__(self, items: Mapping[str, Sequence[Any]]) -> None:
        self.items = {role: list(seq) for role, seq in items.items()}
        self.counts: dict[str, int] = {}

    def next(self, role: str, provider: str) -> Any:
        key = role if role in self.items else ANY
        index = self.counts.get(key, 0)
        self.counts[key] = index + 1
        queue = self.items.get(key, [])
        if index >= len(queue):
            raise LLMError(
                LLMErrorKind.DEAD,
                f"no recorded response for ({role}, {index})",
                provider=provider,
            )
        return queue[index]


# ---------------------------------------------------------------------------
# Chat models
# ---------------------------------------------------------------------------


class ScriptedLLM:
    """Implements ``LLMProvider`` (and the ``ProviderChain`` surface, so it can stand in for
    a chain in replay mode)."""

    def __init__(
        self,
        script: Sequence[LLMItem] | Mapping[ModelRole, Sequence[LLMItem]] = (),
        *,
        name: str = "scripted",
        model: str = "scripted",
        role: ModelRole = "planner",
        remap_ids: bool = True,
    ) -> None:
        items = dict(script) if isinstance(script, Mapping) else {ANY: list(script)}
        self._queues = _Queues(items)
        self.name = name
        self.model = model
        self.role = role
        self.remap_ids = remap_ids
        self.requests: list[LLMRequest] = []
        self._down = False

    @classmethod
    def from_jsonl(cls, path: str | Path, **kw: Any) -> ScriptedLLM:
        script: dict[str, list[LLMItem]] = {}
        for role, lines in load_recordings(path, "llm").items():
            script[role] = [
                error_from_json(line["error"])
                if "error" in line
                else LLMResponse.model_validate(line["response"])
                for line in lines
            ]
        kw.setdefault("name", "replay")
        return cls(script, **kw)  # type: ignore[arg-type]

    async def complete(self, req: LLMRequest) -> LLMResponse:
        self.requests.append(req)
        if self._down:
            raise LLMError(LLMErrorKind.DEAD, "simulated outage", provider=self.name)
        item = self._queues.next(req.role, self.name)
        if isinstance(item, LLMError | ProviderChainExhausted):
            raise item
        resp = item(req) if callable(item) else item
        return remap_call_ids(resp, req.call_id_prefix) if self.remap_ids else resp

    def health(self) -> list[ProviderHealth]:
        state = "simulated_outage" if self._down else "healthy"
        return [ProviderHealth(name=self.name, role=self.role, model=self.model, state=state)]

    def simulate_outage(self, provider: str, enabled: bool = True) -> None:
        if provider == self.name:
            self._down = enabled


class _Recorder:
    def __init__(self, path: str | Path, kind: str) -> None:
        self.path = Path(path)
        self.kind = kind
        self.counts: dict[str, int] = {}

    def claim(self, role: str) -> int:
        index = self.counts.get(role, 0)
        self.counts[role] = index + 1
        return index

    def _append(self, line: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    async def write(self, role: str, index: int, request: Any, outcome: dict[str, Any]) -> None:
        line = {
            "kind": self.kind,
            "role": role,
            "index": index,
            "hash": request_hash(request),
            "request": request,
            **outcome,
        }
        await asyncio.to_thread(self._append, json.dumps(line, sort_keys=True))


class RecordingLLM:
    """Wraps a live provider or chain and records every call for replay (``make record``)."""

    def __init__(self, inner: LLMProvider, path: str | Path) -> None:
        self.inner = inner
        self.name = inner.name
        self.model = str(getattr(inner, "model", ""))
        self.role: ModelRole = getattr(inner, "role", "planner")
        self._rec = _Recorder(path, "llm")

    async def complete(self, req: LLMRequest) -> LLMResponse:
        index = self._rec.claim(req.role)
        payload = req.model_dump(mode="json")
        try:
            resp = await self.inner.complete(req)
        except (LLMError, ProviderChainExhausted) as exc:
            await self._rec.write(req.role, index, payload, {"error": error_to_json(exc)})
            raise
        await self._rec.write(req.role, index, payload, {"response": resp.model_dump(mode="json")})
        return resp

    def health(self) -> list[ProviderHealth]:
        health = getattr(self.inner, "health", None)
        return health() if callable(health) else []

    def simulate_outage(self, provider: str, enabled: bool = True) -> None:
        simulate = getattr(self.inner, "simulate_outage", None)
        if callable(simulate):
            simulate(provider, enabled)


# ---------------------------------------------------------------------------
# Judges
# ---------------------------------------------------------------------------


class ScriptedJudge:
    """Implements ``Judge`` (and the ``JudgeChain`` surface) from a list or a recording."""

    def __init__(
        self,
        script: Sequence[JudgeItem] = (),
        *,
        name: str = "scripted_judge",
        model: str = "scripted",
    ) -> None:
        self._queues = _Queues({ANY: list(script)})
        self.name = name
        self.model = model
        self.role: ModelRole = "judge"
        self.calls: list[tuple[JudgeState, dict[str, Question]]] = []
        self._down = False

    @classmethod
    def from_jsonl(cls, path: str | Path, **kw: Any) -> ScriptedJudge:
        lines = load_recordings(path, "judge").get("judge", [])
        script: list[JudgeItem] = [
            error_from_json(line["error"])
            if "error" in line
            else DecisionResult.model_validate(line["response"])
            for line in lines
        ]
        kw.setdefault("name", "replay_judge")
        return cls(script, **kw)

    async def decide(self, state: JudgeState, questions: dict[str, Question]) -> DecisionResult:
        self.calls.append((state, questions))
        if self._down:
            raise LLMError(LLMErrorKind.DEAD, "simulated outage", provider=self.name)
        item = self._queues.next("judge", self.name)
        if isinstance(item, LLMError | ProviderChainExhausted):
            raise item
        return item(state, questions) if callable(item) else item

    def health(self) -> list[ProviderHealth]:
        state = "simulated_outage" if self._down else "healthy"
        return [ProviderHealth(name=self.name, role="judge", model=self.model, state=state)]

    def simulate_outage(self, provider: str, enabled: bool = True) -> None:
        if provider == self.name:
            self._down = enabled


class RecordingJudge:
    """Wraps a live judge or judge chain and records every call for replay."""

    def __init__(self, inner: Judge, path: str | Path) -> None:
        self.inner = inner
        self.name = inner.name
        self.role: ModelRole = "judge"
        self._rec = _Recorder(path, "judge")

    async def decide(self, state: JudgeState, questions: dict[str, Question]) -> DecisionResult:
        index = self._rec.claim("judge")
        payload = {"state": state, "questions": _QUESTIONS.dump_python(questions, mode="json")}
        try:
            result = await self.inner.decide(state, questions)
        except (LLMError, ProviderChainExhausted) as exc:
            await self._rec.write("judge", index, payload, {"error": error_to_json(exc)})
            raise
        await self._rec.write("judge", index, payload, {"response": result.model_dump(mode="json")})
        return result

    def health(self) -> list[ProviderHealth]:
        health = getattr(self.inner, "health", None)
        return health() if callable(health) else []

    def simulate_outage(self, provider: str, enabled: bool = True) -> None:
        simulate = getattr(self.inner, "simulate_outage", None)
        if callable(simulate):
            simulate(provider, enabled)
