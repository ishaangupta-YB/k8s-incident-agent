"""P0 shared helpers: settings parsing, ID formats, timestamps."""

from __future__ import annotations

import re

import pytest

from app import clock, ids
from app.config import ChainEntry, load_settings, parse_chain


def test_parse_chain_reads_provider_model_and_effort() -> None:
    chain = parse_chain("mercury:mercury-3@medium, bedrock:global.anthropic.claude-sonnet-5-5")
    assert chain == (
        ChainEntry("mercury", "mercury-3", "medium"),
        ChainEntry("bedrock", "global.anthropic.claude-sonnet-5-5", None),
    )
    assert str(chain[0]) == "mercury:mercury-3@medium"


@pytest.mark.parametrize(
    "spec",
    ["", "mercury", "mercury:", "mercury:m@extreme", "bedrock:<verified haiku 5.5 profile id>"],
)
def test_parse_chain_rejects_bad_specs(spec: str) -> None:
    with pytest.raises(ValueError):
        parse_chain(spec)


def test_load_settings_defaults_need_no_credentials() -> None:
    s = load_settings({})
    assert s.llm_mode == "live" and s.backend == "sim"
    assert s.planner_chain[0].provider == "mercury"
    assert s.planner_chain[-1].provider == "bedrock", "every role has a Bedrock fallback"
    assert s.judge_chain[-1].provider == "bedrock"
    assert s.summarizer_chain[-1].provider == "bedrock"


def test_replay_flag_overrides_mode() -> None:
    assert load_settings({"REPLAY": "1", "LLM_MODE": "live"}).llm_mode == "replay"


def test_bad_enum_settings_fail_loudly() -> None:
    with pytest.raises(ValueError):
        load_settings({"BACKEND": "prod"})
    with pytest.raises(ValueError):
        load_settings({"LLM_MODE": "yolo"})


def test_secrets_never_appear_in_repr() -> None:
    s = load_settings({"INCEPTION_API_KEY": "secret-value-123"})
    assert s.inception_api_key == "secret-value-123"
    assert "secret-value-123" not in repr(s)


def test_ulid_format_and_ordering() -> None:
    a = ids.new_ulid(1_000)
    b = ids.new_ulid(2_000)
    assert re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{26}", a)
    assert a[:10] < b[:10], "time prefix sorts"
    assert ids.new_run_id().startswith("run_")
    with pytest.raises(ValueError):
        ids.new_ulid(2**48)


def test_tool_id_and_idem_key_formats() -> None:
    run_id = ids.new_run_id()
    call_id = ids.tool_call_id(run_id, 7, 2)
    assert call_id == f"tc_{run_id}_7_2"
    key = ids.tool_idem_key(run_id, 7, call_id)
    assert key == f"{run_id}:7:{call_id}"
    assert ids.tool_started_event_key(key, 2) == f"{key}#2"


def test_clock_round_trip() -> None:
    now = clock.utc_now()
    text = clock.to_iso(now)
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", text)
    assert abs((clock.parse_iso(text) - now).total_seconds()) < 0.001
    with pytest.raises(ValueError):
        clock.to_iso(now.replace(tzinfo=None))
