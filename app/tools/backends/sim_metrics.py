"""SimCluster metrics and periodic background noise, sampled every 15 simulated seconds.

Series per deployment: ``restart_count`` (cumulative), ``ready_replicas``,
``memory_usage_mb`` (mean over running pods) and ``error_rate`` (fraction of failed requests).
The ``worker`` deployment is a distractor: noisy probe-timeout warnings and a higher baseline
error rate, but it is healthy.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.tools.backends.sim_model import (
    BASE_RSS_MI,
    METRIC_KEEP,
    outcome,
    parse_mi,
)

if TYPE_CHECKING:
    from app.tools.backends.sim_model import World

METRICS = ("restart_count", "ready_replicas", "memory_usage_mb", "error_rate")


def current_value(world: World, dep_name: str, metric: str) -> float:
    dep = world.deployments[dep_name]
    if metric == "restart_count":
        return float(sum(r.restarts_total for r in dep.replica_sets))
    if metric == "ready_replicas":
        return float(world.ready_count(dep_name))
    if metric == "memory_usage_mb":
        values = []
        for pod in world.pods_of(dep_name):
            if pod.phase != "Running":
                continue
            tpl = world.template_of(pod)
            limit = parse_mi(tpl.memory_limit)
            kind = outcome(world, dep_name, tpl)
            if kind == "oom":
                values.append(limit - 2 - world.rng.random() * 6)
            else:
                alloc = int(tpl.env_dict().get("ALLOC_MB", "0") or 0)
                values.append(BASE_RSS_MI.get(dep_name, 32) + alloc + world.rng.random() * 6)
        return round(sum(values) / len(values), 1) if values else 0.0
    if metric == "error_rate":
        if dep_name == "redis":
            return 0.0
        if dep_name == "worker":
            return round(0.02 + world.rng.random() * 0.03, 4)
        if world.ready_count(dep_name) == 0 or not world.redis_ready():
            return 1.0
        return round(0.002 + world.rng.random() * 0.006, 4)
    raise ValueError(f"unknown metric {metric!r}")


def sample(world: World) -> None:
    for name in world.deployments:
        for metric in METRICS:
            series = world.metrics.setdefault((name, metric), [])
            series.append((world.t, current_value(world, name, metric)))
            del series[:-METRIC_KEEP]
    _worker_noise(world)


def _worker_noise(world: World) -> None:
    if int(world.t) % 120 != 0 or "worker" not in world.deployments:
        return
    pods = world.pods_of("worker")
    if not pods:
        return
    pod = pods[int(world.t // 120) % len(pods)]
    world.event(
        "Warning",
        "Unhealthy",
        f"pod/{pod.name}",
        'Readiness probe failed: Get "http://10.244.2.31:8081/ready": context deadline '
        "exceeded (Client.Timeout exceeded while awaiting headers)",
    )


def window_average(world: World, dep_name: str, metric: str, window_s: float) -> float:
    points = [v for t, v in world.metrics.get((dep_name, metric), []) if t >= world.t - window_s]
    if not points:
        return current_value(world, dep_name, metric)
    return sum(points) / len(points)
