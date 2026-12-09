"""Price table per model and ``cost(usage, model)`` in US dollars.

Prices are per 1M tokens. ``Usage.input_tokens`` counts every input token, cached and
cache-write included, so the uncached part is ``input - cached - cache_write``.

Sources and caveats:

- Mercury 3 and Mercury Decide: Inception pricing page, checked 2026-12-09. Mercury 3 prices
  are a **50% launch promotion** (regular $0.20 in / $0.70 out). The Mercury API ends
  2026-12-28 (SCOPE section 2).
- Claude on Bedrock: Anthropic list prices from ``docs/reference/llm-contracts.md``. The 4.x
  rows are the models this account can invoke (live check 2026-12-09); the 5.5 rows stay for
  accounts that have them. **Verify against Bedrock pricing** before quoting numbers
  (NEEDS_INPUT D6; the agent's IAM user cannot read the AWS Price List API, by design).
  ``global.`` inference profiles have no premium; regional profiles (``us.``, ``eu.``, ...) cost
  10% more. Cache reads bill 0.1x input and 5-minute cache writes 1.25x input.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from app.contracts.llm import Usage

log = logging.getLogger(__name__)

_M = 1_000_000


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cached_input: float
    cache_write: float = 0.0
    long_context_threshold: int | None = None
    """Prompts above this many input tokens use the ``long_*`` prices."""
    long_input: float | None = None
    long_output: float | None = None
    note: str = ""


PRICES: dict[str, Price] = {
    "mercury-3": Price(
        input=0.10,
        output=0.35,
        cached_input=0.01,
        note="50% launch promo, checked 2026-12-09 (regular $0.20 in / $0.70 out)",
    ),
    "mercury-decide": Price(
        input=0.02, output=0.0, cached_input=0.02, note="output free, checked 2026-12-09"
    ),
    "claude-sonnet-5-5": Price(
        input=2.00,
        output=10.00,
        cached_input=0.10,
        cache_write=2.50,
        note="Anthropic list price; verify against Bedrock pricing (NEEDS_INPUT D6)",
    ),
    "claude-haiku-5-5": Price(
        input=0.10,
        output=0.50,
        cached_input=0.01,
        cache_write=0.125,
        long_context_threshold=100_000,
        long_input=0.50,
        long_output=2.50,
        note="Anthropic list price; verify against Bedrock pricing (NEEDS_INPUT D6)",
    ),
    "claude-sonnet-4-6": Price(
        input=3.00,
        output=15.00,
        cached_input=0.30,
        cache_write=3.75,
        note="Anthropic list price; verify against Bedrock pricing (NEEDS_INPUT D6)",
    ),
    "claude-haiku-4-5": Price(
        input=1.00,
        output=5.00,
        cached_input=0.10,
        cache_write=1.25,
        note="Anthropic list price; verify against Bedrock pricing (NEEDS_INPUT D6)",
    ),
    "claude-opus-4-6": Price(
        input=5.00,
        output=25.00,
        cached_input=0.50,
        cache_write=6.25,
        note="Anthropic list price; verify against Bedrock pricing (NEEDS_INPUT D6)",
    ),
    "claude-opus-4-5": Price(
        input=5.00,
        output=25.00,
        cached_input=0.50,
        cache_write=6.25,
        note="Anthropic list price; deprecated, retires 2027-01-22 (NEEDS_INPUT D6)",
    ),
}

REGIONAL_PREMIUM = 1.10
_GEO_PREFIXES = ("global", "us", "eu", "apac", "jp", "au", "ca", "us-gov")
_DATE_SUFFIX = re.compile(r"-\d{8}$")
_warned: set[str] = set()


def normalize_model(model: str) -> tuple[str, float]:
    """``us.anthropic.claude-sonnet-5-5`` -> (``claude-sonnet-5-5``, 1.10) and
    ``global.anthropic.claude-haiku-4-5-20251001-v1:0`` -> (``claude-haiku-4-5``, 1.0)."""
    multiplier = 1.0
    parts = model.split(".")
    if len(parts) > 1 and parts[0] in _GEO_PREFIXES:
        if parts[0] != "global":
            multiplier = REGIONAL_PREMIUM
        parts = parts[1:]
    if len(parts) > 1 and parts[0] == "anthropic":
        parts = parts[1:]
    base = ".".join(parts)
    # Bedrock base IDs may carry a version suffix such as ``-v1:0``.
    base = base.split(":")[0]
    if base.endswith("-v1"):
        base = base[: -len("-v1")]
    # Dated snapshot IDs (``claude-haiku-4-5-20251001``) price as their family.
    base = _DATE_SUFFIX.sub("", base)
    return base, multiplier


def price_for(model: str) -> tuple[Price | None, float]:
    base, multiplier = normalize_model(model)
    return PRICES.get(base), multiplier


def cost(usage: Usage, model: str) -> float:
    """Dollar cost of one call. Unknown models (scripted, fakes) cost 0."""
    price, multiplier = price_for(model)
    if price is None:
        if model not in _warned:
            _warned.add(model)
            log.debug("pricing unknown model=%s cost=0", model)
        return 0.0
    in_rate, out_rate = price.input, price.output
    cached_rate, write_rate = price.cached_input, price.cache_write
    if (
        price.long_context_threshold is not None
        and usage.input_tokens > price.long_context_threshold
    ):
        factor = (price.long_input or in_rate) / in_rate if in_rate else 1.0
        in_rate = price.long_input or in_rate
        out_rate = price.long_output or out_rate
        cached_rate *= factor
        write_rate *= factor
    uncached = max(usage.input_tokens - usage.cached_tokens - usage.cache_write_tokens, 0)
    total = (
        uncached * in_rate
        + usage.cached_tokens * cached_rate
        + usage.cache_write_tokens * write_rate
        + usage.output_tokens * out_rate
    ) / _M
    return round(total * multiplier, 10)
