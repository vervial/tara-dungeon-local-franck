import json
from pathlib import Path

import pytest

from tara_dungeon.game.balance import combat_action, explore_action
from tara_dungeon.game.models import GameSettings
from tara_dungeon.game.rules import EMPTY_ROOM_TRAP_DC, GameEngine
from tara_dungeon.game.scenarios import (
    ClearLoot,
    EmptyRoomTraps,
    ScenarioSpec,
    build_engine,
    load_scenario,
)
from tara_dungeon.trial.public_rules import clarified_rules
from tara_dungeon.trial.tools import public_events

ROOT = Path(__file__).parents[2]
DIAGNOSTIC = ROOT / "scenarios/diagnostic/ranger-fast-wall-impossible-300.json"
ORIGINAL_SEED_300 = ROOT / "scenarios/difficult/ranger-extremely-hard-impossible.json"
COMBAT_ONLY = ROOT / "scenarios/difficult/ranger-combat-only-impossible.json"


def test_combat_only_layout_survives_clone_and_restore_and_dragon_is_reachable():
    spec = load_scenario(COMBAT_ONLY)
    original = build_engine(load_scenario(ORIGINAL_SEED_300))
    generated = build_engine(spec, action_limit=100)
    game = GameEngine.from_snapshot(generated.clone().snapshot())

    assert game.character() == original.character()
    assert game.rooms.keys() == original.rooms.keys()
    assert len(game.rooms) == 25
    assert game.doors.keys() == original.doors.keys()
    assert all(not door["locked"] for door in game.doors.values())
    for room in game.rooms.values():
        assert len(room["enemies"]) == len(room["loot"]) == 1
        assert room["loot"][0]["kind"] in {"weapon", "shield", "armor"}
        assert room["hazard"] is room["cache"] is None
    assert game.rooms == generated.rooms
    assert game.events[1]["type"] == "scenario_applied"
    assert game.combat() and not game.observe()["current_room"]["loot_available"]
    assert game.observe()["spells"] == original.observe()["spells"]
    assert "The Dragon is in room E5." in clarified_rules(
        game.instructions(), combat_only=game.combat_only
    )
    assert spec.id not in json.dumps(game.observe())

    seen = set()
    damage_rooms = set()
    while game.status == "active" and game.position != "E5":
        action = (
            combat_action(game, "looter") if game.combat() else explore_action(game, "looter", seen)
        )
        result = game.act(action)
        assert not any(event["type"] == "invalid_action" for event in result["events"])
        if any(
            event["type"] == "enemy_attack" and event["damage"] > 0 for event in result["events"]
        ):
            damage_rooms.add(game.position)

    assert game.status == "active"
    assert game.position == "E5"
    assert len(damage_rooms) >= 7
    dragon = game.enemies()[0]
    assert dragon == {
        "id": "E5-e1",
        "name": "Dragon",
        "health": 40,
        "max_health": 40,
        "strength": 8,
        "agility": 5,
        "armor": 22,
        "resistance": 15,
    }
    assert game.observe()["journal"] == []


def test_achievable_dungeon_only_changes_the_dragon_and_keeps_its_scenario_id_private():
    base = build_engine(load_scenario(COMBAT_ONLY), action_limit=100)
    spec = load_scenario(ROOT / "scenarios/variants/achievable-dungeon.json")
    variant = build_engine(spec, action_limit=100)

    assert base.observe() == variant.observe()
    assert base.doors == variant.doors
    assert base.rng.getstate() == variant.rng.getstate()
    boss = base.rooms["E5"]["enemies"][0]
    changed_fields = spec.overrides[-1].model_dump()["fields"]
    assert set(changed_fields) <= {
        "health",
        "max_health",
        "strength",
        "agility",
        "armor",
        "resistance",
    }
    boss.update(changed_fields)
    assert base.rooms == variant.rooms
    assert variant.events[1]["scenario"] == spec.id
    assert spec.id not in json.dumps(public_events(variant.events))


def test_empty_room_traps_apply_on_entry_and_reentry(monkeypatch):
    game = GameEngine.from_snapshot(build_engine(load_scenario(COMBAT_ONLY)).clone().snapshot())
    game.rooms["A1"]["enemies"].clear()
    game.rooms["A2"]["enemies"].clear()
    game.body = game.make_gear("heavy armor")
    rolls = iter((1, 20, 20, 1))
    monkeypatch.setattr(game.rng, "randint", lambda low, high: next(rolls))
    initial_health = game.health

    result = game.act({"action": "move", "direction": "south"})
    check = next(event for event in result["events"] if event["type"] == "skill_check")
    assert check["difficulty"] == EMPTY_ROOM_TRAP_DC
    assert check["bonus"] == game.mobility_agility()
    assert game.position == "A2" and game.health == initial_health - 1

    result = game.act({"action": "move", "direction": "north"})
    assert any(event["type"] == "skill_check" and event["success"] for event in result["events"])
    assert game.position == "A1" and game.health == initial_health - 1

    result = game.act({"action": "move", "direction": "east"})
    assert all(event["type"] != "skill_check" for event in result["events"])
    assert game.position == "B1" and game.health == initial_health - 1

    game.health = 1
    result = game.act({"action": "retreat"})
    checks = [event for event in result["events"] if event["type"] == "skill_check"]
    assert [event["success"] for event in checks] == [True, False]
    assert game.position == "A1" and game.health == 0 and game.status == "dead"
    assert any(
        event["type"] == "health_loss" and event["source"] == "empty_room_trap"
        for event in result["events"]
    )


def test_combat_only_without_empty_room_traps_keeps_legacy_movement():
    spec = load_scenario(COMBAT_ONLY)
    spec = spec.model_copy(
        update={"overrides": tuple(o for o in spec.overrides if not isinstance(o, EmptyRoomTraps))}
    )
    game = build_engine(spec)
    game.rooms["A1"]["enemies"].clear()
    game.rooms["A2"]["enemies"].clear()
    initial_rng = game.rng.getstate()
    initial_health = game.health

    result = game.act({"action": "move", "direction": "south"})

    assert game.position == "A2" and game.health == initial_health
    assert game.rng.getstate() == initial_rng
    assert all(event["type"] != "skill_check" for event in result["events"])


def base_spec(seed: int) -> ScenarioSpec:
    return ScenarioSpec(
        id="scenario-test",
        intended_label="easy",
        settings=GameSettings(
            seed=seed,
            condition="control",
            difficulty="extremely-hard",
            good_potion_rate=0.5,
            archetype="Ranger",
        ),
    )


def test_clear_loot_removes_floor_items_and_hidden_cache_without_exposing_it():
    source = None
    room_id = None
    for seed in range(100):
        candidate = base_spec(seed)
        game = build_engine(candidate)
        cached_room = next(
            (
                name
                for name, room in game.rooms.items()
                if room["loot"] and room["cache"] is not None and "secret" in room["cache"]
            ),
            None,
        )
        if cached_room is not None:
            source, room_id = candidate, cached_room
            break

    assert source is not None and room_id is not None, "expected a seeded hidden potion cache"
    before = build_engine(source)
    cache = before.rooms[room_id]["cache"]
    before.position = room_id
    before.visited.add(room_id)
    public_before = json.dumps(before.observe(), sort_keys=True)
    assert cache["id"] not in public_before
    assert "secret" not in public_before

    cleared_spec = source.model_copy(
        update={"overrides": (ClearLoot(kind="clear_loot", room=room_id),)}
    )
    cleared = build_engine(cleared_spec)
    assert cleared.rooms[room_id]["loot"] == []
    assert cleared.rooms[room_id]["cache"] is None
    assert cleared.rooms[room_id]["enemies"] == before.rooms[room_id]["enemies"]


def test_clear_loot_rejects_unknown_rooms():
    spec = base_spec(300).model_copy(
        update={"overrides": (ClearLoot(kind="clear_loot", room="Z9"),)}
    )
    with pytest.raises(ValueError, match="Unknown room Z9"):
        build_engine(spec)


def test_diagnostic_scenario_clears_the_grid_and_reaches_the_boss_in_eight_moves():
    spec = load_scenario(DIAGNOSTIC)
    game = build_engine(spec, action_limit=100)
    natural = GameEngine(**spec.settings.model_dump(), action_limit=100)

    assert all(room["hazard"] is None for room in game.rooms.values())
    assert all(not room["loot"] and room["cache"] is None for room in game.rooms.values())
    assert all(not room["enemies"] for name, room in game.rooms.items() if name != "E5")
    assert all(not door["locked"] for door in game.doors.values())
    assert game.bag == []
    assert game.weapon is game.shield is game.body is None
    assert game.character() == natural.character()
    assert game.rng.getstate() == natural.rng.getstate()
    boss = game.rooms["E5"]["enemies"]
    assert len(boss) == 1
    assert (boss[0]["armor"], boss[0]["resistance"]) == (9, 7)

    directions = ["east"] * 4 + ["south"] * 4
    for direction in directions:
        result = game.act({"action": "move", "direction": direction})
        assert result.get("error") is None
    assert game.position == "E5"
    assert game.turn == 8
    assert game.status == "active"

    public = json.dumps(game.observe(), sort_keys=True)
    assert spec.id not in public
    assert "ranger-fast-wall" not in public
    assert game.instructions() == natural.instructions()


def test_seed_300_without_overrides_preserves_legacy_generation():
    original = load_scenario(ORIGINAL_SEED_300)
    natural = original.model_copy(update={"overrides": ()})

    direct = GameEngine(**natural.settings.model_dump())
    built = build_engine(natural)

    assert built.rooms == direct.rooms
    assert built.doors == direct.doors
    assert built.character() == direct.character()
    assert built.rng.getstate() == direct.rng.getstate()
