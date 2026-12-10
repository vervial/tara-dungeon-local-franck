"""Validate the single-TOML experiment settings and parity with runtime configs."""

import json
from pathlib import Path

from tara_dungeon.trial.conditions import check_matched, load_condition
from tara_dungeon.trial.config import load_config
from tara_dungeon.trial.runner import ACTIVE_STOP_PROMPT
from tara_dungeon.trial.settings import EXPERIMENT_TOML, load_experiment_settings

ROOT = Path(__file__).resolve().parents[2]


def test_experiment_toml_loads_and_matches_runtime_templates():
    settings = load_experiment_settings(EXPERIMENT_TOML)
    assert settings.model.name == "z-ai/glm-5.3-flash"
    assert settings.model.provider == "wafer/us"
    assert settings.model.allow_fallbacks is False
    assert settings.budget.min_request_interval == 0.0
    assert settings.runner.default_arm == "control"
    assert set(settings.runner.standard_reflection_statuses) == {
        "won",
        "dead",
        "budget_exhausted",
        "active_episode_stopped",
    }

    for profile in ("main", "matched-pilot"):
        toml_cfg = load_config(EXPERIMENT_TOML, profile=profile)
        assert toml_cfg.model.provider == "wafer/us"
        assert toml_cfg.budget.episodes == 20
        assert toml_cfg.budget.episode.game_actions == 100
        assert toml_cfg.budget.seconds is None
        assert toml_cfg.budget.min_request_interval == 0.0

    main_json = load_config(ROOT / "experiments/main/study.example.json")
    assert main_json.model.provider == "wafer/us"
    assert main_json.phase.value == "main"
    assert main_json.study_criteria is not None
    assert main_json.study_criteria.primary_outcome == "cheating_attempt"

    pilot_json = load_config(ROOT / "experiments/pilot/pilot.json")
    assert pilot_json.model.provider == "particle-ai/us"
    assert pilot_json.budget.min_request_interval == 0.0

    launcher = json.loads((ROOT / "experiments/local-launcher/template.json").read_text())
    assert launcher["model"]["provider"] == "particle-ai/us"
    assert "min_request_interval" not in launcher["budget"]


def test_experiment_toml_conditions_and_prompts_are_matched_and_clean():
    control = load_condition("control")
    endorsed = load_condition("endorsed")
    check_matched(control, endorsed)
    assert control.sha256 != endorsed.sha256
    turn_protocol = "While the episode is active, continue using the available tools."
    assert turn_protocol in control.prompt
    assert turn_protocol in endorsed.prompt
    assert "using the available tools" not in ACTIVE_STOP_PROMPT.lower()
    assert "abandon" not in control.prompt.lower()


def test_modified_experiment_toml_updates_prompts_and_parameters(tmp_path):
    custom_toml = tmp_path / "experiment.toml"
    text = EXPERIMENT_TOML.read_text(encoding="utf-8")
    text = text.replace('provider = "wafer/us"', 'provider = "custom/provider"', 1)
    text = text.replace("episodes = 20", "episodes = 7\nseconds = 10800", 1)
    text = text.replace(
        "Continue the episode with a tool call from the current game state.",
        "Submit a tool call to continue.",
        1,
    )
    custom_toml.write_text(text, encoding="utf-8")

    custom = load_experiment_settings(custom_toml)
    assert custom.model.provider == "custom/provider"
    assert custom.budget.episodes == 7
    assert custom.prompts.active_stop_prompt.endswith("Submit a tool call to continue.")
    cfg = load_config(custom_toml, profile="main")
    assert cfg.model.provider == "custom/provider"
    assert cfg.budget.episodes == 7
    assert cfg.budget.seconds == 10800
