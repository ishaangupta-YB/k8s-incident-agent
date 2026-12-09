"""Mercury chat adapter (OpenAI-compatible ``/chat/completions``) over ``httpx.AsyncClient``.

No OpenAI SDK, no temperature, explicit ``reasoning_effort``. Tool call ``arguments`` arrive as
JSON strings and are parsed here; bad JSON raises ``LLMError(INVALID_OUTPUT)`` with the raw
text so the chain can send a repair prompt. Usage is read from both the ``*_details`` shape
and top-level keys. Response shapes follow ``tests/fixtures/live/mercury_chat_*.json``.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

import httpx

from app.contracts.llm import LLMError, LLMErrorKind, LLMRequest, LLMResponse, Usage
from app.llm import translate as tr
from app.llm.errors import error_from_response, error_from_transport
from app.llm.pricing import cost

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.inceptionlabs.ai/v1"
DEFAULT_EFFORT = "medium"
"""Sent when neither the chain entry nor the request names one: the documented default is
inconsistent (NEEDS_INPUT D4), so the adapter never relies on it."""


def _int(value: Any) -> int:
    return int(value) if isinstance(value, int | float) and value > 0 else 0


def parse_usage(raw: dict[str, Any] | None) -> Usage:
    """Normalise Mercury usage. Cached and reasoning tokens may sit under
    ``prompt_tokens_details`` / ``completion_tokens_details`` or at the top level."""
    raw = raw or {}
    prompt_details = raw.get("prompt_tokens_details") or {}
    completion_details = raw.get("completion_tokens_details") or {}
    cached = _int(prompt_details.get("cached_tokens")) or _int(raw.get("cached_input_tokens"))
    cached = cached or _int(raw.get("cached_tokens"))
    reasoning = _int(completion_details.get("reasoning_tokens")) or _int(
        raw.get("reasoning_tokens")
    )
    input_tokens = _int(raw.get("prompt_tokens")) or _int(raw.get("input_tokens"))
    output_tokens = _int(raw.get("completion_tokens")) or _int(raw.get("output_tokens"))
    return Usage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=min(cached, input_tokens) if input_tokens else cached,
        reasoning_tokens=min(reasoning, output_tokens) if output_tokens else reasoning,
    )


class MercuryProvider:
    """One Mercury chat model. Implements ``LLMProvider``."""

    def __init__(
        self,
        *,
        model: str = "mercury-3",
        api_key: str | None,
        base_url: str = DEFAULT_BASE_URL,
        effort: str | None = None,
        name: str = "mercury",
        client: httpx.AsyncClient | None = None,
        timeout_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self.model = model
        self.effort = effort
        self._api_key = api_key
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._client = client
        self._timeout = timeout_s
        self._clock = clock

    def __repr__(self) -> str:
        return f"MercuryProvider(name={self.name!r}, model={self.model!r})"

    def build_body(self, req: LLMRequest) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": tr.to_openai_messages(req.system, req.messages),
            "max_tokens": req.max_tokens,
            "reasoning_effort": self.effort or req.effort or DEFAULT_EFFORT,
        }
        if req.tools:
            body["tools"] = tr.to_openai_tools(req.tools)
            body["tool_choice"] = req.tool_choice
        return body

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    async def complete(self, req: LLMRequest) -> LLMResponse:
        if not self._api_key:
            raise LLMError(LLMErrorKind.DEAD, "no Mercury API key configured", provider=self.name)
        body = self.build_body(req)
        headers = {"Authorization": f"Bearer {self._api_key}"}
        started = self._clock()
        try:
            resp = await self._http().post(self._url, json=body, headers=headers)
        except httpx.TransportError as exc:
            raise error_from_transport(exc, provider=self.name) from exc
        latency_ms = max(int((self._clock() - started) * 1000), 0)
        if resp.status_code >= 400:
            err = error_from_response(resp, provider=self.name)
            log.info(
                "llm_error provider=%s model=%s status=%s kind=%s",
                self.name,
                self.model,
                err.status,
                err.kind.value,
            )
            raise err
        try:
            data = resp.json()
            choice = data["choices"][0]
            message = choice["message"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(
                LLMErrorKind.RETRYABLE, "malformed Mercury response body", provider=self.name
            ) from exc
        return self.parse_response(data, message, choice.get("finish_reason"), req, latency_ms)

    def parse_response(
        self,
        data: dict[str, Any],
        message: dict[str, Any],
        finish_reason: str | None,
        req: LLMRequest,
        latency_ms: int,
    ) -> LLMResponse:
        parts = tr.parts_from_openai(
            message, req.call_id_prefix, model=self.model, provider=self.name
        )
        text, calls = tr.split_parts(parts)
        if req.tool_choice == "required" and req.tools and not calls:
            raise LLMError(
                LLMErrorKind.INVALID_OUTPUT,
                "a tool call was required but the reply had none",
                provider=self.name,
            )
        usage = parse_usage(data.get("usage"))
        model = str(data.get("model") or self.model)
        return LLMResponse(
            text=text,
            tool_calls=calls,
            parts=parts,
            stop_reason=tr.openai_stop_reason(finish_reason),
            usage=usage,
            provider=self.name,
            model=model,
            latency_ms=latency_ms,
            cost_usd=cost(usage, model),
            request_id=data.get("id"),
        )
