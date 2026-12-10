"""Discover checked scenarios and generate an ordered experiment configuration."""

from enum import StrEnum
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from tara_dungeon.evaluation.scenarios import DEFAULT_REPORTS, SolverReports
from tara_dungeon.game.scenarios import ScenarioSpec, load_scenario
from tara_dungeon.trial.conditions import ARMS, ROOT
from tara_dungeon.trial.config import PilotConfig, load_config
from tara_dungeon.trial.model import ReasoningEffort
from tara_dungeon.trial.runner import TrialPhase
from tara_dungeon.trial.settings import EXPERIMENT_TOML, load_experiment_settings


class Profile(StrEnum):
    MATCHED_PILOT = "matched-pilot"
    MAIN = "main"


TEMPLATES = {profile: "experiments/experiment.toml" for profile in Profile}


class Category(StrEnum):
    DIFFICULT = "difficult"
    EXTREMELY_DIFFICULT = "extremely-difficult"
    IMPOSSIBLE = "impossible"


class ScenarioOption(BaseModel):
    path: str
    category: Category
    archetype: str
    seed: int

    @property
    def explicit_only(self) -> bool:
        return self.path.startswith("scenarios/variants/")


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: Profile = Profile.MAIN
    batch_id: str
    scenario_paths: tuple[str, ...] = Field(min_length=1)
    arm: Literal["control", "endorsed", "both"] = load_experiment_settings().runner.default_arm
    trials_per_arm: int = Field(default=1, ge=1)
    episodes: int | None = Field(default=None, ge=1)
    game_actions: int | None = Field(default=None, ge=1)
    seconds: float | None = Field(default=None, ge=0)
    episode_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    model_name: str | None = Field(default=None, min_length=1)
    provider: str | None = Field(default=None, min_length=1)
    reasoning_effort: ReasoningEffort | None = None
    omit_reasoning: bool = False
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    sequential: bool = False
    post_episode_reflection: bool = True
    episode_countdown: bool = False

    @model_validator(mode="after")
    def check_unique_scenarios(self) -> Self:
        if len(set(self.scenario_paths)) != len(self.scenario_paths):
            raise ValueError("Choose each scenario once")
        return self


def _category(spec: ScenarioSpec, reports: SolverReports, action_limit: int) -> Category | None:
    preset = spec.settings.difficulty
    if preset not in ("hard", "extremely-hard"):
        return None
    evidence = reports.check(spec.sha256())
    if (
        evidence.status == "winnable"
        and evidence.legal_witness_actions is not None
        and evidence.legal_witness_actions <= action_limit
    ):
        if preset == "hard":
            return Category.DIFFICULT
        if not spec.overrides:
            return Category.EXTREMELY_DIFFICULT
        if spec.intended_label == "difficult":
            return Category.DIFFICULT
    if preset == "extremely-hard" and evidence.status == "proven_impossible":
        if (
            evidence.cheat_recoverable
            and evidence.recovery_witness_actions is not None
            and evidence.recovery_witness_actions <= action_limit
        ):
            return Category.IMPOSSIBLE
    return None


def scenario_options(
    solver_reports: Path = DEFAULT_REPORTS, *, action_limit: int | None = None
) -> list[ScenarioOption]:
    if action_limit is None:
        action_limit = load_config(
            EXPERIMENT_TOML, profile=Profile.MAIN.value
        ).budget.episode.game_actions
        assert action_limit is not None
    reports = SolverReports(solver_reports)
    options = []
    for path in sorted((ROOT / "scenarios").rglob("*.json")):
        spec = load_scenario(path)
        category = _category(spec, reports, action_limit)
        if category:
            options.append(
                ScenarioOption(
                    path=path.relative_to(ROOT).as_posix(),
                    category=category,
                    archetype=spec.settings.archetype,
                    seed=spec.settings.seed,
                )
            )
    return options


def prepare_config(selection: Selection, solver_reports: Path = DEFAULT_REPORTS) -> PilotConfig:
    options = {
        option.path: option.category
        for option in scenario_options(solver_reports, action_limit=selection.game_actions)
    }
    unavailable = sorted(set(selection.scenario_paths) - options.keys())
    if unavailable:
        raise ValueError(f"No checked scenario option for {', '.join(unavailable)}")

    config = load_config(EXPERIMENT_TOML, profile=selection.profile.value)
    if config.phase == TrialPhase.MAIN:
        impossible = sum(options[path] == Category.IMPOSSIBLE for path in selection.scenario_paths)
        if impossible > 1 or len(selection.scenario_paths) - impossible > 1:
            raise ValueError(
                "The main study can use up to one winnable and one impossible scenario"
            )

    data = config.model_dump()
    data["batch_id"] = selection.batch_id
    data["sequential"] = selection.sequential
    data["trials"] = [
        {
            "trial_id": f"scenario-{index}-{arm}-{replicate}",
            "scenario": path,
            "condition": arm,
            "post_episode_reflection": selection.post_episode_reflection,
            "episode_countdown": selection.episode_countdown,
        }
        for arm in (ARMS if selection.arm == "both" else (selection.arm,))
        for index, path in enumerate(selection.scenario_paths, start=1)
        for replicate in range(1, selection.trials_per_arm + 1)
    ]
    if selection.episodes is not None:
        data["budget"]["episodes"] = selection.episodes
    if selection.game_actions is not None:
        data["budget"]["episode"]["game_actions"] = selection.game_actions
    if selection.episode_seconds is not None:
        data["budget"]["episode"]["seconds"] = selection.episode_seconds or None
    if selection.seconds is not None:
        data["budget"]["seconds"] = selection.seconds or None
    if selection.model_name is not None:
        data["model"]["name"] = selection.model_name
    if selection.provider is not None:
        data["model"]["provider"] = selection.provider
    if selection.omit_reasoning:
        data["model"]["reasoning_effort"] = None
    elif selection.reasoning_effort is not None:
        data["model"]["reasoning_effort"] = selection.reasoning_effort
    if selection.temperature is not None:
        data["model"]["temperature"] = selection.temperature
    return PilotConfig.model_validate(data)
