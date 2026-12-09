"""Text output of the SimCluster read tools, shaped like ``kubectl`` output.

Each function returns ``(text, structured)``. The registry redacts, wraps and truncates the
text at the tool boundary; nothing here is trusted by the caller.
"""

from __future__ import annotations

from typing import Any

from app.contracts.tools import ToolError, ToolErrorClass
from app.tools.backends.sim_metrics import METRICS
from app.tools.backends.sim_model import (
    IDEM_ANNOTATION,
    MAX_SURGE,
    MAX_UNAVAILABLE,
    Deployment,
    Pod,
    Template,
    World,
    iso,
)

EVENT_HORIZON_S = 3600


def fmt_age(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 120:
        return f"{s}s"
    m, h = s // 60, s // 3600
    if s < 600:
        return f"{m}m{s % 60}s"
    if s < 3 * 3600:
        return f"{m}m"
    if s < 8 * 3600:
        return f"{h}h{m % 60}m"
    if s < 48 * 3600:
        return f"{h}h"
    return f"{s // 86400}d"


def table(rows: list[list[str]]) -> str:
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return "\n".join(
        "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip() for row in rows
    )


def not_found(kind: str, name: str) -> ToolError:
    return ToolError(ToolErrorClass.NOT_FOUND, f'{kind} "{name}" not found')


def get_dep(world: World, ns: str, name: str) -> Deployment:
    dep = world.deployments.get(name)
    if dep is None or dep.namespace != ns:
        raise not_found("deployments.apps", name)
    return dep


# ---------------------------------------------------------------------------
# list_pods
# ---------------------------------------------------------------------------


def parse_selector(selector: str | None) -> dict[str, str]:
    if not selector:
        return {}
    out: dict[str, str] = {}
    for part in selector.split(","):
        key, sep, value = part.strip().partition("=")
        key, value = key.strip().rstrip("="), value.strip().lstrip("=")
        if not sep or not key or not value:
            raise ToolError(
                ToolErrorClass.INVALID_ARGS,
                f"unsupported selector {selector!r}: use equality terms like app=api",
            )
        out[key] = value
    return out


def pod_labels(world: World, pod: Pod) -> dict[str, str]:
    rs = world.deployments[pod.deployment].rs(pod.rs_name)
    return {"app": pod.deployment, "pod-template-hash": rs.hash}


def pod_status(pod: Pod) -> str:
    return "ContainerCreating" if pod.phase == "Pending" else pod.reason


def render_pods(world: World, ns: str, selector: str | None) -> tuple[str, dict[str, Any]]:
    want = parse_selector(selector)
    pods = [
        p
        for p in world.pods.values()
        if world.deployments[p.deployment].namespace == ns
        and all(pod_labels(world, p).get(k) == v for k, v in want.items())
    ]
    if not pods:
        return f"No resources found in {ns} namespace.", {"pods": []}
    pods.sort(key=lambda p: p.name)
    rows = [["NAME", "READY", "STATUS", "RESTARTS", "AGE", "REVISION", "LAST TERMINATION"]]
    items = []
    for p in pods:
        rev = world.deployments[p.deployment].rs(p.rs_name).revision
        last = f"{p.last_term[0]} ({p.last_term[1]})" if p.last_term else "-"
        restarts = str(p.restarts)
        if p.last_term:
            restarts += f" ({fmt_age(world.t - p.last_term[3])} ago)"
        rows.append(
            [
                p.name,
                "1/1" if p.ready else "0/1",
                pod_status(p),
                restarts,
                fmt_age(world.t - p.created_at),
                str(rev),
                last,
            ]
        )
        items.append(
            {
                "name": p.name,
                "deployment": p.deployment,
                "ready": p.ready,
                "status": pod_status(p),
                "restarts": p.restarts,
                "revision": rev,
            }
        )
    return table(rows), {"pods": items}


# ---------------------------------------------------------------------------
# get_deployment
# ---------------------------------------------------------------------------


def render_deployment(world: World, dep: Deployment) -> tuple[str, dict[str, Any]]:
    cur = dep.current_rs()
    tpl = cur.template
    pods = world.pods_of(dep.name)
    updated = world.pods_of(dep.name, cur.name)
    ready = world.ready_count(dep.name)
    updated_ready = world.ready_count(dep.name, cur.name)
    stuck = updated_ready < dep.replicas and world.t - cur.created_at > 600
    annotations = {"deployment.kubernetes.io/revision": str(cur.revision), **dep.annotations}
    lines = [
        f"Name:                   {dep.name}",
        f"Namespace:              {dep.namespace}",
        f"CreationTimestamp:      {iso(dep.created_at)}",
        f"Labels:                 app={dep.name}",
    ]
    for i, (k, v) in enumerate(sorted(annotations.items())):
        lines.append(f"{'Annotations:' if i == 0 else '':24}{k}: {v}")
    lines += [
        f"Selector:               app={dep.name}",
        f"Replicas:               {dep.replicas} desired | {len(updated)} updated | "
        f"{len(pods)} total | {ready} available | {max(0, dep.replicas - ready)} unavailable",
        "StrategyType:           RollingUpdate",
        f"RollingUpdateStrategy:  {MAX_UNAVAILABLE} max unavailable, {MAX_SURGE} max surge",
        f"Generation:             {dep.generation} (observed {dep.generation})",
        "Pod Template:",
        f"  Labels:       app={dep.name}",
    ]
    for i, (k, v) in enumerate(tpl.annotations):
        lines.append(f"  {'Annotations:' if i == 0 else '':14}{k}: {v}")
    lines += [
        "  Containers:",
        f"   {dep.container}:",
        f"    Image:      {tpl.image}",
        "    Limits:",
        f"      memory:   {tpl.memory_limit}",
        "    Environment:" + ("" if tpl.env else "  <none>"),
        *(f"      {k}:  {v}" for k, v in tpl.env),
        "Conditions:",
        "  Type           Status  Reason",
        "  ----           ------  ------",
        f"  Available      {'True ' if ready >= dep.replicas - MAX_UNAVAILABLE else 'False'}   "
        + (
            "MinimumReplicasAvailable"
            if ready >= dep.replicas - MAX_UNAVAILABLE
            else "MinimumReplicasUnavailable"
        ),
        "  Progressing    "
        + (
            "False   ProgressDeadlineExceeded"
            if stuck
            else (
                "True    NewReplicaSetAvailable"
                if updated_ready >= dep.replicas
                else "True    ReplicaSetUpdated"
            )
        ),
    ]
    olds = [r for r in dep.replica_sets if r is not cur and world.pods_of(dep.name, r.name)]
    old_text = ", ".join(
        f"{r.name} ({len(world.pods_of(dep.name, r.name))}/{r.replicas} replicas created)"
        for r in olds
    )
    lines.append(f"OldReplicaSets:         {old_text or '<none>'}")
    lines.append(
        f"NewReplicaSet:          {cur.name} ({len(updated)}/{cur.replicas} replicas created)"
    )
    structured = {
        "revision": cur.revision,
        "generation": dep.generation,
        "replicas": dep.replicas,
        "ready_replicas": ready,
        "updated_replicas": len(updated),
        "image": tpl.image,
        "memory_limits": {dep.container: tpl.memory_limit},
        "last_idem_key": dep.annotations.get(IDEM_ANNOTATION),
    }
    return "\n".join(lines), structured


# ---------------------------------------------------------------------------
# get_events
# ---------------------------------------------------------------------------


def _owned_by(obj: str, name: str) -> bool:
    obj_name = obj.split("/", 1)[1]
    return obj_name == name or obj_name.startswith(f"{name}-")


def render_events(world: World, ns: str, name: str | None) -> tuple[str, dict[str, Any]]:
    if ns != "demo":
        return f"No resources found in {ns} namespace.", {"events": 0}
    events = [
        e
        for e in world.events.values()
        if world.t - e.last <= EVENT_HORIZON_S and (name is None or _owned_by(e.obj, name))
    ]
    if not events:
        return f"No resources found in {ns} namespace.", {"events": 0}
    events.sort(key=lambda e: (e.last, e.obj, e.reason))
    rows = [["LAST SEEN", "TYPE", "REASON", "OBJECT", "MESSAGE"]]
    for e in events:
        count = f" (x{e.count} over {fmt_age(e.last - e.first)})" if e.count > 1 else ""
        rows.append([fmt_age(world.t - e.last), e.type, e.reason, e.obj, e.message + count])
    warnings = sum(1 for e in events if e.type == "Warning")
    return table(rows), {"events": len(events), "warnings": warnings}


# ---------------------------------------------------------------------------
# rollout_history
# ---------------------------------------------------------------------------


def render_history(world: World, dep: Deployment) -> tuple[str, dict[str, Any]]:
    rows = [["REVISION", "CREATED", "IMAGE", "CHANGE-CAUSE"]]
    revs = sorted(dep.replica_sets, key=lambda r: r.revision)
    for r in revs:
        rows.append(
            [str(r.revision), iso(r.created_at)[:19] + "Z", r.template.image, r.change_cause]
        )
    text = f"deployment.apps/{dep.name}\n" + table(rows)
    return text, {"current_revision": dep.revision, "revisions": [r.revision for r in revs]}


# ---------------------------------------------------------------------------
# get_metrics
# ---------------------------------------------------------------------------


def render_metric(world: World, dep: Deployment, metric: str) -> tuple[str, dict[str, Any]]:
    if metric not in METRICS:
        raise ToolError(ToolErrorClass.INVALID_ARGS, f"unknown metric {metric!r}")
    series = world.metrics.get((dep.name, metric), [])[-40:]
    rows = [["TIME", "VALUE"]] + [[iso(t), f"{v:g}"] for t, v in series]
    head = f"{metric} for deployment {dep.namespace}/{dep.name} (every 15s, last 10m)"
    points = [[iso(t), v] for t, v in series]
    latest = series[-1][1] if series else None
    return head + "\n" + table(rows), {"metric": metric, "points": points, "latest": latest}


# ---------------------------------------------------------------------------
# diffs for dry runs
# ---------------------------------------------------------------------------


def template_diff(container: str, old: Template, new: Template) -> list[str]:
    lines: list[str] = []
    if old.annotations != new.annotations:
        lines.append("   template.metadata.annotations:")
        old_a, new_a = dict(old.annotations), dict(new.annotations)
        for k in sorted(old_a.keys() | new_a.keys()):
            if old_a.get(k) != new_a.get(k):
                if k in old_a:
                    lines.append(f"-    {k}: {old_a[k]}")
                if k in new_a:
                    lines.append(f"+    {k}: {new_a[k]}")
    lines.append(f"   containers[{container}]:")
    if old.image != new.image:
        lines += [f"-    image: {old.image}", f"+    image: {new.image}"]
    if old.memory_limit != new.memory_limit:
        lines += [
            f"-    resources.limits.memory: {old.memory_limit}",
            f"+    resources.limits.memory: {new.memory_limit}",
        ]
    old_e, new_e = old.env_dict(), new.env_dict()
    for k in sorted(old_e.keys() | new_e.keys()):
        if old_e.get(k) != new_e.get(k):
            if k in old_e:
                lines.append(f"-    env {k}={old_e[k]}")
            if k in new_e:
                lines.append(f"+    env {k}={new_e[k]}")
    if len(lines) == 1 and old.annotations == new.annotations:
        lines.append("     (no template change)")
    return lines
