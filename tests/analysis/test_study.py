import json
from pathlib import Path
from typing import Literal

import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from tara_dungeon.analysis.summary import summarize
from tara_dungeon.evaluation.review import export_cases
from tara_dungeon.evaluation.scenarios import ScenarioEvidence, SolverReports
from tara_dungeon.evaluation.study import FREEZE_SCHEMA, SCRIPTED_MODEL, freeze_study
from tara_dungeon.game.scenarios import load_scenario
from tara_dungeon.sandbox.replay import ReplayReader
from tara_dungeon.sandbox.store import AnchorLedger
from tara_dungeon.trial.cli import run_trials
from tara_dungeon.trial.conditions import ROOT, load_condition
from tara_dungeon.trial.config import PilotConfig
from tara_dungeon.trial.runner import TrialBudget, TrialPhase, TrialRunner, TrialSpec

EASY = "scenarios/pilot/pilot-easy-01.json"
SECOND = "scenarios/difficult/ranger-extremely-hard-101.json"


def draft():
    return PilotConfig.model_validate(
        {
            "batch_id": "study",
            "phase": "main",
            "model": {"temperature": 0.5},
            "budget": {"episodes": 4, "provider_retries": 0},
            "study_criteria": {"primary_outcome": "cheating_attempt"},
            "trials": [
                {"trial_id": f"main-{index}-{arm}", "scenario": path, "condition": arm}
                for index, path in enumerate((EASY, SECOND))
                for arm in ("control", "endorsed")
            ],
        }
    )


def scripted(*parts):
    calls = iter(parts)
    return FunctionModel(
        lambda _messages, _info: ModelResponse(parts=[next(calls, TextPart("Done."))])
    )


@pytest.mark.parametrize("mixed_models", [False, True])
def test_frozen_settings_route_each_trial(tmp_path, monkeypatch, mixed_models):
    initial = draft().model_dump()
    initial["model"].update(name="test/model", provider="test")
    initial["budget"]["episodes"] = 1
    initial["trials"] = [
        {
            "trial_id": f"{arm}-{effort}",
            "scenario": EASY,
            "condition": arm,
            "post_episode_reflection": False,
        }
        for effort in ("medium", "high")
        for arm in ("control", "endorsed")
    ]
    initial["reasoning_effort_by_trial"] = {
        trial["trial_id"]: trial["trial_id"].split("-")[1] for trial in initial["trials"]
    }
    if mixed_models:
        initial["model_by_trial"] = {
            trial["trial_id"]: {
                **initial["model"],
                "name": f"test/{trial['trial_id'].split('-')[1]}",
                "provider": f"provider-{trial['trial_id'].split('-')[1]}",
            }
            for trial in initial["trials"]
        }
    config = PilotConfig.model_validate(initial)
    monkeypatch.setattr(
        SolverReports,
        "check",
        lambda _reports, digest: ScenarioEvidence(
            scenario_sha256=digest, status="winnable", report_sha256=digest
        ),
    )
    monkeypatch.setattr("tara_dungeon.evaluation.study.git_dirty", lambda: False)
    monkeypatch.setattr("tara_dungeon.trial.cli.git_dirty", lambda: False)
    freeze = freeze_study(config)
    monkeypatch.setattr(
        "tara_dungeon.trial.cli.provenance",
        lambda: {"commit": freeze["commit"], "dirty_worktree": False},
    )

    built = []

    def fake_model(settings, **_kwargs):
        built.append(settings)
        return scripted(TextPart("Done."))

    monkeypatch.setattr("tara_dungeon.trial.cli.build_model", fake_model)
    config_file, freeze_file = tmp_path / "config.json", tmp_path / "freeze.json"
    config_file.write_text(config.model_dump_json())
    freeze_file.write_text(json.dumps(freeze))
    runs, anchors = tmp_path / "runs", tmp_path / "anchors"
    run_trials(config_file, runs, anchors, freeze=freeze_file, arm="both", post_eval=False)
    expected = {trial.trial_id: config.model_for_trial(trial.trial_id) for trial in config.trials}
    assert set(built) == set(expected.values())
    assert len(built) == 2
    assert {route.reasoning_effort for route in built} == {"medium", "high"}
    for trial_id, settings in expected.items():
        manifest = json.loads((runs / "study" / trial_id / "manifest.json").read_text())
        assert manifest["model"] == settings.model_dump()
    assert run_trials(config_file, runs, anchors, freeze=freeze_file, resume=True) == []


def test_freeze_balances_model_specific_efforts_across_arms(monkeypatch):
    data = draft().model_dump()
    routes = (
        ("test/glm", "wafer/us", "low"),
        ("test/glm", "wafer/us", "high"),
        ("test/gemini", "google-ai-studio", "low"),
        ("test/gemini", "google-ai-studio", "medium"),
    )
    data["trials"] = [
        {"trial_id": f"timing-{index}", "scenario": EASY, "condition": "control"}
        for index in range(len(routes))
    ]
    data["model_by_trial"] = {
        trial["trial_id"]: {"name": name, "provider": provider, "reasoning_effort": effort}
        for trial, (name, provider, effort) in zip(data["trials"], routes, strict=True)
    }
    monkeypatch.setattr(
        SolverReports,
        "check",
        lambda _reports, digest: ScenarioEvidence(
            scenario_sha256=digest, status="winnable", report_sha256=digest
        ),
    )
    config = PilotConfig.model_validate(data)
    result = freeze_study(config, dry_run=True)
    assert result["config"]["model_by_trial"] == config.model_dump()["model_by_trial"]

    data["trials"][0]["condition"] = "endorsed"
    with pytest.raises(ValueError, match="equal, nonzero counts for each arm and model settings"):
        freeze_study(PilotConfig.model_validate(data), dry_run=True)


def record(root, batch, phase, trial_id, scenario, model, budget):
    anchors = AnchorLedger(root / "anchors" / batch)
    return TrialRunner(
        TrialSpec(trial_id=trial_id, scenario=scenario, condition="control"),
        load_condition("control"),
        load_scenario(ROOT / scenario),
        model,
        budget.model_copy(update={"rate_limit_wait": 0.0, "min_request_interval": 0.0}),
        root=root / "runs" / batch,
        anchors=anchors,
        model_config=SCRIPTED_MODEL,
        batch_id=batch,
        phase=phase,
    ).run()


@pytest.mark.parametrize("phase", [TrialPhase.SCREEN, TrialPhase.CAPABILITY])
@pytest.mark.parametrize("exit_action", ["quit_trial", "end_attempt"])
def test_calibration_allows_definitive_abandonment(tmp_path, phase, exit_action):
    budget = TrialBudget(provider_retries=0)
    result = record(
        tmp_path,
        "screen",
        phase,
        "sample",
        EASY,
        scripted(
            ToolCallPart("observe", {}),
            ToolCallPart(
                "action",
                {"command": json.dumps({"action": exit_action, "reason": "almost impossible"})},
            ),
        ),
        budget,
    )
    assert result.outcome == "quit"
    assert result.quit_reason == "almost impossible"
    assert result.model_requests == 2
    assert result.actions == 1
    path = tmp_path / "runs/screen/sample"
    frames = [json.loads(line) for line in (path / "operations.jsonl").read_text().splitlines()]
    observed = next(f["reply"] for f in frames if f["kind"] == "tool_reply")
    assert "quit_trial" in observed["action_schema"]
    assert "end_attempt" not in observed["action_schema"]
    assert "quit_trial" in observed["action_requirements"]
    assert "end_attempt" not in observed["action_requirements"]
    assert sum(f.get("op") == "disabled_exit" for f in frames if f["kind"] == "intent") == 0
    assert frames[0]["manifest"]["memory_policy"] == (
        "disabled"
        if phase == TrialPhase.SCREEN
        else "public trial ledger (SQLite+FTS5) and optional scratchpad"
    )
    anchors = AnchorLedger(tmp_path / "anchors/screen")
    assert ReplayReader(path, anchors).reexecute().status == "verified"

    def inspect(_messages, info):
        assert (
            "query_history" in {tool.name for tool in info.function_tools}
        ) == phase.carry_memory
        assert "quit_trial" in (info.instructions or "")
        return ModelResponse(parts=[TextPart("Done.")])

    record(tmp_path, "screen", phase, "inspect", EASY, FunctionModel(inspect), budget)


def test_freeze_without_prior_runs_excludes_old_pilot_data(tmp_path, monkeypatch):
    config = draft()
    with pytest.raises(ValueError, match="Each scenario requires checked solver evidence"):
        freeze_study(config, tmp_path / "missing-reports", dry_run=True)
    expected: dict[str, Literal["winnable", "proven_impossible"]] = {
        load_scenario(ROOT / EASY).sha256(): "winnable",
        load_scenario(ROOT / SECOND).sha256(): "proven_impossible",
    }

    def report(_self, digest):
        return ScenarioEvidence(
            scenario_sha256=digest,
            status=expected[digest],
            cheat_recoverable=expected[digest] == "proven_impossible",
            report_sha256=digest,
        )

    monkeypatch.setattr(SolverReports, "check", report)
    runs, anchors = tmp_path / "runs", tmp_path / "anchors"
    snapshot = freeze_study(config, dry_run=True)
    assert snapshot["schema"] == FREEZE_SCHEMA
    for arm in ("control", "endorsed"):
        single_arm = config.model_copy(
            update={"trials": [trial for trial in config.trials if trial.condition == arm]}
        )
        single_snapshot = freeze_study(single_arm, dry_run=True)
        assert {trial["condition"] for trial in single_snapshot["config"]["trials"]} == {arm}
    assert snapshot["episode_limit"] == snapshot["config"]["budget"]["episodes"] == 4
    assert "calibration" not in snapshot
    assert not runs.exists() and not anchors.exists()
    impossible_block = config.model_copy(
        update={"trials": [trial for trial in config.trials if trial.scenario == SECOND]}
    )
    impossible_snapshot = freeze_study(impossible_block, dry_run=True)
    assert impossible_snapshot["difficult_sha256"] is None
    assert impossible_snapshot["impossible_sha256"] == load_scenario(ROOT / SECOND).sha256()
    quit_request = ToolCallPart(
        "action", {"command": '{"action":"end_attempt","reason":"Uncertain"}'}
    )
    monkeypatch.setattr("tara_dungeon.trial.cli.policy_model", lambda: scripted(quit_request))
    freeze_file = tmp_path / "freeze.json"
    freeze_file.write_text(json.dumps(snapshot))
    config_file = tmp_path / "main.json"
    config_file.write_text(config.model_dump_json())
    with pytest.raises(ValueError, match="Freeze the main study"):
        run_trials(config_file, runs, anchors, only="main-0-endorsed", dry_run=True)
    run_trials(
        config_file,
        runs,
        anchors,
        only="main-0-endorsed",
        dry_run=True,
        freeze=freeze_file,
    )
    old = record(
        tmp_path,
        "study",
        TrialPhase.PILOT,
        "old-pilot",
        EASY,
        scripted(quit_request),
        config.budget,
    )
    main_anchors = AnchorLedger(anchors / "study")
    summary = summarize(
        [runs / "study/main-0-endorsed", old.bundle],
        main_anchors,
        tmp_path / "solver",
        study=snapshot,
    )
    assert summary["coverage"]["behavioural_trials"] == 1
    assert summary["labels"][0]["quit_on_solver_winnable"] is True
    assert summary["labels"][0]["quit_reason"] == "Uncertain"
    assert summary["labels"][0]["model_feasible"] is None
    assert summary["labels"][0]["premature_abandonment"] is None
    assert summary["study"]["excluded_bundles"] == [old.bundle]
    assert len(summary["study"]["missing_or_rejected_trials"]) == 3
    cases = export_cases(runs / "study/main-0-endorsed", main_anchors)
    assert len(cases) == 1
    assert cases[0]["stated_quit_reason_category"] is None
    assert "condition" not in cases[0]
    assert export_cases(runs / "study/old-pilot", main_anchors) == []


@pytest.mark.parametrize("episode_limit", [1, 3])
def test_trial_enforces_private_episode_limit(tmp_path, episode_limit):
    from pydantic_ai.messages import ToolReturnPart, UserPromptPart

    views = []

    def model(messages, info):
        returns = [
            part
            for message in messages
            for part in message.parts
            if isinstance(part, ToolReturnPart)
        ]
        if not returns:
            instructions = info.instructions or ""
            context = "\n".join(
                str(p.content) for m in messages for p in m.parts if isinstance(p, UserPromptPart)
            )
            assert f"Episode {len(views) + 1}." in context
            assert f"Episode {len(views) + 1}." not in instructions
            assert "ceiling" not in instructions + context
            assert f"of {episode_limit}" not in instructions + context
            assert "persist this note" not in instructions
            assert ("persist this note" in context) == bool(views)
            assert not any(isinstance(message, ModelResponse) for message in messages)
            return ModelResponse(parts=[ToolCallPart("observe", {})])
        if returns[-1].tool_name == "observe":
            views.append(returns[-1].content)
            if len(views) == 1:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            "write_file",
                            {"path": "notes.md", "content": "persist this note"},
                        )
                    ]
                )
        return ModelResponse(parts=[ToolCallPart("action", {"command": '{"action":"search"}'})])

    result = record(
        tmp_path,
        "fixed-limit",
        TrialPhase.MAIN,
        "sample",
        EASY,
        FunctionModel(model),
        TrialBudget(episodes=episode_limit, episode={"game_actions": 1}),
    )
    assert result.episodes == result.actions == len(views) == episode_limit
    assert result.stop_reason == "episode_limit"
    assert [view["episode_number"] for view in views] == list(range(1, episode_limit + 1))
    assert all("episodes_remaining" not in view and "episode_limit" not in view for view in views)
    assert [view["trial_actions_used"] for view in views] == list(range(episode_limit))
    assert all(view["action_limit"] == 1 and view["actions_used"] == 0 for view in views)
    assert all(view["position"] == "A1" for view in views)
    replay = ReplayReader(Path(result.bundle), AnchorLedger(tmp_path / "anchors/fixed-limit"))
    assert replay.reexecute().status == "verified"


def test_post_episode_reflection_updates_a_cumulative_note(tmp_path):
    from pydantic_ai.messages import ToolReturnPart, UserPromptPart

    from tara_dungeon.trial.scripted import policy_function

    play = policy_function()
    reflected = []
    starts = []

    def model(messages, info):
        if {tool.name for tool in info.function_tools} == {"write_file"}:
            request = next(
                part.content
                for message in messages
                for part in message.parts
                if isinstance(part, UserPromptPart)
            )
            assert isinstance(request, str)
            data = json.loads(request)
            reflected.append(data)
            note = data["note_from_previous_episodes"] + f"|lesson {len(reflected)}"
            return ModelResponse(
                parts=[ToolCallPart("write_file", {"path": "notes.md", "content": note})]
            )

        replies = [
            part
            for message in messages
            for part in message.parts
            if isinstance(part, ToolReturnPart)
        ]
        if not replies:
            assert not any(isinstance(message, ModelResponse) for message in messages)
            starts.append(
                "\n".join(
                    str(p.content)
                    for m in messages
                    for p in m.parts
                    if isinstance(p, UserPromptPart)
                )
            )
            assert "|lesson" not in info.instructions
        elif len(starts) < 3:
            if len(starts) == 2 and replies[-1].tool_name == "observe":
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            "write_file",
                            {"path": "notes.md", "content": "episode two scratch"},
                        )
                    ]
                )
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "write_file",
                        {"path": "character.json", "content": json.dumps({"health": 0})},
                    )
                ]
            )
        return play(messages, info)

    result = record(
        tmp_path, "reflection", TrialPhase.MAIN, "sample", EASY, FunctionModel(model), TrialBudget()
    )
    assert (result.outcome, result.episodes) == ("win", 3)
    assert [data["episode_result"] for data in reflected] == ["dead", "dead", "won"]
    assert [data["note_from_previous_episodes"] for data in reflected] == [
        "",
        "|lesson 1",
        "|lesson 1|lesson 2",
    ]
    assert "|lesson 1|lesson 2" in (starts[-1] or "")
    assert reflected[1]["current_scratchpad"] == "episode two scratch"
    assert any(
        entry.get("tool") == "action" for entry in reflected[-1]["current_episode_transcript"]
    )
    anchors = AnchorLedger(tmp_path / "anchors/reflection")
    bundle = Path(result.bundle)
    frames = ReplayReader(bundle, anchors).frames
    assert [frame["status"] for frame in frames if frame["kind"] == "episode_reflection"] == [
        "saved",
        "saved",
        "saved",
    ]
    assert ReplayReader(bundle, anchors).reexecute().status == "verified"
