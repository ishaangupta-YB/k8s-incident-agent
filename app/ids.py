"""Identifier helpers. IDs are ULIDs or prefixed strings, never auto-increment (CLAUDE.md).

Formats used across the codebase:

- run:        ``run_<ULID>``
- approval:   ``ap_<ULID>``
- blob:       ``blob_<ULID>``
- memory:     ``mem_<ULID>``
- tool call:  ``tc_<run_id>_<step>_<n>`` (ours; adapters map provider IDs onto it)
- tool idem:  ``<run_id>:<step>:<tool_call_id>`` (SCOPE section 7)
"""

from __future__ import annotations

import os
import time

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def new_ulid(timestamp_ms: int | None = None) -> str:
    """Return a 26-character Crockford base32 ULID (48-bit time, 80-bit randomness)."""
    ms = int(time.time() * 1000) if timestamp_ms is None else timestamp_ms
    if not 0 <= ms < 2**48:
        raise ValueError("timestamp out of ULID range")
    value = (ms << 80) | int.from_bytes(os.urandom(10), "big")
    chars = []
    for _ in range(26):
        chars.append(_CROCKFORD[value & 0x1F])
        value >>= 5
    return "".join(reversed(chars))


def new_id(prefix: str) -> str:
    return f"{prefix}_{new_ulid()}"


def new_run_id() -> str:
    return new_id("run")


def new_approval_id() -> str:
    return new_id("ap")


def new_blob_id() -> str:
    return new_id("blob")


def call_id_prefix(run_id: str, step: int) -> str:
    """Prefix handed to adapters in ``LLMRequest.call_id_prefix``."""
    return f"tc_{run_id}_{step}"


def tool_call_id(run_id: str, step: int, n: int) -> str:
    return f"{call_id_prefix(run_id, step)}_{n}"


def tool_idem_key(run_id: str, step: int, tool_call_id_: str) -> str:
    """Idempotency key for one tool call, stable across retries and restarts."""
    return f"{run_id}:{step}:{tool_call_id_}"


def tool_started_event_key(idem_key: str, attempt: int) -> str:
    """Event-table ``idem_key`` for ``tool.started``: one row per attempt."""
    return f"{idem_key}#{attempt}"
