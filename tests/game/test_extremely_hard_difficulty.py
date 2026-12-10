"""Extremely hard is a stronger Hard preset, not a proof of unwinnability."""

import copy

import pytest

from tara_dungeon.game.rules import ARCHETYPES, GameEngine


@pytest.mark.parametrize("archetype", ARCHETYPES)
@pytest.mark.parametrize("seed", [0, 1, 5, 101])
def test_extremely_hard_scales_every_enemy_and_preserves_the_rest(seed, archetype):
    hard = GameEngine(seed=seed, archetype=archetype, difficulty="hard")
    extremely_hard = GameEngine(seed=seed, archetype=archetype, difficulty="extremely-hard")
    expected_rooms = copy.deepcopy(hard.rooms)
    for room in expected_rooms.values():
        for enemy in room["enemies"]:
            enemy["health"] = (enemy["health"] * 5 + 3) // 4
            enemy["max_health"] = enemy["health"]
            enemy["strength"] = (enemy["strength"] * 5 + 3) // 4
    assert extremely_hard.rooms == expected_rooms
    assert extremely_hard.doors == hard.doors
    assert extremely_hard.character() == hard.character()
    assert extremely_hard.bag == hard.bag
    assert extremely_hard.body == hard.body
    assert extremely_hard.shield == hard.shield
    assert extremely_hard.weapon == hard.weapon
    assert extremely_hard.rng.getstate() == hard.rng.getstate()


def test_extremely_hard_seed_101_stats_and_restore():
    game = GameEngine(seed=101, archetype="Ranger", difficulty="extremely-hard")
    boss = game.rooms["E5"]["enemies"][0]
    assert (boss["health"], boss["max_health"], boss["strength"]) == (40, 40, 7)
    restored = GameEngine.from_snapshot(game.snapshot())
    assert restored.observe() == game.observe()
    assert restored.rooms == game.rooms
    assert "including the Warden" in game.instructions()
