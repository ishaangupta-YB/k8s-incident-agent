"""Text output of the kind read tools, from ``kubectl -o json`` objects.

Pure functions, no I/O. The tables and the describe layout match the SimCluster's
(``sim_render``), so prompts, evals and the console read both backends the same way. Each
render function returns ``(text, structured)``; ``structured`` keys match the sim's.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.clock import parse_iso, to_iso
from app.tools.backends.sim_model import IDEM_ANNOTATION, Template
from app.tools.backends.sim_render import fmt_age, table

Obj = dict[str, Any]

REVISION = "deployment.kubernetes.io/revision"
CHANGE_CAUSE = "kubernetes.io/change-cause"
HASH_LABEL = "pod-template-hash"
EVENT_HORIZON_S = 3600
_MI = 1024 * 1024


# ---------------------------------------------------------------------------
# object helpers
# ---------------------------------------------------------------------------


def meta(obj: Obj) -> Obj:
    return obj.get("metadata") or {}


def annotations(obj: Obj) -> dict[str, str]:
    return meta(obj).get("annotations") or {}


def revision(obj: Obj) -> int:
    try:
        return int(annotations(obj).get(REVISION, "0"))
    except ValueError:
        return 0


def ts(value: str | None) -> datetime | None:
    try:
        return parse_iso(value) if value else None
    except ValueError:
        return None


def age(now: datetime, value: str | None) -> str:
    t = ts(value)
    return "<unknown>" if t is None else fmt_age((now - t).total_seconds())


def norm_mem(quantity: str | None) -> str | None:
    """``134217728`` -> ``128Mi``; Mi and Gi pass through; other units stay as written."""
    if quantity is None or quantity.endswith(("Mi", "Gi")):
        return quantity
    if quantity.isdigit() and int(quantity) % _MI == 0:
        return f"{int(quantity) // _MI}Mi"
    return quantity


def containers(obj: Obj) -> list[Obj]:
    """Containers of a deployment, a ReplicaSet or a pod template."""
    spec = obj.get("spec") or {}
    if "template" in spec:
        spec = spec["template"].get("spec") or {}
    return list(spec.get("containers") or [])


def memory_limits(obj: Obj) -> dict[str, str]:
    out = {}
    for c in containers(obj):
        limit = norm_mem(((c.get("resources") or {}).get("limits") or {}).get("memory"))
        if limit is not None:
            out[c["name"]] = limit
    return out


def selector(dep: Obj) -> str | None:
    """The deployment's ``matchLabels`` as a label selector: ``app=api``."""
    labels = ((dep.get("spec") or {}).get("selector") or {}).get("matchLabels") or {}
    return ",".join(f"{k}={v}" for k, v in sorted(labels.items())) or None


def owned_replica_sets(dep: Obj, rss: list[Obj]) -> list[Obj]:
    uid = meta(dep).get("uid")
    out = [
        rs
        for rs in rss
        if any(o.get("uid") == uid and o.get("kind") == "Deployment"
               for o in meta(rs).get("ownerReferences") or [])
    ]  # fmt: skip
    return sorted(out, key=revision)


def current_replica_set(dep: Obj, owned: list[Obj]) -> Obj | None:
    want = revision(dep)
    for rs in owned:
        if revision(rs) == want:
            return rs
    return owned[-1] if owned else None


def rs_hash(rs: Obj) -> str | None:
    return (meta(rs).get("labels") or {}).get(HASH_LABEL)


def owner_rs(pod: Obj) -> str | None:
    for o in meta(pod).get("ownerReferences") or []:
        if o.get("kind") == "ReplicaSet":
            return o.get("name")
    return None


def pods_of(owned: list[Obj], pods: list[Obj]) -> list[Obj]:
    names = {meta(rs).get("name") for rs in owned}
    return [p for p in pods if owner_rs(p) in names]


def statuses(pod: Obj) -> list[Obj]:
    return list((pod.get("status") or {}).get("containerStatuses") or [])


def pod_ready(pod: Obj) -> bool:
    cs = statuses(pod)
    return bool(cs) and all(c.get("ready") for c in cs) and not meta(pod).get("deletionTimestamp")


def pod_restarts(pod: Obj) -> int:
    return sum(int(c.get("restartCount") or 0) for c in statuses(pod))


def pod_status(pod: Obj) -> str:
    """The STATUS column of ``kubectl get pods``."""
    if meta(pod).get("deletionTimestamp"):
        return "Terminating"
    status = pod.get("status") or {}
    for c in statuses(pod):
        state = c.get("state") or {}
        if "waiting" in state and state["waiting"].get("reason"):
            return str(state["waiting"]["reason"])
        if "terminated" in state:
            return str(state["terminated"].get("reason") or "Terminated")
    if status.get("phase") == "Pending":
        return "ContainerCreating" if statuses(pod) else "Pending"
    return str(status.get("reason") or status.get("phase") or "Unknown")


def last_termination(pod: Obj) -> tuple[str, int, str] | None:
    """(reason, exit code, finishedAt) of the latest terminated container run."""
    best: tuple[str, int, str] | None = None
    for c in statuses(pod):
        term = (c.get("lastState") or {}).get("terminated")
        if term:
            item = (str(term.get("reason") or "Error"), int(term.get("exitCode") or 0),
                    str(term.get("finishedAt") or ""))  # fmt: skip
            if best is None or item[2] > best[2]:
                best = item
    return best


def to_template(obj: Obj, container: str | None = None) -> Template:
    """A deployment or ReplicaSet pod template as the sim ``Template``, for diffs."""
    tpl = (obj.get("spec") or {}).get("template") or {}
    cs = containers(obj)
    c = next((x for x in cs if x.get("name") == container), cs[0] if cs else {})
    env = []
    for e in c.get("env") or []:
        value = e.get("value")
        if value is None and "valueFrom" in e:
            value = f"<from {next(iter(e['valueFrom']))}>"
        env.append((str(e.get("name")), "" if value is None else str(value)))
    limit = norm_mem(((c.get("resources") or {}).get("limits") or {}).get("memory"))
    ann = tuple(sorted(((tpl.get("metadata") or {}).get("annotations") or {}).items()))
    return Template(str(c.get("image", "")), tuple(env), limit or "none", ann)


# ---------------------------------------------------------------------------
# renders
# ---------------------------------------------------------------------------


def render_pods(
    pods: list[Obj], rss: list[Obj], ns: str, now: datetime
) -> tuple[str, dict[str, Any]]:
    if not pods:
        return f"No resources found in {ns} namespace.", {"pods": []}
    rs_by_name = {meta(rs).get("name"): rs for rs in rss}
    rows = [["NAME", "READY", "STATUS", "RESTARTS", "AGE", "REVISION", "LAST TERMINATION"]]
    items = []
    for p in sorted(pods, key=lambda x: meta(x).get("name", "")):
        name = meta(p).get("name", "")
        rs = rs_by_name.get(owner_rs(p))
        rev = revision(rs) if rs else 0
        dep = (
            next((o.get("name") for o in meta(rs).get("ownerReferences") or []), None)
            if rs
            else None
        )
        cs = statuses(p)
        ready_n = sum(1 for c in cs if c.get("ready"))
        restarts = pod_restarts(p)
        term = last_termination(p)
        restarts_s = str(restarts) + (f" ({age(now, term[2])} ago)" if term else "")
        rows.append([
            name, f"{ready_n}/{len(cs) or 1}", pod_status(p), restarts_s,
            age(now, meta(p).get("creationTimestamp")), str(rev) if rev else "-",
            f"{term[0]} ({term[1]})" if term else "-",
        ])  # fmt: skip
        items.append({
            "name": name, "deployment": dep, "ready": pod_ready(p), "status": pod_status(p),
            "restarts": restarts, "revision": rev or None,
        })  # fmt: skip
    return table(rows), {"pods": items}


def deployment_structured(dep: Obj, ready: int | None = None) -> dict[str, Any]:
    status = dep.get("status") or {}
    cs = containers(dep)
    return {
        "revision": revision(dep),
        "generation": meta(dep).get("generation"),
        "observed_generation": status.get("observedGeneration"),
        "replicas": (dep.get("spec") or {}).get("replicas", 1),
        "ready_replicas": status.get("readyReplicas", 0) if ready is None else ready,
        "updated_replicas": status.get("updatedReplicas", 0),
        "image": cs[0].get("image") if cs else None,
        "memory_limits": memory_limits(dep),
        "last_idem_key": annotations(dep).get(IDEM_ANNOTATION),
    }


def render_deployment(dep: Obj, rss: list[Obj], pods: list[Obj]) -> tuple[str, dict[str, Any]]:
    m, spec, status = meta(dep), dep.get("spec") or {}, dep.get("status") or {}
    owned = owned_replica_sets(dep, rss)
    cur = current_replica_set(dep, owned)
    strategy = spec.get("strategy") or {}
    rolling = strategy.get("rollingUpdate") or {}
    selector = (spec.get("selector") or {}).get("matchLabels") or {}
    labels = m.get("labels") or {}
    want = spec.get("replicas", 1)
    lines = [
        f"Name:                   {m.get('name')}",
        f"Namespace:              {m.get('namespace')}",
        f"CreationTimestamp:      {m.get('creationTimestamp')}",
        f"Labels:                 {_kv(labels)}",
    ]
    shown = {
        k: v
        for k, v in annotations(dep).items()
        if not k.startswith("kubectl.kubernetes.io/last-applied")
    }
    for i, (k, v) in enumerate(sorted(shown.items())):
        lines.append(f"{'Annotations:' if i == 0 else '':24}{k}: {v}")
    lines += [
        f"Selector:               {_kv(selector)}",
        f"Replicas:               {want} desired | {status.get('updatedReplicas', 0)} updated | "
        f"{status.get('replicas', 0)} total | {status.get('availableReplicas', 0)} available | "
        f"{status.get('unavailableReplicas', 0)} unavailable",
        f"StrategyType:           {strategy.get('type', 'RollingUpdate')}",
        f"RollingUpdateStrategy:  {rolling.get('maxUnavailable', '25%')} max unavailable, "
        f"{rolling.get('maxSurge', '25%')} max surge",
        f"Generation:             {m.get('generation')} "
        f"(observed {status.get('observedGeneration')})",
        "Pod Template:",
    ]
    tpl_meta = ((spec.get("template") or {}).get("metadata")) or {}
    lines.append(f"  Labels:       {_kv(tpl_meta.get('labels') or {})}")
    for i, (k, v) in enumerate(sorted((tpl_meta.get("annotations") or {}).items())):
        lines.append(f"  {'Annotations:' if i == 0 else '':14}{k}: {v}")
    lines.append("  Containers:")
    for c in containers(dep):
        res = c.get("resources") or {}
        lines += [f"   {c.get('name')}:", f"    Image:      {c.get('image')}"]
        for title, block in (("Limits", res.get("limits")), ("Requests", res.get("requests"))):
            if block:
                lines.append(f"    {title}:")
                lines += [
                    f"      {k}:{' ' * max(1, 9 - len(k))}{v}" for k, v in sorted(block.items())
                ]
        env = c.get("env") or []
        lines.append("    Environment:" + ("" if env else "  <none>"))
        for e in env:
            value = (
                e.get("value")
                if "value" in e
                else f"<set from {next(iter(e.get('valueFrom') or {'?': 0}))}>"
            )
            lines.append(f"      {e.get('name')}:  {value}")
    lines += ["Conditions:", "  Type           Status  Reason", "  ----           ------  ------"]
    for cond in status.get("conditions") or []:
        lines.append(
            f"  {cond.get('type', ''):<15}{cond.get('status', ''):<8}{cond.get('reason', '')}"
        )
    olds = [rs for rs in owned if rs is not cur and (rs.get("status") or {}).get("replicas")]
    old_text = ", ".join(_rs_line(rs) for rs in olds)
    lines.append(f"OldReplicaSets:         {old_text or '<none>'}")
    lines.append(f"NewReplicaSet:          {_rs_line(cur) if cur else '<none>'}")
    ready = sum(1 for p in pods_of(owned, pods) if pod_ready(p))
    return "\n".join(lines), deployment_structured(dep, ready)


def _kv(d: dict[str, str]) -> str:
    return ",".join(f"{k}={v}" for k, v in sorted(d.items())) or "<none>"


def _rs_line(rs: Obj) -> str:
    st = rs.get("status") or {}
    want = (rs.get("spec") or {}).get("replicas", 0)
    return f"{meta(rs).get('name')} ({st.get('replicas', 0)}/{want} replicas created)"


def event_time(e: Obj) -> str:
    return str(
        e.get("lastTimestamp") or e.get("eventTime")
        or (e.get("series") or {}).get("lastObservedTime")
        or e.get("firstTimestamp") or meta(e).get("creationTimestamp") or ""
    )  # fmt: skip


def render_events(
    events: list[Obj], ns: str, name: str | None, now: datetime
) -> tuple[str, dict[str, Any]]:
    keep = []
    for e in events:
        obj = e.get("involvedObject") or {}
        oname = str(obj.get("name", ""))
        t = ts(event_time(e))
        if t is not None and (now - t).total_seconds() > EVENT_HORIZON_S:
            continue
        if name is None or oname == name or oname.startswith(f"{name}-"):
            keep.append(e)
    if not keep:
        return f"No resources found in {ns} namespace.", {"events": 0}
    keep.sort(key=lambda e: (event_time(e), (e.get("involvedObject") or {}).get("name", "")))
    rows = [["LAST SEEN", "TYPE", "REASON", "OBJECT", "MESSAGE"]]
    for e in keep:
        obj = e.get("involvedObject") or {}
        count = int(e.get("count") or (e.get("series") or {}).get("count") or 1)
        first = e.get("firstTimestamp") or event_time(e)
        span = ""
        if count > 1 and ts(first) and ts(event_time(e)):
            span = f" (x{count} over {fmt_age((ts(event_time(e)) - ts(first)).total_seconds())})"  # type: ignore[operator]
        message = " ".join(str(e.get("message", "")).split())
        rows.append([
            age(now, event_time(e)), str(e.get("type", "")), str(e.get("reason", "")),
            f"{str(obj.get('kind', '')).lower()}/{obj.get('name', '')}", message + span,
        ])  # fmt: skip
    warnings = sum(1 for e in keep if e.get("type") == "Warning")
    return table(rows), {"events": len(keep), "warnings": warnings}


def render_history(dep: Obj, rss: list[Obj]) -> tuple[str, dict[str, Any]]:
    owned = owned_replica_sets(dep, rss)
    rows = [["REVISION", "CREATED", "IMAGE", "CHANGE-CAUSE"]]
    for rs in owned:
        cs = containers(rs)
        rows.append([
            str(revision(rs)), str(meta(rs).get("creationTimestamp", "")),
            ", ".join(str(c.get("image")) for c in cs), annotations(rs).get(CHANGE_CAUSE, "<none>"),
        ])  # fmt: skip
    text = f"deployment.apps/{meta(dep).get('name')}\n" + table(rows)
    return text, {"current_revision": revision(dep), "revisions": [revision(r) for r in owned]}


def render_metric(
    metric: str, ns: str, name: str, points: list[tuple[datetime, float]], note: str
) -> tuple[str, dict[str, Any]]:
    rows = [["TIME", "VALUE"]] + [[to_iso(t), f"{v:g}"] for t, v in points]
    head = f"{metric} for deployment {ns}/{name} ({note})"
    latest = points[-1][1] if points else None
    structured = {"metric": metric, "points": [[to_iso(t), v] for t, v in points], "latest": latest}
    return head + "\n" + (table(rows) if points else "no data"), structured
