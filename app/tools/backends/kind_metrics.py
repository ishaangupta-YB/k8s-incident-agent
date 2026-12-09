"""``error_rate`` on kind, read from access logs (there is no metrics-server or Prometheus).

The demo app logs one line per request, ``<UTC time> LEVEL GET <path> <status> <ms>ms``
(``kind/demo-app/server.py``); loadgen logs ``error`` in place of a status when a request
fails to connect. Probe paths are skipped. Only ready pods are read, at most
``MAX_LOG_PODS``. A deployment that wants replicas and has no ready pod serves nothing, so
its error rate is 1.0, as in the SimCluster.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta
from typing import Any

from app.contracts.tools import ToolError, ToolErrorClass
from app.tools.backends import kind_render as r
from app.tools.backends.kubectl import Kubectl

Obj = dict[str, Any]

METRIC_WINDOW_S = 600
METRIC_BUCKET_S = 60
MAX_LOG_PODS = 6
ACCESS = re.compile(r"^(\S+)\s+\w+\s+GET (\S+) (\d{3}|error)\b")
PROBES = ("/healthz", "/livez", "/readyz")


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
