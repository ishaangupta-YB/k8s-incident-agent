"""Tool boundary text processing (invariant 7), in this order:

1. redact secrets (before anything is stored or truncated, so a secret on line 201 never
   reaches the blob unredacted),
2. strip control characters (keep newline and tab),
3. neutralise ``<tool_result`` / ``</tool_result`` so untrusted text cannot close or forge
   the provenance wrapper,
4. truncate to the top ``max_lines`` lines; the caller stores the full processed text as a
   blob and the shown content ends with a footer naming the ``fetch_blob`` handle.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.redact import redact

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f​-‏‪-‮⁦-⁩]")
_WRAPPER_TAG = re.compile(r"<(/?)(tool_result)", re.IGNORECASE)
MAX_LINE_CHARS = 4000


def strip_control(text: str) -> str:
    return _CONTROL.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))


def neutralise_wrapper(text: str) -> str:
    return _WRAPPER_TAG.sub(lambda m: f"&lt;{m.group(1)}{m.group(2)}", text)


def sanitize(text: str) -> str:
    """Redact, strip control characters, neutralise wrapper tags. Idempotent."""
    return neutralise_wrapper(strip_control(redact(text)))


@dataclass(frozen=True)
class Truncated:
    shown: str
    total_lines: int
    shown_lines: int
    truncated: bool


def truncate(text: str, max_lines: int) -> Truncated:
    lines = text.split("\n")
    clipped = [
        ln if len(ln) <= MAX_LINE_CHARS else ln[:MAX_LINE_CHARS] + " [line clipped]"
        for ln in lines[:max_lines]
    ]
    cut = len(lines) > max_lines or any(len(ln) > MAX_LINE_CHARS for ln in lines[:max_lines])
    return Truncated("\n".join(clipped), len(lines), len(clipped), cut)


def truncation_footer(shown: int, total: int, blob_id: str) -> str:
    return (
        f"[truncated: showing lines 1-{shown} of {total}; read more with "
        f'fetch_blob(handle="{blob_id}", offset_line={shown})]'
    )
