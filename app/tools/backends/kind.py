"""``KindBackend``: the ``ClusterBackend`` for the kind cluster. Stub; P3 fills it.

P3 rules (CLAUDE.md invariant 6, SCOPE sections 10 and 14): ``kubectl`` runs through
``asyncio.create_subprocess_exec`` with an argv list and the agent kubeconfig, never
``shell=True``. Dry runs use ``--dry-run=server``. Mutations stamp the idem key as the
``incident-agent.dev/idem-key`` annotation. ``wait`` sleeps on the wall clock.
"""

from __future__ import annotations

from app.contracts.common import TargetRef
from app.contracts.tools import (
    CheckResult,
    DryRun,
    GetDeploymentArgs,
    GetEventsArgs,
    GetLogsArgs,
    GetMetricsArgs,
    ListPodsArgs,
    RestartDeploymentArgs,
    RolloutHistoryArgs,
    RolloutUndoArgs,
    ScaleArgs,
    SetMemoryLimitArgs,
    TargetSnapshot,
    ToolArgs,
    ToolName,
    ToolOutput,
    VerifyCriterion,
)

_P3 = "KindBackend lands in P3 (docs/PHASES.md)"


class KindBackend:
    name = "kind"

    def __init__(self, kubeconfig: str, *, namespace: str = "demo") -> None:
        self.kubeconfig = kubeconfig
        self.namespace = namespace

    async def list_pods(self, args: ListPodsArgs) -> ToolOutput:
        raise NotImplementedError(_P3)

    async def get_deployment(self, args: GetDeploymentArgs) -> ToolOutput:
        raise NotImplementedError(_P3)

    async def get_events(self, args: GetEventsArgs) -> ToolOutput:
        raise NotImplementedError(_P3)

    async def rollout_history(self, args: RolloutHistoryArgs) -> ToolOutput:
        raise NotImplementedError(_P3)

    async def get_logs(self, args: GetLogsArgs) -> ToolOutput:
        raise NotImplementedError(_P3)

    async def get_metrics(self, args: GetMetricsArgs) -> ToolOutput:
        raise NotImplementedError(_P3)

    async def rollout_undo(self, args: RolloutUndoArgs, idem_key: str) -> ToolOutput:
        raise NotImplementedError(_P3)

    async def set_memory_limit(self, args: SetMemoryLimitArgs, idem_key: str) -> ToolOutput:
        raise NotImplementedError(_P3)

    async def restart_deployment(self, args: RestartDeploymentArgs, idem_key: str) -> ToolOutput:
        raise NotImplementedError(_P3)

    async def scale(self, args: ScaleArgs, idem_key: str) -> ToolOutput:
        raise NotImplementedError(_P3)

    async def dry_run(self, tool: ToolName, args: ToolArgs) -> DryRun:
        raise NotImplementedError(_P3)

    async def snapshot_target(self, target: TargetRef) -> TargetSnapshot:
        raise NotImplementedError(_P3)

    async def check(self, criterion: VerifyCriterion, target: TargetRef) -> CheckResult:
        raise NotImplementedError(_P3)

    async def wait(self, seconds: float) -> None:
        raise NotImplementedError(_P3)
