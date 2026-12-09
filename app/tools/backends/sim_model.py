"""SimCluster state and dynamics: templates, replica sets, pods, kubelet and controllers.

Simulated time only (seconds from :data:`SIM_EPOCH`), advanced one-second tick at a time by
:meth:`World.advance`. Never reads the wall clock. Deterministic for a given seed: every random
choice comes from ``World.rng``, which is seeded once.

What a container does is decided by :func:`outcome` from its template and the cluster:

- image not in the registry -> ``image_pull`` (ImagePullBackOff, never starts)
- api without ``REDIS_URL`` -> ``config`` (exit 1 after start, CrashLoopBackOff)
- ``ALLOC_MB`` + base RSS above the memory limit -> ``oom`` (OOMKilled, CrashLoopBackOff)
- api while no redis pod is ready -> ``dep_down`` (not ready; liveness kills it every 30 s)
- otherwise ``ok``

Rolling updates use max surge 1 and max unavailable 1, close to the Kubernetes deployment
controller: a new revision that never becomes ready leaves the rollout stuck with old pods
still serving. ``rollout restart`` is a template change (``restartedAt``), so it creates a new
revision with the same (bad) spec.
"""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Literal

from app.clock import to_iso

SIM_EPOCH = datetime(2026, 12, 9, 9, 30, 0, tzinfo=UTC)
HASH_ALPHABET = "bcdfghjklmnpqrstvwxz2456789"
IDEM_ANNOTATION = "incident-agent.dev/idem-key"
RESTARTED_AT = "kubectl.kubernetes.io/restartedAt"

KNOWN_IMAGES = frozenset(
    {
        "registry.local/demo-api:1.4.2",
        "registry.local/demo-api:1.4.3",
        "registry.local/demo-api:2.0.0",
        "registry.local/demo-worker:3.1.0",
        "redis:7.2-alpine",
    }
)
BASE_RSS_MI = {"api": 48, "redis": 12, "worker": 90}
MAX_SURGE = 1
MAX_UNAVAILABLE = 1
CREATE_S = 2  # ContainerCreating
READY_AFTER_S = 3  # readiness probe passes this long after start
OOM_AFTER_S = 2
CONFIG_EXIT_AFTER_S = 1
LIVENESS_KILL_S = 30
OOM_EVICT_RESTARTS = 5  # a pod OOMKilled this often is evicted and replaced
METRIC_EVERY_S = 15
METRIC_KEEP = 80

Outcome = Literal["ok", "oom", "config", "dep_down", "image_pull"]


def iso(t: float) -> str:
    return to_iso(SIM_EPOCH + timedelta(seconds=t))


def parse_mi(quantity: str) -> int:
    if quantity.endswith("Gi"):
        return int(quantity[:-2]) * 1024
    if quantity.endswith("Mi"):
        return int(quantity[:-2])
    raise ValueError(f"unsupported quantity {quantity!r}")


@dataclass(frozen=True)
class Template:
    image: str
    env: tuple[tuple[str, str], ...]
    memory_limit: str
    annotations: tuple[tuple[str, str], ...] = ()

    def env_dict(self) -> dict[str, str]:
        return dict(self.env)

    def with_env(self, **changes: str | None) -> Template:
        env = dict(self.env)
        for k, v in changes.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
        return replace(self, env=tuple(env.items()))

    def with_annotation(self, key: str, value: str) -> Template:
        ann = dict(self.annotations)
        ann[key] = value
        return replace(self, annotations=tuple(sorted(ann.items())))

    def pod_hash(self, seed: int) -> str:
        digest = hashlib.sha256(f"{seed}|{self!r}".encode()).digest()
        return "".join(HASH_ALPHABET[b % len(HASH_ALPHABET)] for b in digest[:9])


@dataclass
class ReplicaSet:
    name: str
    hash: str
    template: Template
    revision: int
    created_at: float
    change_cause: str
    replicas: int = 0
    restarts_total: int = 0
    """Cumulative container restarts of every pod this RS ever had (verify reads this)."""


@dataclass
class Pod:
    name: str
    deployment: str
    rs_name: str
    created_at: float
    phase: Literal["Pending", "Running", "Waiting"] = "Pending"
    reason: str = "ContainerCreating"
    ready: bool = False
    restarts: int = 0
    started_at: float | None = None
    next_at: float = 0.0
    unhealthy_since: float | None = None
    last_term: tuple[str, int, float, float] | None = None
    """(reason, exit code, container start, finished) of the last terminated container."""


@dataclass
class Deployment:
    name: str
    namespace: str
    container: str
    replicas: int
    created_at: float
    replica_sets: list[ReplicaSet] = field(default_factory=list)
    current: str = ""
    generation: int = 1
    annotations: dict[str, str] = field(default_factory=dict)
    applied: dict[str, tuple[str, dict]] = field(default_factory=dict)
    """idem key -> (output text, structured) of mutations already applied (idempotency)."""

    def rs(self, name: str) -> ReplicaSet:
        return next(r for r in self.replica_sets if r.name == name)

    def current_rs(self) -> ReplicaSet:
        return self.rs(self.current)

    @property
    def revision(self) -> int:
        return self.current_rs().revision

    def by_revision(self, revision: int) -> ReplicaSet | None:
        return next((r for r in self.replica_sets if r.revision == revision), None)

    def previous_revision(self) -> int | None:
        older = [r.revision for r in self.replica_sets if r.revision < self.revision]
        return max(older) if older else None


@dataclass
class SimEvent:
    type: str
    reason: str
    obj: str
    message: str
    first: float
    last: float
    count: int = 1


class World:
    """All mutable sim state plus the tick function."""

    def __init__(self, seed: int, t: float = 0.0) -> None:
        self.seed = seed
        self.rng = random.Random(seed)
        self.t = t
        self._frac = 0.0
        self.namespaces = ("default", "demo", "kube-system", "monitoring", "prod")
        self.deployments: dict[str, Deployment] = {}
        self.pods: dict[str, Pod] = {}
        self.gone: dict[str, float] = {}
        self.events: dict[tuple[str, str, str], SimEvent] = {}
        self.metrics: dict[tuple[str, str], list[tuple[float, float]]] = {}
        self.log_injection = False

    # -- construction ---------------------------------------------------------------------

    def add_deployment(
        self,
        name: str,
        template: Template,
        replicas: int,
        *,
        created_at: float,
        change_cause: str = "initial",
        restarts: tuple[int, ...] = (),
    ) -> Deployment:
        dep = Deployment(
            name=name, namespace="demo", container=name, replicas=replicas, created_at=created_at
        )
        h = template.pod_hash(self.seed)
        rs = ReplicaSet(f"{name}-{h}", h, template, 1, created_at, change_cause, replicas)
        dep.replica_sets.append(rs)
        dep.current = rs.name
        self.deployments[name] = dep
        for i in range(replicas):
            pod = self._new_pod(dep, rs, created_at)
            pod.phase, pod.reason, pod.ready = "Running", "Running", True
            pod.started_at = created_at
            pod.restarts = restarts[i] if i < len(restarts) else 0
            rs.restarts_total += pod.restarts
        return dep

    def _new_pod(self, dep: Deployment, rs: ReplicaSet, t: float) -> Pod:
        while True:
            suffix = "".join(self.rng.choice(HASH_ALPHABET) for _ in range(5))
            name = f"{rs.name}-{suffix}"
            if name not in self.pods and name not in self.gone:
                break
        pod = Pod(name=name, deployment=dep.name, rs_name=rs.name, created_at=t)
        pod.next_at = t + CREATE_S
        self.pods[name] = pod
        return pod

    # -- queries --------------------------------------------------------------------------

    def pods_of(self, dep: str, rs_name: str | None = None) -> list[Pod]:
        return [
            p
            for p in self.pods.values()
            if p.deployment == dep and (rs_name is None or p.rs_name == rs_name)
        ]

    def ready_count(self, dep: str, rs_name: str | None = None) -> int:
        return sum(1 for p in self.pods_of(dep, rs_name) if p.ready)

    def redis_ready(self) -> bool:
        return self.ready_count("redis") > 0

    def template_of(self, pod: Pod) -> Template:
        return self.deployments[pod.deployment].rs(pod.rs_name).template

    def outcome(self, pod: Pod) -> Outcome:
        return outcome(self, pod.deployment, self.template_of(pod))

    def event(self, type_: str, reason: str, obj: str, message: str) -> None:
        key = (obj, reason, message)
        ev = self.events.get(key)
        if ev is None:
            self.events[key] = SimEvent(type_, reason, obj, message, self.t, self.t)
        else:
            ev.last = self.t
            ev.count += 1

    # -- time -----------------------------------------------------------------------------

    def advance(self, seconds: float) -> None:
        self._frac += max(0.0, seconds)
        whole = int(self._frac)
        self._frac -= whole
        for _ in range(whole):
            self.t += 1
            self.tick()

    def tick(self) -> None:
        from app.tools.backends.sim_kubelet import kubelet

        for pod in list(self.pods.values()):
            kubelet(self, pod)
        for dep in self.deployments.values():
            self._deployment_controller(dep)
            self._replicaset_controller(dep)
        if int(self.t) % METRIC_EVERY_S == 0:
            from app.tools.backends.sim_metrics import sample

            sample(self)

    def delete_pod(self, name: str) -> None:
        pod = self.pods.pop(name, None)
        if pod is not None:
            self.gone[name] = self.t
            self.event("Normal", "Killing", f"pod/{name}", "Stopping container")

    # -- controllers ----------------------------------------------------------------------

    def _deployment_controller(self, dep: Deployment) -> None:
        new = dep.current_rs()
        olds = [r for r in dep.replica_sets if r is not new and r.replicas > 0]
        want = dep.replicas
        before = {r.name: r.replicas for r in dep.replica_sets}
        if not olds:
            new.replicas = want
        else:
            total = sum(r.replicas for r in dep.replica_sets)
            if new.replicas < want:
                new.replicas += max(0, min(want - new.replicas, want + MAX_SURGE - total))
            new.replicas = min(new.replicas, want)
            min_available = max(0, want - MAX_UNAVAILABLE)
            all_pods = len(self.pods_of(dep.name))
            new_unavailable = new.replicas - self.ready_count(dep.name, new.name)
            max_down = all_pods - min_available - new_unavailable
            for rs in sorted(olds, key=lambda r: r.created_at):
                if max_down <= 0:
                    break
                unhealthy = rs.replicas - self.ready_count(dep.name, rs.name)
                cut = max(0, min(max_down, unhealthy))
                rs.replicas -= cut
                max_down -= cut
            can = self.ready_count(dep.name) - min_available
            for rs in sorted(olds, key=lambda r: r.created_at):
                if can <= 0:
                    break
                cut = min(rs.replicas, can, self.ready_count(dep.name, rs.name))
                rs.replicas -= cut
                can -= cut
        for rs in dep.replica_sets:
            if rs.replicas != before[rs.name]:
                verb = "up" if rs.replicas > before[rs.name] else "down"
                self.event(
                    "Normal",
                    "ScalingReplicaSet",
                    f"deployment/{dep.name}",
                    f"Scaled {verb} replica set {rs.name} to {rs.replicas}",
                )

    def _replicaset_controller(self, dep: Deployment) -> None:
        for rs in dep.replica_sets:
            pods = self.pods_of(dep.name, rs.name)
            for _ in range(rs.replicas - len(pods)):
                pod = self._new_pod(dep, rs, self.t)
                self.event(
                    "Normal",
                    "Scheduled",
                    f"pod/{pod.name}",
                    f"Successfully assigned demo/{pod.name} to kind-worker",
                )
            if len(pods) > rs.replicas:
                rank = {"Pending": 0, "Waiting": 1, "Running": 2}
                victims = sorted(
                    pods, key=lambda p: (p.ready, rank[p.phase], -p.restarts, -p.created_at)
                )
                for pod in victims[: len(pods) - rs.replicas]:
                    self.delete_pod(pod.name)

    # -- spec changes ---------------------------------------------------------------------

    def set_template(self, dep: Deployment, template: Template, change_cause: str) -> int:
        """Apply a pod template. Reuses an RS with the same template (renumbered to the next
        revision, as ``rollout undo`` does) or creates one. Returns the new revision."""
        h = template.pod_hash(self.seed)
        top = max(r.revision for r in dep.replica_sets)
        existing = next((r for r in dep.replica_sets if r.hash == h), None)
        if existing is not None and existing.name == dep.current:
            return existing.revision
        if existing is None:
            existing = ReplicaSet(f"{dep.name}-{h}", h, template, top + 1, self.t, change_cause)
            dep.replica_sets.append(existing)
        else:
            existing.revision = top + 1
        dep.current = existing.name
        dep.generation += 1
        return existing.revision


def outcome(world: World, deployment: str, template: Template) -> Outcome:
    if template.image not in KNOWN_IMAGES:
        return "image_pull"
    env = template.env_dict()
    if deployment == "api" and "REDIS_URL" not in env:
        return "config"
    alloc = int(env.get("ALLOC_MB", "0") or 0)
    if alloc + BASE_RSS_MI.get(deployment, 32) > parse_mi(template.memory_limit):
        return "oom"
    if deployment == "api" and not world.redis_ready():
        return "dep_down"
    return "ok"
