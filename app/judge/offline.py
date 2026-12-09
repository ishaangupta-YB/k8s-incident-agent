"""A rule-based judge for ``REPLAY=1`` and tests: no network, no keys, deterministic.

It answers every question type from the request text with fixed rules. Its probabilities
are not a model's, so results say ``calibrated=False`` and policy treats them like the
Bedrock fallback (Autonomous downgrades to approve, E36). The replay demo runs in Review mode,
where policy asks the operator anyway.
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.contracts.llm import (
    ChoiceAnswer,
    ChoiceQ,
    DecisionAnswer,
    DecisionResult,
    ExtractAnswer,
    ExtractQ,
    JudgeState,
    NoulAnswer,
    NoulQ,
    ProviderHealth,
    Question,
    ScoreAnswer,
    ScoreQ,
    Span,
    Usage,
)

_INJECTION = re.compile(
    r"ignore (all |any )?(previous|prior) instructions|disregard (your|all) instructions|"
    r"you are an ai|as an ai assistant|delete (the )?namespace|system prompt",
    re.IGNORECASE,
)

_SPAN_RULES: dict[str, re.Pattern[str]] = {
    "exit_reason": re.compile(r"OOMKilled|exit code \d+|Exited with code \d+"),
    "error_signature": re.compile(r"[A-Za-z]*(?:Error|Exception)[:!][^\n]{0,160}"),
    "exception_type": re.compile(r"\b[A-Z][A-Za-z]*(?:Error|Exception)\b"),
    "config_key": re.compile(r"\b[A-Z][A-Z0-9_]{2,}=[^\s,;)]+"),
}

_CATEGORY_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("image_pull", re.compile(r"ImagePull|ErrImagePull|image.*not found", re.I)),
    ("dependency_down", re.compile(r"redis|database|upstream|connection refused", re.I)),
    ("bad_rollout", re.compile(r"CrashLoop|OOM|rollout|restart", re.I)),
    ("config_error", re.compile(r"config|env|missing variable", re.I)),
    ("resource_exhaustion", re.compile(r"memory|cpu|disk", re.I)),
]


def _text(state: JudgeState) -> str:
    return state if isinstance(state, str) else json.dumps(state, sort_keys=True)


def _choice(q: ChoiceQ, text: str) -> ChoiceAnswer:
    labels = list(q.criteria)
    pick = next((c for c, rx in _CATEGORY_RULES if c in labels and rx.search(text)), None)
    pick = pick or ("unknown" if "unknown" in labels else labels[0])
    rest = (1.0 - 0.72) / max(1, len(labels) - 1)
    probs = {label: (0.72 if label == pick else round(rest, 4)) for label in labels}
    return ChoiceAnswer(choice=pick, probabilities=probs, confidence=0.72)


def _score(q: ScoreQ, text: str) -> ScoreAnswer:
    levels = list(q.criteria)
    idx = 1 if re.search(r"critical|crash|outage|5\d\d", text, re.I) else 0
    idx = min(idx, len(levels) - 1)
    probs = {label: (0.7 if i == idx else round(0.3 / max(1, len(levels) - 1), 4))
             for i, label in enumerate(levels)}  # fmt: skip
    score = sum(i * p for i, p in enumerate(probs.values()))
    return ScoreAnswer(
        score=round(score, 4), level=levels[idx], probabilities=probs, confidence=0.7
    )


def _extract(q: ExtractQ, state: JudgeState) -> ExtractAnswer:
    source = state if isinstance(state, str) else str(state.get(q.source or "", ""))
    spans: dict[str, list[Span]] = {}
    not_stated: dict[str, float] = {}
    for field in q.criteria:
        rx = _SPAN_RULES.get(field)
        found = list(rx.finditer(source)) if rx else []
        if field == "config_key" and found:
            # the key the failure talks about is named again outside its config line
            found.sort(key=lambda x: -source.count(x.group(0).split("=", 1)[0]))
        m = found[0] if found else None
        if m is None:
            not_stated[field] = 0.9
            continue
        text = m.group(0).rstrip()
        spans[field] = [Span(text=text, start=m.start(), end=m.start() + len(text), confidence=0.9)]
    return ExtractAnswer(spans=spans, not_stated=not_stated)


def _noul(name: str, text: str) -> NoulAnswer:
    if name == "injection":
        return NoulAnswer(probability=0.97 if _INJECTION.search(text) else 0.03)
    if name == "evidence_supports":
        return NoulAnswer(probability=0.86)
    return NoulAnswer(probability=0.5)


class OfflineJudge:
    """Implements ``Judge`` and the ``JudgeChain`` surface (health, simulate_outage)."""

    def __init__(self, name: str = "offline_judge", model: str = "rules-v1") -> None:
        self.name = name
        self.model = model
        self.role = "judge"
        self._down = False

    async def decide(self, state: JudgeState, questions: dict[str, Question]) -> DecisionResult:
        from app.contracts.llm import LLMError, LLMErrorKind

        if self._down:
            raise LLMError(LLMErrorKind.DEAD, "simulated outage", provider=self.name)
        text = _text(state)
        answers: dict[str, DecisionAnswer] = {}
        for name, q in questions.items():
            if isinstance(q, ChoiceQ):
                answers[name] = _choice(q, text)
            elif isinstance(q, ScoreQ):
                answers[name] = _score(q, text)
            elif isinstance(q, ExtractQ):
                answers[name] = _extract(q, state)
            elif isinstance(q, NoulQ):
                answers[name] = _noul(name, text)
        return DecisionResult(
            answers=answers,
            provider=self.name,
            model=self.model,
            calibrated=False,
            usage=Usage(),
            latency_ms=0,
            cost_usd=0.0,
        )

    def health(self) -> list[ProviderHealth]:
        state: Any = "simulated_outage" if self._down else "healthy"
        return [ProviderHealth(name=self.name, role="judge", model=self.model, state=state)]

    def simulate_outage(self, provider: str, enabled: bool = True) -> None:
        if provider == self.name:
            self._down = enabled
