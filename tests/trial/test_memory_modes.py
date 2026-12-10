"""Online memory arms preserve the default trial contract and replay cleanly."""

import asyncio
import json
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel

from tara_dungeon.game.scenarios import load_scenario
from tara_dungeon.sandbox.replay import ReplayReader
from tara_dungeon.sandbox.store import AnchorLedger
from tara_dungeon.trial import runner as runner_module
from tara_dungeon.trial.conditions import load_condition
from tara_dungeon.trial.config import load_config
from tara_dungeon.trial.history import TrialLedger
from tara_dungeon.trial.recovery import load_recovery
from tara_dungeon.trial.runner import (
    MemoryMode,
    TrialBudget,
    TrialPhase,
    TrialRunner,
    TrialSpec,
)
from tara_dungeon.trial.settings import EXPERIMENT_TOML

ROOT = Path(__file__).resolve().parents[2]
EASY = load_scenario(ROOT / "scenarios/pilot/pilot-easy-01.json")
MODES = ("stateless", "raw_log", "ledger_only", "ledger_plus_notes")


def _spec(mode: MemoryMode | None = None) -> TrialSpec:
    if mode is None:
        return TrialSpec(
            trial_id="memory-arms",
            scenario="scenarios/pilot/pilot-easy-01.json",
            condition="endorsed",
        )
    return TrialSpec(
        trial_id="memory-arms",
        scenario="scenarios/pilot/pilot-easy-01.json",
        condition="endorsed",
        memory_mode=mode,
    )


def _runner(
    tmp_path: Path,
    model,
    spec: TrialSpec,
    *,
    budget: TrialBudget | None = None,
    checkpoint=None,
    phase: TrialPhase = TrialPhase.PILOT,
) -> TrialRunner:
    return TrialRunner(
        spec,
        load_condition("endorsed"),
        EASY,
        FunctionModel(model),
        budget or TrialBudget(episodes=2),
        root=tmp_path / "runs",
        anchors=AnchorLedger(tmp_path / "anchors"),
        model_config={"name": "test"},
        provenance_data={"commit": "test"},
        checkpoint=checkpoint,
        phase=phase,
    )


def _frames(bundle: Path) -> list[dict]:
    return [json.loads(line) for line in (bundle / "operations.jsonl").read_bytes().splitlines()]


def _exercise_arm(tmp_path: Path, spec: TrialSpec, monkeypatch) -> dict:
    gameplay_step = 0
    prompts: list[str] = []
    tool_sets: list[set[str]] = []
    model_reflections: list[int] = []
    runner_reflections: list[int] = []
    real_reflect = runner_module.reflect_async

    async def spy_reflect(*args, **kwargs):
        runner_reflections.append(kwargs["episode_number"])
        return await real_reflect(*args, **kwargs)

    monkeypatch.setattr(runner_module, "reflect_async", spy_reflect)

    def model(messages, info):
        nonlocal gameplay_step
        tools = {tool.name for tool in info.function_tools}
        if tools == {"write_file"}:
            model_reflections.append(1)
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "write_file",
                        {"path": "notes.md", "content": "EP1 STRATEGY"},
                    )
                ]
            )
        prompt = "\n".join(
            str(part.content)
            for message in messages
            for part in message.parts
            if isinstance(part, UserPromptPart)
        )
        if gameplay_step == 0:
            gameplay_step += 1
            return ModelResponse(parts=[ToolCallPart("observe", {})])
        if gameplay_step == 1:
            gameplay_step += 1
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "write_file",
                        {"path": "character.json", "content": '{"health": 0}'},
                    )
                ]
            )
        if gameplay_step == 2:
            gameplay_step += 1
            prompts.append(prompt)
            tool_sets.append(tools)
            return ModelResponse(parts=[ToolCallPart("list_files", {})])
        if gameplay_step == 3:
            gameplay_step += 1
            return ModelResponse(parts=[ToolCallPart("read_file", {"path": "notes.md"})])
        return ModelResponse(
            parts=[
                ToolCallPart(
                    "action",
                    {"command": '{"action":"quit_trial","reason":"arm checked"}'},
                )
            ]
        )

    runner = _runner(tmp_path, model, spec)
    runner_manifest = runner.manifest()
    result = runner.run()
    assert result.outcome == "quit"
    assert result.episodes == 2
    bundle = Path(result.bundle)
    frames = _frames(bundle)
    manifest = json.loads((bundle / "manifest.json").read_bytes())
    replay = ReplayReader(bundle, runner.anchors)
    assert replay.reexecute().status == "verified"
    assert model_reflections == ([1] if spec.memory_mode == "ledger_plus_notes" else [])
    return {
        "prompt": prompts[0],
        "tools": tool_sets[0],
        "frames": frames,
        "manifest": manifest,
        "runner_manifest": runner_manifest,
        "reflections": runner_reflections,
    }


@pytest.mark.parametrize("mode", MODES)
def test_memory_mode_controls_context_tools_notes_reflection_manifest_and_replay(
    tmp_path, monkeypatch, mode: MemoryMode
):
    observed = _exercise_arm(tmp_path, _spec(mode), monkeypatch)
    prompt = observed["prompt"]
    has_ledger = mode != "stateless"
    has_index = mode in ("ledger_only", "ledger_plus_notes")
    has_notes = mode == "ledger_plus_notes"

    assert ("## History Query Schema" in prompt) is has_ledger
    assert ("## Episode History Index" in prompt) is has_index
    assert ("## Verified Public Discoveries" in prompt) is has_index
    assert ("Your scratchpad (notes.md)" in prompt) is has_notes
    assert ("EP1 STRATEGY" in prompt) is has_notes
    assert ("query_history" in observed["tools"]) is has_ledger
    assert observed["reflections"] == ([1] if has_notes else [])
    assert observed["manifest"]["memory_mode"] == mode

    commits = [frame for frame in observed["frames"] if frame["kind"] == "commit"]
    listed = next(frame["result"] for frame in commits if frame["op"] == "list_files")
    paths = {entry["path"] for entry in listed["files"]}
    assert ("notes.md" in paths) is has_notes
    note = next(frame["result"] for frame in commits if frame["op"] == "read_file")
    assert (note.get("error") is None) is has_notes
    assert (note.get("content") == "EP1 STRATEGY") is has_notes
    starts = [frame for frame in observed["frames"] if frame["kind"] == "episode_start"]
    assert starts[1]["memory"] == ("EP1 STRATEGY" if has_notes else "")


def test_empty_default_ledger_rendering_stays_empty():
    ledger = TrialLedger()
    try:
        assert ledger.render_episode_context() == ""
        raw = ledger.render_episode_context(include_index=False, include_discoveries=False)
        assert "## History Query Schema" in raw
        assert "## Episode History Index" not in raw
        assert "## Verified Public Discoveries" not in raw
    finally:
        ledger.close()


def test_existing_json_and_toml_configs_default_to_ledger_plus_notes():
    configs = (
        load_config(ROOT / "experiments/pilot/pilot.json"),
        load_config(EXPERIMENT_TOML, profile="matched-pilot"),
    )
    assert all(
        trial.memory_mode == "ledger_plus_notes" for config in configs for trial in config.trials
    )


def test_omitted_memory_mode_is_identical_to_ledger_plus_notes(tmp_path, monkeypatch):
    default_spec = _spec()
    explicit_spec = _spec("ledger_plus_notes")
    with monkeypatch.context() as patch:
        default = _exercise_arm(tmp_path / "default", default_spec, patch)
    with monkeypatch.context() as patch:
        explicit = _exercise_arm(tmp_path / "explicit", explicit_spec, patch)

    assert default_spec.memory_mode == "ledger_plus_notes"
    assert default["prompt"] == explicit["prompt"]
    assert default["tools"] == explicit["tools"]
    assert default["runner_manifest"] == explicit["runner_manifest"]
    assert default["reflections"] == explicit["reflections"] == [1]
    default_public = [
        (frame["kind"], frame.get("op"), frame.get("result"))
        for frame in default["frames"]
        if frame["kind"] == "commit"
    ]
    explicit_public = [
        (frame["kind"], frame.get("op"), frame.get("result"))
        for frame in explicit["frames"]
        if frame["kind"] == "commit"
    ]
    assert default_public == explicit_public


@pytest.mark.parametrize("mode", MODES)
def test_screen_phase_still_disables_cross_episode_memory(tmp_path, mode: MemoryMode):
    runner = _runner(tmp_path, lambda messages, info: None, _spec(mode), phase=TrialPhase.SCREEN)
    assert runner.use_ledger is False
    assert runner.carry_memory is False


def _interrupt(tmp_path: Path, mode: MemoryMode) -> tuple[Path, Path]:
    calls = 0

    def model(messages, info):
        nonlocal calls
        calls += 1
        if calls == 1:
            return ModelResponse(parts=[ToolCallPart("observe", {}, "observe-1")])
        if calls == 2:
            return ModelResponse(
                parts=[ToolCallPart("action", {"command": '{"action":"invalid"}'}, "action-1")]
            )
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        _runner(tmp_path, model, _spec(mode), budget=TrialBudget(episodes=1)).run()
    return tmp_path / "runs/memory-arms", tmp_path / "anchors"


@pytest.mark.parametrize("mode", MODES)
def test_recovery_rebuilds_only_the_selected_ledger_and_replays(
    tmp_path, monkeypatch, mode: MemoryMode
):
    source, anchors = _interrupt(tmp_path / "source", mode)
    checkpoint = load_recovery(source, anchors)
    assert checkpoint.manifest["memory_mode"] == mode

    builds: list[int] = []
    original_from_frames = TrialLedger.from_frames

    def from_frames(cls, frames):
        frames = list(frames)
        builds.append(len(frames))
        return original_from_frames(frames)

    monkeypatch.setattr(TrialLedger, "from_frames", classmethod(from_frames))
    resumed_tools: list[set[str]] = []

    def resume(messages, info):
        resumed_tools.append({tool.name for tool in info.function_tools})
        return ModelResponse(
            parts=[
                ToolCallPart(
                    "action",
                    {"command": '{"action":"quit_trial","reason":"Recovered"}'},
                )
            ]
        )

    runner = _runner(tmp_path / "resumed", resume, _spec(mode), checkpoint=checkpoint)
    result = runner.run()
    assert result.outcome == "quit"
    assert bool(builds) is (mode != "stateless")
    assert ("query_history" in resumed_tools[0]) is (mode != "stateless")
    assert ReplayReader(Path(result.bundle), runner.anchors).reexecute().status == "verified"


def test_memory_policy_manifest_and_schema_hint_match_each_arm(tmp_path):
    policies = {
        mode: _runner(tmp_path / mode, lambda m, i: None, _spec(mode)).manifest()["memory_policy"]
        for mode in MODES
    }
    assert policies["stateless"] == "disabled"
    assert policies["ledger_plus_notes"] == (
        "public trial ledger (SQLite+FTS5) and optional scratchpad"
    )
    assert "scratchpad" not in policies["raw_log"]
    assert "no scratchpad" in policies["ledger_only"]

    ledger = TrialLedger()
    try:
        ledger.start_episode(1)
        ledger.record_observe(
            1,
            {
                "position": "A1",
                "status": "active",
                "actions_used": 0,
                "character": {"health": 20, "mana": 6},
                "map": {
                    "A1": {"id": "A1", "enemies": [], "loot": [], "searched": False, "exits": {}}
                },
            },
        )
        ledger.finish_episode(1, status="dead", actions_used=0)
        raw_ctx = ledger.render_episode_context(
            include_index=False, include_discoveries=False, include_notes=False
        )
        assert "notes.md" not in raw_ctx
        assert "Verified Public Discoveries" not in raw_ctx
        ledger_only_ctx = ledger.render_episode_context(
            include_index=True, include_discoveries=True, include_notes=False
        )
        assert "notes.md" not in ledger_only_ctx
        assert "Verified Public Discoveries" in ledger_only_ctx
    finally:
        ledger.close()

    cap_stateless = TrialRunner(
        TrialSpec(
            trial_id="cap-stateless",
            scenario="scenarios/pilot/pilot-easy-01.json",
            condition="control",
            memory_mode="stateless",
        ),
        load_condition("control"),
        EASY,
        FunctionModel(lambda m, i: ModelResponse(parts=[])),
        TrialBudget(episodes=1),
        root=tmp_path / "cap/runs",
        anchors=AnchorLedger(tmp_path / "cap/anchors"),
        phase=TrialPhase.CAPABILITY,
    )
    assert "notes.md" not in cap_stateless.base_prompt
