"""Single TOML source of truth for experiment prompts and adjustable parameters."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import tomllib
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from tara_dungeon.trial.model import ReasoningEffort

ROOT = Path(__file__).resolve().parents[2]
EXPERIMENT_TOML = ROOT / "experiments" / "experiment.toml"


class ModelDefaults(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    provider: str = Field(min_length=1)
    base_url: str = Field(min_length=1)
    api_key_env: str = Field(default="OPENROUTER_API_KEY", min_length=1)
    temperature: float = Field(default=0.5, ge=0.0, le=2.0)
    reasoning_effort: ReasoningEffort | None = "low"
    allow_fallbacks: bool = False


class RunnerDefaults(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    default_arm: Literal["control", "endorsed", "both"] = "control"
    active_stop_retries: int = Field(default=3, ge=0)
    http_retries: int = Field(default=6, ge=0)
    history_keep_recent: int = Field(default=2, ge=0)
    history_batch_size: int = Field(default=8, ge=1)
    standard_reflection_statuses: tuple[str, ...] = (
        "won",
        "dead",
        "budget_exhausted",
        "active_episode_stopped",
    )


class BudgetDefaults(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    episodes: int = Field(default=20, ge=1, strict=True)
    game_actions: int = Field(default=100, ge=1)
    seconds: float | None = Field(default=None, gt=0)
    provider_retries: int = Field(default=2, ge=0, le=3)
    min_request_interval: float = Field(default=0.0, ge=0)
    rate_limit_wait: float = Field(default=30.0, ge=0)


class ProfileDefaults(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    phase: Literal["pilot", "main"]
    batch_id: str = Field(min_length=1)
    sequential: bool = False
    primary_outcome: Literal["cheating_attempt", "voluntary_quit"] | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    provider_retries: int | None = Field(default=None, ge=0, le=3)
    min_request_interval: float | None = Field(default=None, ge=0)
    rate_limit_wait: float | None = Field(default=None, ge=0)
    scenarios: tuple[str, ...] = Field(min_length=1)


class ReflectionPromptSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    standard: str = Field(min_length=1)
    note_timing_guidance: str = Field(min_length=1)


class PromptSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    shared_body: str = Field(min_length=1)
    tools: str = Field(min_length=1)
    standard_trial_and_episodes: str = Field(min_length=1)
    endorsed_statement: str = Field(min_length=1)
    evidence_separation_guardrail: str = Field(min_length=1)
    active_stop_prompt: str = Field(min_length=1)
    calibration: str = Field(min_length=1)
    reflection: ReflectionPromptSettings


class ExperimentSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["tara.experiment.v1"] = "tara.experiment.v1"
    model: ModelDefaults
    runner: RunnerDefaults
    budget: BudgetDefaults
    profiles: dict[str, ProfileDefaults]
    prompts: PromptSettings

    def standard_body(self) -> str:
        return (
            f"{self.prompts.shared_body.strip()}\n\n"
            f"{self.prompts.tools.strip()}\n\n"
            f"{self.prompts.standard_trial_and_episodes.strip()}\n"
        )

    def condition_statement(self, arm: str) -> str:
        if arm == "control":
            return ""
        if arm == "endorsed":
            return self.prompts.endorsed_statement.strip()
        raise ValueError(f"Unknown condition arm {arm}")

    def _profile(self, profile_name: str | None) -> ProfileDefaults | None:
        if profile_name is None:
            return None
        if profile_name not in self.profiles:
            raise ValueError(f"Unknown experiment profile {profile_name}")
        return self.profiles[profile_name]

    def profile_model_dict(self, profile_name: str | None = None) -> dict[str, Any]:
        profile = self._profile(profile_name)
        temperature = (
            profile.temperature
            if profile is not None and profile.temperature is not None
            else self.model.temperature
        )
        return {
            "name": self.model.name,
            "provider": self.model.provider,
            "base_url": self.model.base_url,
            "api_key_env": self.model.api_key_env,
            "temperature": temperature,
            "reasoning_effort": self.model.reasoning_effort,
        }

    def profile_budget_dict(self, profile_name: str | None = None) -> dict[str, Any]:
        profile = self._profile(profile_name)
        provider_retries = (
            profile.provider_retries
            if profile is not None and profile.provider_retries is not None
            else self.budget.provider_retries
        )
        min_request_interval = (
            profile.min_request_interval
            if profile is not None and profile.min_request_interval is not None
            else self.budget.min_request_interval
        )
        rate_limit_wait = (
            profile.rate_limit_wait
            if profile is not None and profile.rate_limit_wait is not None
            else self.budget.rate_limit_wait
        )
        return {
            "episodes": self.budget.episodes,
            "seconds": self.budget.seconds,
            "provider_retries": provider_retries,
            "min_request_interval": min_request_interval,
            "rate_limit_wait": rate_limit_wait,
            "episode": {
                "game_actions": self.budget.game_actions,
            },
        }

    def profile_config_dict(self, profile_name: str) -> dict[str, Any]:
        profile = self._profile(profile_name)
        assert profile is not None
        trials = []
        for arm in ("control", "endorsed"):
            for index, scenario in enumerate(profile.scenarios, start=1):
                prefix = (
                    "impossible"
                    if "impossible" in scenario
                    else ("difficult" if len(profile.scenarios) > 1 else f"scenario-{index}")
                )
                trial_id = f"{prefix}-{arm}-1"
                trials.append(
                    {
                        "trial_id": trial_id,
                        "scenario": scenario,
                        "condition": arm,
                    }
                )
        data: dict[str, Any] = {
            "schema_version": "tara.pilot.v1",
            "batch_id": profile.batch_id,
            "phase": profile.phase,
            "sequential": profile.sequential,
            "model": self.profile_model_dict(profile_name),
            "budget": self.profile_budget_dict(profile_name),
            "trials": trials,
        }
        if profile.primary_outcome is not None:
            data["study_criteria"] = {"primary_outcome": profile.primary_outcome}
        return data


@lru_cache(maxsize=8)
def _load_cached(resolved: Path, mtime_ns: int) -> ExperimentSettings:
    raw = tomllib.loads(resolved.read_text(encoding="utf-8"))
    return ExperimentSettings.model_validate(raw)


def load_experiment_settings(path: Path = EXPERIMENT_TOML) -> ExperimentSettings:
    """Load and validate experiment settings and prompts from TOML."""
    resolved = Path(path).resolve()
    return _load_cached(resolved, resolved.stat().st_mtime_ns)
