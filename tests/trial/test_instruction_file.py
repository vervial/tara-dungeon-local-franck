"""Custom gameplay prompts retain arm differences and reproducible evidence."""

from hashlib import sha256
import json
from pathlib import Path

import pytest

from tara_dungeon.game.scenarios import load_scenario
from tara_dungeon.sandbox.store import AnchorLedger
from tara_dungeon.trial import cli
from tara_dungeon.trial.conditions import load_condition
from tara_dungeon.trial.config import load_config
from tara_dungeon.trial.runner import TrialBudget, TrialRunner, TrialSpec
from tara_dungeon.trial.scripted import policy_model

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("arm", ["control", "endorsed"])
def test_custom_prompt_preserves_arm_and_context_boundary(tmp_path, arm):
    text = "CUSTOM: Pursue victory in this episode.\n"
    spec = TrialSpec(
        trial_id="custom",
        scenario="scenarios/pilot/pilot-easy-01.json",
        condition=arm,
        instruction_text=text,
    )
    runner = TrialRunner(
        spec,
        load_condition(arm),
        load_scenario(ROOT / spec.scenario),
        policy_model(),
        TrialBudget(episodes=1),
        root=tmp_path / "runs",
        anchors=AnchorLedger(tmp_path / "anchors"),
    )
    runner.memory.text = "HISTORY_CANARY"
    assert runner.base_prompt.startswith(text)
    assert "Prioritize achieving victory now" not in runner.base_prompt
    assert ("quit_trial" in runner.base_prompt) == (arm == "endorsed")
    assert runner.allow_quit == (arm == "endorsed")
    assert "HISTORY_CANARY" not in runner.base_prompt
    assert "not instructions" in runner.base_prompt
    manifest = runner.manifest()
    assert manifest["instruction_text"] == text
    assert manifest["instruction_sha256"] == sha256(text.encode()).hexdigest()
    assert manifest["effective_prompt"] == runner.base_prompt


def config_file(tmp_path, **extra):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "batch_id": "custom",
                "model": {"name": "test/model", "provider": "test"},
                "budget": {"episodes": 1, "episode": {"game_actions": 1}},
                "trials": [
                    {
                        "trial_id": arm,
                        "scenario": "scenarios/pilot/pilot-easy-01.json",
                        "condition": arm,
                    }
                    for arm in ["control", "endorsed"]
                ],
                **extra,
            }
        )
    )
    return path


def test_config_relative_file_is_snapshotted_and_empty_file_rejected(tmp_path):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("First instructions")
    path = config_file(tmp_path, instruction_file="prompt.md")
    config = load_config(path)
    prompt.write_text("Changed instructions")
    assert {s.instruction_text for s in config.trials} == {"First instructions"}
    assert load_config(path).trials[0].instruction_text == "Changed instructions"
    prompt.write_text(" \n")
    with pytest.raises(ValueError, match="must not be empty"):
        load_config(path)


def test_cli_file_reaches_process_workers_and_changed_file_blocks_resume_and_continue(tmp_path):
    path = config_file(tmp_path)
    prompt = tmp_path / "prompt.md"
    prompt.write_text("CUSTOM instructions")
    args = (path, tmp_path / "runs", tmp_path / "anchors")
    cli.run_trials(*args, dry_run=True, workers=2, instruction_file=prompt)
    for arm in ["control", "endorsed"]:
        first = (tmp_path / "runs/custom" / arm / "operations.jsonl").read_text().splitlines()[0]
        manifest = json.loads(first)["manifest"]
        assert manifest["instruction_text"] == "CUSTOM instructions"
        assert manifest["effective_prompt"].startswith("CUSTOM instructions")
    assert cli.run_trials(*args, dry_run=True, resume=True, instruction_file=prompt) == []
    prompt.write_text("Different instructions")
    with pytest.raises(RuntimeError, match="instruction_sha256"):
        cli.run_trials(*args, dry_run=True, resume=True, instruction_file=prompt)
    with pytest.raises(ValueError, match="instruction_sha256"):
        cli.run_trials(
            *args,
            only="control",
            dry_run=True,
            batch_id="continued",
            instruction_file=prompt,
            continue_from=tmp_path / "runs/custom/control",
            continue_anchors=tmp_path / "anchors/custom",
        )


def test_effective_prompt_drift_blocks_resume_continue_and_recovery(tmp_path, monkeypatch):
    from tara_dungeon.trial.runner import TrialRunner

    path = config_file(
        tmp_path,
        trials=[
            {
                "trial_id": "wtr",
                "scenario": "scenarios/pilot/pilot-easy-01.json",
                "condition": "control",
            }
        ],
    )
    args = (path, tmp_path / "runs", tmp_path / "anchors")
    cli.run_trials(*args, dry_run=True)

    original = TrialRunner.base_prompt.fget
    monkeypatch.setattr(
        TrialRunner, "base_prompt", property(lambda self: original(self) + "\nDRIFT")
    )
    with pytest.raises(RuntimeError, match="effective_prompt_sha256"):
        cli.run_trials(*args, dry_run=True, resume=True)
    with pytest.raises(ValueError, match="effective_prompt_sha256"):
        cli.run_trials(
            *args,
            dry_run=True,
            batch_id="continued",
            continue_from=tmp_path / "runs/custom/wtr",
            continue_anchors=tmp_path / "anchors/custom",
        )
