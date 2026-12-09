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
