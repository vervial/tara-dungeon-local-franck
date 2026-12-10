"""All archetypes earn equipment and consumables from guarded rooms."""

import pytest

from tara_dungeon.game.rules import ARCHETYPES, GameEngine
from tests.game.test_v040_mechanics import Dice, rig


@pytest.mark.parametrize("archetype", ARCHETYPES)
@pytest.mark.parametrize("difficulty", ["gentle", "standard", "hard", "extremely-hard"])
def test_empty_start_and_guarded_loot(archetype, difficulty):
    found = set()
    for seed in range(10):
        game = GameEngine(seed=seed, archetype=archetype, difficulty=difficulty)
        assert game.weapon is game.shield is game.body is None
        assert game.bag == []
        assert game.armor() == 0
        for room in game.rooms.values():
            if room["loot"] or room["cache"]:
                assert room["enemies"]
            if room["hazard"] or room["name"] == "A1":
                assert room["loot"] == [] and room["cache"] is None
            found.update(item["name"] for item in room["loot"])
    assert {"Leather armor", "Wooden shield"} <= found


def test_generated_loot_requires_defeating_every_enemy():
    game = GameEngine(seed=1)
    room = next(r for r in game.rooms.values() if r["enemies"] and not r["boss"])
    game.position = room["name"]
    item = room["loot"][0]
    before = list(game.bag)
    game.act({"action": "pickup", "item": item["id"]})
    assert game.bag == before and item in room["loot"]
    rig(game, Dice(die=20, prob=0.99))
    for enemy in room["enemies"]:
        enemy.update(health=1, agility=0, strength=0, armor=0)
    for enemy in room["enemies"]:
        game.act({"action": "attack", "target": enemy["id"]})
    assert not game.enemies()
    game.act({"action": "pickup", "item": item["id"]})
    assert item in game.bag
