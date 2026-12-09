"""HTTP and transport error classification shared by the Mercury chat and Decide clients.

Table: ``docs/reference/llm-contracts.md`` ("Error classification"), SCOPE section 11.
Messages never include request bodies or keys.
"""

from __future__ import annotations

import socket
import ssl
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

from app.contracts.llm import LLMError, LLMErrorKind

DEAD_STATUSES = frozenset({401, 402, 403, 404})
BAD_REQUEST_STATUSES = frozenset({400, 413, 422})
RETRYABLE_4XX = frozenset({408, 409, 425, 429})
_MAX_BODY = 300


def kind_for_status(status: int) -> LLMErrorKind:
    if status in DEAD_STATUSES:
        return LLMErrorKind.DEAD
    if status in RETRYABLE_4XX or status >= 500:
        return LLMErrorKind.RETRYABLE
    return LLMErrorKind.BAD_REQUEST


def parse_retry_after(value: str | None) -> float | None:
    """``Retry-After`` as seconds (delta-seconds or an HTTP date)."""
    if not value:
        return None
    value = value.strip()
    try:
        return max(float(value), 0.0)
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max((when - datetime.now(UTC)).total_seconds(), 0.0)


def _error_summary(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:_MAX_BODY]
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            parts = [str(err.get(k)) for k in ("type", "code", "message") if err.get(k)]
            return ": ".join(parts)[:_MAX_BODY]
        if "detail" in body:
            return str(body["detail"])[:_MAX_BODY]
    return str(body)[:_MAX_BODY]


def error_from_response(response: httpx.Response, *, provider: str) -> LLMError:
    status = response.status_code
    return LLMError(
        kind_for_status(status),
        f"HTTP {status}: {_error_summary(response)}",
        provider=provider,
        status=status,
        retry_after_s=parse_retry_after(response.headers.get("retry-after")),
    )


def is_dns_or_tls(exc: BaseException) -> bool:
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, ssl.SSLError | ssl.CertificateError | socket.gaierror):
            return True
        text = str(cur).lower()
        if "name or service not known" in text or "nodename nor servname" in text:
            return True
        if "certificate verify failed" in text:
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def error_from_transport(exc: httpx.TransportError, *, provider: str) -> LLMError:
    """Timeouts and resets are retryable; DNS and TLS failures mean dead (SCOPE section 2)."""
    if isinstance(exc, httpx.TimeoutException):
        return LLMError(LLMErrorKind.RETRYABLE, f"timeout: {type(exc).__name__}", provider=provider)
    if is_dns_or_tls(exc):
        return LLMError(
            LLMErrorKind.DEAD, f"DNS or TLS failure: {type(exc).__name__}", provider=provider
        )
    return LLMError(
        LLMErrorKind.RETRYABLE, f"transport error: {type(exc).__name__}", provider=provider
    )
