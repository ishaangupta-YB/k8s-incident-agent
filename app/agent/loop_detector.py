"""Loop detector (SCOPE E15, E16).

A step *triggers* when one of these holds, checked in this order:

- ``denied_repeat``: one of its calls repeats a tool-plus-normalized-args hash that policy
  denied earlier (E15);
- ``repeat``: one of its calls repeats a hash for the ``REPEAT_LIMIT``-th time or more;
- ``no_new_evidence``: it ends a streak of ``NO_EVIDENCE_STEPS`` steps in a row that brought
  no new evidence. The streak restarts after a trigger.

A step brings new evidence when a call of it returned output not seen earlier in the run
(compared by :func:`output_digest`, which ignores digits so re-polling ages and counters does
not count), an evidence span was extracted from it, or a mutation of it ran. A step whose
calls only failed, were denied, or only updated the plan brings none.

The detector is pure and crash-safe: it counts triggering steps from state and compares with
``state.loop_trips`` (one ``loop.detected`` per triggering step). The first trip nudges, the
second stops the run as ``inconclusive``. Tool output comes in as ``outputs`` (tool_call_id ->
digest), which the runtime builds from the ``tool.completed`` events: history may be
compacted, the event log is not.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from app.contracts.events import EventType, RunState

REPEAT_LIMIT = 3
NO_EVIDENCE_STEPS = 4
INTERNAL = frozenset({"update_plan", "request_operator_input", "conclude"})

Reason = Literal["repeat", "denied_repeat", "no_new_evidence"]

_DIGITS = re.compile(r"\d+")


def call_hash(tool: str, args: dict[str, Any]) -> str:
    blob = json.dumps({"tool": tool, "args": args}, sort_keys=True, separators=(",", ":"))
    return "sha1:" + hashlib.sha1(blob.encode(), usedforsecurity=False).hexdigest()[:12]


def output_digest(content: str) -> str:
    """Digest of tool output with digit runs masked: "restarts 9, age 12s" and "restarts 10,
    age 14s" are the same observation for loop purposes."""
    norm = _DIGITS.sub("#", content)
    return hashlib.sha1(norm.encode(), usedforsecurity=False).hexdigest()[:16]


class OutputDigests:
    """tool_call_id -> output digest per run, read from ``tool.completed`` events (history
    may be compacted; the event log is not). Incremental: each read fetches only events
    after the last digested seq (the log is append-only, invariant 1)."""

    def __init__(self) -> None:
        self._runs: dict[str, tuple[int, dict[str, str]]] = {}

    async def read(self, store: Any, run_id: str) -> dict[str, str]:
        last, digests = self._runs.get(run_id, (0, {}))
        for e in await store.events_since(run_id, last):
            last = e.seq
            if e.type == EventType.TOOL_COMPLETED:
                digests[e.payload.tool_call_id] = output_digest(e.payload.content)
        self._runs[run_id] = (last, digests)
        return digests

    def forget(self, run_id: str) -> None:
        self._runs.pop(run_id, None)


@dataclass(frozen=True)
class LoopTrip:
    call_hash: str
    count: int
    tool: str | None
    reason: Reason
    action: Literal["nudge", "stop"]


def _step_has_new_evidence(
    state: RunState, call_ids: list[str], seen: set[str], outputs: Mapping[str, str]
) -> bool:
    new = False
    evidence_calls = {e.tool_call_id for e in state.evidence}
    for cid in call_ids:
        call = state.tool_calls.get(cid)
        if call is None or call.status != "completed" or call.tool in INTERNAL:
            continue
        if call.mutating or cid in evidence_calls:
            new = True
        digest = outputs.get(cid)
        if digest is not None and digest not in seen:
            seen.add(digest)
            new = True
    return new


def check(state: RunState, outputs: Mapping[str, str] | None = None) -> LoopTrip | None:
    outputs = outputs or {}
    counts: Counter[str] = Counter()
    denied: set[str] = set()
    seen: set[str] = set()
    streak = 0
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
        if rec.tool_call_ids and all(
            state.tool_calls[c].status in ("completed", "failed")
            for c in rec.tool_call_ids
            if c in state.tool_calls
        ):
            evidence = _step_has_new_evidence(state, rec.tool_call_ids, seen, outputs)
        else:
            # a turn with no calls is no evidence; an unfinished step is not judged yet
            evidence = bool(rec.tool_call_ids)
            if not rec.tool_call_ids and rec.provider is None:
                evidence = True  # the model call has not completed: nothing to judge
        streak = 0 if evidence else streak + 1
        if found is None and streak >= NO_EVIDENCE_STEPS:
            first = rec.step - streak + 1
            found = LoopTrip(f"steps:{first}-{rec.step}", streak, None, "no_new_evidence", "nudge")
        if found is not None:
            streak = 0
            triggers.append(found)
    if len(triggers) <= state.loop_trips:
        return None
    trip = triggers[-1]
    action: Literal["nudge", "stop"] = "nudge" if state.loop_trips == 0 else "stop"
    return LoopTrip(trip.call_hash, trip.count, trip.tool, trip.reason, action)
