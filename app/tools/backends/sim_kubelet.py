"""SimCluster kubelet: one pod per tick through Pending, Running and Waiting.

Pulls images, starts containers, applies the container outcome (OOM, config exit, failed
probes against a missing dependency) and the CrashLoopBackOff back-off (10 s doubling, capped
at 300 s). A pod OOMKilled ``OOM_EVICT_RESTARTS`` times is evicted and its ReplicaSet
replaces it, which is how a pod name goes stale mid-investigation (E9).
"""

from __future__ import annotations

from app.tools.backends.sim_model import (
    CONFIG_EXIT_AFTER_S,
    LIVENESS_KILL_S,
    OOM_AFTER_S,
    OOM_EVICT_RESTARTS,
    READY_AFTER_S,
    Pod,
    World,
)


def kubelet(world: World, pod: Pod) -> None:
    t = world.t
    obj = f"pod/{pod.name}"
    container = world.deployments[pod.deployment].container
    image = world.template_of(pod).image
    if pod.phase == "Pending" and t >= pod.next_at:
        if world.outcome(pod) == "image_pull":
            _pull_failed(world, pod, obj, image)
        else:
            world.event("Normal", "Pulled", obj, f'Container image "{image}" already present')
            _start(world, pod, obj, container)
    elif pod.phase == "Waiting" and t >= pod.next_at:
        if pod.reason == "ImagePullBackOff":
            _pull_failed(world, pod, obj, image)
        else:
            _start(world, pod, obj, container)
    elif pod.phase == "Running":
        _running(world, pod, obj, container)


def _pull_failed(world: World, pod: Pod, obj: str, image: str) -> None:
    world.event("Normal", "Pulling", obj, f'Pulling image "{image}"')
    world.event(
        "Warning",
        "Failed",
        obj,
        f'Failed to pull image "{image}": rpc error: code = NotFound desc = {image}: not found',
    )
    world.event("Warning", "Failed", obj, "Error: ImagePullBackOff")
    pod.phase, pod.reason = "Waiting", "ImagePullBackOff"
    pod.next_at = world.t + 30


def _start(world: World, pod: Pod, obj: str, container: str) -> None:
    if pod.restarts == 0 and pod.started_at is None:
        world.event("Normal", "Created", obj, f"Created container {container}")
    world.event("Normal", "Started", obj, f"Started container {container}")
    pod.phase, pod.reason, pod.ready = "Running", "Running", False
    pod.started_at = world.t
    pod.unhealthy_since = None


def _running(world: World, pod: Pod, obj: str, container: str) -> None:
    t, started = world.t, pod.started_at or world.t
    kind = world.outcome(pod)
    if kind == "oom" and t >= started + OOM_AFTER_S:
        world.event(
            "Warning",
            "OOMKilling",
            obj,
            "Memory cgroup out of memory: Killed process 1 (python) total-vm:412MB",
        )
        _terminate(world, pod, obj, container, "OOMKilled", 137)
    elif kind == "config" and t >= started + CONFIG_EXIT_AFTER_S:
        _terminate(world, pod, obj, container, "Error", 1)
    elif kind == "dep_down":
        if pod.ready or pod.unhealthy_since is None:
            pod.ready = False
            pod.unhealthy_since = t
        if int(t - started) % 10 == 0:  # probe period 10 s
            world.event(
                "Warning",
                "Unhealthy",
                obj,
                "Readiness probe failed: HTTP probe failed with statuscode: 503",
            )
        if t - pod.unhealthy_since >= LIVENESS_KILL_S:
            world.event(
                "Warning",
                "Unhealthy",
                obj,
                "Liveness probe failed: HTTP probe failed with statuscode: 503",
            )
            world.event(
                "Normal",
                "Killing",
                obj,
                f"Container {container} failed liveness probe, will be restarted",
            )
            _terminate(world, pod, obj, container, "Error", 137)
    elif kind == "ok":
        pod.unhealthy_since = None
        if not pod.ready and t >= started + READY_AFTER_S:
            pod.ready = True


def _terminate(world: World, pod: Pod, obj: str, container: str, reason: str, code: int) -> None:
    dep = world.deployments[pod.deployment]
    pod.last_term = (reason, code, pod.started_at or world.t, world.t)
    pod.restarts += 1
    dep.rs(pod.rs_name).restarts_total += 1
    pod.ready = False
    backoff = min(300, 10 * 2 ** (pod.restarts - 1))
    pod.phase, pod.reason, pod.next_at = "Waiting", "CrashLoopBackOff", world.t + backoff
    world.event(
        "Warning",
        "BackOff",
        obj,
        f"Back-off restarting failed container {container} in pod {pod.name}_demo",
    )
    if reason == "OOMKilled" and pod.restarts >= OOM_EVICT_RESTARTS:
        world.event(
            "Warning",
            "Evicted",
            obj,
            "The node was low on resource: memory. Container "
            f"{container} was using 131040Ki, request is 0.",
        )
        world.delete_pod(pod.name)
