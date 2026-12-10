"""FakeBackend (an in-memory deployment) and FakeRegistry (``ToolRegistry``) over it.

The backend stamps the idem key on the target like a real one (``last_idem_key``) and counts
every applied mutation, so tests can assert "applied exactly once". Hooks let a test crash
the process (``SimulatedCrash`` is a ``BaseException``, so nothing in the runtime catches it)
or act while a tool runs.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from app.contracts.llm import ToolSpec
from app.contracts.tools import (
    TOOL_ARGS_MODELS,
    CheckResult,
    DryRun,
    Inverse,
    RestartsStableFor,
    TargetRef,
    TargetSnapshot,
    Tier,
    ToolArgs,
    ToolContext,
    ToolDef,
    ToolError,
    ToolErrorClass,
    ToolName,
    ToolResult,
    VerifyCriterion,
)

Hook = Callable[[str], Awaitable[None]]


class SimulatedCrash(BaseException):
    """The process dies here. Not an ``Exception``, so no handler in app code swallows it."""


TIERS = {
    **{
        n: Tier.READ
        for n in (
            "list_pods",
            "get_deployment",
            "get_events",
            "rollout_history",
            "get_logs",
            "get_metrics",
            "fetch_blob",
        )
    },
    **{n: Tier.INTERNAL for n in ("update_plan", "request_operator_input", "conclude")},
    **{
        n: Tier.MUTATE_REVERSIBLE
        for n in ("rollout_undo", "set_memory_limit", "restart_deployment", "scale")
    },
}


@dataclass
class Deployment:
    revision: int = 2
    generation: int = 7
    images: dict[int, str] = field(default_factory=lambda: {1: "api:1.4.2", 2: "api:2.0.0"})
    replicas: int = 3
    ready: int = 1
    restarts: int = 9
    memory: dict[str, str] = field(default_factory=lambda: {"api": "128Mi"})
    last_idem_key: str | None = None
    healthy: bool = False


class FakeBackend:
    name = "fake"

    def __init__(self) -> None:
        self.dep = Deployment()
        self.applied: list[tuple[str, str]] = []  # (tool, idem_key)
        self.crash_before_apply = False
        self.crash_after_apply = False
        self.transient_reads = 0
        self.on_mutation: Hook | None = None
        self.on_read: Hook | None = None
        self.read_text: dict[str, str] = {}
        """tool -> fixed output text, instead of the default one-line summary."""
        self.healthy_after = {"rollout_undo"}

    @property
    def mutation_count(self) -> int:
        return len(self.applied)

    def snapshot(self, target: TargetRef) -> TargetSnapshot:
        d = self.dep
        return TargetSnapshot(
            target=target, generation=d.generation, observed_generation=d.generation,
            revision=d.revision, replicas=d.replicas, ready_replicas=d.ready,
            restart_count=d.restarts, image=d.images.get(d.revision),
            memory_limits=dict(d.memory), last_idem_key=d.last_idem_key,
        )  # fmt: skip

    async def read(self, tool: str) -> str:
        if self.on_read is not None:
            await self.on_read(tool)
        if self.transient_reads > 0:
            self.transient_reads -= 1
            raise ToolError(ToolErrorClass.TRANSIENT, "timeout", retryable=True)
        if tool in self.read_text:
            return self.read_text[tool]
        d = self.dep
        return f"{tool}: revision {d.revision} ready {d.ready}/{d.replicas} restarts {d.restarts}"

    async def mutate(self, tool: str, args: dict[str, Any], idem_key: str) -> str:
        if self.crash_before_apply:
            self.crash_before_apply = False
            raise SimulatedCrash("before apply")
        d = self.dep
        d.generation += 1
        d.last_idem_key = idem_key
        if tool == "rollout_undo":
            to = args.get("to_revision") or d.revision - 1
            d.revision += 1
            d.images[d.revision] = d.images[to]
        elif tool == "restart_deployment":
            d.restarts = 0
        elif tool == "scale":
            d.replicas = args["replicas"]
        elif tool == "set_memory_limit":
            d.memory[args["container"]] = args["value"]
        if tool in self.healthy_after:
            d.healthy, d.ready, d.restarts = True, d.replicas, 0
        self.applied.append((tool, idem_key))
        if self.on_mutation is not None:
            await self.on_mutation(tool)
        if self.crash_after_apply:
            self.crash_after_apply = False
            raise SimulatedCrash("after apply, before tool.completed")
        return f"{tool} applied; revision {d.revision}"

    async def check(self, criterion: VerifyCriterion, target: TargetRef) -> CheckResult:
        ok = self.dep.healthy
        return CheckResult(
            passed=ok,
            observed={"restarts": self.dep.restarts},
            message="healthy" if ok else "still crash looping",
        )


class FakeVerifier:
    def __init__(self, backend: FakeBackend) -> None:
        self.backend = backend
        self.calls: list[tuple[str, str]] = []

    async def verify(
        self, criterion: VerifyCriterion, target: TargetRef, *, timeout_s: float = 120.0
    ) -> CheckResult:
        self.calls.append((criterion.kind, target.key))
        return await self.backend.check(criterion, target)


class FakeRegistry:
    def __init__(self, backend: FakeBackend) -> None:
        self.backend = backend
        self.guard_reasons: dict[str, list[str]] = {}
        self.defs = {
            name: ToolDef(
                name=ToolName(name),
                description=f"{name} (fake)",
                args_model=TOOL_ARGS_MODELS[ToolName(name)],
                tier=tier,
                untrusted_output=name == "get_logs",
                default_verify=RestartsStableFor() if tier == Tier.MUTATE_REVERSIBLE else None,
                has_dry_run=tier == Tier.MUTATE_REVERSIBLE,
                has_inverse=tier == Tier.MUTATE_REVERSIBLE and name != "restart_deployment",
            )
            for name, tier in TIERS.items()
        }

    def specs(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name=d.name.value,
                description=d.description,
                json_schema=d.args_model.model_json_schema(),
            )
            for d in self.defs.values()
        ]

    def get(self, name: str) -> ToolDef | None:
        return self.defs.get(name)

    def validate(self, name: str, args: dict[str, Any]) -> ToolArgs:
        if name not in self.defs:
            raise ToolError(ToolErrorClass.INVALID_ARGS, f"unknown tool {name}")
        try:
            return TOOL_ARGS_MODELS[ToolName(name)].model_validate(args)
        except ValidationError as exc:
            raise ToolError(ToolErrorClass.INVALID_ARGS, str(exc).splitlines()[0]) from exc

    async def check_guards(self, name: str, args: ToolArgs, state: Any) -> list[str]:
        return list(self.guard_reasons.get(name, []))

    async def execute(self, name: str, args: ToolArgs, ctx: ToolContext) -> ToolResult:
        tier = self.defs[name].tier
        try:
            if tier == Tier.MUTATE_REVERSIBLE:
                text = await self.backend.mutate(name, args.model_dump(), ctx.idem_key)
            else:
                text = await self.backend.read(name)
        except ToolError as exc:
            return ToolResult(
                ok=False,
                content="",
                source=f"fake:{name}",
                error_class=exc.error_class,
                message=exc.message,
                retryable=exc.retryable,
            )
        trust = "untrusted" if self.defs[name].untrusted_output else "trusted"
        return ToolResult(
            ok=True, content=text, source=f"fake:{name}", trust=trust, total_lines=1, shown_lines=1
        )

    def target_of(self, name: str, args: ToolArgs) -> TargetRef | None:
        ns, n = getattr(args, "ns", None), getattr(args, "name", None)
        return TargetRef(namespace=ns, name=n) if ns and n else None

    async def dry_run(self, name: str, args: ToolArgs) -> DryRun:
        target = self.target_of(name, args)
        assert target is not None
        resolved = args.model_dump(exclude_none=True)
        if name == "rollout_undo" and "to_revision" not in resolved:
            resolved["to_revision"] = self.backend.dep.revision - 1
        return DryRun(
            diff=f"{name} diff",
            blast_radius=f"1 deployment ({target.key[11:]})",
            targets=[target],
            pods_affected=3,
            resolved_args=resolved,
        )

    async def inverse(self, name: str, args: ToolArgs, before: TargetSnapshot) -> Inverse | None:
        if name == "rollout_undo":
            return Inverse(
                tool=ToolName.ROLLOUT_UNDO,
                args={
                    "ns": before.target.namespace,
                    "name": before.target.name,
                    "to_revision": before.revision,
                },
            )
        if name == "scale":
            return Inverse(
                tool=ToolName.SCALE, args={**args.model_dump(), "replicas": before.replicas}
            )
        return None

    async def snapshot_target(self, name: str, args: ToolArgs) -> TargetSnapshot | None:
        target = self.target_of(name, args)
        return self.backend.snapshot(target) if target else None
