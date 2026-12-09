"""JSON patches for the kind mutations (ADR-021). Pure functions, no I/O.

Each mutation is **one** RFC 6902 patch on the deployment. It starts with a ``test`` on
``metadata.generation`` (the spec has not changed since we read it), makes the change, and
stamps ``incident-agent.dev/idem-key`` in the same request. The API server applies a patch
atomically, so the idem annotation is on the target if and only if the change is, which is
what reconciliation (``actions.landed``) relies on. The same patch, sent with
``--dry-run=server``, is the dry run the operator approves.
"""

from __future__ import annotations

import copy
from typing import Any

from app.contracts.tools import ToolError, ToolErrorClass
from app.tools.backends.kind_render import (
    CHANGE_CAUSE,
    HASH_LABEL,
    Obj,
    annotations,
    containers,
    meta,
    owned_replica_sets,
    revision,
)
from app.tools.backends.sim_model import IDEM_ANNOTATION, RESTARTED_AT

Op = dict[str, Any]


def pointer(key: str) -> str:
    """Escape a map key for a JSON pointer (RFC 6901)."""
    return key.replace("~", "~0").replace("/", "~1")


def guard(dep: Obj) -> list[Op]:
    return [{"op": "test", "path": "/metadata/generation", "value": meta(dep).get("generation")}]


def annotate(dep: Obj, values: dict[str, str]) -> list[Op]:
    """Set metadata annotations (``add`` replaces an existing key)."""
    if not annotations(dep):
        return [{"op": "add", "path": "/metadata/annotations", "value": dict(values)}]
    return [
        {"op": "add", "path": f"/metadata/annotations/{pointer(k)}", "value": v}
        for k, v in values.items()
    ]


def container_index(dep: Obj, container: str) -> int:
    names = [c.get("name") for c in containers(dep)]
    if container not in names:
        m = meta(dep)
        raise ToolError(
            ToolErrorClass.PERMANENT,
            f'container "{container}" not found in deployment {m.get("namespace")}/'
            f"{m.get('name')} (containers: {', '.join(str(n) for n in names)})",
        )
    return names.index(container)


# -- rollout_undo ----------------------------------------------------------------------------


def undo_target(dep: Obj, rss: list[Obj], to_revision: int | None) -> Obj:
    """The ReplicaSet to roll back to: ``to_revision``, or the previous revision (the highest
    one below the current), as ``kubectl rollout undo`` picks it."""
    owned = owned_replica_sets(dep, rss)
    if to_revision is None:
        older = [rs for rs in owned if revision(rs) < revision(dep)]
        if not older:
            raise ToolError(ToolErrorClass.PERMANENT, "no previous revision to roll back to")
        return older[-1]
    for rs in owned:
        if revision(rs) == to_revision:
            return rs
    raise ToolError(
        ToolErrorClass.PERMANENT, f"unable to find specified revision {to_revision} in history"
    )


def rs_template(rs: Obj) -> Obj:
    """The ReplicaSet's pod template without the controller's ``pod-template-hash`` label."""
    tpl = copy.deepcopy((rs.get("spec") or {}).get("template") or {})
    labels = (tpl.get("metadata") or {}).get("labels") or {}
    labels.pop(HASH_LABEL, None)
    return tpl


def next_revision(dep: Obj, rss: list[Obj]) -> int:
    return max([revision(dep), *(revision(r) for r in owned_replica_sets(dep, rss))]) + 1


def undo_ops(dep: Obj, rs: Obj, idem_key: str) -> list[Op]:
    ann = {IDEM_ANNOTATION: idem_key}
    cause = annotations(rs).get(CHANGE_CAUSE)
    if cause:
        ann[CHANGE_CAUSE] = cause
    ops = guard(dep)
    if rs_template(rs) != (dep.get("spec") or {}).get("template"):
        ops.append({"op": "replace", "path": "/spec/template", "value": rs_template(rs)})
    return ops + annotate(dep, ann)


# -- set_memory_limit, restart, scale ----------------------------------------------------------


def memory_ops(dep: Obj, container: str, value: str, idem_key: str) -> list[Op]:
    i = container_index(dep, container)
    c = containers(dep)[i]
    base = f"/spec/template/spec/containers/{i}"
    ops = [*guard(dep), {"op": "test", "path": f"{base}/name", "value": container}]
    resources = c.get("resources")
    if not resources:
        ops.append(
            {"op": "add", "path": f"{base}/resources", "value": {"limits": {"memory": value}}}
        )
    elif not resources.get("limits"):
        ops.append({"op": "add", "path": f"{base}/resources/limits", "value": {"memory": value}})
    else:
        ops.append({"op": "add", "path": f"{base}/resources/limits/memory", "value": value})
    return ops + annotate(dep, {IDEM_ANNOTATION: idem_key, CHANGE_CAUSE: f"memory limit {value}"})


def restart_ops(dep: Obj, now_iso: str, idem_key: str) -> list[Op]:
    tpl_meta = ((dep.get("spec") or {}).get("template") or {}).get("metadata") or {}
    if tpl_meta.get("annotations"):
        path = f"/spec/template/metadata/annotations/{pointer(RESTARTED_AT)}"
        change: Op = {"op": "add", "path": path, "value": now_iso}
    else:
        change = {
            "op": "add",
            "path": "/spec/template/metadata/annotations",
            "value": {RESTARTED_AT: now_iso},
        }
    return [*guard(dep), change, *annotate(dep, {IDEM_ANNOTATION: idem_key})]


def scale_ops(dep: Obj, replicas: int, idem_key: str) -> list[Op]:
    change = {"op": "replace", "path": "/spec/replicas", "value": replicas}
    return [*guard(dep), change, *annotate(dep, {IDEM_ANNOTATION: idem_key})]
