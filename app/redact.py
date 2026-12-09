"""Secret redaction (E19, invariant 7). Pure regexes, idempotent: ``redact(redact(x)) ==
redact(x)``.

Runs at the tool boundary before anything is stored, shown to a model or written to memory,
and before truncation, so a secret past the shown lines never reaches the blob unredacted.

Covers AWS access key ids, bearer and basic auth tokens, PEM private key blocks, credentials
in URLs, generic ``key=`` / ``token=`` / ``password=`` / ``secret=`` pairs (``=`` or ``:``,
quoted or bare), email addresses and IPv4 addresses.
"""

from __future__ import annotations

import re
from typing import Any, Final

REDACTED: Final = "[REDACTED]"

_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
    r"(?:[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----|[\s\S]*\Z)"
)
_AUTH_SCHEME = re.compile(r"(?i)\b(bearer|basic)(\s+)[A-Za-z0-9\-._~+/]+=*")
_URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s:@\[\]]+:[^/\s@]+@")
_AWS_ACCESS_KEY = re.compile(r"\b(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA|ANVA|AIPA)[0-9A-Z]{16}\b")
_KV_SECRET = re.compile(
    r"(?i)(\b[\w.-]*(?:key|token|password|passwd|pwd|secret|credentials?)\b[\"']?\s*[=:]\s*)"
    r"(?:\[REDACTED\]|\"[^\"\n]*\"|'[^'\n]*'|[^\s,;&\"'}\]]+)"
)
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_IPV4 = re.compile(rf"(?<![\d.]){_OCTET}(?:\.{_OCTET}){{3}}(?!\.?\d)")


def redact(text: str) -> str:
    """Replace secrets in ``text`` with ``[REDACTED]``. Idempotent."""
    if not text:
        return text
    out = _PRIVATE_KEY.sub(REDACTED, text)
    out = _AUTH_SCHEME.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", out)
    out = _URL_USERINFO.sub(lambda m: f"{m.group(1)}{REDACTED}@", out)
    out = _AWS_ACCESS_KEY.sub(REDACTED, out)
    out = _KV_SECRET.sub(lambda m: f"{m.group(1)}{REDACTED}", out)
    out = _EMAIL.sub(REDACTED, out)
    return _IPV4.sub(REDACTED, out)


def redact_obj(value: Any) -> Any:
    """Redact every string inside a JSON-like value. Returns a new value."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: redact_obj(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact_obj(v) for v in value]
    return value
