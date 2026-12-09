"""Typed tool registry over a ``ClusterBackend`` (implements the ``ToolRegistry`` Protocol).

Validation, guards, dry run, inverse, snapshots and the tool boundary (redact, strip,
neutralise, truncate with a blob handle, provenance). Authorization is not here: it lives in
``app/policy.py`` (invariant 5). Guards are validation; their reasons become
``tool.failed(guard)`` in the loop.
"""

from __future__ import annotations

import copy
import json
import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from app.contracts.common import TargetRef
from app.contracts.llm import ToolSpec
from app.contracts.tools import (
    BlobStore,
    ClusterBackend,
    ConcludeArgs,
    DryRun,
    FetchBlobArgs,
    Inverse,
    RequestOperatorInputArgs,
    RolloutUndoArgs,
    ScaleArgs,
    SetMemoryLimitArgs,
    TargetSnapshot,
    Tier,
    ToolArgs,
    ToolContext,
    ToolDef,
    ToolError,
    ToolErrorClass,
    ToolName,
    ToolOutput,
    ToolResult,
    UpdatePlanArgs,
)
from app.redact import redact_obj
from app.tools.boundary import sanitize, truncate, truncation_footer
from app.tools.defs import (
    DEFAULT_NAMESPACES,
    MAX_MEMORY_FACTOR,
    MAX_MEMORY_MI,
    MAX_REPLICAS,
    TOOL_DEFS,
    TRUNCATE_LINES,
)

if TYPE_CHECKING:
    from app.contracts.events import RunState

log = logging.getLogger(__name__)

_MUTATING = (Tier.MUTATE_REVERSIBLE, Tier.DESTRUCTIVE)


def parse_mi(quantity: str) -> int:
    """``256Mi`` -> 256, ``1Gi`` -> 1024 (the ``Quantity`` args type allows only Mi and Gi)."""
    return int(quantity[:-2]) * (1024 if quantity.endswith("Gi") else 1)


def _schema(model: type[ToolArgs]) -> dict[str, Any]:
    schema = model.model_json_schema()
    schema.pop("title", None)
    # round-trip through sorted JSON: byte-stable regardless of dict construction order
    return json.loads(json.dumps(schema, sort_keys=True))


class Registry:
    """``ToolRegistry`` implementation. ``namespaces`` is the allowlist (default ``demo``)."""

    def __init__(
        self,
        backend: ClusterBackend,
        blobs: BlobStore,
        *,
        namespaces: Iterable[str] = DEFAULT_NAMESPACES,
        max_lines: int = TRUNCATE_LINES,
    ) -> None:
        self.backend = backend
        self.blobs = blobs
        self.namespaces = tuple(namespaces)
        self.max_lines = max_lines
        self._specs = [
            ToolSpec(
                name=d.name.value, description=self._describe(d), json_schema=_schema(d.args_model)
            )  # type: ignore[arg-type]
            for d in sorted(TOOL_DEFS.values(), key=lambda d: d.name.value)
        ]

    @staticmethod
    def _describe(d: ToolDef) -> str:
        text = f"[{d.tier.value}] {d.description}"
        if d.guards:
            text += " Guards: " + "; ".join(d.guards) + "."
        return text

    # -- lookup and validation ------------------------------------------------------------

    def specs(self) -> list[ToolSpec]:
        return [
            s.model_copy(update={"json_schema": copy.deepcopy(s.json_schema)}) for s in self._specs
        ]

    def get(self, name: str) -> ToolDef | None:
        return TOOL_DEFS.get(name)

    def validate(self, name: str, args: dict[str, Any]) -> ToolArgs:
        d = self.get(name)
        if d is None:
            raise ToolError(ToolErrorClass.POLICY, f"tool '{name}' is not registered")
        if not isinstance(args, dict):
            raise ToolError(ToolErrorClass.INVALID_ARGS, f"{name}: args must be a JSON object")
        try:
            return d.args_model.model_validate(args)  # type: ignore[return-value]
        except ValidationError as e:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in err['loc']) or '(args)'}: {err['msg']}"
                for err in e.errors(include_url=False)
            )
            raise ToolError(
                ToolErrorClass.INVALID_ARGS, f"invalid args for {name}: {problems}"
            ) from e

    async def check_guards(self, name: str, args: ToolArgs, state: RunState) -> list[str]:
        reasons: list[str] = []
        ns = getattr(args, "ns", None)
        if ns is not None and ns not in self.namespaces:
            allowed = ", ".join(self.namespaces)
            reasons.append(f"namespace '{ns}' is not in the allowlist ({allowed})")
            return reasons
        if isinstance(args, ScaleArgs) and args.replicas > MAX_REPLICAS:
            reasons.append(f"replicas {args.replicas} exceeds the maximum of {MAX_REPLICAS}")
        if isinstance(args, SetMemoryLimitArgs):
            reasons += await self._memory_guard(args)
        if name == ToolName.RESTART_DEPLOYMENT:
            done = [
                m
                for m in state.mutations
                if m.tool == ToolName.RESTART_DEPLOYMENT and m.status in ("started", "applied")
            ]
            if done:
                reasons.append("restart_deployment is allowed once per run and already ran")
        return reasons

    async def _memory_guard(self, args: SetMemoryLimitArgs) -> list[str]:
        value = parse_mi(args.value)
        reasons = []
        if value > MAX_MEMORY_MI:
            reasons.append(f"memory limit {args.value} exceeds the maximum of 1Gi")
        snap = await self.backend.snapshot_target(TargetRef(namespace=args.ns, name=args.name))
        current = snap.memory_limits.get(args.container) if snap.exists else None
        if current is None:
            reasons.append(
                f"cannot read the current memory limit of container '{args.container}' in "
                f"{args.ns}/{args.name}"
            )
        elif value > MAX_MEMORY_FACTOR * parse_mi(current):
            reasons.append(f"memory limit {args.value} exceeds 2x the current limit {current}")
        return reasons

    # -- targets, dry run, inverse --------------------------------------------------------

    def _mutating(self, name: str) -> bool:
        d = self.get(name)
        return d is not None and d.tier in _MUTATING

    def target_of(self, name: str, args: ToolArgs) -> TargetRef | None:
        if not self._mutating(name):
            return None
        return TargetRef(namespace=args.ns, name=args.name)  # type: ignore[attr-defined]

    async def dry_run(self, name: str, args: ToolArgs) -> DryRun:
        if not self._mutating(name):
            raise ToolError(ToolErrorClass.PERMANENT, f"{name} has no dry run (not a mutation)")
        dry = await self.backend.dry_run(ToolName(name), args)
        self.validate(name, dry.resolved_args)  # the loop executes resolved_args (ADR-015)
        return dry

    async def snapshot_target(self, name: str, args: ToolArgs) -> TargetSnapshot | None:
        target = self.target_of(name, args)
        return None if target is None else await self.backend.snapshot_target(target)

    async def inverse(self, name: str, args: ToolArgs, before: TargetSnapshot) -> Inverse | None:
        if not before.exists:
            return None
        if isinstance(args, RolloutUndoArgs) and before.revision is not None:
            return Inverse(
                tool=ToolName.ROLLOUT_UNDO,
                args={"ns": args.ns, "name": args.name, "to_revision": before.revision},
                description=f"re-apply revision {before.revision}",
            )
        if isinstance(args, SetMemoryLimitArgs):
            prev = before.memory_limits.get(args.container)
            if prev is None:
                return None
            return Inverse(
                tool=ToolName.SET_MEMORY_LIMIT,
                args={"ns": args.ns, "name": args.name, "container": args.container, "value": prev},
                description=f"restore memory limit {prev}",
            )
        if isinstance(args, ScaleArgs) and before.replicas is not None:
            return Inverse(
                tool=ToolName.SCALE,
                args={"ns": args.ns, "name": args.name, "replicas": before.replicas},
                description=f"scale back to {before.replicas} replicas",
            )
        return None  # restart_deployment and non-mutations have no inverse

    # -- execute (the boundary) -----------------------------------------------------------

    async def execute(self, name: str, args: ToolArgs, ctx: ToolContext) -> ToolResult:
        d = self.get(name)
        source = self._source(name, args)
        trust = "untrusted" if d is None or d.untrusted_output else "trusted"
        try:
            if d is None:
                raise ToolError(ToolErrorClass.POLICY, f"tool '{name}' is not registered")
            if isinstance(args, FetchBlobArgs):
                return await self._fetch_blob(args, ctx)
            output = await self._call(name, args, ctx)
        except ToolError as e:
            return self._error(e.error_class, e.message, e.retryable, source, trust)
        except TimeoutError as e:
            return self._error(ToolErrorClass.TRANSIENT, f"timeout: {e}", True, source, trust)
        except Exception as e:  # never raise for tool failures
            log.warning("tool=%s error=%s", name, type(e).__name__)
            return self._error(
                ToolErrorClass.PERMANENT, f"{type(e).__name__}: {e}", False, source, trust
            )
        return await self._finish(output, source, trust, ctx)

    async def _call(self, name: str, args: ToolArgs, ctx: ToolContext) -> ToolOutput:
        b = self.backend
        match name:
            case ToolName.LIST_PODS:
                return await b.list_pods(args)  # type: ignore[arg-type]
            case ToolName.GET_DEPLOYMENT:
                return await b.get_deployment(args)  # type: ignore[arg-type]
            case ToolName.GET_EVENTS:
                return await b.get_events(args)  # type: ignore[arg-type]
            case ToolName.ROLLOUT_HISTORY:
                return await b.rollout_history(args)  # type: ignore[arg-type]
            case ToolName.GET_LOGS:
                return await b.get_logs(args)  # type: ignore[arg-type]
            case ToolName.GET_METRICS:
                return await b.get_metrics(args)  # type: ignore[arg-type]
            case ToolName.ROLLOUT_UNDO:
                return await b.rollout_undo(args, ctx.idem_key)  # type: ignore[arg-type]
            case ToolName.SET_MEMORY_LIMIT:
                return await b.set_memory_limit(args, ctx.idem_key)  # type: ignore[arg-type]
            case ToolName.RESTART_DEPLOYMENT:
                return await b.restart_deployment(args, ctx.idem_key)  # type: ignore[arg-type]
            case ToolName.SCALE:
                return await b.scale(args, ctx.idem_key)  # type: ignore[arg-type]
            case ToolName.UPDATE_PLAN:
                assert isinstance(args, UpdatePlanArgs)
                return ToolOutput(text=f"plan updated ({len(args.hypotheses)} hypotheses)")
            case ToolName.REQUEST_OPERATOR_INPUT:
                assert isinstance(args, RequestOperatorInputArgs)
                return ToolOutput(
                    text="question sent to the operator; the run waits for the answer"
                )
            case ToolName.CONCLUDE:
                assert isinstance(args, ConcludeArgs)
                return ToolOutput(text=f"concluded: {args.outcome}")
        raise ToolError(ToolErrorClass.PERMANENT, f"no handler for tool '{name}'")

    async def _finish(
        self, output: ToolOutput, source: str, trust: str, ctx: ToolContext
    ) -> ToolResult:
        clean = sanitize(output.text)  # redact first, before the blob and truncation
        cut = truncate(clean, self.max_lines)
        blob_id = None
        content = cut.shown
        if cut.truncated:
            blob_id = await self.blobs.put_blob(ctx.run_id, clean)
            content = f"{cut.shown}\n{truncation_footer(cut.shown_lines, cut.total_lines, blob_id)}"
        return ToolResult(
            ok=True,
            content=content,
            source=source,
            trust=trust,  # type: ignore[arg-type]
            truncated=cut.truncated,
            total_lines=cut.total_lines,
            shown_lines=cut.shown_lines,
            blob_id=blob_id,
            structured=redact_obj(output.structured) if output.structured else None,
        )

    async def _fetch_blob(self, args: FetchBlobArgs, ctx: ToolContext) -> ToolResult:
        text = await self.blobs.get_blob(ctx.run_id, args.handle)
        source = f"blob:{args.handle}"
        if text is None:
            return self._error(
                ToolErrorClass.NOT_FOUND,
                f"blob {args.handle} not found in this run",
                False,
                source,
                "untrusted",
            )
        lines = text.split("\n")
        part = lines[args.offset_line : args.offset_line + args.limit]
        shown = sanitize("\n".join(part))
        return ToolResult(
            ok=True,
            content=shown,
            source=source,
            trust="untrusted",
            truncated=args.offset_line + args.limit < len(lines) or args.offset_line > 0,
            total_lines=len(lines),
            shown_lines=len(part),
            blob_id=args.handle,
            structured={"offset_line": args.offset_line, "lines": len(part)},
        )

    @staticmethod
    def _error(
        error_class: ToolErrorClass, message: str, retryable: bool, source: str, trust: str
    ) -> ToolResult:
        msg = sanitize(message)
        return ToolResult(
            ok=False,
            content=msg,
            source=source,
            trust=trust,  # type: ignore[arg-type]
            total_lines=msg.count("\n") + 1,
            shown_lines=msg.count("\n") + 1,
            error_class=error_class,
            message=msg,
            retryable=retryable,
        )

    @staticmethod
    def _source(name: str, args: ToolArgs) -> str:
        a = args.model_dump() if isinstance(args, ToolArgs) else {}
        ns, obj = a.get("ns"), a.get("name")
        match name:
            case ToolName.LIST_PODS:
                return f"k8s:list_pods:{ns}"
            case ToolName.GET_LOGS:
                return f"logs:{ns}/{a.get('pod')}"
            case ToolName.GET_EVENTS:
                return f"k8s:events:{ns}/{obj}" if obj else f"k8s:events:{ns}"
            case ToolName.GET_DEPLOYMENT:
                return f"k8s:deployment:{ns}/{obj}"
            case ToolName.GET_METRICS:
                return f"metrics:{ns}/{obj}:{a.get('metric')}"
            case ToolName.FETCH_BLOB:
                return f"blob:{a.get('handle')}"
        if name in (ToolName.UPDATE_PLAN, ToolName.REQUEST_OPERATOR_INPUT, ToolName.CONCLUDE):
            return f"agent:{name}"
        return f"k8s:{name}:{ns}/{obj}" if ns else f"tool:{name}"
