"""Claude on Bedrock adapter (``anthropic.AsyncAnthropicBedrock``, ``bedrock-runtime``).

Facts this follows (``docs/reference/llm-contracts.md``, "Claude on Bedrock: verified facts"
and "live matrix"):

- No ``temperature``, ``top_p``, ``top_k``. ``thinking`` and ``output_config.effort`` follow the
  model's row in :mod:`app.llm.bedrock_models`: adaptive thinking and effort on Sonnet and Opus
  4.6, effort only on Opus 4.5, neither on Haiku 4.5, effort only on 5.x (adaptive is their
  default).
- ``tool_choice="required"`` is sent as ``any`` when the model accepts it and thinking is off
  (Haiku 4.5, Opus 4.5), else as ``auto``. Either way a reply without a tool call raises
  ``LLMError(INVALID_OUTPUT)``.
- Thinking blocks come back as ``ReasoningPart`` in place and are resent unchanged only to the
  same provider and model. A 400 on a request that carried them is retried once without them.
- Explicit cache breakpoints only: the system block and the last tool.
- ``stop_reason == "refusal"`` raises ``LLMError(BAD_REQUEST)``.

``anthropic`` is imported lazily so a missing AWS setup never breaks import or replay mode.
The SDK's own retries are off: the chain owns retries.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Collection
from typing import Any

from app.contracts.llm import LLMError, LLMErrorKind, LLMRequest, LLMResponse, Usage
from app.llm import translate as tr
from app.llm.bedrock_models import caps_for
from app.llm.errors import is_dns_or_tls, kind_for_status, parse_retry_after
from app.llm.pricing import cost

log = logging.getLogger(__name__)

EFFORT_MAP = {"instant": "low", "low": "low", "medium": "medium", "high": "high"}
DEFAULT_EFFORT = "medium"


def parse_usage(raw: dict[str, Any] | None) -> Usage:
    """Anthropic usage: ``input_tokens`` excludes cache reads and writes, so add them."""
    raw = raw or {}

    def n(key: str, src: dict[str, Any] = raw) -> int:
        value = src.get(key)
        return int(value) if isinstance(value, int) and value > 0 else 0

    cache_read = n("cache_read_input_tokens")
    cache_write = n("cache_creation_input_tokens")
    details = raw.get("output_tokens_details") or {}
    return Usage(
        input_tokens=n("input_tokens") + cache_read + cache_write,
        output_tokens=n("output_tokens"),
        cached_tokens=cache_read,
        cache_write_tokens=cache_write,
        reasoning_tokens=min(n("thinking_tokens", details), n("output_tokens")),
    )


def _as_dict(obj: Any) -> dict[str, Any]:
    if isinstance(obj, dict):
        return obj
    to_dict = getattr(obj, "to_dict", None)
    if callable(to_dict):
        return to_dict(mode="json")
    return obj.model_dump(mode="json", exclude_unset=True)


def classify_exception(exc: BaseException, *, provider: str) -> LLMError:
    """Map ``anthropic`` (and botocore credential) exceptions to ``LLMErrorKind``."""
    import anthropic

    if isinstance(exc, anthropic.APIStatusError):
        status = exc.status_code
        kind = LLMErrorKind.RETRYABLE if status == 529 else kind_for_status(status)
        headers = getattr(getattr(exc, "response", None), "headers", None) or {}
        retry_after = parse_retry_after(headers.get("retry-after"))
        return LLMError(
            kind,
            f"HTTP {status}: {type(exc).__name__}",
            provider=provider,
            status=status,
            retry_after_s=retry_after,
        )
    if isinstance(exc, anthropic.APITimeoutError):
        return LLMError(LLMErrorKind.RETRYABLE, "timeout", provider=provider)
    if isinstance(exc, anthropic.APIConnectionError):
        if is_dns_or_tls(exc):
            return LLMError(LLMErrorKind.DEAD, "DNS or TLS failure", provider=provider)
        return LLMError(LLMErrorKind.RETRYABLE, "connection error", provider=provider)
    name = type(exc).__name__
    if name in ("NoCredentialsError", "NoRegionError", "CredentialsError", "ProfileNotFound"):
        return LLMError(LLMErrorKind.DEAD, f"AWS configuration: {name}", provider=provider)
    if isinstance(exc, anthropic.AnthropicError):
        return LLMError(LLMErrorKind.RETRYABLE, f"client error: {name}", provider=provider)
    return LLMError(LLMErrorKind.RETRYABLE, f"unexpected error: {name}", provider=provider)


class BedrockProvider:
    """One Claude model on Bedrock, addressed by an inference profile ID. Implements
    ``LLMProvider``. ``client`` may be any object with ``messages.create(**kwargs)``."""

    def __init__(
        self,
        *,
        model: str,
        aws_region: str = "us-east-1",
        aws_profile: str | None = None,
        effort: str | None = None,
        name: str = "bedrock",
        client: Any = None,
        strict_tools: Collection[str] = (),
        timeout_s: float = 120.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self.model = model
        self.effort = effort
        self._region = aws_region
        self._profile = aws_profile
        self._client = client
        self._strict = frozenset(strict_tools)
        self._timeout = timeout_s
        self._clock = clock
        self.caps = caps_for(model)
        if self.caps.retires:  # providers are built once per chain, at startup
            log.warning("bedrock_model_deprecated model=%s retires=%s", model, self.caps.retires)

    def __repr__(self) -> str:
        return f"BedrockProvider(name={self.name!r}, model={self.model!r})"

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                import anthropic

                self._client = anthropic.AsyncAnthropicBedrock(
                    aws_region=self._region,
                    aws_profile=self._profile,
                    max_retries=0,
                    timeout=self._timeout,
                )
            except Exception as exc:  # missing extra, bad AWS config
                raise LLMError(
                    LLMErrorKind.DEAD,
                    f"cannot create Bedrock client: {type(exc).__name__}",
                    provider=self.name,
                ) from exc
        return self._client

    def build_kwargs(self, req: LLMRequest) -> dict[str, Any]:
        caps = self.caps
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": req.max_tokens,
            "messages": tr.to_anthropic_messages(
                req.messages, provider=tr.BEDROCK, model=self.model
            ),
        }
        effort = EFFORT_MAP.get(self.effort or req.effort or DEFAULT_EFFORT, DEFAULT_EFFORT)
        if effort in caps.efforts:
            kwargs["output_config"] = {"effort": effort}
        if caps.thinking == "adaptive":
            kwargs["thinking"] = {"type": "adaptive"}
        system = tr.anthropic_system(req.system)
        if system:
            kwargs["system"] = system
        if req.tools:
            kwargs["tools"] = tr.to_anthropic_tools(req.tools, strict=self._strict)
            kwargs["tool_choice"] = {"type": self._tool_choice(req)}
        return kwargs

    def _tool_choice(self, req: LLMRequest) -> str:
        if req.tool_choice == "none":
            return "none"
        forced = self.caps.forced_tool_choice and self.caps.thinking == "omit"
        return "any" if req.tool_choice == "required" and forced else "auto"

    async def _create(self, kwargs: dict[str, Any]) -> Any:
        client = self._get_client()
        try:
            return await client.messages.create(**kwargs)
        except LLMError:
            raise
        except Exception as exc:
            raise classify_exception(exc, provider=self.name) from exc

    async def complete(self, req: LLMRequest) -> LLMResponse:
        kwargs = self.build_kwargs(req)
        started = self._clock()
        try:
            raw = await self._create(kwargs)
        except LLMError as err:
            if err.status != 400 or not tr.has_reasoning(kwargs["messages"]):
                raise
            # Preserved thinking: a 400 here is most likely a changed-history check. Strip
            # every thinking block and retry once; a second failure is classified as usual.
            log.info("bedrock_strip_reasoning_retry provider=%s model=%s", self.name, self.model)
            kwargs = {**kwargs, "messages": tr.strip_reasoning(kwargs["messages"])}
            raw = await self._create(kwargs)
        latency_ms = max(int((self._clock() - started) * 1000), 0)
        return self.parse_response(_as_dict(raw), req, latency_ms)

    def parse_response(self, data: dict[str, Any], req: LLMRequest, latency_ms: int) -> LLMResponse:
        stop_reason = tr.anthropic_stop_reason(data.get("stop_reason"))
        if stop_reason == "refusal":
            details = data.get("stop_details") or {}
            raise LLMError(
                LLMErrorKind.BAD_REQUEST,
                f"refusal (category={details.get('category')})",
                provider=self.name,
            )
        parts = tr.parts_from_anthropic(
            data.get("content") or [], req.call_id_prefix, provider=tr.BEDROCK, model=self.model
        )
        text, calls = tr.split_parts(parts)
        if req.tool_choice == "required" and req.tools and not calls:
            raise LLMError(
                LLMErrorKind.INVALID_OUTPUT,
                "a tool call was required but the reply had none",
                provider=self.name,
            )
        usage = parse_usage(data.get("usage"))
        return LLMResponse(
            text=text,
            tool_calls=calls,
            parts=parts,
            stop_reason=stop_reason,
            usage=usage,
            provider=self.name,
            model=self.model,
            latency_ms=latency_ms,
            cost_usd=cost(usage, self.model),
            request_id=data.get("id"),
        )
