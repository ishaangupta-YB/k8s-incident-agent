"""``SimCluster``: seeded fake cluster behind the ``ClusterBackend`` and ``FaultInjector``
Protocols (SCOPE section 14). Default backend and the eval base.

Simulated time advances per tool call (reads 2 s, mutations 1 s) and by :meth:`wait`, never
by the wall clock. The same seed and the same calls give the same outputs. The model, kubelet
and controllers live in ``sim_model``; text output in ``sim_render`` and ``sim_logs``; faults
in ``sim_faults``.
"""

from __future__ import annotations

import random

from app.contracts.common import Alert, TargetRef
from app.contracts.tools import (
    CheckResult,
    DryRun,
    ErrorRateBelow,
    FaultName,
    GetDeploymentArgs,
    GetEventsArgs,
    GetLogsArgs,
    GetMetricsArgs,
    ListPodsArgs,
    PodsReady,
    RestartDeploymentArgs,
    RolloutHistoryArgs,
    RolloutUndoArgs,
    ScaleArgs,
    SetMemoryLimitArgs,
    TargetSnapshot,
    ToolArgs,
    ToolError,
    ToolErrorClass,
    ToolName,
    ToolOutput,
    VerifyCriterion,
)
from app.tools.backends import sim_render as render
from app.tools.backends.sim_faults import build_world, inject
from app.tools.backends.sim_logs import render_logs
from app.tools.backends.sim_metrics import window_average
from app.tools.backends.sim_model import (
    IDEM_ANNOTATION,
    RESTARTED_AT,
    Deployment,
    Template,
    World,
    iso,
)

READ_STEP_S = 2.0
MUTATION_STEP_S = 1.0
FLAKY_RATE = 0.3


class SimCluster:
    """Deterministic simulated cluster. Implements ``ClusterBackend`` and ``FaultInjector``."""

    name = "sim"

    def __init__(self, seed: int = 7) -> None:
        self.seed = seed
        self._resets = 0
        self.world: World = build_world(seed)
        self.flaky = False
        self._flaky_rng = random.Random(f"flaky:{seed}")

    # -- helpers --------------------------------------------------------------------------

    @property
    def now(self) -> str:
        return iso(self.world.t)

    def _read(self) -> None:
        if self.flaky and self._flaky_rng.random() < FLAKY_RATE:
            self.world.advance(5)
            raise ToolError(
                ToolErrorClass.TRANSIENT,
                "timeout: the API server did not answer within 5s",
                retryable=True,
            )
        self.world.advance(READ_STEP_S)

    def _dep(self, ns: str, name: str) -> Deployment:
        return render.get_dep(self.world, ns, name)

    def evict_pod(self, name: str) -> None:
        """Delete a pod as an eviction would; its ReplicaSet replaces it (E9 tests, demo)."""
        if name not in self.world.pods:
            raise KeyError(name)
        self.world.event("Warning", "Evicted", f"pod/{name}", "The node was low on resource")
        self.world.delete_pod(name)

    # -- reads ----------------------------------------------------------------------------

    async def list_pods(self, args: ListPodsArgs) -> ToolOutput:
        self._read()
        text, structured = render.render_pods(self.world, args.ns, args.selector)
        return ToolOutput(text=text, structured=structured)

    async def get_deployment(self, args: GetDeploymentArgs) -> ToolOutput:
        self._read()
        text, structured = render.render_deployment(self.world, self._dep(args.ns, args.name))
        return ToolOutput(text=text, structured=structured)

    async def get_events(self, args: GetEventsArgs) -> ToolOutput:
        self._read()
        text, structured = render.render_events(self.world, args.ns, args.name)
        return ToolOutput(text=text, structured=structured)

    async def rollout_history(self, args: RolloutHistoryArgs) -> ToolOutput:
        self._read()
        text, structured = render.render_history(self.world, self._dep(args.ns, args.name))
        return ToolOutput(text=text, structured=structured)

    async def get_logs(self, args: GetLogsArgs) -> ToolOutput:
        self._read()
        text = render_logs(self.world, args.ns, args.pod, args.tail, args.previous, args.container)
        return ToolOutput(text=text, structured={"pod": args.pod, "previous": args.previous})

    async def get_metrics(self, args: GetMetricsArgs) -> ToolOutput:
        self._read()
        text, structured = render.render_metric(
            self.world, self._dep(args.ns, args.name), args.metric
        )
        return ToolOutput(text=text, structured=structured)

    # -- mutations ------------------------------------------------------------------------

    def _replay(self, dep: Deployment, idem_key: str) -> ToolOutput | None:
        done = dep.applied.get(idem_key)
        if done is None:
            return None
        text, structured = done
        return ToolOutput(
            text=f"{text} (already applied with this idempotency key; no change)",
            structured={**structured, "idempotent_replay": True},
        )

    def _applied(self, dep: Deployment, idem_key: str, text: str, structured: dict) -> ToolOutput:
        dep.annotations[IDEM_ANNOTATION] = idem_key
        dep.applied[idem_key] = (text, structured)
        self.world.advance(MUTATION_STEP_S)
        return ToolOutput(text=text, structured=structured)

    def _undo_target(self, dep: Deployment, to_revision: int | None) -> int:
        if to_revision is None:
            prev = dep.previous_revision()
            if prev is None:
                raise ToolError(ToolErrorClass.PERMANENT, "no previous revision to roll back to")
            return prev
        if dep.by_revision(to_revision) is None:
            raise ToolError(
                ToolErrorClass.PERMANENT,
                f"unable to find specified revision {to_revision} in history",
            )
        return to_revision

    async def rollout_undo(self, args: RolloutUndoArgs, idem_key: str) -> ToolOutput:
        dep = self._dep(args.ns, args.name)
        if (replay := self._replay(dep, idem_key)) is not None:
            return replay
        target = self._undo_target(dep, args.to_revision)
        before = dep.revision
        if target == before:
            text = (
                f"deployment.apps/{dep.name} skipped rollback "
                f"(current template already matches revision {target})"
            )
            return self._applied(
                dep,
                idem_key,
                text,
                {"from_revision": before, "to_revision": before, "template_of": target},
            )
        tpl = dep.by_revision(target).template  # type: ignore[union-attr]
        new_rev = self.world.set_template(dep, tpl, dep.by_revision(target).change_cause)  # type: ignore[union-attr]
        text = (
            f"deployment.apps/{dep.name} rolled back to the template of revision {target} "
            f"(now revision {new_rev})"
        )
        return self._applied(
            dep,
            idem_key,
            text,
            {"from_revision": before, "to_revision": new_rev, "template_of": target},
        )

    def _container_check(self, dep: Deployment, container: str) -> None:
        if container != dep.container:
            raise ToolError(
                ToolErrorClass.PERMANENT,
                f'container "{container}" not found in deployment {dep.namespace}/{dep.name} '
                f"(containers: {dep.container})",
            )

    async def set_memory_limit(self, args: SetMemoryLimitArgs, idem_key: str) -> ToolOutput:
        dep = self._dep(args.ns, args.name)
        if (replay := self._replay(dep, idem_key)) is not None:
            return replay
        self._container_check(dep, args.container)
        cur = dep.current_rs().template
        tpl = Template(cur.image, cur.env, args.value, cur.annotations)
        rev = self.world.set_template(dep, tpl, f"memory limit {args.value}")
        text = (
            f"deployment.apps/{dep.name} container {dep.container} memory limit "
            f"{cur.memory_limit} -> {args.value} (revision {rev})"
        )
        return self._applied(
            dep,
            idem_key,
            text,
            {"previous": cur.memory_limit, "value": args.value, "revision": rev},
        )

    async def restart_deployment(self, args: RestartDeploymentArgs, idem_key: str) -> ToolOutput:
        dep = self._dep(args.ns, args.name)
        if (replay := self._replay(dep, idem_key)) is not None:
            return replay
        tpl = dep.current_rs().template.with_annotation(RESTARTED_AT, self.now)
        rev = self.world.set_template(dep, tpl, dep.current_rs().change_cause)
        text = f"deployment.apps/{dep.name} restarted (restartedAt={self.now}); new revision {rev}"
        return self._applied(dep, idem_key, text, {"restarted_at": self.now, "revision": rev})

    async def scale(self, args: ScaleArgs, idem_key: str) -> ToolOutput:
        dep = self._dep(args.ns, args.name)
        if (replay := self._replay(dep, idem_key)) is not None:
            return replay
        before = dep.replicas
        if args.replicas != before:
            dep.replicas = args.replicas
            dep.generation += 1
        text = f"deployment.apps/{dep.name} scaled {before} -> {args.replicas} replicas"
        return self._applied(dep, idem_key, text, {"previous": before, "replicas": args.replicas})

    # -- dry run, snapshot, check, wait -------------------------------------------------------

    async def dry_run(self, tool: ToolName, args: ToolArgs) -> DryRun:
        a = args.model_dump()
        dep = self._dep(a["ns"], a["name"])
        ref = TargetRef(namespace=dep.namespace, name=dep.name)
        key = f"{dep.namespace}/{dep.name}"
        cur = dep.current_rs()
        warnings: list[str] = []
        resolved = dict(a)
        pods = dep.replicas
        if tool is ToolName.ROLLOUT_UNDO:
            target = self._undo_target(dep, a.get("to_revision"))
            resolved["to_revision"] = target
            new = dep.by_revision(target).template  # type: ignore[union-attr]
            head = [
                f"--- deployment/{dep.name} revision {cur.revision}",
                f"+++ deployment/{dep.name} revision {cur.revision + 1} "
                f"(template of revision {target})",
            ]
            diff = head + render.template_diff(dep.container, cur.template, new)
            if target == cur.revision or new == cur.template:
                warnings.append(f"no-op: revision {target} is the current template")
                pods = 0
            blast = f"1 deployment ({key}), {pods} pods replaced"
        elif tool is ToolName.SET_MEMORY_LIMIT:
            self._container_check(dep, a["container"])
            new = Template(
                cur.template.image, cur.template.env, a["value"], cur.template.annotations
            )
            diff = render.template_diff(dep.container, cur.template, new)
            if a["value"] == cur.template.memory_limit:
                warnings.append("no-op: the limit already has this value")
                pods = 0
            blast = f"1 deployment ({key}), {pods} pods replaced"
        elif tool is ToolName.RESTART_DEPLOYMENT:
            diff = ["   template.metadata.annotations:", f"+    {RESTARTED_AT}: <now>"]
            env = ", ".join(f"{k}={v}" for k, v in cur.template.env)
            warnings.append(
                f"restart keeps the revision {cur.revision} template (image {cur.template.image}"
                + (f", {env}" if env else "")
                + ")"
            )
            blast = f"1 deployment ({key}), {pods} pods restarted, spec unchanged"
        elif tool is ToolName.SCALE:
            diff = [f"-  replicas: {dep.replicas}", f"+  replicas: {a['replicas']}"]
            pods = abs(a["replicas"] - dep.replicas)
            if pods == 0:
                warnings.append("no-op: replica count unchanged")
            verb = "added" if a["replicas"] >= dep.replicas else "removed"
            blast = f"1 deployment ({key}), {pods} pods {verb}"
        else:
            raise ToolError(ToolErrorClass.PERMANENT, f"no dry run for {tool}")
        return DryRun(
            diff="\n".join(diff),
            blast_radius=blast,
            targets=[ref],
            pods_affected=pods,
            resolved_args=resolved,
            warnings=warnings,
        )

    async def snapshot_target(self, target: TargetRef) -> TargetSnapshot:
        dep = self.world.deployments.get(target.name)
        if dep is None or dep.namespace != target.namespace:
            return TargetSnapshot(target=target, exists=False, observed_at=self.now)
        tpl = dep.current_rs().template
        return TargetSnapshot(
            target=target,
            generation=dep.generation,
            observed_generation=dep.generation,
            revision=dep.revision,
            replicas=dep.replicas,
            ready_replicas=self.world.ready_count(dep.name),
            restart_count=sum(p.restarts for p in self.world.pods_of(dep.name)),
            image=tpl.image,
            memory_limits={dep.container: tpl.memory_limit},
            last_idem_key=dep.annotations.get(IDEM_ANNOTATION),
            observed_at=self.now,
        )

    async def check(self, criterion: VerifyCriterion, target: TargetRef) -> CheckResult:
        dep = self.world.deployments.get(target.name)
        if dep is None or dep.namespace != target.namespace:
            return CheckResult(passed=False, message=f"deployment {target.key} not found")
        cur = dep.current_rs()
        updated_ready = self.world.ready_count(dep.name, cur.name)
        terms = [p.last_term for p in self.world.pods_of(dep.name, cur.name) if p.last_term]
        observed = {
            "replicas": dep.replicas,
            "ready_replicas": self.world.ready_count(dep.name),
            "updated_ready": updated_ready,
            "revision": cur.revision,
            "restart_count": cur.restarts_total,
            "last_termination_reason": max(terms, key=lambda x: x[3])[0] if terms else None,
            "at": self.now,
        }
        ready_msg = f"{updated_ready}/{dep.replicas} updated pods ready"
        if isinstance(criterion, PodsReady):
            need = criterion.min_ready or dep.replicas
            passed = need > 0 and updated_ready >= need
            return CheckResult(passed=passed, observed=observed, message=ready_msg)
        if isinstance(criterion, ErrorRateBelow):
            rate = window_average(self.world, dep.name, "error_rate", criterion.window_s)
            observed["error_rate"] = round(rate, 4)
            return CheckResult(
                passed=rate < criterion.threshold,
                observed=observed,
                message=f"error rate {rate:.3f} over {criterion.window_s}s "
                f"(threshold {criterion.threshold})",
            )
        healthy = dep.replicas > 0 and updated_ready >= dep.replicas
        return CheckResult(passed=healthy, observed=observed, message=ready_msg)

    async def wait(self, seconds: float) -> None:
        self.world.advance(seconds)

    # -- faults ---------------------------------------------------------------------------

    async def inject_fault(self, fault: FaultName) -> Alert | None:
        fault = FaultName(fault)
        if fault is FaultName.FLAKY_TOOLS:
            self.flaky = True
            return None
        return inject(self.world, fault)

    async def clear_faults(self) -> None:
        """Back to the healthy seeded cluster. Simulated time keeps moving forward."""
        self._resets += 1
        self.world = build_world(self.seed, self.world.t)
        self.flaky = False
