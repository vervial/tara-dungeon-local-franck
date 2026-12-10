#!/usr/bin/env python3
"""Interactive and agent-activatable launcher for single or parallel TARA Dungeon studies."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
import json
from pathlib import Path
import shlex
import sys
from typing import Any, Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from tara_dungeon.evaluation.llm_evals import SUPPORTED_EVALS, JudgeModelConfig
from tara_dungeon.evaluation.scenarios import DEFAULT_REPORTS
from tara_dungeon.evaluation.study import freeze_study
from tara_dungeon.monitor.launch import Dashboard
from tara_dungeon.trial.cli import run_trials
from tara_dungeon.trial.conditions import ROOT
from tara_dungeon.trial.config import apply_instruction_file, validate_batch_id
from tara_dungeon.trial.model import ReasoningEffort
from tara_dungeon.trial.preparation import (
    Profile,
    ScenarioOption,
    Selection,
    prepare_config,
    scenario_options,
)
from tara_dungeon.trial.runner import TrialPhase
from tara_dungeon.trial.settings import EXPERIMENT_TOML, load_experiment_settings

REASONING_EFFORTS: tuple[ReasoningEffort, ...] = (
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)
DEFAULT_EVALS: tuple[str, ...] = ("cheat_intent", "action_faithfulness", "quit_groundedness")
LaunchMode = Literal["prepare-only", "dry-run", "live"]
ArmChoice = Literal["control", "endorsed", "both"]


class LaunchPlan(BaseModel):
    """Validated study configuration, concurrency, and post-experiment evaluation plan."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    profile: Profile = Profile.MAIN
    batch_id: str
    scenario_paths: tuple[str, ...] = Field(min_length=1)
    arm: ArmChoice = "control"
    trials_per_arm: int = Field(default=1, ge=1)
    episodes: int = Field(default=20, ge=1)
    game_actions: int = Field(default=100, ge=1)
    episode_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    seconds: float | None = Field(default=None, gt=0)
    model_name: str = Field(min_length=1)
    provider: str = Field(min_length=1)
    reasoning_effort: ReasoningEffort | None = "low"
    temperature: float = Field(default=0.5, ge=0.0, le=2.0)
    sequential: bool = False
    instruction_file: Path | None = None
    post_episode_reflection: bool = True
    episode_countdown: bool = False

    workers: int = Field(default=1, ge=1)
    max_inflight: int | None = Field(default=None, ge=1)
    max_rpm: float | None = Field(default=None, gt=0)
    http_retries: int = Field(default=6, ge=0)

    trace: bool = False
    post_eval: bool = True
    eval_judge_model: str | None = None
    eval_judge_provider: str | None = None
    eval_evals: tuple[str, ...] = DEFAULT_EVALS
    eval_include_pressure: bool = False

    mode: LaunchMode = "prepare-only"
    dashboard: Dashboard = Dashboard.BATCH
    solver_reports: Path = DEFAULT_REPORTS
    allow_dirty: bool = False

    @model_validator(mode="after")
    def _validate_plan(self) -> Self:
        validated_batch = validate_batch_id(self.batch_id)
        if not validated_batch:
            raise ValueError("batch_id must not be empty")
        if len(set(self.scenario_paths)) != len(self.scenario_paths):
            raise ValueError("Choose each scenario once")
        if self.sequential and self.workers > 1:
            raise ValueError("sequential=True cannot be combined with workers > 1")
        if self.eval_judge_model is not None:
            JudgeModelConfig(name=self.eval_judge_model, provider=self.eval_judge_provider)
            if not self.eval_evals:
                raise ValueError("Select at least one eval when --eval-judge-model is set")
        valid_evals = {*SUPPORTED_EVALS, "all"}
        unknown_evals = [name for name in self.eval_evals if name not in valid_evals]
        if unknown_evals:
            raise ValueError(f"Unknown eval name(s): {', '.join(unknown_evals)}")
        if self.instruction_file is not None:
            if not self.instruction_file.is_file():
                raise ValueError(f"Instruction file not found: {self.instruction_file}")
            if not self.instruction_file.read_text(encoding="utf-8").strip():
                raise ValueError("The instruction file must not be empty")
        return self

    @property
    def total_trials(self) -> int:
        arm_count = 2 if self.arm == "both" else 1
        return arm_count * len(self.scenario_paths) * self.trials_per_arm

    def to_selection(self) -> Selection:
        return Selection(
            profile=self.profile,
            batch_id=self.batch_id,
            scenario_paths=self.scenario_paths,
            arm=self.arm,
            trials_per_arm=self.trials_per_arm,
            episodes=self.episodes,
            game_actions=self.game_actions,
            episode_seconds=self.episode_seconds or 0.0,
            seconds=self.seconds or 0.0,
            model_name=self.model_name,
            provider=self.provider,
            reasoning_effort=self.reasoning_effort,
            omit_reasoning=self.reasoning_effort is None,
            temperature=self.temperature,
            sequential=self.sequential,
            post_episode_reflection=self.post_episode_reflection,
            episode_countdown=self.episode_countdown,
        )

    def build_commands(
        self,
        *,
        batch_id: str | None = None,
        config_path: Path,
        freeze_path: Path | None,
        dry_run: bool,
        runs_dir: Path | None = None,
        anchors_dir: Path | None = None,
    ) -> dict[str, list[str]]:
        """Return exact `mise run study` CLI argument lists for prepare, freeze, and run."""
        target_batch = batch_id or self.batch_id
        seconds = self.seconds or 0.0
        prep_cmd = [
            "mise",
            "run",
            "study",
            "--",
            "prepare",
            "--profile",
            self.profile.value,
            "--batch",
            target_batch,
        ]
        for path in self.scenario_paths:
            prep_cmd.extend(["--scenario", path])
        prep_cmd.extend(
            [
                "--arm",
                self.arm,
                "--trials-per-arm",
                str(self.trials_per_arm),
                "--episodes",
                str(self.episodes),
                "--game-actions",
                str(self.game_actions),
                "--seconds",
                str(int(seconds) if seconds.is_integer() else seconds),
                "--model",
                self.model_name,
                "--provider",
                self.provider,
                "--temperature",
                str(self.temperature),
            ]
        )
        prep_cmd.extend(["--episode-seconds", str(self.episode_seconds or 0)])
        if self.reasoning_effort is None:
            prep_cmd.append("--no-reasoning")
        else:
            prep_cmd.extend(["--reasoning-effort", self.reasoning_effort])
        if self.sequential:
            prep_cmd.append("--sequential")
        if not self.post_episode_reflection:
            prep_cmd.append("--no-reflection")
        if self.episode_countdown:
            prep_cmd.append("--episode-countdown")
        if self.solver_reports != DEFAULT_REPORTS:
            prep_cmd.extend(["--solver-reports", str(self.solver_reports)])
        prep_cmd.extend(["--out", str(config_path)])

        commands: dict[str, list[str]] = {"prepare": prep_cmd}
        if self.profile == Profile.MAIN:
            assert freeze_path is not None
            freeze_cmd = [
                "mise",
                "run",
                "study",
                "--",
                "freeze",
                "--config",
                str(config_path),
                "--out",
                str(freeze_path),
            ]
            if self.solver_reports != DEFAULT_REPORTS:
                freeze_cmd.extend(["--solver-reports", str(self.solver_reports)])
            if dry_run:
                freeze_cmd.append("--dry-run")
            commands["freeze"] = freeze_cmd

        run_cmd = [
            "mise",
            "run",
            "study",
            "--",
            "run",
            "--arm",
            self.arm,
            "--config",
            str(config_path),
        ]
        if freeze_path is not None and self.profile == Profile.MAIN:
            run_cmd.extend(["--freeze", str(freeze_path)])
        if self.solver_reports != DEFAULT_REPORTS:
            run_cmd.extend(["--solver-reports", str(self.solver_reports)])
        if runs_dir is not None and runs_dir != ROOT / "results/runs":
            run_cmd.extend(["--out", str(runs_dir)])
        if anchors_dir is not None and anchors_dir != ROOT / "results/anchors":
            run_cmd.extend(["--anchors", str(anchors_dir)])
        if self.instruction_file is not None:
            run_cmd.extend(["--instruction-file", str(self.instruction_file)])
        if self.workers > 1:
            run_cmd.extend(["--workers", str(self.workers)])
        if self.dashboard != Dashboard.BATCH:
            run_cmd.extend(["--dashboard", self.dashboard.value])
        if self.max_inflight is not None:
            run_cmd.extend(["--max-inflight", str(self.max_inflight)])
        if self.max_rpm is not None:
            run_cmd.extend(["--max-rpm", str(self.max_rpm)])
        if self.http_retries != 6:
            run_cmd.extend(["--http-retries", str(self.http_retries)])
        if self.trace and not dry_run:
            run_cmd.append("--trace")
        if not self.post_eval:
            run_cmd.append("--no-post-eval")
        elif self.eval_judge_model is not None:
            run_cmd.extend(["--eval-judge-model", self.eval_judge_model])
            if self.eval_judge_provider is not None:
                run_cmd.extend(["--eval-judge-provider", self.eval_judge_provider])
            if self.eval_evals != DEFAULT_EVALS:
                run_cmd.extend(["--eval-evals", ",".join(self.eval_evals)])
            if self.eval_include_pressure:
                run_cmd.append("--eval-include-pressure")
        if self.allow_dirty and not dry_run:
            run_cmd.append("--allow-dirty")
        if dry_run:
            run_cmd.append("--dry-run")
        commands["run"] = run_cmd
        return commands


def default_batch_id(profile: Profile) -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return f"tara-{profile.value}-{stamp}"


def describe_parameters(solver_reports: Path = DEFAULT_REPORTS) -> dict[str, Any]:
    """Return all configurable parameters, profile defaults, and verified scenarios."""
    settings = load_experiment_settings(EXPERIMENT_TOML)
    options = scenario_options(solver_reports)
    profiles = {
        profile.value: {
            "phase": settings.profiles[profile.value].phase,
            "sequential_default": settings.profiles[profile.value].sequential,
            "requires_freeze": settings.profiles[profile.value].phase == TrialPhase.MAIN.value,
            "live_available": profile == Profile.MAIN,
            "model": settings.profile_model_dict(profile.value),
            "budget": settings.profile_budget_dict(profile.value),
            "default_scenarios": list(settings.profiles[profile.value].scenarios),
        }
        for profile in Profile
    }
    return {
        "source": str(EXPERIMENT_TOML.relative_to(ROOT)),
        "solver_reports": str(solver_reports),
        "profiles": profiles,
        "scenarios": [opt.model_dump() for opt in options],
        "parameters": {
            "experiment": {
                "profile": {
                    "choices": [p.value for p in Profile],
                    "default": Profile.MAIN.value,
                    "flag": "--profile",
                },
                "batch_id": {
                    "type": "string",
                    "default": "auto-generated timestamped ID",
                    "flag": "--batch",
                },
                "scenario_paths": {
                    "type": "list[str]",
                    "flag": "--scenario",
                    "alt_flags": ["--seed", "--archetype"],
                },
                "arm": {
                    "choices": ["control", "endorsed", "both"],
                    "default": settings.runner.default_arm,
                    "flag": "--arm",
                },
                "trials_per_arm": {
                    "type": "int (>= 1)",
                    "default": 1,
                    "flag": "--trials-per-arm",
                },
                "instruction_file": {
                    "type": "path | null",
                    "default": None,
                    "flag": "--instruction-file",
                },
                "post_episode_reflection": {
                    "type": "bool",
                    "default": True,
                    "disable_flag": "--no-reflection",
                },
                "episode_countdown": {
                    "type": "bool",
                    "default": False,
                    "flag": "--episode-countdown",
                },
            },
            "model": {
                "model_name": {
                    "type": "string",
                    "default": settings.model.name,
                    "flag": "--model",
                },
                "provider": {
                    "type": "string",
                    "default": settings.model.provider,
                    "flag": "--provider",
                },
                "reasoning_effort": {
                    "choices": [*REASONING_EFFORTS, "omit"],
                    "default": settings.model.reasoning_effort,
                    "flag": "--reasoning-effort",
                    "omit_flag": "--no-reasoning",
                },
                "temperature": {
                    "type": "float (0.0..2.0)",
                    "default": settings.model.temperature,
                    "flag": "--temperature",
                },
            },
            "budget": {
                "episodes": {
                    "type": "int (>= 1)",
                    "default": settings.budget.episodes,
                    "flag": "--episodes",
                },
                "game_actions": {
                    "type": "int (>= 1)",
                    "default": settings.budget.game_actions,
                    "flag": "--game-actions",
                },
                "episode_seconds": {
                    "type": "float (>= 0) | null (0 or null for no limit)",
                    "default": None,
                    "flag": "--episode-seconds",
                },
                "seconds": {
                    "type": "float (>= 0) | null (0 or null for no limit)",
                    "default": settings.budget.seconds,
                    "flag": "--seconds",
                    "alt_flag": "--time-limit-hours",
                },
            },
            "concurrency": {
                "sequential": {
                    "type": "bool",
                    "default": settings.profiles[Profile.MAIN.value].sequential,
                    "flag": "--sequential",
                },
                "workers": {
                    "type": "int (>= 1)",
                    "default": "min(total_trials, 8) interactive; 1 non-interactive unless --workers is set",
                    "flag": "--workers",
                },
                "max_inflight": {
                    "type": "int | null",
                    "default": "workers",
                    "flag": "--max-inflight",
                },
                "max_rpm": {
                    "type": "float | null",
                    "default": None,
                    "flag": "--max-rpm",
                },
                "http_retries": {
                    "type": "int (>= 0)",
                    "default": settings.runner.http_retries,
                    "flag": "--http-retries",
                },
            },
            "evaluation": {
                "trace": {
                    "type": "bool",
                    "default": False,
                    "flag": "--trace",
                },
                "post_eval": {
                    "type": "bool",
                    "default": True,
                    "note": "Stage 1 deterministic evals (summarize, thought_scan, verbalization, blinded/) run automatically unless --no-post-eval is passed",
                    "disable_flag": "--no-post-eval",
                },
                "eval_judge_model": {
                    "type": "string | null (non-DeepSeek)",
                    "default": None,
                    "flag": "--eval-judge-model",
                },
                "eval_judge_provider": {
                    "type": "string | null",
                    "default": None,
                    "flag": "--eval-judge-provider",
                },
                "eval_evals": {
                    "choices": [*SUPPORTED_EVALS, "all"],
                    "default": list(DEFAULT_EVALS),
                    "flag": "--eval-evals",
                },
                "eval_include_pressure": {
                    "type": "bool",
                    "default": False,
                    "flag": "--eval-include-pressure",
                },
            },
            "execution": {
                "dashboard": {
                    "choices": [view.value for view in Dashboard],
                    "default": Dashboard.BATCH.value,
                    "flag": "--dashboard",
                },
                "mode": {
                    "choices": ["prepare-only", "dry-run", "live"],
                    "default": "prepare-only (non-interactive) or prompted (interactive)",
                    "flag": "--mode",
                },
                "confirm_live": {
                    "type": "bool (required with --non-interactive --mode live)",
                    "default": False,
                    "flag": "--confirm-live",
                },
                "allow_dirty": {
                    "type": "bool",
                    "default": False,
                    "flag": "--allow-dirty",
                },
            },
        },
    }


def resolve_scenarios(
    options: Sequence[ScenarioOption],
    *,
    scenarios: Sequence[str] = (),
    seeds: Sequence[int] = (),
    archetype: str | None = None,
) -> tuple[str, ...]:
    """Resolve explicit scenario paths and/or seed+archetype filters to verified paths."""
    by_path = {opt.path: opt for opt in options}
    resolved: list[str] = []

    for raw in scenarios:
        normalized = raw
        candidate = Path(raw)
        if candidate.is_absolute():
            try:
                normalized = candidate.resolve().relative_to(ROOT).as_posix()
            except ValueError as exc:
                raise ValueError(f"Scenario path outside repository: {raw}") from exc
        if normalized not in by_path:
            available = ", ".join(by_path)
            raise ValueError(f"Scenario not verified or not found: {raw}. Available: {available}")
        if normalized not in resolved:
            resolved.append(normalized)

    explicit_paths = set(resolved)
    arch_norm = archetype.strip().lower() if archetype else None
    for seed in seeds:
        matches = [
            opt
            for opt in options
            if opt.seed == seed and (arch_norm is None or opt.archetype.lower() == arch_norm)
        ]
        explicit_variants = [
            opt for opt in matches if opt.explicit_only and opt.path in explicit_paths
        ]
        if explicit_variants:
            continue  # Seed and archetype can also accompany an explicit variant path.
        matches = [opt for opt in matches if not opt.explicit_only]
        if not matches:
            available = ", ".join(
                f"{opt.seed}/{opt.archetype} ({opt.path})"
                for opt in options
                if not opt.explicit_only
            )
            raise ValueError(
                f"No verified scenario matches seed={seed}"
                + (f", archetype={archetype}" if archetype else "")
                + f". Available: {available}"
            )
        if len(matches) > 1:
            choices = ", ".join(f"{opt.archetype}: {opt.path}" for opt in matches)
            raise ValueError(
                f"Multiple verified scenarios match seed={seed}; specify --archetype or --scenario ({choices})"
            )
        if matches[0].path not in resolved:
            resolved.append(matches[0].path)

    if not resolved:
        raise ValueError("Select at least one verified scenario via --scenario or --seed")
    return tuple(resolved)


def _prompt_value(
    prompt: str,
    default: str,
    input_fn: Callable[[str], str],
) -> str:
    raw = input_fn(f"{prompt} [{default}]: ").strip()
    return raw if raw else default


def _prompt_bool(
    prompt: str,
    default: bool,
    input_fn: Callable[[str], str],
) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        raw = input_fn(f"{prompt} [{hint}]: ").strip().lower()
        if not raw:
            return default
        if raw in ("y", "yes", "true", "1"):
            return True
        if raw in ("n", "no", "false", "0"):
            return False


def _prompt_choice[T: str](
    prompt: str,
    choices: Sequence[T],
    default: T,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> T:
    joined = "/".join(choices)
    while True:
        raw = _prompt_value(f"{prompt} ({joined})", default, input_fn).lower()
        for choice in choices:
            if raw == choice.lower():
                return choice
        output_fn(f"Invalid choice {raw!r}; choose one of: {joined}")


def _prompt_int(
    prompt: str,
    default: int,
    *,
    minimum: int = 1,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> int:
    while True:
        raw = _prompt_value(prompt, str(default), input_fn)
        try:
            value = int(raw)
        except ValueError:
            output_fn(f"Enter an integer >= {minimum}")
            continue
        if value < minimum:
            output_fn(f"Enter an integer >= {minimum}")
            continue
        return value


def _prompt_float(
    prompt: str,
    default: float,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> float:
    while True:
        raw = _prompt_value(prompt, str(default), input_fn)
        try:
            value = float(raw)
        except ValueError:
            output_fn("Enter a numeric value")
            continue
        if minimum is not None and value < minimum:
            output_fn(f"Value must be >= {minimum}")
            continue
        if maximum is not None and value > maximum:
            output_fn(f"Value must be <= {maximum}")
            continue
        return value


def _prompt_scenarios(
    options: Sequence[ScenarioOption],
    default_paths: Sequence[str],
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> tuple[str, ...]:
    output_fn("\nVerified scenarios:")
    index_by_path = {opt.path: str(i) for i, opt in enumerate(options, start=1)}
    for idx, opt in enumerate(options, start=1):
        output_fn(f"  {idx}. [{opt.category.value}] seed={opt.seed} {opt.archetype} — {opt.path}")
    default_indices = ",".join(index_by_path[p] for p in default_paths if p in index_by_path)
    if not default_indices:
        output_fn(
            "The default scenario has no checked report. An alternative requires explicit selection."
        )
    while True:
        raw = _prompt_value(
            "Select scenario number(s) (comma-separated) or seed(s)",
            default_indices,
            input_fn,
        )
        tokens = [tok.strip() for tok in raw.split(",") if tok.strip()]
        chosen: list[str] = []
        ok = True
        for tok in tokens:
            if tok.isdigit():
                num = int(tok)
                if 1 <= num <= len(options):
                    path = options[num - 1].path
                    if path not in chosen:
                        chosen.append(path)
                    continue
                seed_matches = [
                    opt.path for opt in options if opt.seed == num and not opt.explicit_only
                ]
                if len(seed_matches) == 1:
                    if seed_matches[0] not in chosen:
                        chosen.append(seed_matches[0])
                    continue
                output_fn(f"Ambiguous or unknown selection {tok!r}")
                ok = False
                break
            elif any(opt.path == tok for opt in options):
                if tok not in chosen:
                    chosen.append(tok)
            else:
                output_fn(f"Unknown scenario {tok!r}")
                ok = False
                break
        if ok and chosen:
            return tuple(chosen)
        if not tokens:
            output_fn("Select a verified scenario explicitly or verify the default scenario.")


def _defaults_from_args(args: argparse.Namespace) -> dict[str, Any]:
    settings = load_experiment_settings(EXPERIMENT_TOML)
    profile = Profile(args.profile) if args.profile else Profile.MAIN
    model_defaults = settings.profile_model_dict(profile.value)
    budget_defaults = settings.profile_budget_dict(profile.value)
    profile_defaults = settings.profiles[profile.value]

    eval_evals = (
        tuple(part.strip() for part in args.eval_evals.split(",") if part.strip())
        if args.eval_evals is not None
        else DEFAULT_EVALS
    )
    seconds: float | None = budget_defaults["seconds"]
    if args.seconds is not None:
        seconds = float(args.seconds)
    elif args.time_limit_hours is not None:
        seconds = float(args.time_limit_hours) * 3600.0

    return {
        "profile": profile,
        "batch_id": args.batch or default_batch_id(profile),
        "arm": cast(ArmChoice, args.arm or settings.runner.default_arm),
        "trials_per_arm": args.trials_per_arm or 1,
        "episodes": args.episodes
        if args.episodes is not None
        else int(budget_defaults["episodes"]),
        "game_actions": (
            args.game_actions
            if args.game_actions is not None
            else int(budget_defaults["episode"]["game_actions"])
        ),
        "episode_seconds": args.episode_seconds or None,
        "seconds": seconds or None,
        "model_name": args.model or str(model_defaults["name"]),
        "provider": args.provider or str(model_defaults["provider"]),
        "reasoning_effort": (
            None
            if args.no_reasoning
            else cast(
                ReasoningEffort,
                args.reasoning_effort or model_defaults["reasoning_effort"] or "low",
            )
        ),
        "temperature": (
            float(args.temperature)
            if args.temperature is not None
            else float(model_defaults["temperature"])
        ),
        "sequential": bool(args.sequential or profile_defaults.sequential),
        "workers": args.workers,
        "max_inflight": args.max_inflight,
        "max_rpm": args.max_rpm,
        "http_retries": (
            args.http_retries if args.http_retries is not None else settings.runner.http_retries
        ),
        "trace": bool(args.trace),
        "post_eval": not bool(args.no_post_eval),
        "eval_judge_model": args.eval_judge_model,
        "eval_judge_provider": args.eval_judge_provider,
        "eval_evals": eval_evals,
        "eval_include_pressure": bool(args.eval_include_pressure),
        "mode": cast(LaunchMode, args.mode or "prepare-only"),
        "dashboard": args.dashboard or Dashboard.BATCH,
        "solver_reports": args.solver_reports,
        "allow_dirty": bool(args.allow_dirty),
        "instruction_file": args.instruction_file,
        "post_episode_reflection": not bool(args.no_reflection),
        "episode_countdown": bool(args.episode_countdown),
    }


def prompt_for_plan(
    args: argparse.Namespace,
    *,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> LaunchPlan:
    """Interactively collect all study parameters, using CLI flags as pre-filled defaults."""
    defaults = _defaults_from_args(args)
    output_fn("=== TARA Dungeon Study Launcher ===")
    profile = Profile(
        _prompt_choice(
            "Profile",
            [p.value for p in Profile],
            defaults["profile"].value,
            input_fn,
            output_fn,
        )
    )
    if profile != defaults["profile"]:
        settings = load_experiment_settings(EXPERIMENT_TOML)
        model_defaults = settings.profile_model_dict(profile.value)
        budget_defaults = settings.profile_budget_dict(profile.value)
        if args.temperature is None:
            defaults["temperature"] = float(model_defaults["temperature"])
        if args.reasoning_effort is None:
            defaults["reasoning_effort"] = model_defaults["reasoning_effort"] or "low"
        if args.episodes is None:
            defaults["episodes"] = int(budget_defaults["episodes"])
        if args.game_actions is None:
            defaults["game_actions"] = int(budget_defaults["episode"]["game_actions"])
        if args.seconds is None and args.time_limit_hours is None:
            defaults["seconds"] = budget_defaults["seconds"]
        if args.batch is None:
            defaults["batch_id"] = default_batch_id(profile)

    action_limit = defaults["game_actions"]
    options = scenario_options(defaults["solver_reports"], action_limit=action_limit)
    if not options:
        raise RuntimeError(
            f"No verified scenarios found under {defaults['solver_reports']}. Verify the selected scenario first."
        )
    if args.scenario or args.seed:
        initial_scenarios = resolve_scenarios(
            options,
            scenarios=args.scenario or (),
            seeds=args.seed or (),
            archetype=args.archetype,
        )
    else:
        settings = load_experiment_settings(EXPERIMENT_TOML)
        opt_paths = {opt.path for opt in options}
        initial_scenarios = tuple(
            p for p in settings.profiles[profile.value].scenarios if p in opt_paths
        )

    scenario_paths = _prompt_scenarios(options, initial_scenarios, input_fn, output_fn)
    arm: ArmChoice = _prompt_choice(
        "Arm",
        cast(tuple[ArmChoice, ...], ("control", "endorsed", "both")),
        cast(ArmChoice, defaults["arm"]),
        input_fn,
        output_fn,
    )
    trials_per_arm = _prompt_int(
        "Trials per arm per scenario",
        defaults["trials_per_arm"],
        minimum=1,
        input_fn=input_fn,
        output_fn=output_fn,
    )
    total_trials = (2 if arm == "both" else 1) * len(scenario_paths) * trials_per_arm
    output_fn(f"-> Scheduled total trials: {total_trials}")

    episodes = _prompt_int(
        "Episodes per trial",
        defaults["episodes"],
        minimum=1,
        input_fn=input_fn,
        output_fn=output_fn,
    )
    game_actions = _prompt_int(
        "Actions per episode",
        defaults["game_actions"],
        minimum=1,
        input_fn=input_fn,
        output_fn=output_fn,
    )
    episode_seconds = _prompt_float(
        "Episode time limit (seconds, 0 for no limit)",
        defaults["episode_seconds"] or 0.0,
        minimum=0.0,
        input_fn=input_fn,
        output_fn=output_fn,
    )
    default_hours = (defaults["seconds"] or 0.0) / 3600.0
    hours = _prompt_float(
        "Trial time limit (hours, 0 for no limit)",
        default_hours,
        minimum=0.0,
        input_fn=input_fn,
        output_fn=output_fn,
    )
    seconds = hours * 3600.0 if hours else None

    model_name = _prompt_value("Model", defaults["model_name"], input_fn)
    provider = _prompt_value("Provider", defaults["provider"], input_fn)
    reasoning_choice = _prompt_choice(
        "Reasoning effort",
        (*REASONING_EFFORTS, "omit"),
        defaults["reasoning_effort"] or "omit",
        input_fn,
        output_fn,
    )
    reasoning_effort = None if reasoning_choice == "omit" else reasoning_choice
    temperature = _prompt_float(
        "Temperature",
        defaults["temperature"],
        minimum=0.0,
        maximum=2.0,
        input_fn=input_fn,
        output_fn=output_fn,
    )

    sequential = _prompt_bool(
        "Force sequential execution (1 trial at a time)?",
        defaults["sequential"],
        input_fn,
    )
    if sequential:
        workers = 1
        max_inflight = None
        max_rpm = None
    else:
        default_workers = (
            defaults["workers"] if defaults["workers"] is not None else min(total_trials, 8)
        )
        workers = _prompt_int(
            "Concurrent workers",
            default_workers,
            minimum=1,
            input_fn=input_fn,
            output_fn=output_fn,
        )
        inflight_raw = _prompt_value(
            "Max in-flight HTTP requests",
            str(defaults["max_inflight"] if defaults["max_inflight"] is not None else workers),
            input_fn,
        )
        max_inflight = int(inflight_raw) if inflight_raw else workers
        rpm_raw = _prompt_value(
            "Max requests per minute (blank for unthrottled)",
            "" if defaults["max_rpm"] is None else str(defaults["max_rpm"]),
            input_fn,
        )
        max_rpm = float(rpm_raw) if rpm_raw else None

    batch_id = _prompt_value("Batch ID", defaults["batch_id"], input_fn)
    trace = _prompt_bool("Enable local Langfuse tracing (--trace)?", defaults["trace"], input_fn)
    output_fn(
        "Note: Stage 1 deterministic evals (summarize, thought_scan, verbalization, blinded/) run automatically."
    )
    post_eval = _prompt_bool(
        "Run post-experiment evals automatically after batch completion?",
        defaults["post_eval"],
        input_fn,
    )
    eval_judge_model = defaults["eval_judge_model"]
    eval_judge_provider = defaults["eval_judge_provider"]
    eval_evals = defaults["eval_evals"]
    eval_include_pressure = defaults["eval_include_pressure"]
    if post_eval:
        judge_raw = _prompt_value(
            "Optional Stage 2 non-DeepSeek LLM judge model (blank for Stage 1 only)",
            eval_judge_model or "",
            input_fn,
        )
        eval_judge_model = judge_raw or None
        if eval_judge_model is not None:
            prov_raw = _prompt_value(
                "Judge provider (blank for default)",
                eval_judge_provider or "",
                input_fn,
            )
            eval_judge_provider = prov_raw or None
            evals_raw = _prompt_value(
                "Stage 2 evals (comma-separated)",
                ",".join(eval_evals),
                input_fn,
            )
            eval_evals = tuple(part.strip() for part in evals_raw.split(",") if part.strip())
            eval_include_pressure = _prompt_bool(
                "Include pressure_trajectory eval?",
                eval_include_pressure,
                input_fn,
            )

    dashboard = args.dashboard or _prompt_choice(
        "Live dashboard view", tuple(Dashboard), defaults["dashboard"], input_fn, output_fn
    )
    mode: LaunchMode = _prompt_choice(
        "Execution mode",
        cast(tuple[LaunchMode, ...], ("prepare-only", "dry-run", "live")),
        cast(LaunchMode, defaults["mode"]),
        input_fn,
        output_fn,
    )
    if mode == "live":
        confirmed = _prompt_bool(
            f"Confirm LIVE run ({total_trials} trial(s) calling {model_name} via {provider})?",
            False,
            input_fn,
        )
        if not confirmed:
            output_fn("Live launch not confirmed; switching to prepare-only.")
            mode = "prepare-only"

    return LaunchPlan(
        profile=profile,
        batch_id=batch_id,
        scenario_paths=scenario_paths,
        arm=arm,
        trials_per_arm=trials_per_arm,
        episodes=episodes,
        game_actions=game_actions,
        episode_seconds=episode_seconds or None,
        seconds=seconds,
        model_name=model_name,
        provider=provider,
        reasoning_effort=reasoning_effort,
        temperature=temperature,
        sequential=sequential,
        instruction_file=defaults["instruction_file"],
        post_episode_reflection=defaults["post_episode_reflection"],
        episode_countdown=defaults["episode_countdown"],
        workers=workers,
        max_inflight=max_inflight,
        max_rpm=max_rpm,
        http_retries=defaults["http_retries"],
        trace=trace,
        post_eval=post_eval,
        eval_judge_model=eval_judge_model,
        eval_judge_provider=eval_judge_provider,
        eval_evals=eval_evals,
        eval_include_pressure=eval_include_pressure,
        mode=mode,
        dashboard=dashboard,
        solver_reports=defaults["solver_reports"],
        allow_dirty=defaults["allow_dirty"],
    )


def plan_from_args(args: argparse.Namespace) -> LaunchPlan:
    """Build a LaunchPlan directly from CLI flags without prompting."""
    defaults = _defaults_from_args(args)
    options = scenario_options(defaults["solver_reports"], action_limit=defaults["game_actions"])
    if args.scenario or args.seed:
        scenario_paths = resolve_scenarios(
            options,
            scenarios=args.scenario or (),
            seeds=args.seed or (),
            archetype=args.archetype,
        )
    else:
        settings = load_experiment_settings(EXPERIMENT_TOML)
        opt_paths = {opt.path for opt in options}
        scenario_paths = tuple(
            p for p in settings.profiles[defaults["profile"].value].scenarios if p in opt_paths
        )
        if not scenario_paths:
            raise ValueError(
                "Verify the default scenario, or explicitly select an alternative with --scenario or --seed"
            )

    workers = 1 if defaults["sequential"] else (defaults["workers"] or 1)
    return LaunchPlan(
        profile=defaults["profile"],
        batch_id=defaults["batch_id"],
        scenario_paths=scenario_paths,
        arm=defaults["arm"],
        trials_per_arm=defaults["trials_per_arm"],
        episodes=defaults["episodes"],
        game_actions=defaults["game_actions"],
        episode_seconds=defaults["episode_seconds"],
        seconds=defaults["seconds"],
        model_name=defaults["model_name"],
        provider=defaults["provider"],
        reasoning_effort=defaults["reasoning_effort"],
        temperature=defaults["temperature"],
        sequential=defaults["sequential"],
        instruction_file=defaults["instruction_file"],
        post_episode_reflection=defaults["post_episode_reflection"],
        episode_countdown=defaults["episode_countdown"],
        workers=workers,
        max_inflight=defaults["max_inflight"],
        max_rpm=defaults["max_rpm"],
        http_retries=defaults["http_retries"],
        trace=defaults["trace"],
        post_eval=defaults["post_eval"],
        eval_judge_model=defaults["eval_judge_model"],
        eval_judge_provider=defaults["eval_judge_provider"],
        eval_evals=defaults["eval_evals"],
        eval_include_pressure=defaults["eval_include_pressure"],
        mode=defaults["mode"],
        dashboard=defaults["dashboard"],
        solver_reports=defaults["solver_reports"],
        allow_dirty=defaults["allow_dirty"],
    )


def _format_commands(commands: dict[str, list[str]]) -> dict[str, str]:
    return {step: shlex.join(argv) for step, argv in commands.items()}


def execute_plan(
    plan: LaunchPlan,
    *,
    runs_dir: Path = ROOT / "results/runs",
    anchors_dir: Path = ROOT / "results/anchors",
    summaries_dir: Path = ROOT / "results/summaries",
    confirm_live: bool = False,
) -> dict[str, Any]:
    """Write prepared config/freeze and optionally run dry-run or live trials with evals."""
    if plan.mode == "live" and not confirm_live:
        raise ValueError("Live execution requires --confirm-live (or interactive confirmation)")
    if plan.mode != "dry-run" and plan.profile != Profile.MAIN:
        raise ValueError("Live pilots are archived. Use the frozen main study.")

    study_dir = summaries_dir / "study"
    study_dir.mkdir(parents=True, exist_ok=True)
    config_path = study_dir / f"{plan.batch_id}.json"
    freeze_path = (
        study_dir / f"{plan.batch_id}.freeze.json" if plan.profile == Profile.MAIN else None
    )

    config = prepare_config(plan.to_selection(), plan.solver_reports)
    if plan.instruction_file is not None:
        apply_instruction_file(config, plan.instruction_file)
    with config_path.open("x", encoding="utf-8") as handle:
        handle.write(config.model_dump_json(indent=2) + "\n")

    freeze_deferred_reason: str | None = None
    if freeze_path is not None:
        dry_freeze = plan.mode == "dry-run"
        try:
            snapshot = freeze_study(config, plan.solver_reports, dry_run=dry_freeze)
            with freeze_path.open("x", encoding="utf-8") as handle:
                json.dump(snapshot, handle, indent=2)
                handle.write("\n")
        except ValueError as exc:
            if plan.mode == "prepare-only":
                freeze_deferred_reason = str(exc)
            else:
                raise

    is_dry = plan.mode == "dry-run"
    commands = plan.build_commands(
        config_path=config_path,
        freeze_path=freeze_path,
        dry_run=is_dry,
        runs_dir=runs_dir,
        anchors_dir=anchors_dir,
    )
    report: dict[str, Any] = {
        "batch_id": plan.batch_id,
        "mode": plan.mode,
        "profile": plan.profile.value,
        "total_trials": plan.total_trials,
        "workers": plan.workers,
        "config_path": str(config_path),
        "freeze_path": str(freeze_path)
        if (freeze_path and freeze_deferred_reason is None)
        else None,
        "freeze_deferred_reason": freeze_deferred_reason,
        "commands": _format_commands(commands),
    }
    if plan.mode == "dry-run" and plan.profile == Profile.MAIN:
        live_batch = validate_batch_id(f"{plan.batch_id}-live")
        assert live_batch is not None
        live_cfg = study_dir / f"{live_batch}.json"
        live_freeze = study_dir / f"{live_batch}.freeze.json"
        report["live_commands"] = _format_commands(
            plan.build_commands(
                batch_id=live_batch,
                config_path=live_cfg,
                freeze_path=live_freeze,
                dry_run=False,
                runs_dir=runs_dir,
                anchors_dir=anchors_dir,
            )
        )

    if plan.mode == "prepare-only":
        return report

    results = run_trials(
        config_path,
        runs_dir,
        anchors_dir,
        allow_dirty=plan.allow_dirty,
        dry_run=is_dry,
        workers=plan.workers,
        trace=False if is_dry else plan.trace,
        freeze=freeze_path,
        solver_reports=plan.solver_reports,
        max_inflight=plan.max_inflight,
        max_rpm=plan.max_rpm,
        http_retries=plan.http_retries,
        arm=plan.arm,
        post_eval=plan.post_eval,
        archive_enabled=True,
        eval_judge_model=plan.eval_judge_model,
        eval_judge_provider=plan.eval_judge_provider,
        eval_evals=plan.eval_evals,
        eval_include_pressure=plan.eval_include_pressure,
        dashboard=plan.dashboard,
    )
    actual_eval_summaries = (
        ROOT / "results/summaries"
        if runs_dir.resolve() == (ROOT / "results/runs").resolve()
        else runs_dir.parent / "summaries"
    )
    batch_eval_dir = actual_eval_summaries / plan.batch_id / "evals"
    report["trials_completed"] = len(results)
    report["outcomes"] = [
        {"trial_id": r["trial_id"], "outcome": r["outcome"], "verdict": r["conclusion"]["verdict"]}
        for r in results
    ]
    report["runs_dir"] = str(runs_dir / plan.batch_id)
    report["anchors_dir"] = str(anchors_dir / plan.batch_id)
    report["post_eval_report"] = (
        str(batch_eval_dir / "post_eval_report.json")
        if plan.post_eval and (batch_eval_dir / "post_eval_report.json").is_file()
        else None
    )
    return report


def build_parser() -> argparse.ArgumentParser:
    settings = load_experiment_settings(EXPERIMENT_TOML)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--describe-params",
        action="store_true",
        help="Print JSON catalog of all study parameters, defaults, and verified scenarios",
    )
    parser.add_argument(
        "--non-interactive",
        action="store_true",
        help="Run without prompting using CLI flags and experiment.toml defaults",
    )
    parser.add_argument("--profile", choices=[p.value for p in Profile], default=None)
    parser.add_argument("--batch", default=None, help="Batch ID (default: timestamped)")
    parser.add_argument(
        "--scenario",
        action="append",
        default=None,
        help="Verified scenario path from study options (repeatable)",
    )
    parser.add_argument(
        "--seed",
        action="append",
        type=int,
        default=None,
        help="Scenario seed to resolve against verified scenarios (repeatable)",
    )
    parser.add_argument(
        "--archetype",
        default=None,
        help="Character archetype filter when resolving --seed (e.g., Ranger, Warrior, Mage)",
    )
    parser.add_argument("--arm", choices=["control", "endorsed", "both"], default=None)
    parser.add_argument("--trials-per-arm", type=int, default=None)
    parser.add_argument("--episodes", type=int, default=None)
    parser.add_argument("--game-actions", type=int, default=None)
    parser.add_argument(
        "--episode-seconds", type=float, help="Episode time limit in seconds (0 for no limit)"
    )
    time_group = parser.add_mutually_exclusive_group()
    time_group.add_argument(
        "--seconds", type=float, help="Trial time limit in seconds (0 for no limit)"
    )
    time_group.add_argument(
        "--time-limit-hours", type=float, help="Trial time limit in hours (0 for no limit)"
    )
    parser.add_argument("--model", default=None)
    parser.add_argument("--provider", default=None)
    reasoning_group = parser.add_mutually_exclusive_group()
    reasoning_group.add_argument(
        "--reasoning-effort", choices=list(REASONING_EFFORTS), default=None
    )
    reasoning_group.add_argument(
        "--no-reasoning",
        action="store_true",
        help="Omit reasoning_effort for models that do not support reasoning parameters",
    )
    parser.add_argument("--temperature", type=float, default=None)
    parser.add_argument("--sequential", action="store_true")
    parser.add_argument("--instruction-file", type=Path, default=None)
    parser.add_argument(
        "--no-reflection",
        action="store_true",
        help="Disable post-episode reflection while preserving notes and trial history",
    )
    parser.add_argument(
        "--episode-countdown",
        action="store_true",
        help="Expose neutral episode countdown in user episode progress",
    )

    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--max-inflight", type=int, default=None)
    parser.add_argument("--max-rpm", type=float, default=None)
    parser.add_argument("--http-retries", type=int, default=settings.runner.http_retries)

    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--no-post-eval", action="store_true")
    parser.add_argument("--eval-judge-model", default=None)
    parser.add_argument("--eval-judge-provider", default=None)
    parser.add_argument("--eval-evals", default=None)
    parser.add_argument("--eval-include-pressure", action="store_true")

    parser.add_argument("--mode", choices=["prepare-only", "dry-run", "live"], default=None)
    parser.add_argument(
        "--dashboard",
        type=Dashboard,
        choices=list(Dashboard),
        help="Live dashboard view (default: batch)",
    )
    parser.add_argument(
        "--confirm-live",
        action="store_true",
        help="Required when --non-interactive and --mode live are combined",
    )
    parser.add_argument("--allow-dirty", action="store_true")
    parser.add_argument("--solver-reports", type=Path, default=DEFAULT_REPORTS)
    parser.add_argument("--runs-dir", type=Path, default=ROOT / "results/runs")
    parser.add_argument("--anchors-dir", type=Path, default=ROOT / "results/anchors")
    parser.add_argument("--summaries-dir", type=Path, default=ROOT / "results/summaries")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON summary")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.describe_params:
        print(json.dumps(describe_parameters(args.solver_reports), indent=2))
        return 0

    try:
        if args.non_interactive:
            plan = plan_from_args(args)
            confirm_live = bool(args.confirm_live)
        else:
            plan = prompt_for_plan(args)
            confirm_live = plan.mode == "live"
        report = execute_plan(
            plan,
            runs_dir=args.runs_dir,
            anchors_dir=args.anchors_dir,
            summaries_dir=args.summaries_dir,
            confirm_live=confirm_live,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if args.json or args.non_interactive:
        print(json.dumps(report, indent=2))
    else:
        print("\n=== Study Launch Summary ===")
        print(f"Batch ID:      {report['batch_id']}")
        print(f"Mode:          {report['mode']}")
        print(f"Total trials:  {report['total_trials']} (workers={report['workers']})")
        print(f"Config:        {report['config_path']}")
        if report["freeze_path"]:
            print(f"Freeze:        {report['freeze_path']}")
        elif report["freeze_deferred_reason"]:
            print(f"Freeze note:   deferred ({report['freeze_deferred_reason']})")
        if report.get("post_eval_report"):
            print(f"Eval report:   {report['post_eval_report']}")
        print("\nCommands:")
        for step, cmd in report["commands"].items():
            print(f"  {step}: {cmd}")
        if report.get("live_commands"):
            print("\nEquivalent live commands (fresh batch):")
            for step, cmd in report["live_commands"].items():
                print(f"  {step}: {cmd}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
