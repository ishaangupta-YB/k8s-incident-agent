"""Token estimates for context budgets and the UI context bar (SCOPE §12).

A fixed ratio of about 4 characters per token, plus a small per-message overhead. Providers
tokenize differently (Mercury, Claude), and the exact count only exists after the call, in
``llm.called.usage``. The estimate is deterministic and cheap, which is what a budget that is
checked before every call needs; the meter shows the real counts.
"""

from __future__ import annotations

import json
import math

from app.contracts.llm import (
    Message,
    ReasoningPart,
    TextPart,
    ToolCallPart,
    ToolResultPart,
    ToolSpec,
)

CHARS_PER_TOKEN = 4
MESSAGE_OVERHEAD = 4


def estimate(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def message_tokens(m: Message) -> int:
    n = MESSAGE_OVERHEAD
    for p in m.parts:
        if isinstance(p, TextPart):
            n += estimate(p.text)
        elif isinstance(p, ToolCallPart):
            n += estimate(p.name) + estimate(json.dumps(p.args, sort_keys=True))
        elif isinstance(p, ToolResultPart):
            n += estimate(p.content)
        elif isinstance(p, ReasoningPart):
            n += estimate(json.dumps(p.data, sort_keys=True))
    return n


def history_tokens(history: list[Message]) -> int:
    return sum(message_tokens(m) for m in history)


def tools_tokens(tools: list[ToolSpec]) -> int:
    return sum(
        estimate(t.name) + estimate(t.description) + estimate(json.dumps(t.json_schema))
        for t in tools
    )
