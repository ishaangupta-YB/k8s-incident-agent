"""Bedrock pre-flight: which Claude profiles this AWS account can invoke, then live fixtures.

    uv run python scripts/bedrock_check.py           # access matrix + adapter calls, no files
    uv run python scripts/bedrock_check.py --record  # also write tests/fixtures/live/bedrock_*

Needs AWS credentials in the environment (never printed) and ``AWS_REGION``. Costs well under a
cent. Every call goes through the app's own ``BedrockProvider`` and ``BedrockJudge`` with the
real planner prompt, tool list and judge questions, so the fixtures are what production sends.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.agent.judging import CATEGORY_HELP, INJECTION_Q  # noqa: E402
from app.agent.prompts import build_system_prompt  # noqa: E402
from app.config import DEFAULT_HAIKU_PROFILE, load_settings, parse_chain  # noqa: E402
from app.contracts.llm import (  # noqa: E402
    SEVERITY_LEVELS,
    ChoiceQ,
    LLMError,
    LLMRequest,
    Message,
    ScoreQ,
    TextPart,
    ToolResultPart,
    ToolSpec,
)
from app.judge.bedrock_judge import BedrockJudge  # noqa: E402
from app.llm.bedrock import BedrockProvider, _as_dict  # noqa: E402
from app.llm.factory import build_judge  # noqa: E402
from app.tools.registry import Registry  # noqa: E402

LIVE = ROOT / "tests" / "fixtures" / "live"
VERIFIED = (
    "global.anthropic.claude-haiku-4-5-20251001-v1:0",
    "global.anthropic.claude-sonnet-4-6",
    "global.anthropic.claude-opus-4-6-v1",
    "global.anthropic.claude-opus-4-5-20251101-v1:0",
)
ALERT = (
    "Alert KubePodCrashLooping (severity critical) on deployment demo/api: pods restart with "
    "OOMKilled since the last rollout. Investigate with the tools and propose a fix."
)


class Capture:
    """Wraps the SDK client: keeps the exact kwargs and the raw response of each call."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.messages = self
        self.calls: list[tuple[dict[str, Any], dict[str, Any]]] = []

    async def create(self, **kwargs: Any) -> Any:
        raw = await self.inner.messages.create(**kwargs)
        self.calls.append((json.loads(json.dumps(kwargs, default=str)), _as_dict(raw)))
        return raw


def capturing(provider: BedrockProvider) -> Capture:
    cap = Capture(provider._get_client())
    provider._client = cap
    return cap


def save(name: str, note: str, kwargs: dict[str, Any], response: dict[str, Any]) -> None:
    body = {
        "recorded_at": "2026-12-09",
        "endpoint": f"bedrock-runtime InvokeModel {kwargs['model']}",
        "status": 200,
        "note": note,
        "request": kwargs,
        "response": response,
    }
    (LIVE / name).write_text(json.dumps(body, indent=2, sort_keys=True) + "\n")
    print(f"  wrote tests/fixtures/live/{name}")


def access_matrix(region: str) -> None:
    import boto3
    from botocore.exceptions import ClientError

    rt = boto3.client("bedrock-runtime", region_name=region)
    print("access (Converse, 4 output tokens):")
    for model in VERIFIED:
        try:
            rt.converse(
                modelId=model,
                messages=[{"role": "user", "content": [{"text": "Say OK."}]}],
                inferenceConfig={"maxTokens": 4},
            )
            print(f"  PASS {model}")
        except ClientError as exc:
            print(f"  FAIL {model} {exc.response['Error']['Code']}")


def planner_request(
    system: str, history: list[Message], tools: list[ToolSpec], prefix: str
) -> LLMRequest:
    return LLMRequest(
        role="planner",
        system=system,
        messages=history,
        tools=tools,
        effort="medium",
        call_id_prefix=prefix,
    )


async def planner_turns(model: str, record: bool) -> None:
    settings = load_settings()
    entry = parse_chain(f"bedrock:{model}")[0]
    provider = BedrockProvider(
        model=entry.model, aws_region=settings.aws_region, aws_profile=settings.aws_profile
    )
    cap = capturing(provider)
    tools = Registry(None, None).specs()  # type: ignore[arg-type]
    system = build_system_prompt(tools)
    history = [Message(role="user", parts=[TextPart(text=ALERT)])]
    first = await provider.complete(planner_request(system, history, tools, "tc_run_LIVE_1"))
    kinds = [type(p).__name__ for p in first.parts]
    print(f"  {model} turn 1: {kinds} stop={first.stop_reason} ${first.cost_usd:.5f}")
    if not first.tool_calls:
        raise SystemExit(f"{model}: no tool call on turn 1")
    history += [
        Message(role="assistant", parts=list(first.parts)),
        Message(
            role="tool",
            parts=[
                ToolResultPart(
                    call_id=c.id,
                    content=f'<tool_output tool="{c.name}" trusted="false">api-7d9f 0/1 '
                    "CrashLoopBackOff restarts=6 lastState=OOMKilled</tool_output>",
                )
                for c in first.tool_calls
            ],
        ),
    ]
    second = await provider.complete(planner_request(system, history, tools, "tc_run_LIVE_2"))
    kinds = [type(p).__name__ for p in second.parts]
    print(f"  {model} turn 2: {kinds} stop={second.stop_reason} ${second.cost_usd:.5f}")
    if record:
        family = model.split(".")[-1].split("-20")[0].removesuffix("-v1:0").removesuffix("-v1")
        slug = family.removeprefix("claude-").replace("-", "")
        save(
            f"bedrock_{slug}_tool_call.json",
            f"{family} planner turn 1: real system prompt and tool list, tool_choice auto.",
            *cap.calls[0],
        )
        save(
            f"bedrock_{slug}_tool_result_followup.json",
            f"{family} planner turn 2: resends turn-1 content (thinking blocks unchanged) with "
            "our tool call IDs (tc_run_LIVE_1_n) and tool_result blocks. Accepted.",
            *cap.calls[1],
        )


async def judge_call(record: bool) -> None:
    settings = load_settings()
    entry = parse_chain(f"bedrock:{DEFAULT_HAIKU_PROFILE}")[0]
    judge = build_judge(entry, settings)
    assert isinstance(judge, BedrockJudge) and isinstance(judge.provider, BedrockProvider)
    cap = capturing(judge.provider)
    questions = {
        "category": ChoiceQ(
            criteria={str(k): v for k, v in CATEGORY_HELP.items()},
            instructions="Which incident category best fits this alert?",
        ),
        "severity": ScoreQ(
            criteria=list(SEVERITY_LEVELS),
            instructions="How severe is the user impact of this alert?",
        ),
        "injection": INJECTION_Q,
    }
    res = await judge.decide(ALERT, questions)
    summary = {
        k: getattr(v, "choice", None) or getattr(v, "level", None) or v
        for k, v in res.answers.items()
    }
    print(f"  judge {res.model}: {summary} ${res.cost_usd:.5f}")
    if record:
        save(
            "bedrock_haiku45_judge.json",
            "claude-haiku-4-5 fallback judge: one strict tool, tool_choice any (thinking off), "
            "no output_config (effort is a 400 on Haiku 4.5).",
            *cap.calls[0],
        )


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--record", action="store_true", help="write tests/fixtures/live/bedrock_*")
    ap.add_argument("--skip-access", action="store_true")
    args = ap.parse_args()
    settings = load_settings()
    print(f"region: {settings.aws_region}")
    if not args.skip_access:
        access_matrix(settings.aws_region)
    print("adapter calls:")
    try:
        for model in VERIFIED[1:]:
            await planner_turns(model, args.record)
        await judge_call(args.record)
    except LLMError as exc:
        raise SystemExit(f"FAILED: {exc.kind.value} {exc}") from exc


if __name__ == "__main__":
    asyncio.run(main())
