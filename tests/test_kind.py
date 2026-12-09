"""KindBackend against a fake kubectl serving JSON captured from a live kind cluster in the
bad-deploy state: api revision 2 (image 2.0.0, ALLOC_MB=256) OOMKilled and crash looping,
two revision 1 pods still serving."""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest

from app.agent.actions import landed
from app.contracts.common import TargetRef
from app.contracts.events import MutationRecord
from app.contracts.tools import (
    ClusterBackend,
    ErrorRateBelow,
    GetDeploymentArgs,
    GetEventsArgs,
    GetLogsArgs,
    GetMetricsArgs,
    ListPodsArgs,
    PodsReady,
    RestartDeploymentArgs,
    RestartsStableFor,
    RolloutHistoryArgs,
    RolloutUndoArgs,
    ScaleArgs,
    SetMemoryLimitArgs,
    ToolError,
    ToolErrorClass,
    ToolName,
)
from app.tools.backends.kind import KindBackend
from app.tools.backends.sim_model import IDEM_ANNOTATION, RESTARTED_AT
from tests.fakes.kubectl import FakeKubectl

NOW = datetime(2026, 12, 9, 13, 20, tzinfo=UTC)
API = TargetRef(namespace="demo", name="api")
BAD = ("api-6569bfcbc-hggft", "api-6569bfcbc-pkt4j")
GOOD = ("api-65d8b559cc-lzc6j", "api-65d8b559cc-nvmbf")


@pytest.fixture
def fake() -> FakeKubectl:
    return FakeKubectl()


@pytest.fixture
def kind(fake: FakeKubectl) -> KindBackend:
    return KindBackend(".kube/agent.kubeconfig", kubectl=fake.client(), clock=lambda: NOW)


def access(*codes: str, minute: int = 19) -> str:
    lines = ["2026-12-09T13:15:00.000Z INFO  demo-api 1.4.2 starting pid=1"]
    for i, code in enumerate(codes):
        at = f"2026-12-09T13:{minute:02d}:{30 + i:02d}"
        lines.append(f"{at}.000Z INFO  GET /api/items {code} 2ms")
        lines.append(f"{at}.500Z INFO  GET /healthz 503 1ms")
    return "\n".join(lines) + "\n"


def test_implements_the_cluster_backend_protocol(kind: KindBackend) -> None:
    assert isinstance(kind, ClusterBackend)
    assert kind.name == "kind"


# -- reads ----------------------------------------------------------------------------------


async def test_list_pods_shows_oomkilled_crash_loop_and_revisions(kind: KindBackend) -> None:
    out = await kind.list_pods(ListPodsArgs(ns="demo"))
    assert out.text.splitlines()[0].split() == [
        "NAME", "READY", "STATUS", "RESTARTS", "AGE", "REVISION", "LAST", "TERMINATION",
    ]  # fmt: skip
    bad = next(line for line in out.text.splitlines() if line.startswith(BAD[0]))
    assert "0/1" in bad and "CrashLoopBackOff" in bad and "OOMKilled (137)" in bad
    pods = {p["name"]: p for p in out.structured["pods"]}
    assert pods[BAD[0]]["revision"] == 2 and pods[BAD[0]]["deployment"] == "api"
    assert pods[GOOD[0]] | {"restarts": 0} == pods[GOOD[0]]
    assert pods[GOOD[0]]["ready"] and pods[GOOD[0]]["revision"] == 1


async def test_list_pods_passes_the_selector_as_one_flag_value(
    kind: KindBackend, fake: FakeKubectl
) -> None:
    out = await kind.list_pods(ListPodsArgs(ns="demo", selector="app=redis"))
    assert [p["deployment"] for p in out.structured["pods"]] == ["redis"]
    assert "--selector=app=redis" in fake.calls[0]


async def test_list_pods_in_an_empty_namespace(kind: KindBackend) -> None:
    out = await kind.list_pods(ListPodsArgs(ns="other"))
    assert out.text == "No resources found in other namespace."


async def test_get_deployment_describes_like_the_sim(kind: KindBackend) -> None:
    out = await kind.get_deployment(GetDeploymentArgs(ns="demo", name="api"))
    assert "Image:      registry.local/demo-api:2.0.0" in out.text
    assert "ALLOC_MB:  256" in out.text and "memory:   128Mi" in out.text
    assert "last-applied-configuration" not in out.text
    assert "Progressing" in out.text and "NewReplicaSet:          api-6569bfcbc" in out.text
    assert out.structured == {
        "revision": 2, "generation": 2, "observed_generation": 2, "replicas": 3,
        "ready_replicas": 2, "updated_replicas": 2, "image": "registry.local/demo-api:2.0.0",
        "memory_limits": {"api": "128Mi"}, "last_idem_key": None,
    }  # fmt: skip


async def test_get_deployment_not_found(kind: KindBackend) -> None:
    with pytest.raises(ToolError) as e:
        await kind.get_deployment(GetDeploymentArgs(ns="demo", name="nope"))
    assert e.value.error_class is ToolErrorClass.NOT_FOUND


async def test_get_events_filters_by_owner_name(kind: KindBackend) -> None:
    out = await kind.get_events(GetEventsArgs(ns="demo", name="api"))
    objects = [line.split()[3] for line in out.text.splitlines()[1:]]
    assert objects and all(o.split("/")[1].startswith("api") for o in objects)
    assert "BackOff" in out.text
    assert out.structured["warnings"] > 0


async def test_get_events_drops_events_older_than_an_hour(fake: FakeKubectl) -> None:
    later = KindBackend(
        "k", kubectl=fake.client(), clock=lambda: datetime(2026, 12, 9, 16, tzinfo=UTC)
    )
    out = await later.get_events(GetEventsArgs(ns="demo"))
    assert out.text == "No resources found in demo namespace."


async def test_rollout_history(kind: KindBackend) -> None:
    out = await kind.rollout_history(RolloutHistoryArgs(ns="demo", name="api"))
    assert "image 2.0.0, env ALLOC_MB=256" in out.text and "initial deploy 1.4.2" in out.text
    assert out.structured == {"current_revision": 2, "revisions": [1, 2]}


async def test_get_logs_flags_and_pod_gone(kind: KindBackend, fake: FakeKubectl) -> None:
    fake.logs[BAD[0]] = "line 1\nline 2\n"
    out = await kind.get_logs(
        GetLogsArgs(ns="demo", pod=BAD[0], tail=50, previous=True, container="api")
    )
    assert out.text == "line 1\nline 2"
    assert fake.calls[-1][3:] == [
        "logs", BAD[0], "--namespace=demo", "--tail=50", "--previous", "--container=api",
    ]  # fmt: skip
    with pytest.raises(ToolError) as e:
        await kind.get_logs(GetLogsArgs(ns="demo", pod="api-gone-x"))
    assert e.value.error_class is ToolErrorClass.NOT_FOUND and e.value.retryable
    assert "re-list pods" in e.value.message


async def test_metrics_restart_count_and_ready_replicas(kind: KindBackend) -> None:
    restarts = await kind.get_metrics(GetMetricsArgs(ns="demo", name="api", metric="restart_count"))
    assert restarts.structured["latest"] > 0
    ready = await kind.get_metrics(GetMetricsArgs(ns="demo", name="api", metric="ready_replicas"))
    assert ready.structured["latest"] == 2.0


MEM = GetMetricsArgs(ns="demo", name="api", metric="memory_usage_mb")


async def test_memory_comes_from_metrics_server(kind: KindBackend, fake: FakeKubectl) -> None:
    out = await kind.get_metrics(MEM)
    # mean over the deployment's pods with a sample: (12704Ki + 13312Ki + 250Mi) / 3
    assert out.structured["latest"] == pytest.approx((12.40625 + 13.0 + 250.0) / 3, abs=0.01)
    assert out.structured["pods"] == {
        GOOD[0]: 12.41, GOOD[1]: 13.0, BAD[0]: 250.0,
    }  # fmt: skip
    assert re.search(rf"^{BAD[0]}\s+250$", out.text, re.M)
    # a crash-looping pod that restarts faster than the 15s sample has none: say so
    assert out.structured["unsampled"] == [BAD[1]]
    assert re.search(rf"^{BAD[1]}\s+no sample$", out.text, re.M)
    raw = [c for c in fake.calls if c[4].startswith("--raw=")]
    assert raw == [[
        "kubectl", "--kubeconfig=.kube/agent.kubeconfig", "--request-timeout=10s", "get",
        "--raw=/apis/metrics.k8s.io/v1beta1/namespaces/demo/pods?labelSelector=app%3Dapi",
    ]]  # fmt: skip


async def test_memory_ignores_pods_of_other_deployments(
    kind: KindBackend, fake: FakeKubectl
) -> None:
    assert fake.pod_metrics is not None
    stray = {**fake.pod_metrics[0], "metadata": {**fake.pod_metrics[0]["metadata"],
             "name": "api-copy-abc"}}  # fmt: skip
    fake.pod_metrics.append(stray)
    out = await kind.get_metrics(MEM)
    assert "api-copy-abc" not in out.structured["pods"]


async def test_memory_without_metrics_server_is_unavailable(
    kind: KindBackend, fake: FakeKubectl
) -> None:
    fake.pod_metrics = None
    out = await kind.get_metrics(MEM)
    assert "not available" in out.text and "metrics-server" in out.text
    assert out.structured["latest"] is None and out.structured["points"] == []


async def test_memory_refused_by_rbac_is_unavailable_with_a_hint(
    kind: KindBackend, fake: FakeKubectl
) -> None:
    fake.raw_error = (
        'Error from server (Forbidden): pods.metrics.k8s.io is forbidden: User "x" cannot '
        'list resource "pods" in API group "metrics.k8s.io" in the namespace "demo"'
    )
    out = await kind.get_metrics(MEM)
    assert "not available" in out.text and "make verify-rbac" in out.text
    assert out.structured["latest"] is None


async def test_memory_with_no_samples_yet(kind: KindBackend, fake: FakeKubectl) -> None:
    fake.pod_metrics = []
    out = await kind.get_metrics(MEM)
    assert "no samples yet" in out.text and out.structured["latest"] is None
    assert set(out.structured["unsampled"]) == {*GOOD, *BAD}


async def test_memory_metrics_api_down_is_transient(kind: KindBackend, fake: FakeKubectl) -> None:
    fake.raw_error = (
        "Error from server (ServiceUnavailable): the server is currently unable to handle "
        "the request"
    )
    with pytest.raises(ToolError) as e:
        await kind.get_metrics(MEM)
    assert e.value.error_class is ToolErrorClass.TRANSIENT and e.value.retryable


async def test_memory_on_a_missing_deployment(kind: KindBackend) -> None:
    with pytest.raises(ToolError) as e:
        await kind.get_metrics(GetMetricsArgs(ns="demo", name="nope", metric="memory_usage_mb"))
    assert e.value.error_class is ToolErrorClass.NOT_FOUND


async def test_error_rate_comes_from_access_logs_of_ready_pods(
    kind: KindBackend, fake: FakeKubectl
) -> None:
    fake.logs[GOOD[0]] = access("200", "200", "200", "503")
    fake.logs[GOOD[1]] = access("200", "500", "200", "200")
    out = await kind.get_metrics(GetMetricsArgs(ns="demo", name="api", metric="error_rate"))
    assert out.structured["latest"] == 0.25  # probe lines are not traffic
    logs = [c for c in fake.calls if c[3] == "logs"]
    assert {c[4] for c in logs} == set(GOOD)  # crash-looping pods serve nothing
    check = await kind.check(ErrorRateBelow(threshold=0.3, window_s=60), API)
    assert check.passed and check.observed["error_rate"] == 0.25
    assert check.observed["requests"] == 8


async def test_error_rate_is_one_when_no_pod_is_ready(kind: KindBackend, fake: FakeKubectl) -> None:
    for pod in fake.pods:
        for c in pod["status"].get("containerStatuses") or []:
            c["ready"] = False
    check = await kind.check(ErrorRateBelow(), API)
    assert not check.passed and check.observed["error_rate"] == 1.0


# -- mutations ------------------------------------------------------------------------------


async def test_rollout_undo_is_one_atomic_patch_with_the_idem_key(
    kind: KindBackend, fake: FakeKubectl
) -> None:
    out = await kind.rollout_undo(RolloutUndoArgs(ns="demo", name="api", to_revision=1), "k1")
    assert out.text == (
        "deployment.apps/api rolled back to the template of revision 1 (now revision 3)"
    )
    assert out.structured == {"from_revision": 2, "to_revision": 3, "template_of": 1}
    [ops] = fake.patches
    assert ops[0] == {"op": "test", "path": "/metadata/generation", "value": 2}
    tpl = next(o for o in ops if o["path"] == "/spec/template")["value"]
    assert "pod-template-hash" not in tpl["metadata"]["labels"]
    assert tpl["spec"]["containers"][0]["image"] == "registry.local/demo-api:1.4.2"
    dep = fake.deployments["api"]
    assert dep["metadata"]["annotations"][IDEM_ANNOTATION] == "k1"
    assert dep["metadata"]["annotations"]["kubernetes.io/change-cause"] == "initial deploy 1.4.2"
    assert all(
        e["name"] != "ALLOC_MB" for e in dep["spec"]["template"]["spec"]["containers"][0]["env"]
    )


async def test_a_repeated_idem_key_changes_nothing(kind: KindBackend, fake: FakeKubectl) -> None:
    await kind.rollout_undo(RolloutUndoArgs(ns="demo", name="api"), "k1")
    again = await kind.rollout_undo(RolloutUndoArgs(ns="demo", name="api"), "k1")
    assert again.structured["idempotent_replay"] is True
    assert len(fake.patches) == 1


async def test_rollout_undo_without_revision_picks_the_previous_one(kind: KindBackend) -> None:
    out = await kind.rollout_undo(RolloutUndoArgs(ns="demo", name="api"), "k1")
    assert out.structured["template_of"] == 1


async def test_rollout_undo_errors(kind: KindBackend, fake: FakeKubectl) -> None:
    with pytest.raises(ToolError, match="unable to find specified revision 7"):
        await kind.rollout_undo(RolloutUndoArgs(ns="demo", name="api", to_revision=7), "k1")
    fake.replicasets = [rs for rs in fake.replicasets if rs["metadata"]["name"] != "api-65d8b559cc"]
    with pytest.raises(ToolError, match="no previous revision"):
        await kind.rollout_undo(RolloutUndoArgs(ns="demo", name="api"), "k1")
    assert fake.patches == []


async def test_undo_to_the_current_template_is_skipped_but_stamped(
    kind: KindBackend, fake: FakeKubectl
) -> None:
    out = await kind.rollout_undo(RolloutUndoArgs(ns="demo", name="api", to_revision=2), "k1")
    assert "skipped rollback" in out.text
    assert all(o["path"] != "/spec/template" for o in fake.patches[0])
    assert fake.deployments["api"]["metadata"]["annotations"][IDEM_ANNOTATION] == "k1"


async def test_set_memory_limit(kind: KindBackend, fake: FakeKubectl) -> None:
    out = await kind.set_memory_limit(
        SetMemoryLimitArgs(ns="demo", name="api", container="api", value="256Mi"), "k2"
    )
    assert out.text == "deployment.apps/api container api memory limit 128Mi -> 256Mi (revision 3)"
    c = fake.deployments["api"]["spec"]["template"]["spec"]["containers"][0]
    assert c["resources"]["limits"]["memory"] == "256Mi"
    assert {"op": "test", "path": "/spec/template/spec/containers/0/name", "value": "api"} in (
        fake.patches[0]
    )
    with pytest.raises(ToolError) as e:
        await kind.set_memory_limit(
            SetMemoryLimitArgs(ns="demo", name="api", container="nope", value="256Mi"), "k3"
        )
    assert e.value.error_class is ToolErrorClass.PERMANENT and "containers: api" in e.value.message


async def test_set_memory_limit_adds_missing_limits(kind: KindBackend, fake: FakeKubectl) -> None:
    del fake.deployments["api"]["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]
    await kind.set_memory_limit(
        SetMemoryLimitArgs(ns="demo", name="api", container="api", value="256Mi"), "k2"
    )
    c = fake.deployments["api"]["spec"]["template"]["spec"]["containers"][0]
    assert c["resources"]["limits"] == {"memory": "256Mi"}


async def test_restart_and_scale(kind: KindBackend, fake: FakeKubectl) -> None:
    out = await kind.restart_deployment(RestartDeploymentArgs(ns="demo", name="api"), "k4")
    tpl = fake.deployments["api"]["spec"]["template"]["metadata"]
    assert tpl["annotations"][RESTARTED_AT] == "2026-12-09T13:20:00.000Z"
    assert out.structured["restarted_at"] == "2026-12-09T13:20:00.000Z"
    out = await kind.scale(ScaleArgs(ns="demo", name="api", replicas=5), "k5")
    assert out.text == "deployment.apps/api scaled 3 -> 5 replicas"
    assert fake.deployments["api"]["spec"]["replicas"] == 5
    assert fake.deployments["api"]["metadata"]["annotations"][IDEM_ANNOTATION] == "k5"


async def test_a_concurrent_spec_change_is_stale(kind: KindBackend, fake: FakeKubectl) -> None:
    real_exec = fake.exec

    async def bump_then_patch(argv: list[str], timeout_s: float):
        if argv[3] == "patch" and not fake.patches:
            fake.deployments["api"]["metadata"]["generation"] += 1  # someone else changed it
        return await real_exec(argv, timeout_s)

    kind.kubectl._exec = bump_then_patch
    with pytest.raises(ToolError) as e:
        await kind.scale(ScaleArgs(ns="demo", name="api", replicas=4), "k6")
    assert e.value.error_class is ToolErrorClass.STALE
    assert IDEM_ANNOTATION not in fake.deployments["api"]["metadata"]["annotations"]


# -- dry run ----------------------------------------------------------------------------------


async def test_dry_run_undo_uses_server_dry_run_and_resolves_the_revision(
    kind: KindBackend, fake: FakeKubectl
) -> None:
    before = fake.deployments["api"]
    dry = await kind.dry_run(ToolName.ROLLOUT_UNDO, RolloutUndoArgs(ns="demo", name="api"))
    assert any("--dry-run=server" in c for c in fake.calls)
    assert fake.deployments["api"] == before
    assert dry.resolved_args == {"ns": "demo", "name": "api", "to_revision": 1}
    assert "-    image: registry.local/demo-api:2.0.0" in dry.diff
    assert "+    image: registry.local/demo-api:1.4.2" in dry.diff
    assert "-    env ALLOC_MB=256" in dry.diff
    assert dry.diff.startswith("--- deployment/api revision 2\n+++ deployment/api revision 3")
    assert dry.blast_radius == "1 deployment (demo/api), 3 pods replaced"
    assert dry.targets == [API] and dry.pods_affected == 3 and dry.warnings == []


async def test_dry_run_flags_no_ops(kind: KindBackend) -> None:
    undo = await kind.dry_run(
        ToolName.ROLLOUT_UNDO, RolloutUndoArgs(ns="demo", name="api", to_revision=2)
    )
    assert undo.pods_affected == 0 and undo.warnings
    scale = await kind.dry_run(ToolName.SCALE, ScaleArgs(ns="demo", name="api", replicas=3))
    assert scale.pods_affected == 0 and scale.warnings == ["no-op: replica count unchanged"]


async def test_dry_run_memory_restart_and_scale(kind: KindBackend) -> None:
    mem = await kind.dry_run(
        ToolName.SET_MEMORY_LIMIT,
        SetMemoryLimitArgs(ns="demo", name="api", container="api", value="256Mi"),
    )
    assert "+    resources.limits.memory: 256Mi" in mem.diff
    restart = await kind.dry_run(
        ToolName.RESTART_DEPLOYMENT, RestartDeploymentArgs(ns="demo", name="api")
    )
    assert RESTARTED_AT in restart.diff and "ALLOC_MB=256" in restart.warnings[0]
    scale = await kind.dry_run(ToolName.SCALE, ScaleArgs(ns="demo", name="api", replicas=1))
    assert scale.diff == "-  replicas: 3\n+  replicas: 1"
    assert scale.blast_radius == "1 deployment (demo/api), 2 pods removed"


async def test_dry_run_rejects_a_read_tool(kind: KindBackend) -> None:
    with pytest.raises(ToolError):
        await kind.dry_run(ToolName.GET_DEPLOYMENT, GetDeploymentArgs(ns="demo", name="api"))


# -- snapshot, check ----------------------------------------------------------------------------


async def test_snapshot_target(kind: KindBackend) -> None:
    snap = await kind.snapshot_target(API)
    assert (snap.exists, snap.generation, snap.observed_generation, snap.revision) == (
        True,
        2,
        2,
        2,
    )
    assert snap.replicas == 3 and snap.ready_replicas == 2 and snap.restart_count > 0
    assert snap.image == "registry.local/demo-api:2.0.0"
    assert snap.memory_limits == {"api": "128Mi"} and snap.last_idem_key is None
    gone = await kind.snapshot_target(TargetRef(namespace="demo", name="nope"))
    assert gone.exists is False


async def test_reconcile_sees_a_landed_undo(kind: KindBackend) -> None:
    await kind.rollout_undo(RolloutUndoArgs(ns="demo", name="api", to_revision=1), "k1")
    snap = await kind.snapshot_target(API)
    snap = snap.model_copy(update={"revision": 3})  # the controller bumps it
    m = MutationRecord(
        tool_call_id="tc_1",
        tool="rollout_undo",
        args={"ns": "demo", "name": "api", "to_revision": 1},
        target=API,
        idem_key="k1",
        started_seq=1,
    )
    assert landed(snap, m)
    assert not landed(snap, m.model_copy(update={"idem_key": "other"}))


async def test_check_pods_ready_counts_only_the_current_revision(kind: KindBackend) -> None:
    res = await kind.check(PodsReady(), API)
    assert not res.passed
    assert res.observed["updated_ready"] == 0 and res.observed["ready_replicas"] == 2
    assert res.observed["last_termination_reason"] == "OOMKilled"
    assert (await kind.check(PodsReady(min_ready=1), API)).passed is False
    assert (await kind.check(RestartsStableFor(), API)).passed is False


async def test_check_passes_once_the_current_pods_are_ready(
    kind: KindBackend, fake: FakeKubectl
) -> None:
    fake.deployments["api"]["status"]["observedGeneration"] = 2
    for pod in fake.pods:
        if pod["metadata"]["name"] in BAD:
            pod["status"]["containerStatuses"][0]["ready"] = True
    fake.deployments["api"]["spec"]["replicas"] = 2
    res = await kind.check(PodsReady(), API)
    assert res.passed and res.message == "2/2 updated pods ready"


async def test_check_waits_for_the_controller(kind: KindBackend, fake: FakeKubectl) -> None:
    for pod in fake.pods:
        for c in pod["status"].get("containerStatuses") or []:
            c["ready"] = True
    fake.deployments["api"]["spec"]["replicas"] = 2
    fake.deployments["api"]["metadata"]["generation"] = 3  # patched, not yet observed
    res = await kind.check(PodsReady(), API)
    assert not res.passed and "not processed" in res.message


async def test_check_on_a_missing_deployment(kind: KindBackend) -> None:
    res = await kind.check(PodsReady(), TargetRef(namespace="demo", name="nope"))
    assert not res.passed and "not found" in res.message


async def test_wait_sleeps_on_the_wall_clock(kind: KindBackend, monkeypatch) -> None:
    slept: list[float] = []

    async def fake_sleep(s: float) -> None:
        slept.append(s)

    monkeypatch.setattr("app.tools.backends.kind.asyncio.sleep", fake_sleep)
    await kind.wait(2.5)
    assert slept == [2.5]
