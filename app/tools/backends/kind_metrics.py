"""Metrics on kind that are not plain API reads.

``error_rate`` comes from access logs (there is no Prometheus). ``memory_usage_mb`` comes from
metrics-server through the ``metrics.k8s.io`` API (ADR-022).

The demo app logs one line per request, ``<UTC time> LEVEL GET <path> <status> <ms>ms``
(``kind/demo-app/server.py``); loadgen logs ``error`` in place of a status when a request
fails to connect. Probe paths are skipped. Only ready pods are read, at most
``MAX_LOG_PODS``. A deployment that wants replicas and has no ready pod serves nothing, so
its error rate is 1.0, as in the SimCluster.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote

from app.contracts.tools import GetMetricsArgs, ToolError, ToolErrorClass, ToolOutput
from app.tools.backends import kind_render as r
from app.tools.backends.kubectl import Kubectl

Obj = dict[str, Any]

METRIC_WINDOW_S = 600
METRIC_BUCKET_S = 60
MAX_LOG_PODS = 6
ACCESS = re.compile(r"^(\S+)\s+\w+\s+GET (\S+) (\d{3}|error)\b")
PROBES = ("/healthz", "/livez", "/readyz")
_MIB = 1024 * 1024
_UNITS = {"Ki": 1024, "Mi": _MIB, "Gi": 1024 * _MIB, "Ti": 1024**4,
          "k": 1000, "M": 1000**2, "G": 1000**3, "T": 1000**4}  # fmt: skip
_QUANTITY = re.compile(r"^(\d+(?:\.\d+)?)(Ki|Mi|Gi|Ti|k|M|G|T)?$")


def parse_requests(text: str) -> list[tuple[datetime, bool]]:
    """(time, ok) for each access line. A status of 500 or more, or ``error``, is a failure."""
    out = []
    for line in text.splitlines():
        m = ACCESS.match(line)
        if not m or m.group(2).startswith(PROBES):
            continue
        t = r.ts(m.group(1))
        if t is not None:
            out.append((t, m.group(3) != "error" and int(m.group(3)) < 500))
    return out


def _serving(dep: Obj, pods: list[Obj]) -> bool:
    want = (dep.get("spec") or {}).get("replicas", 1)
    return want == 0 or any(r.pod_ready(p) for p in pods)


async def requests(
    kubectl: Kubectl, ns: str, pods: list[Obj], window_s: int
) -> list[tuple[datetime, bool]]:
    ready = [p for p in pods if r.pod_ready(p)][:MAX_LOG_PODS]

    async def one(pod: Obj) -> str:
        name = r.meta(pod)["name"]
        try:
            return await kubectl.run(
                ["logs", name, f"--namespace={ns}", f"--since={window_s}s", "--tail=5000"]
            )
        except ToolError as e:
            if e.error_class is ToolErrorClass.NOT_FOUND:
                return ""  # replaced while we read
            raise

    out: list[tuple[datetime, bool]] = []
    texts = await asyncio.gather(*(one(p) for p in ready), return_exceptions=True)
    for text in texts:
        if isinstance(text, BaseException):
            raise text
        out += parse_requests(text)
    return out


async def error_rate(
    kubectl: Kubectl, ns: str, dep: Obj, pods: list[Obj], window_s: int
) -> tuple[float, int]:
    """(rate, number of requests) over the last ``window_s`` seconds."""
    if not _serving(dep, pods):
        return 1.0, 0
    reqs = await requests(kubectl, ns, pods, window_s)
    if not reqs:
        return 0.0, 0
    return round(sum(1 for _, ok in reqs if not ok) / len(reqs), 4), len(reqs)


async def error_series(
    kubectl: Kubectl, ns: str, dep: Obj, pods: list[Obj], now: datetime
) -> list[tuple[datetime, float]]:
    """Per-minute error rate over the last ten minutes, oldest first."""
    if not _serving(dep, pods):
        return [(now, 1.0)]
    buckets: dict[int, list[bool]] = {}
    for t, ok in await requests(kubectl, ns, pods, METRIC_WINDOW_S):
        age = max(0, int((now - t).total_seconds())) // METRIC_BUCKET_S
        buckets.setdefault(age, []).append(ok)
    return [
        (now - timedelta(seconds=age * METRIC_BUCKET_S), round(1 - sum(v) / len(v), 4))
        for age, v in sorted(buckets.items(), reverse=True)
    ]


# -- memory_usage_mb ---------------------------------------------------------------------------


class MetricsUnavailable(Exception):
    """The cluster cannot serve pod metrics. ``str()`` says why, for the model."""


def quantity_mib(value: str | None) -> float | None:
    """A Kubernetes memory quantity in MiB: ``12704Ki`` -> 12.40625. Unknown forms -> None."""
    m = _QUANTITY.match(value or "")
    if not m:
        return None
    return float(m.group(1)) * _UNITS.get(m.group(2) or "", 1) / _MIB


async def pod_memory(
    kubectl: Kubectl, ns: str, selector: str | None, pod_names: set[str]
) -> dict[str, float]:
    """MiB per pod (all containers summed) for the named pods that metrics-server has sampled.

    One ``get --raw`` on the pod metrics list: a raw path skips the discovery cache, and RBAC
    sees it as list on ``pods.metrics.k8s.io``. NotFound means no metrics API (no
    metrics-server) and Forbidden means the Role lacks the rule; both raise
    :class:`MetricsUnavailable`. Anything else (the API restarting) raises the ToolError.
    """
    path = f"/apis/metrics.k8s.io/v1beta1/namespaces/{quote(ns, safe='')}/pods"
    if selector:
        path += f"?labelSelector={quote(selector, safe='')}"
    try:
        out = await kubectl.run(["get", f"--raw={path}"])
    except ToolError as e:
        if e.error_class is ToolErrorClass.NOT_FOUND:
            raise MetricsUnavailable(
                "this cluster has no metrics API (metrics-server is not installed; make up "
                "installs it unless METRICS_SERVER=0)"
            ) from None
        if e.message.startswith("refused by RBAC"):
            raise MetricsUnavailable(
                "the agent ServiceAccount may not read pods.metrics.k8s.io (run make verify-rbac)"
            ) from None
        raise
    try:
        items = json.loads(out).get("items") or []
    except (json.JSONDecodeError, AttributeError) as e:
        raise ToolError(ToolErrorClass.TRANSIENT, f"metrics API returned bad JSON: {e}") from e
    usage: dict[str, float] = {}
    for item in items:
        name = r.meta(item).get("name")
        if name not in pod_names:
            continue
        mibs = [
            quantity_mib((c.get("usage") or {}).get("memory")) for c in item.get("containers") or []
        ]
        known = [v for v in mibs if v is not None]
        if known:
            usage[name] = round(sum(known), 2)
    return usage


async def memory_output(
    kubectl: Kubectl, args: GetMetricsArgs, dep: Obj, pods: list[Obj], now: datetime
) -> ToolOutput:
    """``get_metrics(memory_usage_mb)``: the mean MiB over the deployment's sampled pods, as
    in the sim, plus the per-pod values. Pods without a sample are listed, not hidden: an
    OOMKilled pod that restarts faster than metrics-server samples (15s) never gets one."""
    head = f"memory_usage_mb for deployment {args.ns}/{args.name}"
    empty: dict[str, Any] = {"metric": args.metric, "points": [], "latest": None}
    names = sorted(r.meta(p)["name"] for p in pods)
    try:
        usage = await pod_memory(kubectl, args.ns, r.selector(dep), set(names))
    except MetricsUnavailable as e:
        text = (f"{head} is not available: {e}. Use list_pods (LAST TERMINATION shows "
                "OOMKilled) and get_deployment (memory limits) instead.")  # fmt: skip
        return ToolOutput(text=text, structured=empty)
    unsampled = [n for n in names if n not in usage]
    rows = [["POD", "MEMORY_MB"]] + [[n, f"{usage[n]:g}" if n in usage else "no sample"]
                                     for n in names]  # fmt: skip
    if not usage:
        text = (f"{head}: no samples yet (metrics-server samples every 15s; a pod that "
                "crashes sooner never has one; list_pods shows restarts and "
                "OOMKilled)")  # fmt: skip
        if names:
            text += "\n\n" + r.table(rows)
        return ToolOutput(text=text, structured={**empty, "pods": {}, "unsampled": unsampled})
    mean = round(sum(usage.values()) / len(usage), 2)
    note = f"metrics-server, mean over {len(usage)} sampled pod(s), current value"
    text, structured = r.render_metric(args.metric, args.ns, args.name, [(now, mean)], note)
    structured["pods"] = dict(sorted(usage.items()))
    structured["unsampled"] = unsampled
    text += "\n\n" + r.table(rows)
    if unsampled:
        text += ("\n(no sample: crash-looping faster than the 15s sample, or too new; "
                 "list_pods shows restarts and OOMKilled)")  # fmt: skip
    return ToolOutput(text=text, structured=structured)
