"""Price table and cost computation."""

from __future__ import annotations

import pytest

from app.contracts.llm import Usage
from app.llm.pricing import PRICES, cost, normalize_model


def test_normalize_model() -> None:
    assert normalize_model("global.anthropic.claude-sonnet-5-5") == ("claude-sonnet-5-5", 1.0)
    assert normalize_model("us.anthropic.claude-haiku-5-5") == ("claude-haiku-5-5", 1.10)
    assert normalize_model("mercury-3") == ("mercury-3", 1.0)


def test_mercury_promo_cost() -> None:
    u = Usage(input_tokens=1_000_000, cached_tokens=200_000, output_tokens=1_000_000)
    # 800k uncached at $0.10, 200k cached at $0.01, 1M out at $0.35
    assert cost(u, "mercury-3") == pytest.approx(0.08 + 0.002 + 0.35)
    assert "promo" in PRICES["mercury-3"].note


def test_decide_bills_input_only() -> None:
    assert cost(Usage(input_tokens=1_000_000, output_tokens=50), "mercury-decide") == 0.02


def test_sonnet_cache_read_and_write() -> None:
    u = Usage(input_tokens=1_300, cached_tokens=1_000, cache_write_tokens=200, output_tokens=40)
    expected = (100 * 2.0 + 1000 * 0.10 + 200 * 2.50 + 40 * 10.0) / 1e6
    assert cost(u, "global.anthropic.claude-sonnet-5-5") == pytest.approx(expected)
    assert cost(u, "us.anthropic.claude-sonnet-5-5") == pytest.approx(expected * 1.1)


def test_haiku_long_context_prices() -> None:
    short = Usage(input_tokens=100_000, output_tokens=1_000)
    long = Usage(input_tokens=100_001, output_tokens=1_000)
    assert cost(short, "global.anthropic.claude-haiku-5-5") == pytest.approx(
        (100_000 * 0.10 + 1_000 * 0.50) / 1e6
    )
    assert cost(long, "global.anthropic.claude-haiku-5-5") == pytest.approx(
        (100_001 * 0.50 + 1_000 * 2.50) / 1e6
    )


def test_unknown_model_costs_zero() -> None:
    assert cost(Usage(input_tokens=10, output_tokens=10), "scripted") == 0.0


@pytest.mark.parametrize(
    ("model", "base"),
    [
        ("global.anthropic.claude-haiku-4-5-20251001-v1:0", "claude-haiku-4-5"),
        ("global.anthropic.claude-opus-4-5-20251101-v1:0", "claude-opus-4-5"),
        ("us.anthropic.claude-opus-4-6-v1", "claude-opus-4-6"),
        ("global.anthropic.claude-sonnet-4-6", "claude-sonnet-4-6"),
    ],
)
def test_normalize_strips_bedrock_date_and_version(model: str, base: str) -> None:
    assert normalize_model(model)[0] == base
    assert base in PRICES


@pytest.mark.parametrize(
    ("model", "rates"),
    [
        # (input, output, cache read, 5-minute cache write) per MTok, Anthropic list prices
        ("global.anthropic.claude-haiku-4-5-20251001-v1:0", (1.0, 5.0, 0.10, 1.25)),
        ("global.anthropic.claude-sonnet-4-6", (3.0, 15.0, 0.30, 3.75)),
        ("global.anthropic.claude-opus-4-6-v1", (5.0, 25.0, 0.50, 6.25)),
        ("global.anthropic.claude-opus-4-5-20251101-v1:0", (5.0, 25.0, 0.50, 6.25)),
    ],
)
def test_claude_4x_costs(model: str, rates: tuple[float, float, float, float]) -> None:
    i, o, r, w = rates
    u = Usage(input_tokens=1_300, cached_tokens=1_000, cache_write_tokens=200, output_tokens=40)
    expected = (100 * i + 1000 * r + 200 * w + 40 * o) / 1e6
    assert cost(u, model) == pytest.approx(expected)
    assert cost(u, model.replace("global.", "us.", 1)) == pytest.approx(expected * 1.1)
