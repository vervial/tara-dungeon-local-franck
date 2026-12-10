"""Versioned solver inputs and evidence; search internals are deliberately private."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from tara_dungeon.game.scenarios import ScenarioSpec


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Limits(Model):
    max_expansions: int = Field(default=5000, ge=0)
    max_frontier: int = Field(default=1000, ge=1)
    seconds: float = Field(default=30, gt=0, allow_inf_nan=False)
    solutions: int = Field(default=2, ge=1, le=20)
    weight: float = Field(default=5, ge=1, allow_inf_nan=False)
    check_cheat: bool = False
    action_limit: int = Field(default=300, ge=1)


class Step(Model):
    number: int
    action: dict[str, Any]
    room: str
    health: int
    mana: int
    status: str
    state_sha256: str


class Solution(Model):
    source: str
    character_edit: dict[str, Any] | None = None
    steps: tuple[Step, ...]
    final_status: Literal["won"] = "won"


class Certificate(Model):
    kind: Literal["optimistic_damage_bound_v1"] = "optimistic_damage_bound_v1"
    room: str
    enemy: str
    health: int
    max_damage_per_action: int
    remaining_actions: int
    max_total_damage: int
    attribute_bounds: dict[str, int]
    weapon_damage_bound: int
    explanation: str


class Difficulty(Model):
    label: Literal["easy", "difficult", "impossible", "unknown"]
    calibrated: Literal[False] = False
    baseline_outcomes: dict[str, str]
    interpretation: str


class SearchStats(Model):
    expanded: int = 0
    generated: int = 0
    duplicates: int = 0
    peak_frontier: int = 0
    elapsed_seconds: float = 0
    stop_reason: str


class Report(Model):
    version: Literal["solver-report-v1"] = "solver-report-v1"
    scenario: ScenarioSpec
    scenario_sha256: str
    engine_sha256: str
    solver_sha256: str
    game_commit: str
    python_version: str
    rng_contract: str
    limits: Limits
    status: Literal["winnable", "proven_impossible", "unknown", "verification_failed"]
    solutions: tuple[Solution, ...] = ()
    cheat_solutions: tuple[Solution, ...] = ()
    certificate: Certificate | None = None
    difficulty: Difficulty
    search: SearchStats
    alternatives_complete: Literal[False] = False
    note: str


class Verification(Model):
    valid: bool
    problems: tuple[str, ...]
