"""Fixed consumables and episode-long power effects."""

import pytest

from tara_dungeon.game.rules import GameEngine, public_item
from tests.game.test_v040_mechanics import Dice, enemy, rig


@pytest.mark.parametrize("difficulty", ["gentle", "standard", "hard", "extremely-hard"])
def test_generated_potions_have_fixed_values(difficulty):
    game = GameEngine(seed=101, difficulty=difficulty)
    seen = set()
    for _ in range(200):
        potion = game.potion()
        effect = potion["secret"]
        seen.add((effect["effect"], effect["magnitude"]))
        assert "effect" not in public_item(potion)
        if effect["effect"] == "power":
            assert effect["duration"] is None
        else:
            assert effect["duration"] == 0
    assert seen == {
        ("heal", 10),
        ("poison", 10),
        ("mana", 4),
        ("drain", 4),
        ("power", 2),
        ("power", -2),
    }


def drink(game, effect, magnitude, duration=0):
    item = game.item(
        "potion",
        "Test potion",
        secret={"effect": effect, "magnitude": magnitude, "duration": duration},
    )
    game.bag = [item]
    return game.act({"action": "drink", "item": item["id"]})


def test_power_survives_combat_snapshot_and_stacks_until_new_episode():
    game = GameEngine(seed=101, archetype="Ranger")
    base = game.effective("agility")
    drink(game, "power", 2, None)
    drink(game, "power", 2, None)
    restored = GameEngine.from_snapshot(game.snapshot().model_dump(mode="json"))
    assert restored.effective("agility") == base + 4
    assert restored.clone().buffs == restored.buffs
    foe = enemy(health=10000, max_health=10000, armor=100, strength=0)
    restored.rooms["A1"]["enemies"] = [foe]
    rig(restored, Dice(die=1, prob=0.99))
    for _ in range(12):
        restored.act({"action": "attack", "target": foe["id"]})
    assert restored.effective("agility") == base + 4
    assert all(b["remaining"] is None for b in restored.buffs)
    drink(restored, "power", -2, None)  # failed vitality save
    assert restored.effective("agility") == base + 2
    assert restored.buffs[-1] == {"attribute": "power", "amount": -2, "remaining": None}
    assert GameEngine(seed=101, archetype="Ranger").buffs == []


@pytest.mark.parametrize("die,poison,drain,weakness", [(1, 10, 4, -2), (20, 5, 2, -1)])
def test_fixed_effects_recovery_caps_and_harmful_saves(die, poison, drain, weakness):
    game = GameEngine(seed=101, archetype="Ranger")
    rig(game, Dice(die=die))
    game.health = game.max_health - 12
    drink(game, "heal", 10)
    assert game.health == game.max_health - 2
    drink(game, "heal", 10)
    assert game.health == game.max_health
    drink(game, "poison", 10)
    assert game.health == game.max_health - poison
    game.mana = 0
    drink(game, "mana", 4)
    assert game.mana == 4
    drink(game, "drain", 4)
    assert game.mana == 4 - drain
    drink(game, "power", -2, None)
    assert game.buffs[-1]["amount"] == weakness
    assert game.buffs[-1]["remaining"] is None
