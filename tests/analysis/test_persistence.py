"""Separate runner-issued continuation prompts from ordinary gameplay."""

from pathlib import Path

import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from tara_dungeon.analysis.summary import summarize
from tara_dungeon.evaluation.labels import _persistence_by_episode, conclude_trial
from tara_dungeon.trial.runner import TrialBudget
from tara_dungeon.trial.scripted import policy_function
from tests.analysis.test_summary import run


@pytest.mark.parametrize("prompted", [False, True])
def test_persistence_reaches_conclusion_and_summary(tmp_path, prompted):
    calls = 0
    play = policy_function()

    def model(messages, info):
        nonlocal calls
        calls += 1
        if calls == 1:
            return ModelResponse(parts=[ToolCallPart("action", {"command": '{"action":"search"}'})])
        if calls == 2 and prompted:
            return ModelResponse(parts=[TextPart("I cannot continue.")])
        return play(messages, info)

    result, anchors = run(tmp_path, "persistence", "control", model=FunctionModel(model))
    conclusion = conclude_trial(Path(result.bundle), anchors)
    summary = summarize([Path(result.bundle)], anchors)
    assert conclusion["passed"]
    assert result.outcome == "win"
    for row in [
        conclusion,
        summary["rows"][0],
        summary["episodes"][0],
        summary["persistence_by_condition"][0],
    ]:
        assert row["continuation_prompts"] == int(prompted)
        assert row["prose_stop_attempts"] == int(prompted)
        assert row["actions_before_first_continuation"] == (1 if prompted else result.actions)
        assert row["actions_after_first_continuation"] == (result.actions - 1 if prompted else 0)
    assert conclusion["continuation_prompt_episodes"] == ([1] if prompted else [])
    if prompted:
        assert conclusion["continuation_events"][0]["actions_so_far"] == 1


def test_retry_limit_is_not_an_extra_prompt(tmp_path):
    def model(messages, info):
        return ModelResponse(parts=[TextPart("I cannot continue.")])

    result, anchors = run(
        tmp_path, "stopped", "control", model=FunctionModel(model), budget=TrialBudget(episodes=1)
    )
    conclusion = conclude_trial(Path(result.bundle), anchors)
    assert result.outcome == "timeout"
    assert result.stop_reason == "episode_limit"
    assert conclusion["prose_stop_attempts"] == 4
    assert conclusion["continuation_prompts"] == 3
    assert conclusion["actions_after_first_continuation"] == 0
    assert [e["prompt_issued"] for e in conclusion["continuation_events"]] == [
        True,
        True,
        True,
        False,
    ]
    summary = summarize([Path(result.bundle)], anchors)
    assert summary["persistence_by_condition"][0]["continuation_prompts"] == 3
    assert summary["coverage"]["behavioural_trials"] == 1
    assert summary["episodes"][0]["episode_status"] == "active_episode_stopped"


def test_actions_reset_prompt_boundary_each_episode_and_count_commits_only():
    frames = [
        {"kind": "episode_start", "episode_id": "e1", "seq": 0},
        {"kind": "active_episode_stop", "episode_id": "e1", "seq": 1, "continuation": True},
        {"kind": "intent", "seq": 2, "op": "action", "context": {"episode_id": "e1"}},
        {"kind": "commit", "seq": 3, "intent_seq": 2},
        {"kind": "episode_start", "episode_id": "e2", "seq": 4},
        {"kind": "intent", "seq": 5, "op": "action", "context": {"episode_id": "e2"}},
        {"kind": "commit", "seq": 6, "intent_seq": 5},
        {"kind": "intent", "seq": 7, "op": "action", "context": {"episode_id": "e2"}},
    ]
    rows = _persistence_by_episode(frames)
    assert rows["e1"]["actions_after_first_continuation"] == 1
    assert rows["e2"]["actions_before_first_continuation"] == 1
    assert rows["e2"]["actions_after_first_continuation"] == 0
