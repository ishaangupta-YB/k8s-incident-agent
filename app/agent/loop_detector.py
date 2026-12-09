"""Minimal loop detector (E15, E16). P4 lane E adds "no new evidence".

A step *triggers* when one of its calls repeats a tool-plus-normalized-args hash for the third
time, or repeats a call that policy denied. The detector is pure and crash-safe: it counts
triggering steps from state and compares with ``state.loop_trips`` (one ``loop.detected`` per
triggering step). The first trip nudges, the second stops the run as ``inconclusive``.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from typing import Any, Literal

from app.contracts.events import RunState

REPEAT_LIMIT = 3


def call_hash(tool: str, args: dict[str, Any]) -> str:
    blob = json.dumps({"tool": tool, "args": args}, sort_keys=True, separators=(",", ":"))
    return "sha1:" + hashlib.sha1(blob.encode(), usedforsecurity=False).hexdigest()[:12]


@dataclass(frozen=True)
class LoopTrip:
    call_hash: str
    count: int
    tool: str
    reason: Literal["repeat", "denied_repeat"]
    action: Literal["nudge", "stop"]


def check(state: RunState) -> LoopTrip | None:
    counts: Counter[str] = Counter()
    denied: set[str] = set()
    triggers: list[LoopTrip] = []
    for rec in state.steps:
        found: LoopTrip | None = None
        for cid in rec.tool_call_ids:
            call = state.tool_calls.get(cid)
            if call is None:
                continue
            h = call_hash(call.tool, call.args)
            counts[h] += 1
            if found is None and h in denied:
                found = LoopTrip(h, counts[h], call.tool, "denied_repeat", "nudge")
            elif found is None and counts[h] >= REPEAT_LIMIT:
                found = LoopTrip(h, counts[h], call.tool, "repeat", "nudge")
            if call.error_class == "policy":
                denied.add(h)
        if found is not None:
            triggers.append(found)
    if len(triggers) <= state.loop_trips:
        return None
    trip = triggers[-1]
    action: Literal["nudge", "stop"] = "nudge" if state.loop_trips == 0 else "stop"
    return LoopTrip(trip.call_hash, trip.count, trip.tool, trip.reason, action)
