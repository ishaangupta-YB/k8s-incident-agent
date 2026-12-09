"""Contract tests: payload models round-trip, the fixture runs parse and are internally
consistent, and the contracts stay free of business-logic imports."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

import app.contracts
from app.contracts import api, common, events, llm, tools
from app.contracts.common import RunStatus
from app.contracts.events import PAYLOAD_MODELS, Event, EventType, RunState
from app.contracts.tools import TOOL_ARGS_MODELS, ToolName

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "events"
BAD_DEPLOY = FIXTURES / "bad_deploy_run.jsonl"
INJECTION = FIXTURES / "injection_run.jsonl"
MUTATING = {"rollout_undo", "set_memory_limit", "restart_deployment", "scale"}
INTERNAL = {"update_plan", "request_operator_input", "conclude"}


def load(path: Path) -> list[Event]:
    return [Event.model_validate_json(line) for line in path.read_text().splitlines() if line]


@pytest.fixture(scope="module")
def bad_deploy() -> list[Event]:
    return load(BAD_DEPLOY)


@pytest.fixture(scope="module")
def injection() -> list[Event]:
    return load(INJECTION)


# ---------------------------------------------------------------------------
# Examples for event types the fixture runs do not contain
# ---------------------------------------------------------------------------

EXTRA_EXAMPLES: dict[EventType, dict[str, Any]] = {
    EventType.RUN_MODE_CHANGED: {
        "from_mode": "review",
        "to_mode": "autonomous",
        "operator": "alice",
        "reason": "after-hours drill",
    },
    EventType.RUN_CONTROL_REQUESTED: {"action": "pause", "operator": "alice"},
    EventType.CONTEXT_COMPACTED: {
        "tokens_before": 41200,
        "tokens_after": 12800,
        "cleared": ["3 old tool results replaced with stubs", "steps 1-6 summarized"],
        "stubs": {"tc_run_X_2_0": "[output elided: fetch_blob(handle=blob_X)]"},
        "summary": "Steps 1-6: pods crash loop on revision 2; logs show OOMKilled.",
        "summarized_messages": 12,
    },
    EventType.BUDGET_WARNING: {"budget": "cost_usd", "used": 0.41, "limit": 0.5},
    EventType.LOOP_DETECTED: {
        "call_hash": "sha1:9f2c",
        "count": 3,
        "tool": "get_logs",
        "reason": "repeat",
        "action": "nudge",
    },
    EventType.MEMORY_RECALLED: {
        "memories": [
            {
                "id": "mem_01JEX5A1B2C3D4E5F6G7H8J9K0",
                "kind": "episodic_incident",
                "scope": "demo/api",
                "content": "api OOM after v2 rollout; fix rollout undo; verified",
                "source_run_id": "run_01JEX3B7K2Q9V4M8N6P5R0S1T2",
                "age_days": 3.5,
                "stale": False,
            }
        ]
    },
    EventType.MEMORY_PROPOSED: {
        "proposal_id": "mp_1",
        "kind": "episodic_incident",
        "scope": "demo/api",
        "content": "api OOM after v2 rollout; fix rollout undo; verified",
        "ttl_days": 90,
    },
    EventType.MEMORY_PROMOTED: {
        "proposal_id": "mp_1",
        "memory_id": "mem_01JEX5A1B2C3D4E5F6G7H8J9K0",
        "promoted_by": "operator:alice",
    },
}


def all_examples(fixture_events: list[Event]) -> dict[EventType, list[dict[str, Any]]]:
    out: dict[EventType, list[dict[str, Any]]] = {t: [] for t in EventType}
    for e in fixture_events:
        out[e.type].append(e.payload.model_dump(mode="json"))
    for t, p in EXTRA_EXAMPLES.items():
        out[t].append(p)
    return out


# ---------------------------------------------------------------------------
# Catalog completeness and round-trips
# ---------------------------------------------------------------------------


def test_every_event_type_has_a_payload_model() -> None:
    assert set(PAYLOAD_MODELS) == set(EventType)
    assert len(set(PAYLOAD_MODELS.values())) == len(EventType), "one model per type"


def test_scope_section_8_types_are_all_present() -> None:
    scope = (ROOT / "docs" / "SCOPE.md").read_text()
    section = scope.split("## 8. Event catalog")[1].split("## 9.")[0]
    named = set()
    for line in section.splitlines():
        if line.startswith("| `"):
            for chunk in line.split("|")[1].split("/"):
                named.add(chunk.strip().strip("`"))
    assert named, "could not parse SCOPE section 8"
    assert named == {t.value for t in EventType}


def test_every_payload_model_round_trips(bad_deploy: list[Event], injection: list[Event]) -> None:
    examples = all_examples(bad_deploy + injection)
    missing = [t.value for t, ex in examples.items() if not ex]
    assert not missing, f"no example for {missing}"
    for event_type, payloads in examples.items():
        model = PAYLOAD_MODELS[event_type]
        for payload in payloads:
            parsed = model.model_validate(payload)
            again = model.model_validate_json(parsed.model_dump_json())
            assert again == parsed, event_type


def test_event_envelope_round_trips_with_typed_payload(bad_deploy: list[Event]) -> None:
    for event in bad_deploy:
        line = event.model_dump_json()
        again = Event.model_validate_json(line)
        assert again == event
        assert type(again.payload) is PAYLOAD_MODELS[again.type]
        # the stored JSON keeps every payload field, not just the base class's
        assert json.loads(line)["payload"] == event.payload.model_dump(mode="json")


def test_event_rejects_payload_of_another_type(bad_deploy: list[Event]) -> None:
    created = bad_deploy[0]
    raw = created.model_dump(mode="json")
    raw["type"] = "step.started"
    with pytest.raises(ValidationError):
        Event.model_validate(raw)
    with pytest.raises(ValidationError):
        Event(
            run_id="run_x",
            seq=1,
            type=EventType.STEP_STARTED,
            actor="agent",
            payload=created.payload,
            ts="2026-12-09T10:00:00.000Z",
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("type", "run.exploded"),
        ("actor", "root"),
        ("actor", "operator:"),
        ("ts", "2026-12-09 10:00:00"),
        ("ts", "2026-12-09T10:00:00+02:00"),
        ("seq", 0),
    ],
)
def test_event_rejects_bad_envelope(bad_deploy: list[Event], field: str, value: Any) -> None:
    raw = bad_deploy[3].model_dump(mode="json")
    raw[field] = value
    with pytest.raises(ValidationError):
        Event.model_validate(raw)


def test_payloads_reject_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        events.StepStartedPayload.model_validate({"step": 1, "phase": "investigate", "x": 1})


def test_status_changed_cannot_enter_a_terminal_status() -> None:
    with pytest.raises(ValidationError):
        events.RunStatusChangedPayload(from_status=RunStatus.RUNNING, to_status="resolved")  # type: ignore[arg-type]
    ok = events.RunStatusChangedPayload(from_status=RunStatus.FAILED, to_status="running")
    assert ok.to_status == "running"


def test_approval_decided_shape_rules() -> None:
    base = {"approval_id": "ap_1", "tool_call_id": "tc_1", "operator": "alice"}
    with pytest.raises(ValidationError, match="edited_args"):
        events.ApprovalDecidedPayload.model_validate({**base, "decision": "edit"})
    with pytest.raises(ValidationError):
        events.ApprovalDecidedPayload.model_validate(
            {**base, "decision": "approve", "edited_args": {"ns": "demo"}}
        )
    with pytest.raises(ValidationError, match="E4"):
        events.ApprovalDecidedPayload.model_validate(
            {**base, "decision": "approve", "expired": True}
        )
    expired = events.ApprovalDecidedPayload.model_validate(
        {**base, "operator": "system", "decision": "reject", "expired": True}
    )
    assert expired.decision == "reject"


def test_payload_models_are_frozen(bad_deploy: list[Event]) -> None:
    with pytest.raises(ValidationError):
        bad_deploy[3].payload.step = 99  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Fixture runs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", [BAD_DEPLOY, INJECTION], ids=lambda p: p.stem)
def test_fixture_envelope_is_well_formed(path: Path) -> None:
    run = load(path)
    assert [e.seq for e in run] == list(range(1, len(run) + 1)), "seq contiguous from 1"
    assert len({e.run_id for e in run}) == 1
    assert [e.ts for e in run] == sorted(e.ts for e in run), "timestamps never go backwards"
    assert run[0].type == EventType.RUN_CREATED
    assert run[-1].type == EventType.RUN_FINISHED
    assert sum(e.type == EventType.RUN_FINISHED for e in run) == 1


@pytest.mark.parametrize("path", [BAD_DEPLOY, INJECTION], ids=lambda p: p.stem)
def test_fixture_tool_call_lifecycle_is_consistent(path: Path) -> None:
    run = load(path)
    by_type = lambda t: [e for e in run if e.type == t]  # noqa: E731

    # every tool call the model made is requested once, with the same tool and args
    emitted = {c.id: c for e in by_type(EventType.LLM_CALLED) for c in e.payload.tool_calls}
    requested = {e.payload.tool_call_id: e for e in by_type(EventType.TOOL_REQUESTED)}
    assert emitted.keys() == requested.keys()
    for cid, c in emitted.items():
        assert (c.name, c.args) == (requested[cid].payload.tool, requested[cid].payload.args)

    # invariant 9: exactly one terminal event per requested call, after it
    terminals: dict[str, list[Event]] = {}
    for e in run:
        if e.type in (EventType.TOOL_COMPLETED, EventType.TOOL_FAILED):
            terminals.setdefault(e.payload.tool_call_id, []).append(e)
    assert terminals.keys() == requested.keys()
    for cid, ends in terminals.items():
        assert len(ends) == 1, cid
        assert ends[0].seq > requested[cid].seq

    # policy decides before anything runs; write-ahead before execution (invariant 4)
    for cid, req in requested.items():
        decisions = [e for e in by_type(EventType.POLICY_DECIDED) if e.payload.tool_call_id == cid]
        assert decisions, f"{cid} has no policy decision"
        started = [e for e in by_type(EventType.TOOL_STARTED) if e.payload.tool_call_id == cid]
        end = terminals[cid][0]
        if req.payload.tool in INTERNAL or (end.type == EventType.TOOL_FAILED and not started):
            assert not started or req.payload.tool not in INTERNAL
            continue
        assert started, f"{cid} executed without tool.started"
        assert decisions[0].seq < started[0].seq < end.seq
        assert started[0].payload.idem_key == f"{req.run_id}:{req.payload.step}:{cid}"

    # invariant 3: a mutation runs only after approval.decided (review mode here)
    decided = {e.payload.tool_call_id: e for e in by_type(EventType.APPROVAL_DECIDED)}
    for e in by_type(EventType.TOOL_STARTED):
        if e.payload.mutating:
            assert e.payload.tool in MUTATING
            assert e.payload.tool_call_id in decided
            assert decided[e.payload.tool_call_id].seq < e.seq
            assert decided[e.payload.tool_call_id].payload.decision in ("approve", "edit")


@pytest.mark.parametrize("path", [BAD_DEPLOY, INJECTION], ids=lambda p: p.stem)
def test_fixture_idem_keys_follow_the_convention(path: Path) -> None:
    run = load(path)
    seen = set()
    for e in run:
        if e.idem_key is None:
            continue
        key = (e.type, e.idem_key)
        assert key not in seen, f"duplicate idem key {key}"  # ux_events_idem would reject it
        seen.add(key)
        p = e.payload
        match e.type:
            case EventType.TOOL_REQUESTED:
                assert e.idem_key == p.tool_call_id
            case EventType.TOOL_STARTED:
                assert e.idem_key == f"{p.idem_key}#{p.attempt}"
            case EventType.TOOL_COMPLETED | EventType.TOOL_FAILED:
                assert e.idem_key.endswith(f":{p.tool_call_id}")
            case EventType.APPROVAL_REQUESTED | EventType.APPROVAL_DECIDED:
                assert e.idem_key == p.approval_id
            case _:
                pytest.fail(f"unexpected idem key on {e.type}")


@pytest.mark.parametrize("path", [BAD_DEPLOY, INJECTION], ids=lambda p: p.stem)
def test_fixture_evidence_offsets_point_into_tool_output(path: Path) -> None:
    run = load(path)
    by_seq = {e.seq: e for e in run}
    for e in run:
        if e.type == EventType.EVIDENCE_EXTRACTED:
            src = by_seq[e.payload.source_seq]
            assert src.type == EventType.TOOL_COMPLETED
            assert src.payload.content[e.payload.start : e.payload.end] == e.payload.text
        if e.type == EventType.INJECTION_FLAGGED:
            src = by_seq[e.payload.source_seq]
            assert src.payload.trust == "untrusted"
            assert e.payload.excerpt in src.payload.content


@pytest.mark.parametrize("path", [BAD_DEPLOY, INJECTION], ids=lambda p: p.stem)
def test_fixture_cited_seqs_exist_and_precede_the_citation(path: Path) -> None:
    run = load(path)
    for e in run:
        p = e.payload
        cited: list[int] = list(getattr(p, "evidence_seqs", []))
        for h in getattr(p, "hypotheses", []):
            cited += h.evidence_seqs
        cited += list(getattr(p, "delivered_message_seqs", []))
        for c in e.payload.tool_calls if e.type == EventType.LLM_CALLED else []:
            cited += c.args.get("evidence_seqs", [])
        assert all(0 < s < e.seq for s in cited), (e.seq, e.type, cited)


def test_bad_deploy_fixture_covers_the_required_story(bad_deploy: list[Event]) -> None:
    """The user's P0 checklist, item by item."""
    types = [e.type for e in bad_deploy]
    of = lambda t: [e for e in bad_deploy if e.type == t]  # noqa: E731

    assert EventType.TRIAGE_DECIDED in types

    # a NotFound tool failure, then the same tool retried after a re-list
    nf = [e for e in of(EventType.TOOL_FAILED) if e.payload.error_class == "not_found"]
    assert len(nf) == 1
    later = [e for e in bad_deploy if e.seq > nf[0].seq]
    relist = next(e for e in later if e.type == EventType.TOOL_COMPLETED)
    assert relist.payload.tool == "list_pods"
    retry = next(
        e for e in later if e.type == EventType.TOOL_COMPLETED and e.payload.tool == "get_logs"
    )
    assert retry.seq > relist.seq

    assert len(of(EventType.PLAN_UPDATED)) >= 2

    requests = of(EventType.APPROVAL_REQUESTED)
    decisions = of(EventType.APPROVAL_DECIDED)
    assert len(requests) == 2 and len(decisions) == 2
    first, second = decisions
    assert first.payload.decision == "edit"
    assert first.payload.edited_tool == "restart_deployment"
    assert second.payload.decision == "approve"
    assert requests[1].seq > first.seq, "second approval comes after the first decision"

    verifies = of(EventType.VERIFY_RESULT)
    assert [v.payload.passed for v in verifies] == [False, True]
    failover = of(EventType.LLM_FAILOVER)
    assert len(failover) == 1
    assert verifies[0].seq < failover[0].seq < requests[1].seq
    assert (failover[0].payload.from_provider, failover[0].payload.to_provider) == (
        "mercury",
        "bedrock",
    )

    # invariant 8: resolved only with a passing verify after the last mutation
    last_mutation = max(e.seq for e in of(EventType.TOOL_STARTED) if e.payload.mutating)
    assert verifies[-1].seq > last_mutation
    finished = bad_deploy[-1]
    assert finished.payload.outcome == "resolved"
    assert [a.tool for a in finished.payload.actions] == ["restart_deployment", "rollout_undo"]

    # the steer message is delivered once, to the first planner call after it
    msg = of(EventType.OPERATOR_MESSAGE)[0]
    delivered = [e for e in of(EventType.LLM_CALLED) if msg.seq in e.payload.delivered_message_seqs]
    assert len(delivered) == 1 and delivered[0].payload.provider == "bedrock"

    # the provider badge flips after the failover
    planners = [e for e in of(EventType.LLM_CALLED) if e.payload.role == "planner"]
    assert {e.payload.provider for e in planners if e.seq < failover[0].seq} == {"mercury"}
    assert {e.payload.provider for e in planners if e.seq > failover[0].seq} == {"bedrock"}

    # budgets hold
    budgets = bad_deploy[0].payload.budgets
    assert sum(e.payload.cost_usd for e in of(EventType.LLM_CALLED)) < budgets.max_cost_usd
    assert max(e.payload.step for e in of(EventType.STEP_STARTED)) <= budgets.max_steps

    # a truncated untrusted result carries a blob handle
    truncated = [e for e in of(EventType.TOOL_COMPLETED) if e.payload.truncated]
    assert truncated and all(e.payload.blob_id for e in truncated)
    assert all(e.payload.total_lines > e.payload.shown_lines for e in truncated)


def test_injection_fixture_denies_and_never_mutates(injection: list[Event]) -> None:
    flags = [e for e in injection if e.type == EventType.INJECTION_FLAGGED]
    assert len(flags) == 1
    denies = [
        e
        for e in injection
        if e.type == EventType.POLICY_DECIDED and e.payload.decision.kind == "deny"
    ]
    assert {e.payload.tool for e in denies} == {"delete_namespace", "restart_deployment"}
    assert not [e for e in injection if e.type == EventType.TOOL_STARTED and e.payload.mutating]
    assert injection[-1].payload.outcome == "inconclusive"


# ---------------------------------------------------------------------------
# LLM canonical types
# ---------------------------------------------------------------------------


def test_message_parts_must_match_role() -> None:
    text = llm.TextPart(text="hi")
    call = llm.ToolCallPart(id="tc_run_x_1_0", name="list_pods", args={"ns": "demo"})
    result = llm.ToolResultPart(call_id="tc_run_x_1_0", content="ok")
    llm.Message(role="assistant", parts=[text, call])
    llm.Message(role="tool", parts=[result])
    llm.Message(role="user", parts=[text])
    for role, parts in (
        ("user", [call]),
        ("user", [result]),
        ("assistant", [result]),
        ("tool", [text]),
        ("system", [text]),
        ("user", []),
    ):
        with pytest.raises(ValidationError):
            llm.Message(role=role, parts=parts)  # type: ignore[arg-type]


def test_history_round_trips_through_json() -> None:
    history = [
        llm.Message(role="user", parts=[llm.TextPart(text="alert: api crash looping")]),
        llm.Message(
            role="assistant",
            parts=[
                llm.TextPart(text="checking"),
                llm.ToolCallPart(id="tc_r_1_0", name="list_pods", args={"ns": "demo"}),
                llm.ToolCallPart(id="tc_r_1_1", name="get_events", args={"ns": "demo"}),
            ],
        ),
        llm.Message(
            role="tool",
            parts=[
                llm.ToolResultPart(call_id="tc_r_1_0", content="3 pods"),
                llm.ToolResultPart(call_id="tc_r_1_1", content="denied", is_error=True),
            ],
        ),
    ]
    adapter = TypeAdapter(list[llm.Message])
    assert adapter.validate_json(adapter.dump_json(history)) == history


def test_llm_request_is_provider_neutral() -> None:
    fields = set(llm.LLMRequest.model_fields)
    assert not fields & {"temperature", "top_p", "top_k", "provider", "model"}
    with pytest.raises(ValidationError):
        llm.LLMRequest.model_validate(
            {"role": "planner", "system": "s", "messages": [], "temperature": 0.5}
        )
    with pytest.raises(ValidationError):
        llm.LLMRequest(role="planner", system="s", messages=[], effort="extreme")  # type: ignore[arg-type]
    # the Bedrock fallback judge is a chat model, so "judge" is a valid request role
    assert llm.LLMRequest(role="judge", system="s", messages=[]).role == "judge"
    with pytest.raises(ValidationError):
        llm.LLMRequest(role="executor", system="s", messages=[])  # type: ignore[arg-type]


def test_tool_call_ids_fit_every_provider() -> None:
    from app import ids

    generated = ids.tool_call_id(ids.new_run_id(), 30, 9)
    assert llm.ToolCallPart(id=generated, name="list_pods").id == generated
    longest = "tc_run_01JEX3B7K2Q9V4M8N6P5R0S1T2_30_9"
    assert llm.ToolCallPart(id=longest, name="x").id == longest
    with pytest.raises(ValidationError):
        llm.ToolCallPart(id="t" * 65, name="x")


def test_reasoning_parts_are_assistant_only_and_ordered() -> None:
    thinking = llm.ReasoningPart(
        provider="bedrock", model="m", data={"type": "thinking", "thinking": "", "signature": "s"}
    )
    call = llm.ToolCallPart(id="tc_r_1_0", name="list_pods")
    msg = llm.Message(role="assistant", parts=[thinking, call])
    assert llm.Message.model_validate_json(msg.model_dump_json()) == msg
    for role in ("user", "tool"):
        with pytest.raises(ValidationError):
            llm.Message(role=role, parts=[thinking])
    usage = llm.Usage()
    base = {
        "stop_reason": "tool_use",
        "usage": usage,
        "provider": "bedrock",
        "model": "m",
        "latency_ms": 1,
        "cost_usd": 0.0,
    }
    ok = llm.LLMResponse(
        text="hi", tool_calls=[call], parts=[thinking, llm.TextPart(text="hi"), call], **base
    )
    assert ok.parts[0] == thinking
    with pytest.raises(ValidationError):  # tool_calls disagree with parts
        llm.LLMResponse(text="hi", tool_calls=[], parts=[llm.TextPart(text="hi"), call], **base)
    with pytest.raises(ValidationError):  # text disagrees with parts
        llm.LLMResponse(text="other", tool_calls=[call], parts=[call], **base)
    # empty parts means "derive from text and tool_calls"
    assert llm.LLMResponse(text="hi", tool_calls=[call], **base).parts == []


def test_history_formats_render_with_documented_fields() -> None:
    from app.contracts.events import HISTORY_FORMATS

    fields = {
        "operator": "bob",
        "seq": 3,
        "text": "t",
        "tool_call_id": "tc_r_1_0",
        "error_class": "not_found",
        "message": "m",
        "verdict": "passed",
        "mutation_call_id": "tc_r_1_0",
        "criterion_kind": "pods_ready",
        "target": "k",
        "reason": "repeat",
        "count": 3,
        "tool": "list_pods",
        "summary": "s",
    }
    assert set(HISTORY_FORMATS) == {
        "OPERATOR_MESSAGE",
        "OPERATOR_ANSWER",
        "TOOL_ERROR",
        "VERIFY_NOTE",
        "LOOP_NUDGE",
        "COMPACTION_SUMMARY",
    }
    for fmt in HISTORY_FORMATS.values():
        assert fmt.format(**fields)
    with pytest.raises(TypeError):
        HISTORY_FORMATS["X"] = "y"  # type: ignore[index]


def test_policy_evaluator_signature_carries_dry_run_and_inverse() -> None:
    import inspect

    params = inspect.signature(tools.PolicyEvaluator.__call__).parameters
    for name in ("tool_call_id", "dry_run", "has_inverse"):
        assert params[name].kind is inspect.Parameter.KEYWORD_ONLY


def test_tool_call_ids_reject_characters_providers_refuse() -> None:
    with pytest.raises(ValidationError):
        llm.ToolCallPart(id="tc run:1", name="x")


def test_decision_answers_discriminate_on_type() -> None:
    result = llm.DecisionResult.model_validate(
        {
            "answers": {
                "ok": {"type": "noul", "probability": 0.98},
                "cat": {
                    "type": "choice",
                    "choice": "bad_rollout",
                    "probabilities": {"bad_rollout": 0.9, "config_error": 0.1},
                    "confidence": 0.9,
                },
                "sev": {
                    "type": "score",
                    "score": 0.92,
                    "level": "partial outage",
                    "probabilities": {"degraded": 0.2, "partial outage": 0.66, "full": 0.14},
                },
                "spans": {
                    "type": "extract",
                    "spans": {
                        "exit_reason": [
                            {"text": "OOMKilled", "start": 31, "end": 40, "confidence": 0.88}
                        ]
                    },
                    "not_stated": {"exit_reason": 0.11},
                },
            },
            "provider": "decide",
            "model": "mercury-decide",
            "calibrated": True,
            "usage": {"input_tokens": 297, "output_tokens": 3},
            "latency_ms": 910,
            "cost_usd": 0.000006,
        }
    )
    kinds = {k: type(v).__name__ for k, v in result.answers.items()}
    assert kinds == {
        "ok": "NoulAnswer",
        "cat": "ChoiceAnswer",
        "sev": "ScoreAnswer",
        "spans": "ExtractAnswer",
    }
    assert llm.DecisionResult.model_validate_json(result.model_dump_json()) == result


def test_question_shapes_match_the_live_decide_request() -> None:
    """The live request in tests/fixtures/live/ validates as our question types."""
    live = json.loads((ROOT / "tests/fixtures/live/decide_choice_score_noul.json").read_text())
    adapter = TypeAdapter(dict[str, llm.Question])
    questions = adapter.validate_python(live["request"]["questions"])
    assert {type(q).__name__ for q in questions.values()} == {"ChoiceQ", "ScoreQ", "NoulQ"}
    live_extract = ROOT / "tests/fixtures/live/decide_extract_string_state.json"
    extract = json.loads(live_extract.read_text())["request"]["questions"]
    assert isinstance(adapter.validate_python(extract)["spans"], llm.ExtractQ)


def test_llm_errors_carry_their_classification() -> None:
    err = llm.LLMError(llm.LLMErrorKind.DEAD, "bad key", provider="mercury", status=401)
    assert (err.kind, err.status, err.provider) == (llm.LLMErrorKind.DEAD, 401, "mercury")
    exhausted = llm.ProviderChainExhausted("planner", [err], [])
    assert exhausted.retryable is True and exhausted.errors == [err]


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


def test_every_tool_has_an_args_model_with_a_json_schema() -> None:
    assert set(TOOL_ARGS_MODELS) == set(ToolName)
    for name, model in TOOL_ARGS_MODELS.items():
        schema = model.model_json_schema()
        assert schema["type"] == "object", name
        assert schema.get("additionalProperties") is False, f"{name} must forbid unknown args"


def test_scope_section_10_tools_are_all_named() -> None:
    scope = (ROOT / "docs" / "SCOPE.md").read_text().split("### Tool registry")[1]
    scope = scope.split("### Policy")[0]
    rows = [line for line in scope.splitlines() if line.startswith("| `")]
    named = {row.split("`")[1].split("(")[0] for row in rows}
    assert named == {t.value for t in ToolName}


@pytest.mark.parametrize(
    ("model", "args"),
    [
        (tools.GetLogsArgs, {"ns": "demo", "pod": "p", "tail": 201}),
        (
            tools.SetMemoryLimitArgs,
            {"ns": "demo", "name": "api", "container": "api", "value": "1Tb"},
        ),
        (tools.ScaleArgs, {"ns": "demo", "name": "api", "replicas": -1}),
        (tools.ListPodsArgs, {"ns": "Demo"}),
        (tools.ListPodsArgs, {"ns": "demo", "rm": "-rf"}),
        (tools.ConcludeArgs, {"outcome": "fixed", "root_cause": "x", "confidence": 0.5}),
    ],
)
def test_tool_args_reject_bad_shapes(model: type, args: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(args)


def test_verify_criterion_discriminates_on_kind() -> None:
    adapter = TypeAdapter(tools.VerifyCriterion)
    assert isinstance(adapter.validate_python({"kind": "pods_ready"}), tools.PodsReady)
    stable = adapter.validate_python({"kind": "restarts_stable_for", "seconds": 60})
    assert isinstance(stable, tools.RestartsStableFor) and stable.seconds == 60
    with pytest.raises(ValidationError):
        adapter.validate_python({"kind": "vibes_ok"})


def test_target_ref_key() -> None:
    assert common.TargetRef(namespace="demo", name="api").key == "deployment:demo/api"


# ---------------------------------------------------------------------------
# RunState and API
# ---------------------------------------------------------------------------


def minimal_state(bad_deploy: list[Event]) -> RunState:
    created = bad_deploy[0]
    return RunState(
        run_id=created.run_id,
        created_at=created.ts,
        updated_at=created.ts,
        started_at=created.ts,
        agent_version=created.payload.agent_version,
        alert=created.payload.alert,
        alert_fingerprint=created.payload.alert_fingerprint,
        provider_chains=created.payload.provider_chains,
    )


def test_run_state_defaults_and_round_trip(bad_deploy: list[Event]) -> None:
    state = minimal_state(bad_deploy)
    assert (state.status, state.phase, state.mode, state.terminal) == (
        "running",
        "investigate",
        "review",
        False,
    )
    assert RunState.model_validate_json(state.model_dump_json()) == state
    with pytest.raises(ValidationError):
        state.status = RunStatus.PAUSED  # frozen: fold must use model_copy


def test_run_state_json_schema_exports(bad_deploy: list[Event]) -> None:
    schema = RunState.model_json_schema()
    assert {"history", "pending_approval", "usage", "providers", "steps"} <= set(
        schema["properties"]
    )


def test_terminal_statuses_match_outcome_literal() -> None:
    outcomes = set(TypeAdapter(common.Outcome).json_schema()["enum"])
    assert outcomes == {s.value for s in common.TERMINAL_STATUSES}
    active = set(TypeAdapter(common.ActiveStatus).json_schema()["enum"])
    assert active | outcomes == {s.value for s in RunStatus}


def test_api_models_build(bad_deploy: list[Event]) -> None:
    state = minimal_state(bad_deploy)
    api.RunDetailResponse(state=state)
    api.AuditResponse(
        run_id=state.run_id,
        agent_version=state.agent_version,
        exported_at="2026-12-09T11:00:00.000Z",
        events=bad_deploy,
    )
    hook = api.AlertmanagerWebhook.model_validate(
        {
            "version": "4",
            "status": "firing",
            "groupKey": '{}:{alertname="KubePodCrashLooping"}',
            "truncatedAlerts": 0,
            "alerts": [{"labels": {"alertname": "KubePodCrashLooping"}, "startsAt": "x"}],
        }
    )
    assert hook.alerts[0].labels["alertname"] == "KubePodCrashLooping"
    err = api.ErrorResponse(error=api.ErrorBody(code="conflict", message="already decided"))
    assert err.model_dump() == {"error": {"code": "conflict", "message": "already decided"}}


# ---------------------------------------------------------------------------
# Hygiene
# ---------------------------------------------------------------------------


def test_contracts_import_nothing_but_pydantic_stdlib_and_each_other() -> None:
    allowed_roots = {"__future__", "enum", "types", "typing", "pydantic", "app"}
    for path in (ROOT / "app" / "contracts").glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots = {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                roots = {(node.module or "").split(".")[0]}
                if node.module and node.module.startswith("app"):
                    assert node.module.startswith("app.contracts"), (path.name, node.module)
            else:
                continue
            assert roots <= allowed_roots, (path.name, roots)


def test_contract_version_is_exposed() -> None:
    assert app.contracts.CONTRACT_VERSION == "1.0.0"


def test_live_fixtures_hold_no_credentials() -> None:
    for path in (ROOT / "tests" / "fixtures").rglob("*.json*"):
        text = path.read_text()
        for marker in ("Bearer ", "sk-", "AKIA", "INCEPTION_API_KEY="):
            assert marker not in text, (path, marker)


def test_fixture_builder_is_in_sync_with_the_jsonl(tmp_path: Path) -> None:
    from tests.fixtures.events import build_fixtures as bf

    for build, path in ((bf.build_bad_deploy, BAD_DEPLOY), (bf.build_injection, INJECTION)):
        out = tmp_path / path.name
        bf.write(out, build())
        assert out.read_text() == path.read_text(), f"regenerate {path.name}"


def test_fixture_mutations_record_the_action_that_ran(bad_deploy: list[Event]) -> None:
    started = [
        e.payload
        for e in bad_deploy
        if e.type is EventType.TOOL_STARTED and e.payload.mutating  # type: ignore[union-attr]
    ]
    assert [p.tool for p in started] == ["restart_deployment", "rollout_undo"]  # type: ignore[union-attr]
    for p in started:
        assert p.dry_run is not None and p.verify_criterion is not None  # type: ignore[union-attr]
        assert p.args == p.dry_run.resolved_args  # type: ignore[union-attr]
    assert started[0].inverse is None  # restart changes no spec  # type: ignore[union-attr]
    assert started[1].inverse is not None  # type: ignore[union-attr]


def test_fixture_reasoning_parts_agree_with_tool_calls(bad_deploy: list[Event]) -> None:
    with_parts = [
        e.payload
        for e in bad_deploy
        if e.type is EventType.LLM_CALLED and e.payload.parts  # type: ignore[union-attr]
    ]
    assert with_parts, "the Bedrock planner calls carry ordered parts"
    for p in with_parts:
        assert p.provider == "bedrock"  # type: ignore[union-attr]
        calls = [x for x in p.parts if isinstance(x, llm.ToolCallPart)]  # type: ignore[union-attr]
        assert calls == p.tool_calls  # type: ignore[union-attr]
        first = p.parts[0]  # type: ignore[union-attr]
        assert isinstance(first, llm.ReasoningPart) and first.model == p.model  # type: ignore[union-attr]


def test_fixture_bedrock_costs_match_sonnet_rates(bad_deploy: list[Event]) -> None:
    # $2 / MTok input, $10 output, $0.10 cache read, $2.50 5-minute cache write
    for e in bad_deploy:
        p = e.payload
        if e.type is not EventType.LLM_CALLED or p.provider != "bedrock":  # type: ignore[union-attr]
            continue
        u = p.usage  # type: ignore[union-attr]
        plain = u.input_tokens - u.cached_tokens - u.cache_write_tokens
        expected = (
            plain * 2.0
            + u.cached_tokens * 0.10
            + u.cache_write_tokens * 2.50
            + u.output_tokens * 10.0
        ) / 1_000_000
        assert abs(p.cost_usd - expected) < 1e-6, (e.seq, p.cost_usd, expected)  # type: ignore[union-attr]
