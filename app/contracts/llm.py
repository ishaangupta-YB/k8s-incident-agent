"""Canonical LLM and judge types (SCOPE section 11, "Canonical message format").

The agent loop only ever sees these types (CLAUDE.md invariant 11). Provider wire formats
(OpenAI chat for Mercury, Anthropic messages for Bedrock, Mercury Decide) stay inside the
adapters in ``app/llm`` and ``app/judge``.

Frozen after Phase 0. Change only through the contract change process in CLAUDE.md.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal, Protocol, runtime_checkable

from pydantic import Field, model_validator

from app.contracts.common import (
    Contract,
    ModelRole,
    NonNegInt,
    Probability,
    UtcTimestamp,
)

# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------


class TextPart(Contract):
    type: Literal["text"] = "text"
    text: str


class ToolCallPart(Contract):
    """A tool call the model made. ``id`` is always ours (``tc_<run>_<step>_<n>``);
    adapters map provider IDs to it on the way in and send it back verbatim on the way out."""

    type: Literal["tool_call"] = "tool_call"
    id: Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]
    """At most 64 characters so every provider accepts it verbatim (``ids.tool_call_id``
    produces about 40)."""
    name: str
    args: dict[str, Any] = Field(default_factory=dict)


class ToolResultPart(Contract):
    """The result for one tool call. Denials, rejections and expiries are ``is_error=True``
    (CLAUDE.md invariant 9)."""

    type: Literal["tool_result"] = "tool_result"
    call_id: str
    content: str
    is_error: bool = False


class ReasoningPart(Contract):
    """An opaque provider reasoning block, kept so it can be sent back unchanged.

    Claude 5.x on Bedrock returns ``thinking`` / ``redacted_thinking`` blocks that must be
    passed back unchanged, in their original position, on later turns of the same
    conversation; Mercury returns encrypted ``reasoning_details``. ``data`` is the provider's
    block verbatim. An adapter sends a ReasoningPart back only when ``provider`` and
    ``model`` match its own; every other adapter skips it silently. Reasoning is never shown
    to the model of another provider, never rendered as text, and never counted as evidence.
    """

    type: Literal["reasoning"] = "reasoning"
    provider: str
    model: str
    data: dict[str, Any]


Part = Annotated[
    TextPart | ToolCallPart | ToolResultPart | ReasoningPart, Field(discriminator="type")
]

AssistantPart = Annotated[TextPart | ToolCallPart | ReasoningPart, Field(discriminator="type")]

MessageRole = Literal["user", "assistant", "tool"]

_ALLOWED_PARTS: dict[str, tuple[type[Contract], ...]] = {
    "user": (TextPart,),
    "assistant": (TextPart, ToolCallPart, ReasoningPart),
    "tool": (ToolResultPart,),
}


class Message(Contract):
    """One turn of canonical history.

    There is no ``system`` role on purpose: the system prompt lives only in
    ``LLMRequest.system`` so it stays byte-stable and cacheable (invariant 10).
    Results for one assistant turn go in a single ``tool`` message, in call order.
    Adapters split that message (OpenAI) or merge it into a user turn (Anthropic).
    """

    role: MessageRole
    parts: list[Part] = Field(min_length=1)

    @model_validator(mode="after")
    def _parts_match_role(self) -> Message:
        allowed = _ALLOWED_PARTS[self.role]
        for part in self.parts:
            if not isinstance(part, allowed):
                raise ValueError(f"{type(part).__name__} not allowed in a {self.role} message")
        return self


class ToolSpec(Contract):
    """A tool as the model sees it. ``json_schema`` is a JSON Schema object."""

    name: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
    description: str
    json_schema: dict[str, Any]


# ---------------------------------------------------------------------------
# Requests and responses
# ---------------------------------------------------------------------------

Effort = Literal["instant", "low", "medium", "high"]


class LLMRequest(Contract):
    """What the loop asks for. Provider-neutral: no temperature, no provider fields.

    ``effort`` is a hint; an adapter may map or ignore it, and the chain config may
    override it per provider. ``call_id_prefix`` lets adapters return tool call IDs in our
    format (``<prefix>_<n>``, n from 0 in emission order) without knowing how it is built.
    ``run_id`` and ``step`` are for logs and traces only and never reach a provider.

    ``tool_choice="required"`` means "the reply must contain a tool call". Providers that
    reject forced tool choice (Claude Sonnet 5.5 returns 400 for ``any``/``tool``) send
    ``auto`` instead, and the adapter raises ``LLMError(INVALID_OUTPUT)`` when no tool call
    comes back, so the chain's repair-then-failover rule applies.
    ``role="judge"`` is used only by the Bedrock fallback judge, which is a chat model.
    """

    role: ModelRole
    system: str
    messages: list[Message]
    tools: list[ToolSpec] = Field(default_factory=list)
    max_tokens: Annotated[int, Field(ge=1, le=131_072)] = 4096
    effort: Effort | None = None
    tool_choice: Literal["auto", "required", "none"] = "auto"
    call_id_prefix: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]+$")] = "tc"
    run_id: str | None = None
    step: NonNegInt | None = None


class Usage(Contract):
    """Token usage, normalised across providers.

    - ``input_tokens``: every input token processed, cached and cache-write included.
    - ``cached_tokens``: subset of input served from a prompt cache.
    - ``cache_write_tokens``: subset of input written to a prompt cache (Bedrock bills 1.25x).
    - ``output_tokens``: every output token, reasoning included.
    - ``reasoning_tokens``: subset of output spent on reasoning.
    """

    input_tokens: NonNegInt = 0
    output_tokens: NonNegInt = 0
    cached_tokens: NonNegInt = 0
    reasoning_tokens: NonNegInt = 0
    cache_write_tokens: NonNegInt = 0


StopReason = Literal[
    "end_turn", "tool_use", "max_tokens", "stop_sequence", "content_filter", "refusal", "other"
]


class FailoverReason(StrEnum):
    RETRIES_EXHAUSTED = "retries_exhausted"  # 429, 5xx, timeout after retries
    DEAD = "dead"  # 401, 402, 403, 404, DNS, TLS
    BAD_REQUEST = "bad_request"  # 400
    INVALID_OUTPUT = "invalid_output"  # bad tool JSON or schema after one repair retry
    CIRCUIT_OPEN = "circuit_open"
    SIMULATED_OUTAGE = "simulated_outage"


class FailoverNotice(Contract):
    """One provider switch inside a chain call. The loop turns each into ``llm.failover``."""

    role: ModelRole
    from_provider: str
    to_provider: str | None
    """``None`` when no provider was left to try."""
    reason: FailoverReason
    attempt: Annotated[int, Field(ge=1)] = 1
    status_code: int | None = None
    message: str | None = None


class LLMResponse(Contract):
    text: str | None = None
    tool_calls: list[ToolCallPart] = Field(default_factory=list)
    parts: list[AssistantPart] = Field(default_factory=list)
    """The exact assistant content in provider order, reasoning blocks included. History is
    rebuilt from it so a provider that checks its earlier turns byte for byte (Claude 5.x
    preserved thinking) sees them unchanged. Empty means ``[TextPart(text)] + tool_calls``
    (scripted and fake providers may leave it empty). When set, ``tool_calls`` must equal
    its ToolCallParts in order and ``text`` the join of its TextParts."""

    @model_validator(mode="after")
    def _parts_agree(self) -> LLMResponse:
        if self.parts:
            calls = [p for p in self.parts if isinstance(p, ToolCallPart)]
            texts = [p.text for p in self.parts if isinstance(p, TextPart)]
            if calls != self.tool_calls:
                raise ValueError("tool_calls must equal the ToolCallParts in parts")
            if ("".join(texts) or None) != self.text:
                raise ValueError("text must equal the joined TextParts in parts")
        return self

    stop_reason: StopReason
    usage: Usage
    provider: str
    model: str
    latency_ms: NonNegInt
    cost_usd: Annotated[float, Field(ge=0)]
    request_id: str | None = None
    failovers: list[FailoverNotice] = Field(default_factory=list)
    """Switches that happened before this response was produced, in order."""


class LLMErrorKind(StrEnum):
    RETRYABLE = "retryable"
    DEAD = "dead"
    BAD_REQUEST = "bad_request"
    INVALID_OUTPUT = "invalid_output"


class LLMError(Exception):
    """A single provider failure, already classified by the adapter (SCOPE section 11)."""

    def __init__(
        self,
        kind: LLMErrorKind,
        message: str,
        *,
        provider: str = "",
        status: int | None = None,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.provider = provider
        self.status = status
        self.retry_after_s = retry_after_s

    def __repr__(self) -> str:
        return (
            f"LLMError(kind={self.kind.value!r}, provider={self.provider!r}, "
            f"status={self.status!r}, message={self.message!r})"
        )


class ProviderChainExhausted(Exception):
    """Every provider in a chain failed. The run ends ``failed`` with ``retryable=True`` (E23)."""

    def __init__(
        self,
        role: ModelRole,
        errors: list[LLMError],
        failovers: list[FailoverNotice],
        *,
        retryable: bool = True,
    ) -> None:
        super().__init__(f"all {role} providers failed: " + "; ".join(map(repr, errors)))
        self.role = role
        self.errors = errors
        self.failovers = failovers
        self.retryable = retryable


ProviderState = Literal["healthy", "degraded", "circuit_open", "dead", "simulated_outage"]


class ProviderHealth(Contract):
    """Process-level health of one provider in one chain (``GET /api/providers``)."""

    name: str
    role: ModelRole
    model: str
    state: ProviderState = "healthy"
    consecutive_failures: NonNegInt = 0
    last_error: str | None = None
    circuit_open_until: UtcTimestamp | None = None


@runtime_checkable
class LLMProvider(Protocol):
    """One model behind one API. Adapters and the chain both implement it."""

    name: str

    async def complete(self, req: LLMRequest) -> LLMResponse:
        """Raise :class:`LLMError` (adapter) or :class:`ProviderChainExhausted` (chain)."""
        ...


@runtime_checkable
class ProviderChain(LLMProvider, Protocol):
    """Ordered providers for one role with retry, circuit breaker and failover."""

    role: ModelRole

    def health(self) -> list[ProviderHealth]: ...

    def simulate_outage(self, provider: str, enabled: bool = True) -> None:
        """Demo control: force a provider down (or back up) for this process."""
        ...


# ---------------------------------------------------------------------------
# Judge (Mercury Decide shapes; verified live 2026-12-09, tests/fixtures/live/)
# ---------------------------------------------------------------------------


class NoulQ(Contract):
    """Yes/no question. Answer is the probability of yes."""

    type: Literal["noul"] = "noul"
    instructions: str


class ChoiceQ(Contract):
    """Pick one option. ``criteria`` maps option label to an optional description (1 to 255)."""

    type: Literal["choice"] = "choice"
    criteria: Annotated[dict[str, str | None], Field(min_length=1, max_length=255)]
    instructions: str | None = None


class ScoreQ(Contract):
    """Ordered levels, index 0 first (1 to 10). Answer is a probability-weighted level."""

    type: Literal["score"] = "score"
    criteria: Annotated[list[str], Field(min_length=1, max_length=10)]
    instructions: str | None = None


class ExtractQ(Contract):
    """Exact spans with character offsets (1 to 26 fields).

    If the judge ``state`` is a dict, ``source`` must name one of its string fields and
    offsets refer to that field. Decide rejects an object state without ``source`` (422).
    """

    type: Literal["extract"] = "extract"
    criteria: Annotated[dict[str, str], Field(min_length=1, max_length=26)]
    instructions: str | None = None
    source: str | None = None
    threshold: Probability = 0.0


Question = Annotated[NoulQ | ChoiceQ | ScoreQ | ExtractQ, Field(discriminator="type")]


class Span(Contract):
    text: str
    start: NonNegInt
    end: NonNegInt
    """Exclusive. ``text == source[start:end]``."""
    confidence: Probability


class NoulAnswer(Contract):
    type: Literal["noul"] = "noul"
    probability: Probability


class ChoiceAnswer(Contract):
    type: Literal["choice"] = "choice"
    choice: str
    probabilities: dict[str, Probability]
    confidence: Probability | None = None


class ScoreAnswer(Contract):
    type: Literal["score"] = "score"
    score: Annotated[float, Field(ge=0)]
    """Probability-weighted level index, e.g. 0.92 between level 0 and level 1."""
    level: str
    """The most probable level's label."""
    probabilities: dict[str, Probability]
    """Keyed by level label (adapters map Decide's ``"0"``, ``"1"`` keys to labels)."""
    confidence: Probability | None = None


class ExtractAnswer(Contract):
    type: Literal["extract"] = "extract"
    spans: dict[str, list[Span]]
    not_stated: dict[str, Probability] = Field(default_factory=dict)


DecisionAnswer = Annotated[
    NoulAnswer | ChoiceAnswer | ScoreAnswer | ExtractAnswer, Field(discriminator="type")
]


class DecisionResult(Contract):
    """Typed answers keyed by the caller's question names.

    ``calibrated`` is True only for Mercury Decide. The Bedrock fallback judge reports the
    model's stated probabilities with ``calibrated=False``, and policy then downgrades
    Autonomous to approve (E36).
    """

    answers: dict[str, DecisionAnswer]
    provider: str
    model: str
    calibrated: bool
    usage: Usage
    latency_ms: NonNegInt
    cost_usd: Annotated[float, Field(ge=0)]
    failovers: list[FailoverNotice] = Field(default_factory=list)


JudgeState = str | dict[str, Any]


SEVERITY_LEVELS: tuple[str, ...] = ("degraded", "partial_outage", "full_outage")
"""ScoreQ criteria for triage severity, index 0 first. ``Severity`` uses the same labels."""


@runtime_checkable
class Judge(Protocol):
    """One judge backend.

    Callers never mix an ``ExtractQ`` with other question types in one call: Decide answered
    such mixed requests with 504 in three of three live tries (ADR-010). Ask extract
    questions in their own call.
    """

    name: str

    async def decide(self, state: JudgeState, questions: dict[str, Question]) -> DecisionResult:
        """Raise :class:`LLMError` (single judge) or :class:`ProviderChainExhausted` (chain)."""
        ...


@runtime_checkable
class JudgeChain(Judge, Protocol):
    """Ordered judges (Mercury Decide, then the Bedrock judge) with the same retry, circuit
    breaker and failover rules as :class:`ProviderChain`. Failovers come back on
    ``DecisionResult.failovers``."""

    role: ModelRole

    def health(self) -> list[ProviderHealth]: ...

    def simulate_outage(self, provider: str, enabled: bool = True) -> None: ...
