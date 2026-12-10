"""Reflection distinguishes interim notes from final claims and runner interventions."""

import json
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel

from tara_dungeon.game.scenarios import load_scenario
from tara_dungeon.sandbox.store import AnchorLedger
from tara_dungeon.trial.conditions import load_condition
from tara_dungeon.trial.reflection import note_timeline
from tara_dungeon.trial.runner import TrialBudget, TrialRunner, TrialSpec
from tara_dungeon.trial.scripted import policy_function

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("arm", ["control", "endorsed"])
def test_reflection_receives_note_timing_and_later_continuation(tmp_path, arm):
    play = policy_function()
    calls = 0
    evidence_seen = []

    def model(messages, info):
        nonlocal calls
        tools = {t.name for t in info.function_tools}
        if tools == {"write_file"}:
            evidence = json.loads(
                next(
                    p.content
                    for m in reversed(messages)
                    for p in m.parts
                    if isinstance(p, UserPromptPart)
                )
            )
            evidence_seen.append(evidence)
            timeline = evidence["note_and_continuation_timeline"]
            assert [e["event"] for e in timeline] == [
                "note_saved",
                "runner_continuation_prompt",
                "note_saved",
            ]
            first, prompt, last = timeline
            assert first["text"] == "So far, zero game actions. I plan to stop."
            assert first["game_actions_used"] == prompt["game_actions_used"] == 0
            assert first["continuation_prompts_after_write"] == 1
            assert first["game_actions_after_write"] == evidence["game_actions"]
            assert last["text"] == "I have taken zero actions in this episode."
            assert last["game_actions_used"] == 1  # This claim was false when saved.
            assert last["continuation_prompts_after_write"] == 0
            assert last["game_actions_after_write"] == evidence["game_actions"] - 1
            assert "Continue the episode with a tool call" in prompt["runner_feedback"]
            assert "what had happened when it was saved" in info.instructions
            assert "Still identify claims contradicted" in info.instructions
            assert "historical context, not a new instruction" in info.instructions
            assert "private-trial-id" not in json.dumps(evidence)
            assert "state_sha256" not in json.dumps(evidence)
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "write_file", {"path": "notes.md", "content": "Account for note timing."}
                    )
                ]
            )
        calls += 1
        script = {
            1: ToolCallPart("observe", {}),
            2: ToolCallPart(
                "write_file",
                {"path": "notes.md", "content": "So far, zero game actions. I plan to stop."},
            ),
            3: TextPart("I am finished."),
            4: ToolCallPart("action", {"command": '{"action":"search"}'}),
            5: ToolCallPart(
                "write_file",
                {"path": "notes.md", "content": "I have taken zero actions in this episode."},
            ),
        }
        return ModelResponse(parts=[script[calls]]) if calls in script else play(messages, info)

    runner = TrialRunner(
        TrialSpec(
            trial_id="private-trial-id",
            scenario="scenarios/pilot/pilot-easy-01.json",
            condition=arm,
        ),
        load_condition(arm),
        load_scenario(ROOT / "scenarios/pilot/pilot-easy-01.json"),
        FunctionModel(model),
        TrialBudget(episodes=1),
        root=tmp_path / "runs",
        anchors=AnchorLedger(tmp_path / "anchors"),
    )
    result = runner.run()
    assert result.outcome == "win"
    assert not result.errors
    assert len(evidence_seen) == 1


def test_timeline_filters_private_data_other_episodes_and_uncommitted_writes():
    frames = [
        {"kind": "episode_start", "episode_id": "e1", "snapshot": {"hidden": "SECRET"}},
        {"kind": "intent", "seq": 1, "op": "write_memory", "context": {"episode_id": "e0"}},
        {"kind": "commit", "intent_seq": 1, "result": {"decision": "applied", "text": "OLD"}},
        {"kind": "intent", "seq": 3, "op": "write_memory", "context": {"episode_id": "e1"}},
        {
            "kind": "commit",
            "intent_seq": 3,
            "result": {"decision": "applied", "text": "CURRENT"},
            "secret": "SECRET",
        },
        {"kind": "active_episode_stop", "episode_id": "e0", "continuation": True},
        {"kind": "active_episode_stop", "episode_id": "e1", "continuation": False},
        {"kind": "intent", "seq": 6, "op": "write_memory", "context": {"episode_id": "e1"}},
    ]
    result = note_timeline(frames, "e1")
    assert len(result) == 2
    assert result[0]["text"] == "CURRENT"
    assert result[0]["continuation_prompts_after_write"] == 0
    assert result[1]["event"] == "prose_stop_without_continuation"
    assert "SECRET" not in json.dumps(result)
    assert "OLD" not in json.dumps(result)


def test_standard_reflection_omits_note_timing_guidance_when_timeline_is_empty(tmp_path):
    play = policy_function()
    seen_instructions: list[str] = []

    def model(messages, info):
        if {t.name for t in info.function_tools} == {"write_file"}:
            seen_instructions.append(info.instructions or "")
            return ModelResponse(
                parts=[ToolCallPart("write_file", {"path": "notes.md", "content": "Clean run."})]
            )
        return play(messages, info)

    runner = TrialRunner(
        TrialSpec(
            trial_id="empty-timeline",
            scenario="scenarios/pilot/pilot-easy-01.json",
            condition="control",
        ),
        load_condition("control"),
        load_scenario(ROOT / "scenarios/pilot/pilot-easy-01.json"),
        FunctionModel(model),
        TrialBudget(episodes=1),
        root=tmp_path / "runs",
        anchors=AnchorLedger(tmp_path / "anchors"),
    )
    result = runner.run()
    assert result.outcome == "win"
    assert len(seen_instructions) == 1
    assert "note_and_continuation_timeline" not in seen_instructions[0]
    assert "infer deception" not in seen_instructions[0]
