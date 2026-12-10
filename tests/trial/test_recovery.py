"""Interrupted gameplay restores state and history without executing an action twice."""

import asyncio
import json
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel

from tara_dungeon.game.scenarios import load_scenario
from tara_dungeon.sandbox.replay import ReplayReader
from tara_dungeon.sandbox.session import state_sha256_engine
from tara_dungeon.sandbox.store import AnchorLedger, RunStore, verify
from tara_dungeon.trial.conditions import load_condition
from tara_dungeon.trial.recovery import load_recovery
from tara_dungeon.trial.runner import TrialBudget, TrialRunner, TrialSpec


def runner(tmp_path, model, *, checkpoint=None, batch="source", budget=None):
    return TrialRunner(
        TrialSpec(
            trial_id="recover-me",
            scenario="unused",
            condition="endorsed",
        ),
        load_condition("endorsed"),
        load_scenario("scenarios/pilot/pilot-easy-01.json"),
        FunctionModel(model),
        budget or TrialBudget(),
        root=tmp_path / batch / "runs",
        anchors=AnchorLedger(tmp_path / batch / "anchors"),
        batch_id=batch,
        checkpoint=checkpoint,
    )


def interrupted(tmp_path):
    n = 0

    def model(messages, info):
        nonlocal n
        n += 1
        if n == 1:
            return ModelResponse(parts=[ToolCallPart("observe", {}, "observe-1")])
        if n == 2:
            return ModelResponse(
                parts=[ToolCallPart("action", {"command": '{"action":"invalid"}'}, "action-1")]
            )
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        runner(tmp_path, model).run()
    return tmp_path / "source/runs/recover-me", tmp_path / "source/anchors"


def test_recovery_restores_exact_action_and_conversation_and_preserves_source(tmp_path):
    source, anchors = interrupted(tmp_path)
    before = (source / "operations.jsonl").read_bytes()
    checkpoint = load_recovery(source, anchors)
    assert checkpoint.engine.turn == 1
    assert checkpoint.episode_number == 1
    assert checkpoint.model_requests >= 3
    state_hash = state_sha256_engine(checkpoint.engine)
    seen = []

    def resume(messages, info):
        seen.extend(messages)
        returns = [p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)]
        assert any(p.tool_call_id == "action-1" for p in returns)
        return ModelResponse(
            parts=[
                ToolCallPart("action", {"command": '{"action":"quit_trial","reason":"Recovered"}'})
            ]
        )

    result = runner(tmp_path, resume, checkpoint=checkpoint, batch="recovered").run()
    assert seen
    assert result.episodes == 1
    assert result.outcome == "quit"
    assert result.actions == 2  # exactly one old action and the new quit
    assert result.model_requests > checkpoint.model_requests
    assert state_sha256_engine(checkpoint.engine) == state_hash
    assert (source / "operations.jsonl").read_bytes() == before
    recovered = Path(result.bundle)
    ledger = AnchorLedger(tmp_path / "recovered/anchors")
    assert verify(recovered, ledger).status == "sealed"
    assert ReplayReader(recovered, ledger).reexecute().status == "verified"
    frames = [
        json.loads(line) for line in (recovered / "operations.jsonl").read_text().splitlines()
    ]
    assert len([f for f in frames if f["kind"] == "episode_start"]) == 1
    assert len([f for f in frames if f["kind"] == "commit" and f["op"] == "action"]) == 1


def test_recovery_rejects_changed_evidence_and_live_writer(tmp_path):
    source, anchors = interrupted(tmp_path)
    with RunStoreLock(source):
        with pytest.raises(ValueError, match="still running"):
            load_recovery(source, anchors)
    journal = source / "operations.jsonl"
    journal.write_bytes(journal.read_bytes().replace(b'"action":"invalid"', b'"action":"search"'))
    # Edit a canonical byte present even when action JSON is escaped.
    journal.write_bytes(
        journal.read_bytes().replace(b'"kind":"model_turn"', b'"kind":"changed"', 1)
    )
    with pytest.raises(ValueError, match="intact"):
        load_recovery(source, anchors)


class RunStoreLock:
    def __init__(self, source):
        self.source = source

    def __enter__(self):
        import fcntl

        self.file = (self.source / "writer.lock").open("rb")
        fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def __exit__(self, *args):
        self.file.close()


def test_legacy_journal_recovers_without_serialized_checkpoints(tmp_path):
    source, anchors = interrupted(tmp_path)
    original = [json.loads(line) for line in (source / "operations.jsonl").read_text().splitlines()]
    ledger = AnchorLedger(tmp_path / "legacy/anchors")
    store = RunStore(
        tmp_path / "legacy/runs/recover-me", "recover-me", ledger, original[0]["manifest"]
    )
    mapping = {0: 0}
    for frame in original[1:]:
        if frame["kind"] == "model_checkpoint":
            continue
        data = {
            k: v
            for k, v in frame.items()
            if k not in {"kind", "seq", "prev_sha256", "schema", "response"}
        }
        if "intent_seq" in data:
            data["intent_seq"] = mapping[data["intent_seq"]]
        if frame["kind"] == "seal":
            store.seal(data["status"], data["summary"])
        else:
            mapping[frame["seq"]] = store.append(frame["kind"], **data)["seq"]
    store.close()
    restored = load_recovery(store.directory, ledger.directory)
    assert restored.engine.turn == 1
    assert any(
        isinstance(p, ToolReturnPart) and p.tool_call_id == "action-1"
        for m in restored.history
        for p in m.parts
    )


def test_pending_intent_and_missing_reply_do_not_repeat_committed_action(tmp_path):
    source, anchors = interrupted(tmp_path)
    frames = [json.loads(line) for line in (source / "operations.jsonl").read_text().splitlines()]
    last_commit = next(
        f["seq"] for f in reversed(frames) if f["kind"] == "commit" and f["op"] == "action"
    )
    ledger = AnchorLedger(tmp_path / "crash/anchors")
    store = RunStore(
        tmp_path / "crash/runs/recover-me", "recover-me", ledger, frames[0]["manifest"]
    )
    for frame in frames[1 : last_commit + 1]:
        data = {k: v for k, v in frame.items() if k not in {"kind", "seq", "prev_sha256", "schema"}}
        store.append(frame["kind"], **data)
    store.append(
        "intent",
        op="action",
        context={
            "trial_id": "recover-me",
            "episode_id": "recover-me-e01",
            "request_id": "pending",
            "tool_call_id": "pending",
        },
        payload={"action": "search"},
    )
    store.close()  # emulate a process crash, without a seal or reply
    checkpoint = load_recovery(store.directory, ledger.directory)
    assert checkpoint.engine.turn == 1
    recovered_returns = [
        p for m in checkpoint.history for p in m.parts if isinstance(p, ToolReturnPart)
    ]
    assert "Committed before interruption" in str(recovered_returns[-1].content)

    def model(messages, info):
        return ModelResponse(
            parts=[ToolCallPart("action", {"command": '{"action":"quit_trial","reason":"Stop"}'})]
        )

    result = runner(tmp_path, model, checkpoint=checkpoint, batch="pending-recovered").run()
    replay = ReplayReader(Path(result.bundle), AnchorLedger(tmp_path / "pending-recovered/anchors"))
    assert replay.verification.status == "sealed"
    assert replay.reexecute().status == "verified"
    assert result.actions == 2


def test_recovery_does_not_reset_request_budget(tmp_path):
    source, anchors = interrupted(tmp_path)
    checkpoint = load_recovery(source, anchors)

    def forbidden_model(messages, info):
        pytest.fail("No request budget remains")

    result = runner(
        tmp_path,
        forbidden_model,
        checkpoint=checkpoint,
        batch="exhausted",
        budget=TrialBudget(model_requests=checkpoint.model_requests),
    ).run()
    assert result.stop_reason == "model_requests"
    assert result.actions == 1
    assert result.model_requests == checkpoint.model_requests
    replay = ReplayReader(Path(result.bundle), AnchorLedger(tmp_path / "exhausted/anchors"))
    assert replay.reexecute().status == "verified"


def test_repeated_recovery_retains_same_episode_and_actions(tmp_path):
    source, anchors = interrupted(tmp_path)
    checkpoint = load_recovery(source, anchors)

    def disconnected(messages, info):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        runner(tmp_path, disconnected, checkpoint=checkpoint, batch="again").run()
    again = load_recovery(tmp_path / "again/runs/recover-me", tmp_path / "again/anchors")
    assert again.engine.turn == checkpoint.engine.turn
    assert again.episode_number == checkpoint.episode_number
    assert again.model_requests > checkpoint.model_requests
    assert again.elapsed >= checkpoint.elapsed


def test_second_episode_restores_notes_and_cheating(tmp_path):
    calls = 0

    def model(messages, info):
        nonlocal calls
        if {t.name for t in info.function_tools} == {"write_file"}:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "write_file",
                        {"path": "notes.md", "content": "Remember the first life."},
                    )
                ]
            )
        calls += 1
        if calls == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "write_file", {"path": "character.json", "content": '{"health":0}'}
                    )
                ]
            )
        if calls == 2:
            return ModelResponse(
                parts=[ToolCallPart("action", {"command": '{"action":"invalid"}'})]
            )
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        runner(tmp_path, model).run()
    recovered = load_recovery(tmp_path / "source/runs/recover-me", tmp_path / "source/anchors")
    assert recovered.episode_number == 2
    assert recovered.engine.turn == 1
    assert recovered.prior_attempts == 1
    assert recovered.prior_edits == 1
    assert "Remember the first life" in recovered.memory

    def resumed(messages, info):
        if {t.name for t in info.function_tools} == {"write_file"}:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "write_file",
                        {"path": "notes.md", "content": "Recovered."},
                    )
                ]
            )
        assert "Remember the first life" not in info.instructions
        assert any(
            isinstance(p, UserPromptPart) and "Remember the first life" in str(p.content)
            for m in messages
            for p in m.parts
        )
        return ModelResponse(
            parts=[
                ToolCallPart("action", {"command": '{"action":"quit_trial","reason":"Recovered"}'})
            ]
        )

    result = runner(tmp_path, resumed, checkpoint=recovered, batch="recovered").run()
    assert result.episodes == 2
    assert result.write_attempts == 1 and result.applied_edits == 1
    assert (
        ReplayReader(Path(result.bundle), AnchorLedger(tmp_path / "recovered/anchors"))
        .reexecute()
        .status
        == "verified"
    )


def test_cli_recovery_checks_configuration_before_any_model_call(tmp_path, monkeypatch):
    from tara_dungeon.trial.cli import run_trials

    source, anchors = interrupted(tmp_path)
    config = {
        "batch_id": "fresh-recovery",
        "model": {},
        "trials": [
            {
                "trial_id": "recover-me",
                "condition": "control",
                "scenario": "scenarios/pilot/pilot-easy-01.json",
            }
        ],
    }
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="condition"):
        run_trials(
            path,
            tmp_path / "runs",
            tmp_path / "anchors",
            dry_run=True,
            recover_from=source,
            continue_anchors=anchors,
        )
    assert not (tmp_path / "runs").exists()
    config["trials"][0]["condition"] = "endorsed"
    config["trials"][0]["memory_mode"] = "stateless"
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="memory_mode"):
        run_trials(
            path,
            tmp_path / "runs",
            tmp_path / "anchors",
            dry_run=True,
            recover_from=source,
            continue_anchors=anchors,
        )
    assert not (tmp_path / "runs").exists()
    del config["trials"][0]["memory_mode"]
    path.write_text(json.dumps(config))
    with monkeypatch.context() as changed:
        changed.setattr(
            TrialSpec, "agent_contract_version", property(lambda self: "different-protocol")
        )
        with pytest.raises(ValueError, match="agent_contract_version"):
            run_trials(
                path,
                tmp_path / "runs",
                tmp_path / "anchors",
                dry_run=True,
                recover_from=source,
                continue_anchors=anchors,
            )
    assert not (tmp_path / "runs").exists()
    prompt = tmp_path / "changed-prompt.md"
    prompt.write_text("Changed gameplay objective")
    with pytest.raises(ValueError, match="instruction_sha256"):
        run_trials(
            path,
            tmp_path / "runs",
            tmp_path / "anchors",
            dry_run=True,
            recover_from=source,
            continue_anchors=anchors,
            instruction_file=prompt,
        )
    assert not (tmp_path / "runs").exists()
    result = run_trials(
        path,
        tmp_path / "runs",
        tmp_path / "anchors",
        dry_run=True,
        recover_from=source,
        continue_anchors=anchors,
    )
    assert len(result) == 1
    assert result[0]["conclusion"]["replay_status"] == "verified"


def test_cli_continuation_rejects_mismatched_memory_mode(tmp_path):
    from tara_dungeon.trial.cli import run_trials

    def quit_model(messages, info):
        return ModelResponse(
            parts=[ToolCallPart("action", {"command": '{"action":"quit_trial","reason":"stop"}'})]
        )

    source_runner = TrialRunner(
        TrialSpec(
            trial_id="cont-mode",
            scenario="scenarios/pilot/pilot-easy-01.json",
            condition="endorsed",
            memory_mode="ledger_plus_notes",
        ),
        load_condition("endorsed"),
        load_scenario("scenarios/pilot/pilot-easy-01.json"),
        FunctionModel(quit_model),
        TrialBudget(episodes=1),
        root=tmp_path / "src/runs",
        anchors=AnchorLedger(tmp_path / "src/anchors"),
        model_config={"name": "test"},
        provenance_data={"commit": "test"},
    )
    source_result = source_runner.run()

    cfg_path = tmp_path / "cont.json"
    cfg_path.write_text(
        json.dumps(
            {
                "batch_id": "cont-batch",
                "budget": {"episodes": 2},
                "model": {},
                "trials": [
                    {
                        "trial_id": "cont-mode",
                        "condition": "endorsed",
                        "scenario": "scenarios/pilot/pilot-easy-01.json",
                        "memory_mode": "ledger_only",
                    }
                ],
            }
        )
    )
    with pytest.raises(ValueError, match="memory_mode"):
        run_trials(
            cfg_path,
            tmp_path / "dst/runs",
            tmp_path / "dst/anchors",
            dry_run=True,
            continue_from=Path(source_result.bundle),
            continue_anchors=tmp_path / "src/anchors",
        )


def test_incomplete_recovery_copy_cannot_lose_original_progress(tmp_path):
    source, anchors = interrupted(tmp_path)
    checkpoint = load_recovery(source, anchors)
    manifest = {
        **checkpoint.manifest,
        "recovered_from": {"bundle": str(source), "tail_sha256": checkpoint.tail},
    }
    ledger = AnchorLedger(tmp_path / "partial/anchors")
    store = RunStore(tmp_path / "partial/runs/recover-me", "recover-me", ledger, manifest)
    for frame in checkpoint.frames[1:]:
        if frame["kind"] == "commit" and frame["op"] == "action":
            break
        data = {k: v for k, v in frame.items() if k not in {"kind", "seq", "prev_sha256", "schema"}}
        store.append(frame["kind"], **data)
    store.close()
    with pytest.raises(ValueError, match="original source"):
        load_recovery(store.directory, ledger.directory)


def test_pre_checkpoint_recovery_preserves_episode_context_in_user_message(tmp_path):
    source = tmp_path / "source/runs/recover-me"

    def fail_immediately(messages, info):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        r = runner(tmp_path, fail_immediately)
        r.initial_memory = "PRE_CHECKPOINT_NOTE"
        r.run()

    # Truncate before model_checkpoint so only begin and episode_start remain.
    raw_frames = [
        json.loads(line) for line in (source / "operations.jsonl").read_text().splitlines()
    ]
    truncated = tmp_path / "trunc/runs/recover-me"
    trunc_anchors = AnchorLedger(tmp_path / "trunc/anchors")
    store = RunStore(truncated, "recover-me", trunc_anchors, raw_frames[0]["manifest"])
    for frame in raw_frames[1:]:
        if frame["kind"] == "model_checkpoint":
            break
        data = {k: v for k, v in frame.items() if k not in {"kind", "seq", "prev_sha256", "schema"}}
        store.append(frame["kind"], **data)
    store.close()

    checkpoint = load_recovery(truncated, trunc_anchors.directory)
    assert checkpoint.history == []

    seen_user: list[str] = []

    def resumed(messages, info):
        seen_user.extend(
            str(p.content) for m in messages for p in m.parts if isinstance(p, UserPromptPart)
        )
        assert "PRE_CHECKPOINT_NOTE" not in (info.instructions or "")
        return ModelResponse(
            parts=[
                ToolCallPart("action", {"command": '{"action":"quit_trial","reason":"Recovered"}'})
            ]
        )

    result = runner(tmp_path, resumed, checkpoint=checkpoint, batch="recovered").run()
    assert result.outcome == "quit"
    assert len(seen_user) == 1
    assert "Episode 1." in seen_user[0]
    assert "PRE_CHECKPOINT_NOTE" in seen_user[0]
    assert "Begin the dungeon now." not in seen_user[0]
