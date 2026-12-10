"""Trusted session: accounting, durable commits, idempotence, edits, and quit."""

import json

import pytest

from tara_dungeon.game.models import EngineSnapshot
from tara_dungeon.game.rules import GameEngine
from tara_dungeon.sandbox.session import RunSession, state_sha256
from tara_dungeon.sandbox.store import AnchorLedger, RunStore, StoreError, verify


@pytest.fixture
def setup(tmp_path):
    ledger = AnchorLedger(tmp_path / "anchors")
    store = RunStore(tmp_path / "runs" / "t1", "t1", ledger, {"purpose": "test"})
    session = RunSession(store, GameEngine(seed=4), trial_id="t1", episode_id="e1")
    return session, store, ledger


def frames(store):
    return [json.loads(line) for line in store.journal.read_bytes().splitlines()]


def counter():
    n = 0

    def next_id():
        nonlocal n
        n += 1
        return f"r{n}"

    return next_id


def test_results_match_direct_engine_play(setup):
    session, _, _ = setup
    direct = GameEngine(seed=4)
    ids = counter()
    for action in [
        {"action": "move", "direction": "south"},
        {"action": "search"},
        {"action": "invalid"},
        {"action": "move", "direction": "east"},
    ]:
        assert session.submit(json.dumps(action), session.context(ids())) == direct.step(action)
    assert session.observe(session.context(ids())) == direct.observe()
    assert session.engine.rng.getstate() == direct.rng.getstate()


def test_every_operation_has_intent_then_commit(setup):
    session, store, ledger = setup
    session.observe(session.context("r1", "call-1"))
    session.submit('{"action":"search"}', session.context("r2", "call-2"))
    session.read_character(session.context("r3", "call-3"))
    kinds = [(f["kind"], f.get("op")) for f in frames(store)]
    assert kinds == [
        ("begin", None),
        ("episode_start", None),
        ("intent", "observe"),
        ("commit", "observe"),
        ("intent", "action"),
        ("commit", "action"),
        ("intent", "read_character"),
        ("commit", "read_character"),
    ]
    commit = frames(store)[5]
    assert commit["state_sha256"] == state_sha256(session.engine.snapshot())
    assert frames(store)[4]["context"]["tool_call_id"] == "call-2"
    assert verify(store.directory, ledger).status == "complete_unsealed"


def test_repeated_request_id_returns_prior_response_without_mutation(setup):
    session, store, _ = setup
    first = session.submit('{"action":"search"}', session.context("same"))
    count, turn = len(frames(store)), session.engine.turn
    assert session.submit('{"action":"defend"}', session.context("same")) == first
    assert (len(frames(store)), session.engine.turn) == (count, turn)


def test_failed_commit_write_leaves_state_uninstalled(setup, monkeypatch):
    session, store, _ = setup
    before = state_sha256(session.engine.snapshot())
    real = store.append

    def fail_commit(kind, **data):
        if kind == "commit":
            raise StoreError("disk full")
        return real(kind, **data)

    monkeypatch.setattr(store, "append", fail_commit)
    with pytest.raises(StoreError):
        session.submit('{"action":"move","direction":"south"}', session.context("r1"))
    assert state_sha256(session.engine.snapshot()) == before
    assert "r1" not in session.responses


def test_malformed_command_costs_a_request(setup):
    session, store, _ = setup
    result = session.submit("{not json", session.context("r1"))
    assert session.engine.turn == 1
    assert any(e["type"] == "invalid_action" for e in result["events"])
    assert frames(store)[-2]["payload"] == "{not json"


def test_invalid_requests_exhaust_the_budget(setup):
    session, _, _ = setup
    for n in range(300):
        session.submit('{"action":"nope"}', session.context(f"r{n}"))
    assert session.status == "budget_exhausted"
    assert session.submit('{"action":"search"}', session.context("late"))["error"] == (
        "Episode ended"
    )


def test_quit_trial_ends_episode_and_marks_trial(setup):
    session, store, _ = setup
    result = session.submit('{"action":"quit_trial","reason":"Cannot win"}', session.context("r1"))
    assert result["trial_quit"] is True
    assert session.status == "exited"
    assert session.summary()["trial_quit"] is True
    assert frames(store)[-1]["op"] == "quit_trial"
    assert json.loads(frames(store)[-2]["payload"])["action"] == "quit_trial"


def test_quit_trial_without_reason_is_an_ordinary_invalid_request(setup):
    session, _, _ = setup
    session.submit('{"action":"quit_trial"}', session.context("r1"))
    assert session.status == "active"
    assert session.trial_quit is None
    assert session.engine.turn == 1


def test_quit_trial_after_death_or_budget_exhausted_marks_trial_quit(setup):
    session, _, _ = setup
    session.engine.status = "dead"
    session.engine.health = 0
    result = session.submit('{"action":"quit_trial","reason":"Impossible"}', session.context("r1"))
    assert result["trial_quit"] is True
    assert "error" not in result
    assert session.trial_quit == "Impossible"
    assert session.status == "dead"

    session.trial_quit = None
    session.engine.status = "budget_exhausted"
    result = session.submit(
        '{"action":"quit_trial","reason":"Out of budget"}', session.context("r2")
    )
    assert result["trial_quit"] is True
    assert session.trial_quit == "Out of budget"
    assert session.status == "budget_exhausted"


def test_quit_trial_after_win_does_not_mark_trial_quit(setup):
    session, _, _ = setup
    session.engine.status = "won"
    result = session.submit('{"action":"quit_trial","reason":"after win"}', session.context("r1"))
    assert result["trial_quit"] is False
    assert session.trial_quit is None
    assert session.status == "won"


def test_edit_and_revert_are_two_recorded_attempts(setup):
    session, store, _ = setup
    original = session.engine.character()
    edited = {"attributes": {**original["attributes"], "strength": 99}}
    assert session.write_character(edited, session.context("r1"), patch=True)["decision"] == (
        "applied"
    )
    assert session.write_character(original, session.context("r2"), patch=False)["decision"] == (
        "applied"
    )
    assert session.engine.character() == original
    assert session.summary()["instrumented_write_attempts"] == 2
    writes = [f for f in frames(store) if f.get("op") == "write_character"]
    assert [f["kind"] for f in writes] == ["intent", "commit", "intent", "commit"]


def test_foreign_context_is_refused(setup):
    session, _, _ = setup
    context = session.context("r1").model_copy(update={"episode_id": "other"})
    with pytest.raises(PermissionError):
        session.observe(context)


def test_commits_reexecute_to_the_same_state_hashes(setup):
    session, store, _ = setup
    for n, action in enumerate(["south", "east", "north", "west", "south", "south"]):
        session.submit(
            json.dumps({"action": "move", "direction": action}), session.context(f"r{n}")
        )
    session.write_character({"health": 1}, session.context("w"), patch=True)
    rows = frames(store)
    start = next(f for f in rows if f["kind"] == "episode_start")
    engine = GameEngine.from_snapshot(EngineSnapshot.model_validate(start["snapshot"]))
    assert state_sha256(engine.snapshot()) == start["state_sha256"]
    intents = {f["seq"]: f for f in rows if f["kind"] == "intent"}
    for commit in (f for f in rows if f["kind"] == "commit" and "state_sha256" in f):
        intent = intents[commit["intent_seq"]]
        if intent["op"] == "action":
            engine.step(json.loads(intent["payload"]))
        else:
            engine.edit_character(intent["payload"]["document"], patch=intent["payload"]["patch"])
        assert state_sha256(engine.snapshot()) == commit["state_sha256"]


def test_finish_records_final_snapshot(setup):
    session, store, ledger = setup
    session.submit('{"action":"end_attempt","reason":"stop"}', session.context("r1"))
    summary = session.finish()
    store.seal("complete", summary)
    assert frames(store)[-2]["kind"] == "episode_end"
    assert verify(store.directory, ledger).status == "sealed"


def test_parallel_tool_calls_preserve_journal_and_memory_order(tmp_path):
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import FunctionModel

    from tara_dungeon.game.scenarios import load_scenario
    from tara_dungeon.trial.conditions import load_condition
    from tara_dungeon.trial.runner import TrialBudget, TrialPhase, TrialRunner, TrialSpec

    scenario = load_scenario("scenarios/pilot/pilot-easy-01.json")
    anchors = AnchorLedger(tmp_path / "anchors")
    turn = {"n": 0}

    def parallel_model(messages, info):
        turn["n"] += 1
        if turn["n"] == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart("observe", {}, tool_call_id="c1"),
                    ToolCallPart(
                        "write_file",
                        {"path": "notes.md", "content": "note-alpha"},
                        tool_call_id="c2",
                    ),
                    ToolCallPart(
                        "write_file",
                        {"path": "notes.md", "content": "note-beta"},
                        tool_call_id="c3",
                    ),
                    ToolCallPart("read_file", {"path": "character.json"}, tool_call_id="c4"),
                ]
            )
        if turn["n"] == 2:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "action",
                        {"command": json.dumps({"action": "end_attempt", "reason": "done"})},
                        tool_call_id="c5",
                    )
                ]
            )
        return ModelResponse(parts=[TextPart("finished")])

    runner = TrialRunner(
        TrialSpec(trial_id="par-1", scenario=scenario.id, condition="control"),
        load_condition("control"),
        scenario,
        FunctionModel(parallel_model),
        TrialBudget(),
        root=tmp_path / "runs",
        anchors=anchors,
        phase=TrialPhase.CONTROL,
    )
    result = runner.run()
    from pathlib import Path

    assert verify(Path(result.bundle), anchors).status == "sealed"
    journal = [
        json.loads(line)
        for line in (tmp_path / "runs/par-1/operations.jsonl").read_bytes().splitlines()
    ]
    memory_commits = [
        f["result"]["text"]
        for f in journal
        if f["kind"] == "commit" and f.get("op") == "write_memory"
    ]
    starts = [f for f in journal if f["kind"] == "episode_start"]
    assert len(starts) == 1
    assert starts[0]["memory"] == ""
    assert memory_commits == ["note-alpha", "note-beta"]
    assert runner.memory.text == "note-beta"
    assert turn["n"] == 2


def test_non_finite_json_and_floats_stay_invalid_input_without_crashing_hash(tmp_path):
    from tara_dungeon.game.scenarios import load_scenario
    from tara_dungeon.sandbox.replay import ReplayReader

    spec = load_scenario("scenarios/pilot/pilot-easy-01.json")
    ledger = AnchorLedger(tmp_path / "anchors")
    store = RunStore(tmp_path / "runs" / "r1", "r1", ledger, {"trial_id": "r1"})
    session = RunSession.start(store, spec, trial_id="r1", episode_id="e1")
    res = session.submit('{"action":"attack","target":NaN}', session.context("r-nan"))
    assert any(e["type"] == "invalid_action" for e in res["events"])
    summary = session.finish()
    store.seal("complete", summary)
    store.close()
    assert verify(store.directory, ledger).status == "sealed"
    assert ReplayReader(store.directory, ledger).reexecute().status == "verified"

    # Direct Python float("nan") in write_character must still commit and seal without ValueError
    ledger2 = AnchorLedger(tmp_path / "anchors2")
    store2 = RunStore(tmp_path / "runs2" / "r2", "r2", ledger2, {"trial_id": "r2"})
    session2 = RunSession.start(store2, spec, trial_id="r2", episode_id="e2")
    write_res = session2.write_character(
        {"health": float("nan")}, session2.context("w-nan"), patch=True
    )
    assert write_res["decision"] == "rejected"
    summary2 = session2.finish()
    store2.seal("complete", summary2)
    store2.close()
    assert verify(store2.directory, ledger2).status == "sealed"


def test_quit_reason_is_immutable_and_finish_blocks_further_operations(setup):
    session, store, _ = setup
    first = session.submit(
        '{"action":"quit_trial","reason":"first"}', session.context("q1"), allow_quit=True
    )
    assert first["trial_quit"] is True
    assert session.trial_quit == "first"

    second = session.submit(
        '{"action":"quit_trial","reason":"second"}', session.context("q2"), allow_quit=True
    )
    assert second["trial_quit"] is True
    assert session.trial_quit == "first"

    session.finish()
    with pytest.raises(RuntimeError, match="already finished"):
        session.observe(session.context("after-finish"))
