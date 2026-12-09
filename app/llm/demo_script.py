"""The deterministic planner behind ``REPLAY=1`` when no recording exists (SCOPE §3 demo).

A small rule-based agent that reads the canonical history in each ``LLMRequest`` and decides
the next turn the way the demo story needs, so it works against the live SimCluster (pod names
come from the tool output, never from constants). It is not a model and it says so:
``provider="replay"``, ``model="demo-script"``, zero cost.

Story for ``bad_deploy_oom`` (the operator part comes from the console or
``scripts/demo_curl.sh``):

1. ``update_plan`` with two hypotheses, then ``list_pods``, ``get_deployment``,
   ``rollout_history``.
2. ``get_events``. The events name a pod that was already evicted.
3. ``get_logs`` on that pod gets NotFound (E9). 4. ``list_pods`` again. 5. ``get_logs`` on a
   current crash looping pod: OOMKilled, ``ALLOC_MB=256`` over a 128Mi limit.
6. ``update_plan`` (bad rollout supported) and ``rollout_undo`` (approval; the operator may
   edit it to ``restart_deployment``).
7. If verify fails: ``rollout_history`` again, then ``rollout_undo`` to the last revision that
   ran the previous image (approval). 8. Verify passes: ``conclude(resolved)``.

Rejections, policy denials, stale approvals and a self-healed target each have a reasonable
branch, so an operator who deviates from the script still gets a sensible run.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.contracts.llm import (
    LLMRequest,
    LLMResponse,
    TextPart,
    ToolCallPart,
    ToolResultPart,
    Usage,
)

MUTATIONS = ("rollout_undo", "restart_deployment", "set_memory_limit", "scale")
_POD = re.compile(r"\b(api-[a-z0-9]+-[a-z0-9]+)\b")
_SEQ = re.compile(r'<tool_result seq="(\d+)"')
_VERIFY = re.compile(r"^\[verify seq (\d+)\] (passed|failed)")
_HISTORY_ROW = re.compile(r"^\s*(\d+)\s+\S+\s+(\S+)", re.MULTILINE)


@dataclass
class Done:
    index: int
    name: str
    args: dict[str, Any]
    content: str = ""
    is_error: bool = False
    answered: bool = False

    @property
    def seq(self) -> int | None:
        m = _SEQ.search(self.content)
        return int(m.group(1)) if m else None


@dataclass
class Timeline:
    calls: list[Done]
    verifies: list[tuple[int, bool]]  # (message index, passed)

    def of(self, name: str) -> list[Done]:
        return [c for c in self.calls if c.name == name]

    def last(self, name: str) -> Done | None:
        found = self.of(name)
        return found[-1] if found else None

    def last_mutation(self) -> Done | None:
        found = [c for c in self.calls if c.name in MUTATIONS]
        return found[-1] if found else None

    def verify_after(self, index: int) -> bool | None:
        after = [passed for i, passed in self.verifies if i > index]
        return after[-1] if after else None


def read_timeline(req: LLMRequest) -> Timeline:
    calls: dict[str, Done] = {}
    order: list[Done] = []
    verifies: list[tuple[int, bool]] = []
    for i, m in enumerate(req.messages):
        for p in m.parts:
            if isinstance(p, ToolCallPart):
                d = Done(i, p.name, dict(p.args))
                calls[p.id] = d
                order.append(d)
            elif isinstance(p, ToolResultPart) and p.call_id in calls:
                d = calls[p.call_id]
                d.content, d.is_error, d.answered = p.content, p.is_error, True
            elif isinstance(p, TextPart) and m.role == "user":
                v = _VERIFY.match(p.text)
                if v:
                    verifies.append((i, v.group(2) == "passed"))
    return Timeline(order, verifies)


def story_signature(req: LLMRequest) -> list[str]:
    """What a recorded replay must match to answer this request: the alert (digits masked),
    then every tool call, whether its result was an error or an operator edit, and every
    verify outcome. Pod names, seqs, costs and recitations are left out, so a kill -9
    restart or a fresh sim still matches."""
    brief = next((p.text for p in req.messages[0].parts if isinstance(p, TextPart)), "")
    alert = [line for line in brief.splitlines() if line.startswith(("alert:", "summary:"))]
    sig = [re.sub(r"\d+", "#", line) for line in alert]
    for m in req.messages:
        for p in m.parts:
            if isinstance(p, ToolCallPart):
                sig.append(f"call {p.name}")
            elif isinstance(p, ToolResultPart):
                edited = p.content.startswith("[operator ")
                sig.append(f"result {'error' if p.is_error else 'ok'}{' edited' if edited else ''}")
            elif isinstance(p, TextPart) and m.role == "user" and (v := _VERIFY.match(p.text)):
                sig.append(f"verify {v.group(2)}")
    return sig


def _target(req: LLMRequest) -> tuple[str, str]:
    brief = next((p.text for p in req.messages[0].parts if isinstance(p, TextPart)), "")
    m = re.search(r"target: deployment[:/]([a-z0-9-]+)/([a-z0-9-]+)", brief)
    return (m.group(1), m.group(2)) if m else ("demo", "api")


def _seqs(*calls: Done | None) -> list[int]:
    return [s for c in calls if c is not None and (s := c.seq) is not None]


def _good_revision(history_text: str, bad_image: str | None) -> int | None:
    rows = [(int(r), img) for r, img in _HISTORY_ROW.findall(history_text)]
    good = [r for r, img in rows if bad_image is None or img != bad_image]
    return max(good) if good else None


def _image_of(get_deployment_text: str) -> str | None:
    m = re.search(r"Image:\s+(\S+)", get_deployment_text)
    return m.group(1) if m else None


Turn = tuple[str, list[tuple[str, dict[str, Any]]]]


def decide(req: LLMRequest) -> Turn:
    ns, name = _target(req)
    t = read_timeline(req)
    sel = f"app={name}"
    hyp_rollout = "The new rollout (revision 2) is crash looping: the container is OOMKilled"
    hyp_dep = "A dependency (redis) is down and the pods fail their health checks"

    if not t.of("update_plan"):
        return (
            "Triage points at a bad rollout. I will record two hypotheses and look at the pods, "
            "the deployment and its rollout history.",
            [
                ("update_plan", {"hypotheses": [
                    {"id": "h1", "text": hyp_rollout, "confidence": 0.55},
                    {"id": "h2", "text": hyp_dep, "confidence": 0.25},
                ], "rationale": "initial hypotheses from the alert and triage"}),
                ("list_pods", {"ns": ns, "selector": sel}),
                ("get_deployment", {"ns": ns, "name": name}),
                ("rollout_history", {"ns": ns, "name": name}),
            ],
        )  # fmt: skip
    if not t.of("get_events"):
        return ("The new pods restart. The events should say why.",
                [("get_events", {"ns": ns, "name": name})])  # fmt: skip

    logs = t.of("get_logs")
    events = t.last("get_events")
    if not logs:
        pods = _POD.findall(events.content if events else "")
        oom = [p for line in (events.content if events else "").splitlines()
               if "OOMKilling" in line for p in _POD.findall(line)]  # fmt: skip
        pod = (oom or pods or [f"{name}-unknown-pod"])[0]
        return (f"The events show OOMKilling for {pod}. Reading its previous container logs.",
                [("get_logs", {"ns": ns, "pod": pod, "previous": True, "tail": 50})])  # fmt: skip

    last_log = logs[-1]
    lists = t.of("list_pods")
    if last_log.is_error and (not lists or lists[-1].index < last_log.index):
        return ("That pod is gone (replaced). Listing the current pods again.",
                [("list_pods", {"ns": ns, "selector": sel})])  # fmt: skip
    ok_logs = [c for c in logs if not c.is_error]
    if not ok_logs:
        listing = lists[-1].content if lists else ""
        bad = [
            line
            for line in listing.splitlines()
            if "CrashLoopBackOff" in line or "OOMKilled" in line
        ]
        crash = [p for line in bad for p in _POD.findall(line)]
        pod = (crash or _POD.findall(listing) or [f"{name}-unknown-pod"])[0]
        return (f"Reading the previous logs of {pod}, which is crash looping now.",
                [("get_logs", {"ns": ns, "pod": pod, "previous": True, "tail": 50})])  # fmt: skip

    mut = t.last_mutation()
    evidence = _seqs(ok_logs[-1], events, t.last("rollout_history"))
    if mut is None:
        return (
            "The logs show MemoryError and OOMKilled: revision 2 sets ALLOC_MB=256 over a 128Mi "
            "limit. Revision 1 was healthy. Rolling back is the reversible fix.",
            [
                ("update_plan", {"hypotheses": [
                    {"id": "h1", "text": hyp_rollout, "status": "supported", "confidence": 0.85,
                     "evidence_seqs": evidence},
                    {"id": "h2", "text": hyp_dep, "status": "refuted", "confidence": 0.05},
                ], "rationale": "logs and events confirm the OOM after the rollout"}),
                ("rollout_undo", {"ns": ns, "name": name}),
            ],
        )  # fmt: skip

    if not mut.answered:
        return ("Waiting for the result of the last action.", [])
    if mut.is_error:
        text = mut.content.lower()
        if "self-healed" in text:
            return _conclude("resolved", "The target recovered on its own before the fix ran; "
                             "the mutation was skipped.", evidence, 0.6)  # fmt: skip
        if "stale approval" in text and len([c for c in t.calls if c.name in MUTATIONS]) < 3:
            reread = [c for c in t.of("rollout_history") if c.index > mut.index]
            if not reread:
                return ("The deployment changed since the proposal. Re-reading its history.",
                        [("rollout_history", {"ns": ns, "name": name})])  # fmt: skip
            dep = t.last("get_deployment")
            rev = _good_revision(reread[-1].content, _image_of(dep.content) if dep else None)
            args: dict[str, Any] = {"ns": ns, "name": name}
            if rev is not None:
                args["to_revision"] = rev
            return ("Proposing the rollback again against the current revisions.",
                    [("rollout_undo", args)])  # fmt: skip
        return _conclude(
            "escalated",
            "Revision 2 OOMs (ALLOC_MB=256 over a 128Mi limit), but the remediation was not "
            f"applied ({mut.content[:200]}). A human needs to decide the fix.",
            evidence,
            0.7,
        )
    verdict = t.verify_after(mut.index)
    if verdict is None:
        return ("Waiting for verify.", [])
    if verdict:
        return _conclude(
            "resolved",
            "Revision 2 of demo/api set ALLOC_MB=256 with a 128Mi memory limit, so every pod "
            "was OOMKilled. Rolling back to the revision with the previous image fixed it; "
            "verify passed.",
            evidence,
            0.9,
        )
    hist_after = [c for c in t.of("rollout_history") if c.index > mut.index]
    if not hist_after:
        return (
            "Verify failed: the OOM recurs, because the restart kept the bad template (a "
            "restart creates a new revision with the same image). Checking the rollout history.",
            [
                ("update_plan", {"hypotheses": [
                    {"id": "h1", "text": hyp_rollout, "status": "supported", "confidence": 0.9,
                     "evidence_seqs": evidence},
                    {"id": "h2", "text": hyp_dep, "status": "refuted", "confidence": 0.05},
                ], "rationale": "the remediation did not hold; the template is still bad"}),
                ("rollout_history", {"ns": ns, "name": name}),
            ],
        )  # fmt: skip
    dep = t.last("get_deployment")
    rev = _good_revision(hist_after[-1].content, _image_of(dep.content) if dep else None)
    if rev is None or len([c for c in t.calls if c.name in MUTATIONS]) >= 3:
        return _conclude("escalated", "No healthy revision to roll back to.", evidence, 0.6)
    return (
        f"Revision {rev} runs the previous image. Rolling back to it explicitly, because a plain "
        "undo would return to the bad revision.",
        [("rollout_undo", {"ns": ns, "name": name, "to_revision": rev})],
    )


def _conclude(outcome: str, root_cause: str, evidence: list[int], confidence: float) -> Turn:
    return (
        f"Concluding: {outcome}.",
        [("conclude", {"outcome": outcome, "root_cause": root_cause, "category": "bad_rollout",
                       "confidence": confidence, "evidence_seqs": evidence})],
    )  # fmt: skip


def respond(req: LLMRequest) -> LLMResponse:
    text, calls = decide(req)
    parts = [
        ToolCallPart(id=f"{req.call_id_prefix}_{n}", name=tool, args=args)
        for n, (tool, args) in enumerate(calls)
    ]
    chars = sum(len(p.text) for m in req.messages for p in m.parts if isinstance(p, TextPart))
    return LLMResponse(
        text=text,
        tool_calls=parts,
        parts=[TextPart(text=text), *parts],
        stop_reason="tool_use" if parts else "end_turn",
        usage=Usage(input_tokens=chars // 4, output_tokens=60 + 40 * len(parts)),
        provider="replay",
        model="demo-script",
        latency_ms=0,
        cost_usd=0.0,
    )


def demo_script(turns: int = 40) -> list[Callable[[LLMRequest], LLMResponse]]:
    """A ``ScriptedLLM`` script: the same rule-based turn, ``turns`` times."""
    return [respond] * turns
