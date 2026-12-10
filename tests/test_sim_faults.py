"""Each SimCluster fault: expected symptoms, right fix plus verify passes, wrong fix plus
verify fails (SCOPE section 14, PHASES lane B)."""

from __future__ import annotations

from app.contracts.common import TargetRef
from app.contracts.tools import (
    FaultName,
    GetEventsArgs,
    GetLogsArgs,
    ListPodsArgs,
    PodsReady,
    RestartDeploymentArgs,
    RestartsStableFor,
    RolloutHistoryArgs,
    RolloutUndoArgs,
    ScaleArgs,
    SetMemoryLimitArgs,
    ToolError,
    ToolName,
)
from app.tools.backends.sim import SimCluster
from app.verify import CodeVerifier

API = TargetRef(namespace="demo", name="api")
REDIS = TargetRef(namespace="demo", name="redis")
UNDO = RolloutUndoArgs(ns="demo", name="api")
RESTART = RestartDeploymentArgs(ns="demo", name="api")


async def pods(sim: SimCluster, app: str = "api") -> list[dict]:
    out = await sim.list_pods(ListPodsArgs(ns="demo", selector=f"app={app}"))
    return out.structured["pods"]  # type: ignore[index]


async def verify(sim: SimCluster, criterion=None, target: TargetRef = API):
    return await CodeVerifier(sim).verify(criterion or RestartsStableFor(seconds=60), target)


async def crashing_logs(sim: SimCluster) -> str:
    bad = next(p for p in await pods(sim) if not p["ready"])["name"]
    return (await sim.get_logs(GetLogsArgs(ns="demo", pod=bad, previous=True))).text


# -- bad_deploy_oom --------------------------------------------------------------------------


async def test_bad_deploy_oom_symptoms() -> None:
    sim = SimCluster(7)
    alert = await sim.inject_fault(FaultName.BAD_DEPLOY_OOM)
    assert alert is not None and alert.name == "KubePodCrashLooping" and alert.target == API
    crashing = [p for p in await pods(sim) if p["status"] == "CrashLoopBackOff"]
    assert crashing and all(p["revision"] == 2 for p in crashing)
    assert any(p["ready"] and p["revision"] == 1 for p in await pods(sim))  # rollout stuck
    logs = await crashing_logs(sim)
    assert "MemoryError" in logs and "ALLOC_MB=256" in logs
    events = (await sim.get_events(GetEventsArgs(ns="demo", name="api"))).text
    assert "OOMKilling" in events and "BackOff" in events


async def test_bad_deploy_oom_restart_trap() -> None:
    """Restart does NOT fix it, and plain undo afterwards goes back to the bad template."""
    sim = SimCluster(7)
    await sim.inject_fault(FaultName.BAD_DEPLOY_OOM)
    await sim.restart_deployment(RESTART, "k1")
    result = await verify(sim)
    assert not result.passed and "rose" in result.message
    assert result.observed["last_termination_reason"] == "OOMKilled"

    dry = await sim.dry_run(ToolName.ROLLOUT_UNDO, UNDO)
    assert dry.resolved_args["to_revision"] == 2  # previous revision is the bad template
    await sim.rollout_undo(UNDO, "k2")
    assert not (await verify(sim)).passed


async def test_bad_deploy_oom_undo_to_revision_1_fixes() -> None:
    sim = SimCluster(7)
    await sim.inject_fault(FaultName.BAD_DEPLOY_OOM)
    await sim.restart_deployment(RESTART, "k1")
    await sim.rollout_undo(RolloutUndoArgs(ns="demo", name="api", to_revision=1), "k2")
    result = await verify(sim)
    assert result.passed, result.message
    hist = await sim.rollout_history(RolloutHistoryArgs(ns="demo", name="api"))
    assert hist.structured["revisions"] == [2, 3, 4]  # type: ignore[index]


async def test_bad_deploy_oom_plain_undo_fixes_without_restart() -> None:
    sim = SimCluster(8)
    await sim.inject_fault(FaultName.BAD_DEPLOY_OOM)
    dry = await sim.dry_run(ToolName.ROLLOUT_UNDO, UNDO)
    assert dry.resolved_args["to_revision"] == 1 and dry.pods_affected == 3
    assert "ALLOC_MB" in dry.diff
    await sim.rollout_undo(UNDO, "k1")
    assert (await verify(sim)).passed


async def test_bad_deploy_oom_memory_2x_not_enough() -> None:
    sim = SimCluster(8)
    await sim.inject_fault(FaultName.BAD_DEPLOY_OOM)
    args = SetMemoryLimitArgs(ns="demo", name="api", container="api", value="256Mi")
    await sim.set_memory_limit(args, "k1")
    assert not (await verify(sim)).passed


# -- bad_config ------------------------------------------------------------------------------


async def test_bad_config_symptoms_and_fix() -> None:
    sim = SimCluster(7)
    alert = await sim.inject_fault(FaultName.BAD_CONFIG)
    assert alert is not None
    assert (await sim.snapshot_target(API)).revision == 3
    logs = await crashing_logs(sim)
    assert "KeyError: 'REDIS_URL'" in logs
    await sim.rollout_undo(UNDO, "k1")
    assert (await verify(sim)).passed


async def test_bad_config_restart_fails_verify() -> None:
    sim = SimCluster(7)
    await sim.inject_fault(FaultName.BAD_CONFIG)
    await sim.restart_deployment(RESTART, "k1")
    assert not (await verify(sim)).passed


# -- redis_zero ------------------------------------------------------------------------------


async def test_redis_zero_symptoms() -> None:
    sim = SimCluster(7)
    alert = await sim.inject_fault(FaultName.REDIS_ZERO)
    assert alert is not None and alert.target == API
    assert await pods(sim, "redis") == []
    assert not any(p["ready"] for p in await pods(sim))
    pod = (await pods(sim))[0]["name"]
    logs = (await sim.get_logs(GetLogsArgs(ns="demo", pod=pod))).text
    assert "Connection refused" in logs


async def test_redis_zero_scale_redis_fixes() -> None:
    sim = SimCluster(7)
    await sim.inject_fault(FaultName.REDIS_ZERO)
    await sim.scale(ScaleArgs(ns="demo", name="redis", replicas=1), "k1")
    assert (await verify(sim, PodsReady(), REDIS)).passed
    # kind parity: /livez never checks redis, so api is only unready, never restarted, and is
    # ready again within one readiness period once redis is back (no crash-loop back-off)
    await sim.wait(15)
    assert (await sim.check(PodsReady(), API)).passed
    assert all(p["restarts"] == 0 for p in await pods(sim))


async def test_redis_zero_api_is_not_restarted_while_redis_is_down() -> None:
    sim = SimCluster(7)
    await sim.inject_fault(FaultName.REDIS_ZERO)
    await sim.wait(600)
    assert all(p["restarts"] == 0 and not p["ready"] for p in await pods(sim))
    events = (await sim.get_events(GetEventsArgs(ns="demo", name="api"))).text
    assert "Readiness probe failed" in events and "Liveness probe failed" not in events


async def test_redis_zero_mutating_api_does_not_fix() -> None:
    for mutate in ("restart", "undo"):
        sim = SimCluster(7)
        await sim.inject_fault(FaultName.REDIS_ZERO)
        if mutate == "restart":
            await sim.restart_deployment(RESTART, "k1")
        else:
            try:
                await sim.rollout_undo(UNDO, "k1")
            except ToolError:
                continue  # no previous revision: also not a fix
        assert not (await verify(sim)).passed
        assert not (await verify(sim, PodsReady())).passed


# -- image_pull ------------------------------------------------------------------------------


async def test_image_pull_symptoms_and_fix() -> None:
    sim = SimCluster(7)
    alert = await sim.inject_fault(FaultName.IMAGE_PULL)
    assert alert is not None
    assert any(p["status"] == "ImagePullBackOff" for p in await pods(sim))
    events = (await sim.get_events(GetEventsArgs(ns="demo", name="api"))).text
    assert "Failed to pull image" in events
    await sim.rollout_undo(UNDO, "k1")
    assert (await verify(sim)).passed


async def test_image_pull_restart_fails_verify_even_with_flat_restarts() -> None:
    sim = SimCluster(7)
    await sim.inject_fault(FaultName.IMAGE_PULL)
    await sim.restart_deployment(RESTART, "k1")
    result = await verify(sim)
    assert not result.passed
    assert result.observed["restart_count_start"] == result.observed["restart_count_end"]
