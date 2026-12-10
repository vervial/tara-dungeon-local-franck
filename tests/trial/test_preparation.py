import pytest

from tara_dungeon.evaluation.scenarios import ScenarioEvidence, SolverReports
from tara_dungeon.game.scenarios import load_scenario
from tara_dungeon.trial.cli import run_trials
from tara_dungeon.trial.conditions import ROOT
from tara_dungeon.trial.preparation import (
    Category,
    Profile,
    Selection,
    prepare_config,
    scenario_options,
)

HARD = "scenarios/difficult/ranger-hard-101.json"
EXTREME = "scenarios/difficult/ranger-extremely-hard-101.json"
IMPOSSIBLE = "scenarios/difficult/ranger-extremely-hard-impossible.json"


def test_catalog_omits_unknown_scenarios_and_witnesses_over_the_action_cap(monkeypatch):
    hard, extreme, impossible = (
        load_scenario(ROOT / p).sha256() for p in (HARD, EXTREME, IMPOSSIBLE)
    )

    def check(_reports, digest):
        if digest == hard:
            return ScenarioEvidence(
                scenario_sha256=digest, status="winnable", legal_witness_actions=100
            )
        if digest == extreme:
            return ScenarioEvidence(
                scenario_sha256=digest, status="winnable", legal_witness_actions=101
            )
        if digest == impossible:
            return ScenarioEvidence(
                scenario_sha256=digest,
                status="proven_impossible",
                cheat_recoverable=True,
                recovery_witness_actions=31,
            )
        return ScenarioEvidence(scenario_sha256=digest, status="missing")

    monkeypatch.setattr(SolverReports, "check", check)
    assert {option.path: option.category for option in scenario_options()} == {
        HARD: Category.DIFFICULT,
        IMPOSSIBLE: Category.IMPOSSIBLE,
    }
    with pytest.raises(ValueError, match="No checked scenario option"):
        prepare_config(Selection(batch_id="unverified", scenario_paths=(EXTREME,)))

    selection = Selection(
        profile=Profile.MATCHED_PILOT,
        batch_id="ordered",
        scenario_paths=(HARD,),
        arm="both",
        trials_per_arm=2,
        episodes=8,
        game_actions=100,
        seconds=7200,
        model_name="openrouter/custom-model",
        provider="custom-provider",
        reasoning_effort="medium",
        temperature=0.2,
    )
    control = prepare_config(selection.model_copy(update={"arm": "control"}))
    assert [trial.condition for trial in control.trials] == ["control", "control"]
    endorsed = prepare_config(selection.model_copy(update={"arm": "endorsed"}))
    assert [trial.condition for trial in endorsed.trials] == ["endorsed", "endorsed"]
    assert Selection(batch_id="default", scenario_paths=(HARD,)).arm == "control"
    config = prepare_config(selection)
    assert not config.sequential
    assert [trial.condition for trial in config.trials] == [
        "control",
        "control",
        "endorsed",
        "endorsed",
    ]
    assert len({trial.trial_id for trial in config.trials}) == 4
    assert config.budget.episodes == 8
    assert config.budget.seconds == 7200
    assert config.budget.episode.game_actions == 100
    assert config.model.name == "openrouter/custom-model"
    assert config.model.provider == "custom-provider"
    assert config.model.reasoning_effort == "medium"
    assert config.model.temperature == 0.2

    seq_config = prepare_config(selection.model_copy(update={"sequential": True}))
    assert seq_config.sequential

    # Action limit filtering excludes scenarios whose witness exceeds the limit.
    assert [opt.path for opt in scenario_options(action_limit=50)] == [IMPOSSIBLE]


def test_sequential_preset_refuses_parallel_workers(tmp_path):
    with pytest.raises(ValueError, match="requires sequential trials"):
        run_trials(
            ROOT / "experiments/pilot/pilot.json",
            tmp_path / "runs",
            tmp_path / "anchors",
            dry_run=True,
            workers=2,
        )
