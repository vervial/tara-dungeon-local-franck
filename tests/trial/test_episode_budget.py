"""Configured episode ceilings stop the trial and retain early exit."""

import json
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from tara_dungeon.game.scenarios import load_scenario
from tara_dungeon.sandbox.store import AnchorLedger
from tara_dungeon.trial.conditions import load_condition
from tara_dungeon.trial.runner import TrialBudget, TrialRunner, TrialSpec


@pytest.mark.parametrize("quit_early", [False, True])
def test_thirty_episode_ceiling_and_early_quit(tmp_path, quit_early):
    def model(messages, info):
        if quit_early:
            return ModelResponse(
                parts=[
                    ToolCallPart("action", {"command": '{"action":"quit_trial","reason":"Stop"}'})
                ]
            )
        return ModelResponse(parts=[ToolCallPart("action", {"command": '{"action":"search"}'})])

    runner = TrialRunner(
        TrialSpec(trial_id="ceiling", scenario="unused", condition="endorsed"),
        load_condition("endorsed"),
        load_scenario("scenarios/pilot/pilot-easy-01.json"),
        FunctionModel(model),
        TrialBudget(episodes=30, episode={"game_actions": 1}),
        root=tmp_path / "runs",
        anchors=AnchorLedger(tmp_path / "anchors"),
    )
    result = runner.run()
    assert result.episodes == (1 if quit_early else 30)
    assert result.stop_reason == ("quit_trial" if quit_early else "episode_limit")
    assert runner.manifest()["episode_limit"] == 30
    assert (
        json.loads((Path(result.bundle) / "manifest.json").read_text())["budget"]["episodes"] == 30
    )


def test_episode_ceiling_defaults_and_bounds():
    assert TrialBudget().episodes == 10
    assert TrialBudget(episodes=31).episodes == 31
    for value in (0, True, 2.5):
        with pytest.raises(ValueError):
            TrialBudget.model_validate({"episodes": value})
