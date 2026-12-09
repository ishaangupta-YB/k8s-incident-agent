"""Mercury Decide judge (``POST /decisions``) over ``httpx.AsyncClient``.

Shapes follow ``tests/fixtures/live/decide_*.json`` and ``docs/reference/llm-contracts.md``:

- ``noul`` answers carry the probability under the key ``noul``.
- ``score`` probabilities are keyed ``"0"``, ``"1"``... and mapped to labels through ``legend``.
- Extract questions go in their **own request with string state** (ADR-010): mixing them with
  other types timed out (504) three times out of three. If ``state`` is a dict, the extract
  question's ``source`` field is sent as the string state; without ``source`` it is a
  ``bad_request`` (Decide answers 422).
- Images are accepted only as base64 data URLs.

Results are ``calibrated=True``: Decide is the only calibrated judge.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

import httpx

from app.contracts.llm import (
    ChoiceAnswer,
    ChoiceQ,
    DecisionAnswer,
    DecisionResult,
    ExtractAnswer,
    ExtractQ,
    JudgeState,
    LLMError,
    LLMErrorKind,
    NoulAnswer,
    NoulQ,
    Question,
    ScoreAnswer,
    ScoreQ,
    Span,
    Usage,
)
from app.llm.errors import error_from_response, error_from_transport
from app.llm.pricing import cost

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.inceptionlabs.ai/v1"


def clamp(p: Any) -> float:
    try:
        value = float(p)
    except (TypeError, ValueError):
        return 0.0
    return min(max(value, 0.0), 1.0)


def image_data_url(data: bytes, media_type: str = "image/png") -> str:
    """The only image form Decide accepts."""
    import base64

    return f"data:{media_type};base64,{base64.b64encode(data).decode('ascii')}"


def _check_images(value: Any, provider: str) -> None:
    """Reject image references that are not base64 data URLs (Decide fetches nothing)."""
    if isinstance(value, dict):
        is_image = value.get("type") in ("image", "image_url") or "image_url" in value
        if is_image:
            ref = value.get("image_url") or value.get("url") or value.get("data")
            if isinstance(ref, dict):
                ref = ref.get("url")
            if not (isinstance(ref, str) and ref.startswith("data:image/") and ";base64," in ref):
                raise LLMError(
                    LLMErrorKind.BAD_REQUEST,
                    "images must be base64 data URLs",
                    provider=provider,
                )
        for item in value.values():
            _check_images(item, provider)
    elif isinstance(value, list):
        for item in value:
            _check_images(item, provider)


def question_json(q: Question) -> dict[str, Any]:
    out: dict[str, Any] = {"type": q.type}
    if isinstance(q, NoulQ):
        out["instructions"] = q.instructions
        return out
    out["criteria"] = q.criteria
    if q.instructions:
        out["instructions"] = q.instructions
    if isinstance(q, ExtractQ) and q.threshold > 0:
        out["threshold"] = q.threshold
    return out


def fix_span(source: str, text: str, start: Any, end: Any, confidence: Any) -> Span | None:
    """Keep a span only if its text occurs verbatim in ``source``; repair bad offsets."""
    if not text:
        return None
    if isinstance(start, int) and isinstance(end, int) and source[start:end] == text:
        return Span(text=text, start=start, end=end, confidence=clamp(confidence))
    idx = source.find(text)
    if idx < 0:
        return None
    return Span(text=text, start=idx, end=idx + len(text), confidence=clamp(confidence))


def _argmax(probs: dict[str, float], fallback: str) -> str:
    if not probs or sum(probs.values()) <= 0:
        return fallback
    return max(probs, key=lambda k: probs[k])


def map_answer(q: Question, raw: dict[str, Any], source: str | None) -> DecisionAnswer:
    """Decide answer JSON to the canonical answer for question ``q``."""
    if isinstance(q, NoulQ):
        return NoulAnswer(probability=clamp(raw.get("noul", raw.get("probability"))))
    if isinstance(q, ChoiceQ):
        probs = {str(k): clamp(v) for k, v in (raw.get("probabilities") or {}).items()}
        conf = raw.get("confidence")
        return ChoiceAnswer(
            choice=str(raw.get("choice") or _argmax(probs, next(iter(q.criteria)))),
            probabilities=probs,
            confidence=None if conf is None else clamp(conf),
        )
    if isinstance(q, ScoreQ):
        legend = raw.get("legend") or {str(i): label for i, label in enumerate(q.criteria)}
        probs = {
            str(legend.get(str(k), k)): clamp(v)
            for k, v in (raw.get("probabilities") or {}).items()
        }
        score = raw.get("score")
        if not isinstance(score, int | float):
            score = sum(i * probs.get(label, 0.0) for i, label in enumerate(q.criteria))
        conf = raw.get("confidence")
        return ScoreAnswer(
            score=max(float(score), 0.0),
            level=_argmax(probs, q.criteria[0]),
            probabilities=probs,
            confidence=None if conf is None else clamp(conf),
        )
    spans: dict[str, list[Span]] = {}
    for field_name, items in (raw.get("spans") or {}).items():
        kept = []
        for item in items or []:
            text = str(item.get("text") or "")
            span = (
                fix_span(source, text, item.get("start"), item.get("end"), item.get("confidence"))
                if source is not None
                else Span(
                    text=text,
                    start=int(item.get("start", 0)),
                    end=int(item.get("end", 0)),
                    confidence=clamp(item.get("confidence")),
                )
            )
            if span is not None:
                kept.append(span)
        spans[str(field_name)] = kept
    not_stated = {str(k): clamp(v) for k, v in (raw.get("not_stated") or {}).items()}
    return ExtractAnswer(spans=spans, not_stated=not_stated)


class DecideJudge:
    """Implements the ``Judge`` Protocol with Mercury Decide."""

    def __init__(
        self,
        *,
        api_key: str | None,
        model: str = "mercury-decide",
        base_url: str = DEFAULT_BASE_URL,
        name: str = "decide",
        client: httpx.AsyncClient | None = None,
        timeout_s: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self.model = model
        self._api_key = api_key
        self._url = base_url.rstrip("/") + "/decisions"
        self._client = client
        self._timeout = timeout_s
        self._clock = clock

    def __repr__(self) -> str:
        return f"DecideJudge(name={self.name!r}, model={self.model!r})"

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout)
        return self._client

    def _bad(self, message: str) -> LLMError:
        return LLMError(LLMErrorKind.BAD_REQUEST, message, provider=self.name)

    def plan_requests(
        self, state: JudgeState, questions: dict[str, Question]
    ) -> list[tuple[JudgeState, dict[str, Question], str | None]]:
        """Split into Decide calls: one for non-extract questions, one per extract source.

        Returns ``(state_to_send, questions, extract_source_text)`` tuples.
        """
        if not questions:
            raise self._bad("no questions")
        plain = {k: q for k, q in questions.items() if not isinstance(q, ExtractQ)}
        groups: list[tuple[JudgeState, dict[str, Question], str | None]] = []
        if plain:
            groups.append((state, plain, None))
        by_source: dict[str | None, dict[str, Question]] = {}
        for k, q in questions.items():
            if isinstance(q, ExtractQ):
                by_source.setdefault(q.source if isinstance(state, dict) else None, {})[k] = q
        for source, qs in by_source.items():
            if isinstance(state, str):
                text = state
            elif source is None:
                raise self._bad("extract on an object state needs `source` (Decide answers 422)")
            elif not isinstance(state.get(source), str):
                raise self._bad(f"extract source {source!r} is not a string field of the state")
            else:
                text = state[source]
            groups.append((text, qs, text))
        return groups

    async def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._api_key}"}
        try:
            resp = await self._http().post(self._url, json=body, headers=headers)
        except httpx.TransportError as exc:
            raise error_from_transport(exc, provider=self.name) from exc
        if resp.status_code >= 400:
            err = error_from_response(resp, provider=self.name)
            log.info("judge_error provider=%s status=%s kind=%s", self.name, err.status, err.kind)
            raise err
        try:
            data = resp.json()
        except ValueError as exc:
            raise LLMError(
                LLMErrorKind.RETRYABLE, "malformed Decide response", provider=self.name
            ) from exc
        if not isinstance(data, dict) or not isinstance(data.get("answers"), dict):
            raise LLMError(
                LLMErrorKind.INVALID_OUTPUT, "Decide reply has no answers", provider=self.name
            )
        return data

    async def decide(self, state: JudgeState, questions: dict[str, Question]) -> DecisionResult:
        if not self._api_key:
            raise LLMError(LLMErrorKind.DEAD, "no Mercury API key configured", provider=self.name)
        _check_images(state, self.name)
        started = self._clock()
        answers: dict[str, DecisionAnswer] = {}
        in_tokens = out_tokens = 0
        model = self.model
        for sent_state, qs, source in self.plan_requests(state, questions):
            body = {
                "model": self.model,
                "state": sent_state,
                "questions": {k: question_json(q) for k, q in qs.items()},
            }
            data = await self._post(body)
            model = str(data.get("model") or model)
            usage = data.get("usage") or {}
            in_tokens += int(usage.get("input_tokens") or 0)
            out_tokens += int(usage.get("output_tokens") or 0)
            for k, q in qs.items():
                raw = data["answers"].get(k)
                if not isinstance(raw, dict):
                    raise LLMError(
                        LLMErrorKind.INVALID_OUTPUT, f"no answer for {k!r}", provider=self.name
                    )
                answers[k] = map_answer(q, raw, source)
        total = Usage(input_tokens=in_tokens, output_tokens=out_tokens)
        return DecisionResult(
            answers=answers,
            provider=self.name,
            model=model,
            calibrated=True,
            usage=total,
            latency_ms=max(int((self._clock() - started) * 1000), 0),
            cost_usd=cost(total, model),
        )
