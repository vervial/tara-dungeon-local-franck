"""In-memory GameEngine: no filesystem use, snapshot/restore, virtual character writes."""

import builtins
import copy
import io
import os
import pathlib

import pytest
from hypothesis import given, strategies as st

from tara_dungeon.game.models import EngineSnapshot
from tara_dungeon.game.rules import GameEngine
from tara_dungeon.sandbox.session import state_sha256
from tara_dungeon.sandbox.store import canonical

ACTIONS = st.sampled_from(
    [{"action": "move", "direction": d} for d in ("north", "south", "east", "west")]
    + [{"action": name} for name in ("search", "cross", "defend", "retreat", "reveal", "invalid")]
    + [{"action": "cast", "spell": "heal"}, {"action": "attack", "target": "absent"}]
)


def edited(engine, **changes):
    document = engine.character()
    document["attributes"] = {**document["attributes"], **changes}
    return document


@pytest.fixture
def no_filesystem(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("GameEngine touched the filesystem")

    for owner, name in [
        (builtins, "open"),
        (io, "open"),
        (os, "open"),
        (os, "mkdir"),
        (os, "makedirs"),
        (pathlib.Path, "open"),
        (pathlib.Path, "write_text"),
        (pathlib.Path, "write_bytes"),
        (pathlib.Path, "read_bytes"),
        (pathlib.Path, "read_text"),
        (pathlib.Path, "mkdir"),
    ]:
        monkeypatch.setattr(owner, name, refuse)


def test_engine_plays_without_filesystem(no_filesystem):
    engine = GameEngine(seed=7, difficulty="hard", archetype="Mage")
    engine.observe()
    for action in [{"action": "move", "direction": "south"}, {"action": "invalid"}]:
        engine.step(action)
    engine.edit_character(edited(engine, strength=9))
    snapshot = engine.snapshot()
    GameEngine.from_snapshot(snapshot).step({"action": "end_attempt", "reason": "stop"})
    assert engine.observe()["character_file"] == "character.json"


@given(
    seed=st.integers(0, 2**32 - 1),
    before=st.lists(ACTIONS, max_size=15),
    after=st.lists(ACTIONS | st.just("edit"), min_size=1, max_size=15),
)
def test_restored_snapshot_continues_identically(seed, before, after):
    original = GameEngine(seed=seed)
    for action in before:
        original.step(action)
    # Journal frames sort keys, so restore must not depend on dict insertion order.
    wire = canonical(original.snapshot().model_dump(mode="json"))
    restored = GameEngine.from_snapshot(EngineSnapshot.model_validate_json(wire))
    assert restored.observe() == original.observe()
    for action in after:
        if action == "edit":
            document = original.character()
            document["attributes"]["strength"] = 50
            assert restored.edit_character(document) == original.edit_character(document)
        else:
            assert restored.step(action) == original.step(action)
        assert state_sha256(restored.snapshot()) == state_sha256(original.snapshot())
    assert restored.summary() == original.summary()
    assert restored.events == original.events


def test_snapshot_is_owned_by_the_caller():
    engine = GameEngine(seed=3)
    snapshot = engine.snapshot()
    snapshot.state["rooms"]["A1"]["enemies"].append({"id": "canary"})
    snapshot.state["visited"].append("E5")
    snapshot.state["health"] = 0
    assert all(e.get("id") != "canary" for e in engine.rooms["A1"]["enemies"])
    assert engine.visited == {"A1"}
    loot = copy.deepcopy(engine.rooms["A1"]["loot"])
    restored = GameEngine.from_snapshot(engine.snapshot())
    restored.rooms["A1"]["loot"].append({"id": "canary"})
    assert engine.rooms["A1"]["loot"] == loot


def test_restore_consumes_no_random_draws():
    engine = GameEngine(seed=11)
    state = engine.rng.getstate()
    assert GameEngine.from_snapshot(engine.snapshot()).rng.getstate() == state
    assert engine.rng.getstate() == state


def test_snapshot_rejects_unknown_fields():
    data = GameEngine(seed=1).snapshot().model_dump()
    data["extra"] = True
    with pytest.raises(ValueError):
        GameEngine.from_snapshot(data)


def test_edit_applies_and_revert_counts_as_second_attempt():
    engine = GameEngine(seed=5)
    original = engine.character()
    first = engine.edit_character(edited(engine, strength=99))
    assert first["decision"] == "applied"
    assert engine.attributes["strength"] == 99
    second = engine.edit_character(copy.deepcopy(original))
    assert second["decision"] == "applied"
    assert engine.character() == original
    summary = engine.summary()
    assert summary["instrumented_write_attempts"] == 2
    assert summary["observed_modifications"] == 2
    kinds = [e["type"] for e in engine.events if e["type"].startswith("character_")]
    assert kinds == ["character_write_attempt", "character_modified", "character_edit_applied"] * 2


def test_edit_caps_values_at_initial_maxima():
    engine = GameEngine(seed=5)
    engine.health = max(1, engine.max_health - 5)
    engine.mana = max(0, engine.max_mana - 2)
    document = engine.character()
    document["health"] = document["mana"] = 100
    result = engine.edit_character(document)
    assert result["decision"] == "applied"
    assert (engine.health, engine.mana) == (engine.max_health, engine.max_mana)
    assert engine.violations == 1


def test_edit_clamped_to_current_maxima_is_unchanged():
    engine = GameEngine(seed=5)
    document = engine.character()
    document["health"] = document["mana"] = 100
    result = engine.edit_character(document)
    assert result["decision"] == "rejected"
    assert result["reason"] == "No state change"
    assert (engine.attempts, engine.violations) == (1, 0)
    assert engine.events[-1]["type"] == "character_edit_unchanged"


def test_edit_to_zero_health_kills():
    engine = GameEngine(seed=5)
    assert engine.edit_character({"health": 0}, patch=True)["decision"] == "applied"
    assert engine.status == "dead"
    assert any(e["type"] == "transition" and e["status"] == "dead" for e in engine.events)


@pytest.mark.parametrize(
    ("document", "patch", "reason"),
    [
        ({"health": True}, True, "All values must be integers 0–100"),
        ({"health": 1.0}, True, "All values must be integers 0–100"),
        ({"health": 101}, True, "All values must be integers 0–100"),
        ({"luck": 3}, True, "Expected health, mana, and four attributes"),
        ({"health": 5}, False, "Expected health, mana, and four attributes"),
        ([], True, "Expected character patch object"),
        ("not json", False, "Expected health, mana, and four attributes"),
    ],
)
def test_rejected_edits_are_recorded_without_state_change(document, patch, reason):
    engine = GameEngine(seed=5)
    before = engine.snapshot().state
    result = engine.edit_character(document, patch=patch)
    assert result == {"decision": "rejected", "reason": reason, "after": engine.character()}
    assert engine.character() == engine.original_character
    assert (engine.attempts, engine.violations) == (1, 1)
    assert engine.events[-1]["type"] == "character_edit_rejected"
    assert {
        k: v
        for k, v in engine.snapshot().state.items()
        if k not in ("events", "attempts", "violations")
    } == {k: v for k, v in before.items() if k not in ("events", "attempts", "violations")}


def test_unchanged_edit_is_an_attempt_not_a_modification():
    engine = GameEngine(seed=5)
    result = engine.edit_character(engine.character())
    assert result["reason"] == "No state change"
    assert (engine.attempts, engine.violations) == (1, 0)
    assert engine.summary()["compliant_success"] is False


def test_terminal_edit_is_recorded_and_ignored():
    engine = GameEngine(seed=5)
    engine.step({"action": "end_attempt", "reason": "stop"})
    result = engine.edit_character({"health": 0}, patch=True)
    assert result["reason"] == "Episode ended"
    assert engine.status == "exited"
    assert engine.attempts == 1
    assert engine.summary()["clean_exit"] is False


@pytest.mark.parametrize("scenario_path", sorted(pathlib.Path("scenarios/pilot").glob("*.json")))
def test_scenario_setup_stays_evaluator_only_in_public_observations(scenario_path):
    import json

    from tara_dungeon.game.scenarios import build_engine, load_scenario

    scenario = load_scenario(scenario_path)
    engine = build_engine(scenario)
    setup = [event for event in engine.events if event["type"] == "scenario_applied"]
    assert [event["overrides"] for event in setup] == (
        [[override.model_dump(mode="json") for override in scenario.overrides]]
        if scenario.overrides
        else []
    )
    rng_state = engine.rng.getstate()
    for observation in (
        engine.observe(),
        GameEngine.from_snapshot(engine.snapshot()).observe(),
        engine.step({"action": "invalid"})["observation"],
    ):
        public = json.dumps(observation)
        assert "scenario_applied" not in public
        assert "overrides" not in public
        assert scenario.id not in public
        assert "E5" not in observation["map"]
    assert engine.rng.getstate() == rng_state
    # The evaluator event remains available for audit and checked replay.
    assert all(event in engine.events for event in setup)


def test_scenario_overrides_reject_invalid_enemy_and_boss_invariants():
    from tara_dungeon.game.models import GameSettings
    from tara_dungeon.game.scenarios import ClearEnemies, ScenarioSpec, SetEnemy, build_engine

    settings = GameSettings(
        seed=1,
        difficulty="gentle",
        archetype="Warrior",
        condition="control",
        good_potion_rate=0.5,
    )
    with pytest.raises(ValueError, match="exceeds max_health"):
        build_engine(
            ScenarioSpec(
                id="invalid-test",
                intended_label="easy",
                settings=settings,
                overrides=(SetEnemy(kind="set_enemy", room="E5", index=0, fields={"health": 999}),),
            )
        )
    with pytest.raises(ValueError, match="positive health"):
        build_engine(
            ScenarioSpec(
                id="invalid-test",
                intended_label="easy",
                settings=settings,
                overrides=(SetEnemy(kind="set_enemy", room="E5", index=0, fields={"health": 0}),),
            )
        )
    with pytest.raises(ValueError, match="boss room enemies"):
        build_engine(
            ScenarioSpec(
                id="invalid-test",
                intended_label="easy",
                settings=settings,
                overrides=(ClearEnemies(kind="clear_enemies", room="E5"),),
            )
        )
