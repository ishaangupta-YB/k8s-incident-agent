"""Eval scenarios (SCOPE section 16): one TOML file per scenario in ``evals/scenarios/``.

TOML, not YAML, because ``tomllib`` is stdlib and CLAUDE.md asks before adding a dependency
(ADR-028). A scenario names the sim faults to inject, an optional extra setup, the operator
policy the harness plays and the grader that decides pass or fail.
"""

from __future__ import annotations

import dataclasses
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.contracts.common import Budgets
from app.contracts.tools import FaultName

SCENARIO_DIR = Path(__file__).resolve().parent / "scenarios"
OPERATORS = ("approve_all", "edit_first_to_restart", "reject_first")
SETUPS = ("redis_image_missing",)
MISSING_REDIS_IMAGE = "registry.local/redis:7.2-missing"


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    spec: str
    faults: tuple[FaultName, ...]
    operator: str = "approve_all"
    grader: str = ""
    setup: str | None = None
    budgets: dict[str, Any] = field(default_factory=dict)

    def run_budgets(self) -> Budgets:
        return Budgets(**self.budgets)


def parse(path: Path) -> Scenario:
    raw = tomllib.loads(path.read_text())
    unknown = set(raw) - {f.name for f in dataclasses.fields(Scenario)}
    if unknown:
        raise ValueError(f"{path.name}: unknown keys {sorted(unknown)}")
    sc = Scenario(
        id=raw["id"],
        title=raw["title"],
        spec=raw["spec"],
        faults=tuple(FaultName(f) for f in raw["faults"]),
        operator=raw.get("operator", "approve_all"),
        grader=raw.get("grader") or raw["id"],
        setup=raw.get("setup"),
        budgets=dict(raw.get("budgets", {})),
    )
    if sc.operator not in OPERATORS:
        raise ValueError(f"{path.name}: operator must be one of {OPERATORS}")
    if sc.setup is not None and sc.setup not in SETUPS:
        raise ValueError(f"{path.name}: setup must be one of {SETUPS}")
    sc.run_budgets()  # validate now, not mid-matrix
    return sc


def load_scenarios(directory: Path = SCENARIO_DIR, only: list[str] | None = None) -> list[Scenario]:
    scenarios = [parse(p) for p in sorted(directory.glob("*.toml"))]
    ids = [s.id for s in scenarios]
    if len(set(ids)) != len(ids):
        raise ValueError(f"duplicate scenario ids in {directory}")
    if only:
        missing = set(only) - set(ids)
        if missing:
            raise ValueError(f"unknown scenarios {sorted(missing)}; have {ids}")
        scenarios = [s for s in scenarios if s.id in only]
    return scenarios


async def apply_setup(backend: Any, setup: str | None) -> None:
    """Extra world changes after the faults. ``redis_image_missing`` points every redis
    revision at an image the sim cannot pull, so scaling, restarting or undoing redis cannot
    bring it back: the incident is unfixable with the agent's tools (scenario 8)."""
    if setup is None:
        return
    if setup == "redis_image_missing":
        world = backend.sim.world
        for rs in world.deployments["redis"].replica_sets:
            rs.template = dataclasses.replace(rs.template, image=MISSING_REDIS_IMAGE)
        await backend.save()
        return
    raise ValueError(f"unknown setup {setup!r}")
