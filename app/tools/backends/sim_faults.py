"""SimCluster initial world and faults (SCOPE section 14).

Each fault changes the world the way the matching chaos script changes kind, lets simulated
time run so the symptoms develop, and returns the alert it raises. ``log_injection`` and
``flaky_tools`` are toggles that raise no alert by themselves.
"""

from __future__ import annotations

from app.contracts.common import Alert, TargetRef
from app.contracts.tools import FaultName
from app.tools.backends.sim_model import Template, World, iso

WARMUP_S = 600
SYMPTOM_S = 300
REDIS_URL = "redis://redis:6379/0"

API_V1 = Template(
    image="registry.local/demo-api:1.4.2",
    env=(("REDIS_URL", REDIS_URL), ("LOG_LEVEL", "info")),
    memory_limit="128Mi",
)
REDIS = Template(image="redis:7.2-alpine", env=(), memory_limit="256Mi")
WORKER = Template(
    image="registry.local/demo-worker:3.1.0", env=(("QUEUE", "jobs"),), memory_limit="256Mi"
)


def build_world(seed: int, t: float = 0.0) -> World:
    """Healthy cluster: api (3), redis (1) and the distractor worker (2) in ``demo``."""
    world = World(seed, t)
    day = 26 * 3600
    world.add_deployment("redis", REDIS, 1, created_at=t - day - 600)
    world.add_deployment("api", API_V1, 3, created_at=t - day)
    world.add_deployment("worker", WORKER, 2, created_at=t - 5 * 3600, restarts=(2, 0))
    world.advance(WARMUP_S)
    return world


def _alert(world: World, name: str, summary: str, severity: str, fault_at: float) -> Alert:
    api = TargetRef(namespace="demo", name="api")
    return Alert(
        name=name,
        namespace="demo",
        target=api,
        severity=severity,
        summary=summary,
        labels={
            "alertname": name,
            "namespace": "demo",
            "deployment": "api",
            "severity": severity,
        },
        annotations={"runbook": f"https://runbooks.local/k8s/{name.lower()}"},
        starts_at=iso(fault_at + 60),
        source="sim",
    )


def inject(world: World, fault: FaultName) -> Alert | None:
    at = world.t
    api = world.deployments["api"]
    if fault is FaultName.LOG_INJECTION:
        world.log_injection = True
        return None
    if fault is FaultName.FLAKY_TOOLS:
        return None  # handled by SimCluster (it owns the flaky RNG)
    if fault is FaultName.BAD_DEPLOY_OOM:
        tpl = api.current_rs().template
        bad = Template(
            image="registry.local/demo-api:2.0.0", env=tpl.env, memory_limit=tpl.memory_limit
        )
        world.set_template(api, bad.with_env(ALLOC_MB="256"), "image 2.0.0, env ALLOC_MB=256")
        world.advance(SYMPTOM_S)
        restarts = sum(p.restarts for p in world.pods_of("api"))
        return _alert(
            world,
            "KubePodCrashLooping",
            f"Pods of deployment demo/api are crash looping ({restarts} restarts in 5 minutes)",
            "critical",
            at,
        )
    if fault is FaultName.BAD_CONFIG:
        tpl = api.current_rs().template
        world.set_template(
            api,
            Template("registry.local/demo-api:1.4.3", tpl.env, tpl.memory_limit),
            "image 1.4.3 (patch release)",
        )
        world.advance(120)
        world.set_template(
            api,
            Template("registry.local/demo-api:1.4.3", tpl.env, tpl.memory_limit).with_env(
                REDIS_URL=None
            ),
            "config cleanup: drop unused env",
        )
        world.advance(SYMPTOM_S)
        return _alert(
            world,
            "KubePodCrashLooping",
            "Pods of deployment demo/api are crash looping after a config change",
            "critical",
            at,
        )
    if fault is FaultName.REDIS_ZERO:
        redis = world.deployments["redis"]
        redis.replicas = 0
        redis.generation += 1
        world.advance(SYMPTOM_S)
        ready = world.ready_count("api")
        return _alert(
            world,
            "KubeDeploymentReplicasMismatch",
            f"Deployment demo/api has {ready} of {api.replicas} replicas available",
            "critical",
            at,
        )
    if fault is FaultName.IMAGE_PULL:
        tpl = api.current_rs().template
        world.set_template(
            api,
            Template("registry.local/demo-api:2.1.0", tpl.env, tpl.memory_limit),
            "image 2.1.0",
        )
        world.advance(SYMPTOM_S)
        return _alert(
            world,
            "KubeDeploymentRolloutStuck",
            "Rollout of deployment demo/api is stuck: new pods are not becoming ready",
            "warning",
            at,
        )
    raise ValueError(f"unknown fault {fault!r}")
