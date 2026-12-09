"""``KindBackend``: the ``ClusterBackend`` for a real cluster (the kind tier, SCOPE section 14).

Every call is ``kubectl`` through :class:`~app.tools.backends.kubectl.Kubectl`: an argv list
with the agent kubeconfig, ``-o json``, never a shell (invariant 6). The agent's RBAC grants
reads on pods, logs, events, deployments and ReplicaSets in ``demo``, and ``patch`` on
deployments; nothing else (``kind/rbac.yaml``).

- Reads render like the SimCluster (``kind_render``), so both backends read the same.
- Mutations are one JSON patch each, which stamps the idem key atomically (``kind_patch``,
  ADR-021). A repeated idem key is a no-op, as in the sim.
- ``dry_run`` sends the same patch with ``--dry-run=server`` and diffs the server's answer
  against the live object.
- ``get_metrics`` has no metrics-server: ``restart_count`` and ``ready_replicas`` are read
  from the API, ``error_rate`` from the access log of the deployment's ready pods, and
  ``memory_usage_mb`` reports that it is unavailable.
- ``wait`` sleeps on the wall clock.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from app.clock import to_iso, utc_now
from app.contracts.common import TargetRef
from app.contracts.tools import (
    CheckResult,
    DryRun,
    ErrorRateBelow,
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
from app.tools.backends import kind_metrics as metrics
from app.tools.backends import kind_patch as patch
from app.tools.backends import kind_render as r
from app.tools.backends.kubectl import Kubectl
from app.tools.backends.sim_model import IDEM_ANNOTATION
from app.tools.backends.sim_render import template_diff

Obj = dict[str, Any]
REJECTED = "the server rejected our request due to an error in our request"


async def both[T, U](a: Awaitable[T], b: Awaitable[U]) -> tuple[T, U]:
    """Run two kubectl calls at once. Both finish before an error is raised, so no
    subprocess outlives the call."""
    ra, rb = await asyncio.gather(a, b, return_exceptions=True)
    for res in (ra, rb):
        if isinstance(res, BaseException):
            raise res
    return ra, rb  # type: ignore[return-value]


class KindBackend:
    """``ClusterBackend`` over ``kubectl`` and the agent ServiceAccount."""

    name = "kind"

    def __init__(
        self,
        kubeconfig: str,
        *,
        namespace: str = "demo",
        kubectl: Kubectl | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.kubeconfig = kubeconfig
        self.namespace = namespace
        self.kubectl = kubectl or Kubectl(kubeconfig)
        self._clock = clock

    # -- fetch helpers --------------------------------------------------------------------

    async def _dep(self, ns: str, name: str) -> Obj:
        return await self.kubectl.json(["get", "deployment", name, f"--namespace={ns}"])

    async def _items(self, kind: str, ns: str, selector: str | None = None) -> list[Obj]:
        args = ["get", kind, f"--namespace={ns}"]
        if selector:
            args.append(f"--selector={selector}")
        return list((await self.kubectl.json(args)).get("items") or [])

    async def _dep_world(self, ns: str, name: str) -> tuple[Obj, list[Obj], list[Obj]]:
        """The deployment, its ReplicaSets and its pods."""
        dep = await self._dep(ns, name)
        labels = ((dep.get("spec") or {}).get("selector") or {}).get("matchLabels") or {}
        selector = ",".join(f"{k}={v}" for k, v in sorted(labels.items())) or None
        rss, pods = await both(
            self._items("replicasets", ns, selector), self._items("pods", ns, selector)
        )
        owned = r.owned_replica_sets(dep, rss)
        return dep, owned, r.pods_of(owned, pods)

    # -- reads ----------------------------------------------------------------------------

    async def list_pods(self, args: ListPodsArgs) -> ToolOutput:
        pods, rss = await both(
            self._items("pods", args.ns, args.selector), self._items("replicasets", args.ns)
        )
        text, structured = r.render_pods(pods, rss, args.ns, self._clock())
        return ToolOutput(text=text, structured=structured)

    async def get_deployment(self, args: GetDeploymentArgs) -> ToolOutput:
        dep, owned, pods = await self._dep_world(args.ns, args.name)
        text, structured = r.render_deployment(dep, owned, pods)
        return ToolOutput(text=text, structured=structured)

    async def get_events(self, args: GetEventsArgs) -> ToolOutput:
        events = await self._items("events", args.ns)
        text, structured = r.render_events(events, args.ns, args.name, self._clock())
        return ToolOutput(text=text, structured=structured)

    async def rollout_history(self, args: RolloutHistoryArgs) -> ToolOutput:
        dep, owned, _ = await self._dep_world(args.ns, args.name)
        text, structured = r.render_history(dep, owned)
        return ToolOutput(text=text, structured=structured)

    async def get_logs(self, args: GetLogsArgs) -> ToolOutput:
        cmd = ["logs", args.pod, f"--namespace={args.ns}", f"--tail={args.tail}"]
        if args.previous:
            cmd.append("--previous")
        if args.container:
            cmd.append(f"--container={args.container}")
        try:
            text = await self.kubectl.run(cmd)
        except ToolError as e:
            if e.error_class is ToolErrorClass.NOT_FOUND:
                raise ToolError(
                    ToolErrorClass.NOT_FOUND,
                    f"{e.message} (the pod was deleted or replaced; re-list pods)",
                    retryable=True,
                ) from None
            raise
        return ToolOutput(
            text=text.rstrip("\n"), structured={"pod": args.pod, "previous": args.previous}
        )

    async def get_metrics(self, args: GetMetricsArgs) -> ToolOutput:
        now = self._clock()
        if args.metric == "memory_usage_mb":
            await self._dep(args.ns, args.name)  # NotFound like every other metric
            text = (
                f"memory_usage_mb for deployment {args.ns}/{args.name} is not available: this "
                "cluster has no metrics-server. Use list_pods (LAST TERMINATION shows "
                "OOMKilled) and get_deployment (memory limits) instead."
            )
            return ToolOutput(
                text=text, structured={"metric": args.metric, "points": [], "latest": None}
            )
        dep, _, pods = await self._dep_world(args.ns, args.name)
        if args.metric == "error_rate":
            points = await metrics.error_series(self.kubectl, args.ns, dep, pods, now)
            note = "from the access log of ready pods, per minute, last 10m"
        else:
            value = (
                sum(r.pod_restarts(p) for p in pods)
                if args.metric == "restart_count"
                else sum(1 for p in pods if r.pod_ready(p))
            )
            points = [(now, float(value))]
            note = "current value; no metrics history on kind"
        text, structured = r.render_metric(args.metric, args.ns, args.name, points, note)
        return ToolOutput(text=text, structured=structured)

    # -- mutations ------------------------------------------------------------------------

    async def _patch(self, ns: str, name: str, ops: list[dict], *, dry: bool = False) -> Obj:
        cmd = ["patch", "deployment", name, f"--namespace={ns}", "--type=json",
               f"--patch={json.dumps(ops, separators=(',', ':'))}"]  # fmt: skip
        if dry:
            cmd.append("--dry-run=server")
        try:
            return await self.kubectl.json(cmd)
        except ToolError as e:
            if REJECTED not in e.message:
                raise
            # A JSON patch "test" op failed: usually the spec changed since we read it.
            live = r.meta(await self._dep(ns, name)).get("generation")
            if live != ops[0].get("value"):
                raise ToolError(
                    ToolErrorClass.STALE,
                    f"deployment {ns}/{name} changed while the action was applied (generation "
                    f"{ops[0].get('value')} -> {live}); nothing was applied, re-read it",
                ) from None
            raise ToolError(ToolErrorClass.PERMANENT, e.message) from None

    @staticmethod
    def _replay(dep: Obj, idem_key: str) -> ToolOutput | None:
        if r.annotations(dep).get(IDEM_ANNOTATION) != idem_key:
            return None
        name = r.meta(dep).get("name")
        return ToolOutput(
            text=f"deployment.apps/{name} already carries this idempotency key; no change",
            structured={"idempotent_replay": True, "revision": r.revision(dep)},
        )

    async def rollout_undo(self, args: RolloutUndoArgs, idem_key: str) -> ToolOutput:
        dep, owned, _ = await self._dep_world(args.ns, args.name)
        if (replay := self._replay(dep, idem_key)) is not None:
            return replay
        rs = patch.undo_target(dep, owned, args.to_revision)
        target, before = r.revision(rs), r.revision(dep)
        await self._patch(args.ns, args.name, patch.undo_ops(dep, rs, idem_key))
        if patch.rs_template(rs) == (dep.get("spec") or {}).get("template"):
            text = (f"deployment.apps/{args.name} skipped rollback "
                    f"(current template already matches revision {target})")  # fmt: skip
            return ToolOutput(text=text, structured={
                "from_revision": before, "to_revision": before, "template_of": target})  # fmt: skip
        new_rev = patch.next_revision(dep, owned)
        text = (f"deployment.apps/{args.name} rolled back to the template of revision {target} "
                f"(now revision {new_rev})")  # fmt: skip
        return ToolOutput(text=text, structured={
            "from_revision": before, "to_revision": new_rev, "template_of": target})  # fmt: skip

    async def set_memory_limit(self, args: SetMemoryLimitArgs, idem_key: str) -> ToolOutput:
        dep, owned, _ = await self._dep_world(args.ns, args.name)
        if (replay := self._replay(dep, idem_key)) is not None:
            return replay
        previous = r.memory_limits(dep).get(args.container)
        ops = patch.memory_ops(dep, args.container, args.value, idem_key)
        await self._patch(args.ns, args.name, ops)
        rev = patch.next_revision(dep, owned) if previous != args.value else r.revision(dep)
        text = (f"deployment.apps/{args.name} container {args.container} memory limit "
                f"{previous or 'none'} -> {args.value} (revision {rev})")  # fmt: skip
        return ToolOutput(text=text, structured={
            "previous": previous, "value": args.value, "revision": rev})  # fmt: skip

    async def restart_deployment(self, args: RestartDeploymentArgs, idem_key: str) -> ToolOutput:
        dep, owned, _ = await self._dep_world(args.ns, args.name)
        if (replay := self._replay(dep, idem_key)) is not None:
            return replay
        now = to_iso(self._clock())
        await self._patch(args.ns, args.name, patch.restart_ops(dep, now, idem_key))
        rev = patch.next_revision(dep, owned)
        text = f"deployment.apps/{args.name} restarted (restartedAt={now}); new revision {rev}"
        return ToolOutput(text=text, structured={"restarted_at": now, "revision": rev})

    async def scale(self, args: ScaleArgs, idem_key: str) -> ToolOutput:
        dep = await self._dep(args.ns, args.name)
        if (replay := self._replay(dep, idem_key)) is not None:
            return replay
        before = (dep.get("spec") or {}).get("replicas", 1)
        await self._patch(args.ns, args.name, patch.scale_ops(dep, args.replicas, idem_key))
        text = f"deployment.apps/{args.name} scaled {before} -> {args.replicas} replicas"
        return ToolOutput(text=text, structured={"previous": before, "replicas": args.replicas})

    # -- dry run --------------------------------------------------------------------------

    async def dry_run(self, tool: ToolName, args: ToolArgs) -> DryRun:
        a = args.model_dump()
        dep, owned, _ = await self._dep_world(a["ns"], a["name"])
        key = f"{a['ns']}/{a['name']}"
        ref = TargetRef(namespace=a["ns"], name=a["name"])
        cs = r.containers(dep)
        container = a.get("container") or (cs[0].get("name") if cs else "")
        pods = int((dep.get("spec") or {}).get("replicas", 1))
        resolved, warnings, head = dict(a), [], []
        if tool is ToolName.ROLLOUT_UNDO:
            rs = patch.undo_target(dep, owned, a.get("to_revision"))
            resolved["to_revision"] = r.revision(rs)
            ops = patch.undo_ops(dep, rs, "dry-run")
            head = [f"--- deployment/{a['name']} revision {r.revision(dep)}",
                    f"+++ deployment/{a['name']} revision {patch.next_revision(dep, owned)} "
                    f"(template of revision {r.revision(rs)})"]  # fmt: skip
        elif tool is ToolName.SET_MEMORY_LIMIT:
            ops = patch.memory_ops(dep, a["container"], a["value"], "dry-run")
        elif tool is ToolName.RESTART_DEPLOYMENT:
            ops = patch.restart_ops(dep, to_iso(self._clock()), "dry-run")
        elif tool is ToolName.SCALE:
            ops = patch.scale_ops(dep, a["replicas"], "dry-run")
        else:
            raise ToolError(ToolErrorClass.PERMANENT, f"no dry run for {tool}")
        new = await self._patch(a["ns"], a["name"], ops, dry=True)  # server validates and defaults
        if tool is ToolName.SCALE:
            want = (new.get("spec") or {}).get("replicas", a["replicas"])
            diff = [f"-  replicas: {pods}", f"+  replicas: {want}"]
            changed = abs(want - pods)
            if changed == 0:
                warnings.append("no-op: replica count unchanged")
            blast = f"1 deployment ({key}), {changed} pods {'added' if want >= pods else 'removed'}"
            pods = changed
        else:
            old_t, new_t = r.to_template(dep, container), r.to_template(new, container)
            diff = head + template_diff(container, old_t, new_t)
            same = (new.get("spec") or {}).get("template") == (dep.get("spec") or {}).get(
                "template"
            )
            if same:
                warnings.append("no-op: the pod template would not change")
                pods = 0
            verb = (
                "restarted, spec unchanged" if tool is ToolName.RESTART_DEPLOYMENT else "replaced"
            )
            blast = f"1 deployment ({key}), {pods} pods {verb}"
            if tool is ToolName.RESTART_DEPLOYMENT:
                warnings.append(
                    f"restart keeps the revision {r.revision(dep)} template (image {old_t.image}"
                    + "".join(f", {k}={v}" for k, v in old_t.env)
                    + ")"
                )
        return DryRun(diff="\n".join(diff), blast_radius=blast, targets=[ref],
                      pods_affected=pods, resolved_args=resolved, warnings=warnings)  # fmt: skip

    # -- snapshot, check, wait ------------------------------------------------------------

    async def snapshot_target(self, target: TargetRef) -> TargetSnapshot:
        now = to_iso(self._clock())
        try:
            dep, _, pods = await self._dep_world(target.namespace, target.name)
        except ToolError as e:
            if e.error_class is ToolErrorClass.NOT_FOUND:
                return TargetSnapshot(target=target, exists=False, observed_at=now)
            raise
        s = r.deployment_structured(dep, sum(1 for p in pods if r.pod_ready(p)))
        return TargetSnapshot(
            target=target,
            generation=s["generation"],
            observed_generation=s["observed_generation"],
            revision=s["revision"] or None,
            replicas=s["replicas"],
            ready_replicas=s["ready_replicas"],
            restart_count=sum(r.pod_restarts(p) for p in pods),
            image=s["image"],
            memory_limits=s["memory_limits"],
            last_idem_key=s["last_idem_key"],
            observed_at=now,
        )

    async def check(self, criterion: VerifyCriterion, target: TargetRef) -> CheckResult:
        try:
            dep, owned, pods = await self._dep_world(target.namespace, target.name)
        except ToolError as e:
            if e.error_class is ToolErrorClass.NOT_FOUND:
                return CheckResult(passed=False, message=f"deployment {target.key} not found")
            raise
        want = (dep.get("spec") or {}).get("replicas", 1)
        cur = r.current_replica_set(dep, owned)
        cur_pods = [p for p in pods if cur is not None and r.owner_rs(p) == r.meta(cur).get("name")]
        updated_ready = sum(1 for p in cur_pods if r.pod_ready(p))
        terms = [t for p in cur_pods if (t := r.last_termination(p))]
        settled = (dep.get("status") or {}).get("observedGeneration") == r.meta(dep).get(
            "generation"
        )
        observed = {
            "replicas": want, "ready_replicas": sum(1 for p in pods if r.pod_ready(p)),
            "updated_ready": updated_ready, "revision": r.revision(dep),
            "restart_count": sum(r.pod_restarts(p) for p in cur_pods),
            "last_termination_reason": max(terms, key=lambda x: x[2])[0] if terms else None,
            "controller_settled": settled, "at": to_iso(self._clock()),
        }  # fmt: skip
        ready_msg = f"{updated_ready}/{want} updated pods ready"
        if not settled:
            ready_msg += " (the controller has not processed the latest spec yet)"
        if isinstance(criterion, PodsReady):
            need = criterion.min_ready or want
            passed = settled and need > 0 and updated_ready >= need
            return CheckResult(passed=passed, observed=observed, message=ready_msg)
        if isinstance(criterion, ErrorRateBelow):
            rate, n = await metrics.error_rate(
                self.kubectl, target.namespace, dep, pods, criterion.window_s
            )
            observed["error_rate"], observed["requests"] = rate, n
            return CheckResult(
                passed=rate < criterion.threshold,
                observed=observed,
                message=f"error rate {rate:.3f} over {criterion.window_s}s from {n} requests "
                f"(threshold {criterion.threshold})",
            )
        healthy = settled and want > 0 and updated_ready >= want
        return CheckResult(passed=healthy, observed=observed, message=ready_msg)

    async def wait(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
