"""Random *valid* event sequences for the fold/snapshot property test (no new dependency).

``EventGen.next_batch(state)`` looks at the folded state and returns a short batch of events
that is valid when appended in order. The store assigns seqs, so the generator predicts them
as ``state.seq + 1 + i`` (single writer).
"""

from __future__ import annotations

import random
from typing import Any

from app.contracts.common import RunStatus
from app.contracts.events import RunState
from app.ids import tool_call_id, tool_idem_key, tool_started_event_key

Spec = tuple[str, str, dict[str, Any], str | None]  # type, actor, payload, idem_key

TARGET = {"kind": "deployment", "namespace": "demo", "name": "api"}
READS = {"list_pods": {"ns": "demo"}, "get_logs": {"ns": "demo", "pod": "api-1", "tail": 50}}
MUTS = {
    "rollout_undo": {"ns": "demo", "name": "api"},
    "scale": {"ns": "demo", "name": "api", "replicas": 2},
}
USAGE = {"input_tokens": 1000, "output_tokens": 100, "cached_tokens": 10, "reasoning_tokens": 5}


def created_payload(mode: str = "review") -> dict[str, Any]:
    return {
        "alert": {"name": "KubePodCrashLooping", "namespace": "demo", "target": TARGET},
        "alert_fingerprint": "fp_test",
        "mode": mode,
        "provider_chains": {"planner": ["fake:p"], "summarizer": ["fake:s"], "judge": ["fake:j"]},
        "agent_version": "av_test",
    }


class EventGen:
    def __init__(self, rng: random.Random, run_id: str) -> None:
        self.rng = rng
        self.run_id = run_id
        self.n_proposals = 0

    # -- helpers ---------------------------------------------------------------------------

    def _llm(self, role: str, step: int, **extra: Any) -> dict[str, Any]:
        r = self.rng
        usage = {k: v * r.randint(1, 3) for k, v in USAGE.items()}
        provider = r.choice(["mercury", "bedrock", "decide"])
        return {
            "role": role,
            "provider": provider,
            "model": f"{provider}-m",
            "step": step,
            "usage": usage,
            "latency_ms": r.randint(10, 900),
            "cost_usd": round(r.uniform(0, 0.01), 6),
            **extra,
        }

    def _tier(self, tool: str) -> tuple[str | None, bool]:
        if tool in READS:
            return "read", False
        if tool in MUTS or tool == "restart_deployment":
            return "mutate_reversible", True
        if tool in ("update_plan", "request_operator_input"):
            return "internal", False
        return None, False

    def _policy(self, cid: str, tool: str, kind: str, mode: str, **kw: Any) -> Spec:
        tier, _ = self._tier(tool)
        decision = {"kind": kind, "tier": tier, "reasons": [f"{kind} by test"]}
        payload = {"tool_call_id": cid, "tool": tool, "decision": decision, "mode": mode, **kw}
        return ("policy.decided", "policy", payload, None)

    def _terminal(self, st: RunState, cid: str, tool: str, ok: bool, **kw: Any) -> Spec:
        step = st.tool_calls[cid].step
        key = tool_idem_key(self.run_id, step, cid)
        if ok:
            payload = {
                "tool_call_id": cid,
                "tool": tool,
                "content": f"out {cid}",
                "source": f"k8s:{tool}",
                "trust": kw.pop("trust", "trusted"),
                **kw,
            }
            return ("tool.completed", "agent", payload, key)
        actor = kw.pop("actor", "agent")
        payload = {
            "tool_call_id": cid,
            "tool": tool,
            "error_class": kw.pop("error_class"),
            "message": "failed",
            **kw,
        }
        return ("tool.failed", actor, payload, key)

    def _started(
        self,
        st: RunState,
        cid: str,
        tool: str,
        args: dict,
        attempt: int,
        mutating: bool,
        approval_id: str | None = None,
    ) -> Spec:
        key = tool_idem_key(self.run_id, st.tool_calls[cid].step, cid)
        payload: dict[str, Any] = {
            "tool_call_id": cid,
            "tool": tool,
            "args": args,
            "idem_key": key,
            "attempt": attempt,
            "mutating": mutating,
        }
        if mutating:
            payload |= {
                "approval_id": approval_id,
                "dry_run": {
                    "diff": "d",
                    "blast_radius": "1 deployment",
                    "targets": [TARGET],
                    "resolved_args": args,
                },
                "inverse": self.rng.choice([None, {"tool": "rollout_undo", "args": args}]),
                "verify_criterion": {"kind": "pods_ready"},
            }
            if self.rng.random() < 0.5:
                payload["target_before"] = {"target": TARGET, "revision": 2, "generation": 7}
        return ("tool.started", "agent", payload, tool_started_event_key(key, attempt))

    def _run_mutation(
        self, st: RunState, cid: str, tool: str, args: dict, approval_id: str | None
    ) -> list[Spec]:
        out = [
            (
                "run.phase_changed",
                "system",
                {"from_phase": st.phase.value, "to_phase": "execute"},
                None,
            ),
            self._started(st, cid, tool, args, 1, True, approval_id),
        ]
        if self.rng.random() < 0.2:
            out.append(self._terminal(st, cid, tool, False, error_class="permanent"))
            return out
        out.append(self._terminal(st, cid, tool, True, reconciled=self.rng.random() < 0.3))
        passed = self.rng.random() < 0.5
        crit = {"kind": "pods_ready"}
        vp = {"criterion": crit, "target": TARGET, "mutation_call_id": cid}
        out += [
            ("run.phase_changed", "system", {"from_phase": "execute", "to_phase": "verify"}, None),
            ("verify.started", "system", vp, None),
            ("verify.result", "system", {**vp, "passed": passed, "message": "m"}, None),
            (
                "run.phase_changed",
                "system",
                {"from_phase": "verify", "to_phase": "report" if passed else "investigate"},
                None,
            ),
        ]
        return out

    def _status(self, frm: RunStatus, to: str, actor: str = "system") -> Spec:
        return ("run.status_changed", actor, {"from_status": frm.value, "to_status": to}, None)

    # -- macros ----------------------------------------------------------------------------

    def new_step(self, st: RunState) -> list[Spec]:
        r = self.rng
        step = st.step + 1
        out: list[Spec] = [("step.started", "agent", {"step": step, "phase": st.phase.value}, None)]
        if r.random() < 0.2:
            out.append(
                (
                    "llm.failover",
                    "system",
                    {
                        "role": "planner",
                        "from_provider": "mercury",
                        "to_provider": "bedrock",
                        "step": step,
                        "reason": r.choice(["dead", "circuit_open", "retries_exhausted"]),
                    },
                    None,
                )
            )
        pool = [*READS, *MUTS, "update_plan", "request_operator_input", "delete_namespace"]
        calls = []
        for n in range(r.randint(0, 3)):
            tool = r.choice(pool)
            args = dict(READS.get(tool) or MUTS.get(tool) or {})
            if tool == "update_plan":
                args = {"hypotheses": [{"id": "h1", "text": "bad rollout"}]}
            if tool == "request_operator_input":
                args = {"question": "Was there a deploy?"}
            calls.append(
                {
                    "type": "tool_call",
                    "id": tool_call_id(self.run_id, step, n),
                    "name": tool,
                    "args": args,
                }
            )
        text = r.choice([None, f"thinking about step {step}"])
        parts: list[dict[str, Any]] = []
        if r.random() < 0.3:
            parts = [
                {
                    "type": "reasoning",
                    "provider": "bedrock",
                    "model": "m",
                    "data": {"sig": str(step)},
                }
            ]
            parts += ([{"type": "text", "text": text}] if text else []) + calls
        queued = [q.seq for q in st.queued_messages]
        delivered = queued[: r.randint(0, len(queued))]
        out.append(
            (
                "llm.called",
                "agent",
                self._llm(
                    "planner",
                    step,
                    text=text,
                    tool_calls=calls,
                    parts=parts,
                    delivered_message_seqs=delivered,
                    purpose="plan",
                    recitation=r.choice([None, f"[state before step {step}]"]),
                    context_layers=r.choice([{}, {"history": 10}]),
                ),
                None,
            )
        )
        for c in calls:
            tier, mutating = self._tier(c["name"])
            out.append(
                (
                    "tool.requested",
                    "agent",
                    {
                        "tool_call_id": c["id"],
                        "tool": c["name"],
                        "args": c["args"],
                        "step": step,
                        "tier": tier,
                        "mutating": mutating,
                    },
                    c["id"],
                )
            )
        return out

    def process(self, st: RunState, cid: str) -> list[Spec]:
        r = self.rng
        rec = st.tool_calls[cid]
        tool, mode = rec.tool, st.mode.value
        if rec.tier is None or r.random() < 0.1:
            return [
                self._policy(cid, tool, "deny", mode),
                self._terminal(st, cid, tool, False, error_class="policy", actor="policy"),
            ]
        if tool in READS:
            out = [
                self._policy(cid, tool, "allow", mode),
                self._started(st, cid, tool, rec.args, 1, False),
            ]
            if r.random() < 0.3:
                out.append(self._started(st, cid, tool, rec.args, 2, False))
            if r.random() < 0.2:
                out.append(self._terminal(st, cid, tool, False, error_class="transient"))
                return out
            src = st.seq + len(out) + 1
            out.append(
                self._terminal(
                    st,
                    cid,
                    tool,
                    True,
                    trust="untrusted",
                    truncated=r.random() < 0.3,
                    blob_id=r.choice([None, "blob_X"]),
                )
            )
            if r.random() < 0.5:
                out.append(
                    (
                        "evidence.extracted",
                        "agent",
                        {
                            "source_seq": src,
                            "tool_call_id": cid,
                            "field": "exit_reason",
                            "text": "out",
                            "start": 0,
                            "end": 3,
                            "confidence": 0.9,
                        },
                        None,
                    )
                )
            if r.random() < 0.3:
                out.append(
                    (
                        "injection.flagged",
                        "agent",
                        {
                            "source_seq": src,
                            "tool_call_id": cid,
                            "probability": 0.8,
                            "excerpt": "out",
                            "provider": "decide",
                            "calibrated": True,
                        },
                        None,
                    )
                )
            return out
        if tool == "update_plan":
            return [
                self._policy(cid, tool, "allow", mode),
                (
                    "plan.updated",
                    "agent",
                    {"hypotheses": rec.args["hypotheses"], "tool_call_id": cid},
                    None,
                ),
                self._terminal(st, cid, tool, True),
            ]
        if tool == "request_operator_input":
            return [
                self._policy(cid, tool, "allow", mode),
                self._terminal(st, cid, tool, True),
                self._status(st.status, "waiting_input"),
            ]
        # mutation
        if mode == "autonomous":
            return [
                self._policy(cid, tool, "allow", mode, judge_confidence=0.9, calibrated=True),
                *self._run_mutation(st, cid, tool, rec.args, None),
            ]
        self.n_proposals += 1
        ap = f"ap_{self.n_proposals}"
        req = {
            "approval_id": ap,
            "tool_call_id": cid,
            "action": {"tool": tool, "args": rec.args},
            "target": TARGET,
            "tier": "mutate_reversible",
            "dry_run": {"diff": "d", "blast_radius": "1", "targets": [TARGET]},
            "verify_criterion": {"kind": "pods_ready"},
            "rationale": "because",
            "expires_at": "2026-12-09T10:10:00.000Z",
        }
        return [
            self._policy(cid, tool, "approve", mode),
            ("approval.requested", "agent", req, ap),
            self._status(st.status, "waiting_approval"),
        ]

    def decide(self, st: RunState) -> list[Spec]:
        r = self.rng
        pa = st.pending_approval
        assert pa is not None
        cid, ap = pa.request.tool_call_id, pa.approval_id
        tool, args = pa.request.action.tool, pa.request.action.args
        out: list[Spec] = []
        if r.random() < 0.3:
            out.append(
                (
                    "operator.message",
                    "operator:bob",
                    {"text": "steer while waiting", "operator": "bob"},
                    None,
                )
            )
        choice = r.choice(["approve", "edit", "reject", "expire"])
        base = {"approval_id": ap, "tool_call_id": cid}
        running = self._status(RunStatus.WAITING_APPROVAL, "running", "operator:alice")
        if choice in ("reject", "expire"):
            expired = choice == "expire"
            out.append(
                (
                    "approval.decided",
                    "system" if expired else "operator:alice",
                    {
                        **base,
                        "decision": "reject",
                        "expired": expired,
                        "operator": "system" if expired else "alice",
                    },
                    ap,
                )
            )
            out.append(
                self._terminal(
                    st, cid, tool, False, error_class="expired" if expired else "rejected"
                )
            )
            out.append(running)
            return out
        if choice == "approve":
            out += [
                (
                    "approval.decided",
                    "operator:alice",
                    {**base, "decision": "approve", "operator": "alice"},
                    ap,
                ),
                running,
            ]
            return out + self._run_mutation(st, cid, tool, args, ap)
        edited = {"ns": "demo", "name": "api"}
        out.append(
            (
                "approval.decided",
                "operator:alice",
                {
                    **base,
                    "decision": "edit",
                    "edited_tool": "restart_deployment",
                    "edited_args": edited,
                    "operator": "alice",
                },
                ap,
            )
        )
        kind = r.choice(["approve", "allow", "deny"])
        out.append(
            self._policy(
                cid, "restart_deployment", kind, st.mode.value, edited=True, approval_id=ap
            )
        )
        if kind == "deny":
            return [
                *out,
                self._terminal(st, cid, "restart_deployment", False, error_class="policy"),
                running,
            ]
        return [*out, running, *self._run_mutation(st, cid, "restart_deployment", edited, ap)]

    def misc(self, st: RunState) -> list[Spec]:
        r = self.rng
        kind = r.randrange(14)
        if kind == 0:
            return [
                (
                    "triage.decided",
                    "agent",
                    {
                        "category": "bad_rollout",
                        "category_probs": {"bad_rollout": 0.8},
                        "severity": "partial_outage",
                        "severity_score": 1.2,
                        "provider": "decide",
                        "model": "d",
                        "calibrated": True,
                    },
                    None,
                )
            ]
        if kind == 1:
            return [("llm.called", "agent", self._llm("judge", st.step, purpose="injection"), None)]
        if kind == 2:
            return [
                (
                    "llm.failover",
                    "system",
                    {
                        "role": r.choice(["planner", "judge", "summarizer"]),
                        "from_provider": r.choice(["mercury", "decide"]),
                        "to_provider": None,
                        "reason": r.choice(["dead", "simulated_outage", "bad_request"]),
                        "message": "boom",
                    },
                    None,
                )
            ]
        if kind == 3:
            return [
                (
                    "budget.warning",
                    "system",
                    {
                        "budget": r.choice(["steps", "cost_usd", "wall_clock_s"]),
                        "used": 8,
                        "limit": 10,
                    },
                    None,
                )
            ]
        if kind == 4:
            return [
                (
                    "loop.detected",
                    "system",
                    {
                        "call_hash": "h",
                        "count": 3,
                        "tool": r.choice([None, "get_logs"]),
                        "reason": "repeat",
                        "action": r.choice(["nudge", "stop"]),
                    },
                    None,
                )
            ]
        if kind == 5:
            to = r.choice(["read_only", "review", "autonomous"])
            return [
                (
                    "run.mode_changed",
                    "operator:alice",
                    {"from_mode": st.mode.value, "to_mode": to, "operator": "alice"},
                    None,
                )
            ]
        if kind == 6:
            return [
                (
                    "run.control_requested",
                    "operator:alice",
                    {"action": r.choice(["pause", "resume", "cancel"]), "operator": "alice"},
                    None,
                )
            ]
        if kind == 7:
            return [
                ("operator.message", "operator:bob", {"text": "steer", "operator": "bob"}, None)
            ]
        if kind == 8:
            return [
                (
                    "memory.recalled",
                    "system",
                    {
                        "memories": [
                            {
                                "id": "mem_1",
                                "kind": "semantic_fact",
                                "scope": "demo/api",
                                "content": "c",
                            }
                        ]
                    },
                    None,
                )
            ]
        if kind == 9:
            self.n_proposals += 1
            out: list[Spec] = [
                (
                    "memory.proposed",
                    "agent",
                    {
                        "proposal_id": f"mp_{self.n_proposals}",
                        "kind": "episodic_incident",
                        "scope": "demo/api",
                        "content": "c",
                    },
                    None,
                )
            ]
            if r.random() < 0.5:
                out.append(
                    (
                        "memory.promoted",
                        "operator:alice",
                        {
                            "proposal_id": f"mp_{self.n_proposals}",
                            "memory_id": f"mem_{self.n_proposals}",
                            "promoted_by": "operator:alice",
                        },
                        None,
                    )
                )
            return out
        if kind == 10:
            done = [c.id for c in st.tool_calls.values() if c.status in ("completed", "failed")]
            stubs = {c: "[elided]" for c in r.sample(done, min(len(done), 2))}
            n = r.randint(0, len(st.history))
            return [
                (
                    "context.compacted",
                    "system",
                    {
                        "tokens_before": 100,
                        "tokens_after": 50,
                        "stubs": stubs,
                        "summary": r.choice([None, "earlier steps"]),
                        "summarized_messages": n,
                    },
                    None,
                )
            ]
        if kind == 11:
            return [
                (
                    "run.phase_changed",
                    "system",
                    {
                        "from_phase": st.phase.value,
                        "to_phase": r.choice(["investigate", "propose", "report"]),
                    },
                    None,
                )
            ]
        if kind == 12:
            return [
                (
                    "plan.updated",
                    "agent",
                    {"hypotheses": [{"id": "h1", "text": "t", "status": "supported"}]},
                    None,
                )
            ]
        return [
            (
                "evidence.extracted",
                "agent",
                {
                    "source_seq": r.randint(1, st.seq),
                    "tool_call_id": "tc_x",
                    "field": "f",
                    "text": "t",
                    "start": 0,
                    "end": 1,
                    "confidence": 0.5,
                },
                None,
            )
        ]

    def next_batch(self, st: RunState) -> list[Spec] | None:
        """One valid batch for ``st``, or ``None`` when the run cannot go on."""
        r = self.rng
        if st.terminal:
            if st.status == RunStatus.FAILED and st.retryable:
                return [self._status(st.status, "running", "operator:alice")]
            return None
        if r.random() < 0.2:
            return self.misc(st)
        if st.status == RunStatus.PAUSED:
            return [self._status(st.status, "running", "operator:alice")]
        if st.status == RunStatus.WAITING_APPROVAL:
            return self.decide(st)
        if st.status == RunStatus.WAITING_INPUT:
            pq = st.pending_question
            assert pq is not None
            return [
                (
                    "operator.message",
                    "operator:alice",
                    {"text": "yes", "operator": "alice", "answers_tool_call_id": pq.tool_call_id},
                    None,
                ),
                self._status(st.status, "running", "operator:alice"),
            ]
        open_calls = [c.id for c in st.tool_calls.values() if c.status == "requested"]
        if open_calls:
            return self.process(st, open_calls[0])
        x = r.random()
        if x < 0.08:
            return [self._status(st.status, "paused", "operator:alice")]
        if x < 0.14 and st.seq > 40:
            lv = st.last_verify
            can_resolve = lv is not None and lv.passed and lv.seq > (st.last_mutation_seq or 0)
            outcome = r.choice(
                ["inconclusive", "failed", "cancelled"] + (["resolved"] if can_resolve else [])
            )
            return [
                (
                    "run.finished",
                    "agent",
                    {
                        "outcome": outcome,
                        "retryable": outcome == "failed",
                        "summary": "done",
                        "reason": "test",
                    },
                    None,
                )
            ]
        return self.new_step(st)
