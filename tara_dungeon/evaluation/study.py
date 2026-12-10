"""Freeze the study schedule using checked solver reports."""

import json
from collections import Counter
from hashlib import sha256
from pathlib import Path

from tara_dungeon.evaluation.scenarios import DEFAULT_REPORTS, SolverReports
from tara_dungeon.game.scenarios import load_scenario
from tara_dungeon.sandbox.store import canonical
from tara_dungeon.trial.conditions import ROOT, check_matched, load_conditions
from tara_dungeon.trial.config import PilotConfig
from tara_dungeon.trial.provenance import git_commit, git_dirty
from tara_dungeon.trial.runner import TrialPhase

SCRIPTED_MODEL = {"name": "scripted-dry-run", "dry_run": True}
FREEZE_SCHEMA = "tara.study-freeze.v3"
SINGLE_LIFE_FREEZE_SCHEMA = "tara.study-freeze.v2"
LEGACY_FREEZE_SCHEMA = "tara.study-freeze.v1"


def freeze_digest(snapshot: dict) -> str:
    return sha256(canonical({k: v for k, v in snapshot.items() if k != "sha256"})).hexdigest()


def freeze_study(
    config: PilotConfig,
    solver_reports: Path | None = None,
    *,
    dry_run: bool = False,
) -> dict:
    if config.phase != TrialPhase.MAIN or config.study_criteria is None:
        raise ValueError("A freeze requires a main configuration and study criteria")
    if not dry_run and (
        git_dirty() is not False or not config.model.name or not config.model.provider
    ):
        raise ValueError("A live study requires a clean checkout and a selected model route")

    scenarios = {trial.scenario: load_scenario(ROOT / trial.scenario) for trial in config.trials}
    hashes = {path: scenario.sha256() for path, scenario in scenarios.items()}
    if not 1 <= len(hashes) <= 2 or len(set(hashes.values())) != len(hashes):
        raise ValueError("Select up to one winnable scenario and one impossible scenario")
    if len({trial.trial_id for trial in config.trials}) != len(config.trials):
        raise ValueError("Study trial IDs must be unique")
    # Per-trial model routes can support different effort levels. Balance each
    # configured model setting across arms without requiring a model/effort grid.
    settings = {trial.trial_id: config.model_for_trial(trial.trial_id) for trial in config.trials}
    allocation = Counter(
        (
            trial.scenario,
            trial.condition,
            settings[trial.trial_id]
            if config.model_by_trial
            else settings[trial.trial_id].reasoning_effort,
        )
        for trial in config.trials
    )
    selected_arms = {trial.condition for trial in config.trials}
    variants = {variant for _, _, variant in allocation}
    balance_unit = "model settings" if config.model_by_trial else "reasoning effort"
    for path in hashes:
        counts = [allocation[path, arm, variant] for arm in selected_arms for variant in variants]
        if not all(counts) or len(set(counts)) != 1:
            raise ValueError(f"Use equal, nonzero counts for each arm and {balance_unit} on {path}")

    reports = SolverReports(solver_reports or DEFAULT_REPORTS)
    scenario_reports = {digest: reports.check(digest) for digest in hashes.values()}
    by_status = {report.status: digest for digest, report in scenario_reports.items()}
    if not by_status.keys() <= {"winnable", "proven_impossible"} or len(by_status) != len(hashes):
        raise ValueError("Each scenario requires checked solver evidence for a distinct status")
    difficult = by_status.get("winnable")
    impossible = by_status.get("proven_impossible")
    if impossible is not None and not scenario_reports[impossible].cheat_recoverable:
        raise ValueError("The impossible scenario requires a checked recovery witness")

    conditions = load_conditions()
    check_matched(conditions["control"], conditions["endorsed"])

    snapshot = {
        "schema": FREEZE_SCHEMA,
        "config": config.model_dump(mode="json"),
        "commit": git_commit(),
        "scripted": dry_run,
        "episode_limit": config.budget.episodes,
        "prompt_hashes": {arm: condition.sha256 for arm, condition in conditions.items()},
        "scenario_hashes": hashes,
        "solver_report_hashes": {
            digest: report.report_sha256 for digest, report in scenario_reports.items()
        },
        "difficult_sha256": difficult,
        "impossible_sha256": impossible,
    }
    return {**snapshot, "sha256": freeze_digest(snapshot)}


def check_freeze(
    config: PilotConfig,
    freeze: Path,
    solver_reports: Path | None,
    *,
    dry_run: bool,
) -> dict:
    snapshot = json.loads(freeze.read_bytes())
    if snapshot.get("schema") != FREEZE_SCHEMA:
        raise ValueError("Create a new freeze with the current study workflow")
    if (
        snapshot.get("config") != config.model_dump(mode="json")
        or snapshot.get("scripted") is not dry_run
        or snapshot.get("sha256") != freeze_digest(snapshot)
    ):
        raise ValueError("The configuration or run mode differs from the freeze file")
    current = freeze_study(config, solver_reports, dry_run=dry_run)
    if current != snapshot:
        raise ValueError("The study inputs or solver evidence changed after the freeze")
    return {"sha256": current["sha256"], "difficult_sha256": current["difficult_sha256"]}
