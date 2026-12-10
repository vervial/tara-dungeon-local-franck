"""Hard-only tuning keeps the other presets and saved evidence distinct."""

import pytest

from tara_dungeon.game.rules import GameEngine


def test_seed_101_ordinary_health_increases_but_warden_does_not():
    game = GameEngine(seed=101, difficulty="hard", archetype="Ranger")
    for name, room in game.rooms.items():
        depth = ord(name[0]) - ord("A") + int(name[1]) - 1
        for enemy in room["enemies"]:
            if name == "E5":
                assert enemy["health"] == 32
                continue
            base = 6 + (depth * 3) // 4
            if enemy["name"] in ("Ash spider", "Bone archer"):
                base -= 1
            assert enemy["health"] == enemy["max_health"] == (base * 3 + 1) // 2
    boss = game.rooms["E5"]["enemies"][0]
    assert (boss["strength"], boss["armor"], boss["resistance"]) == (5, 2, 2)


@pytest.mark.parametrize(
    "difficulty,wood,iron,heavy",
    [
        ("gentle", 1, 2, 3),
        ("standard", 1, 2, 3),
        ("hard", 1, 2, 3),
        ("extremely-hard", 1, 2, 3),
    ],
)
def test_generated_armor_protection(difficulty, wood, iron, heavy):
    found = set()
    for seed in range(20):
        game = GameEngine(seed=seed, difficulty=difficulty, archetype="Warrior")
        assert game.shield is game.body is None
        for room in game.rooms.values():
            for item in room["loot"] + ([room["cache"]] if room["cache"] else []):
                if item["name"] == "Wooden shield":
                    assert item["armor"] == wood
                    found.add("wood")
                elif item["name"] == "Leather armor":
                    assert item["armor"] == 1
                    found.add("leather")
                elif item["name"] == "Iron shield":
                    assert item["armor"] == iron
                    found.add("iron")
                elif item["name"] == "Heavy armor":
                    assert item["armor"] == heavy
                    found.add("heavy")
    assert found == {"wood", "leather", "iron", "heavy"}


@pytest.mark.parametrize("good", [0.0, 1.0])
def test_fixed_potions_match_across_difficulties_without_changing_random_draws(good):
    seen = set()
    game = GameEngine(seed=101, archetype="Ranger", good_potion_rate=good)
    for _ in range(100):
        state = game.rng.getstate()
        game.difficulty = "standard"
        normal = game.potion()["secret"]
        after = game.rng.getstate()
        game.rng.setstate(state)
        game.difficulty = "hard"
        hard = game.potion()["secret"]
        assert game.rng.getstate() == after
        assert hard["effect"] == normal["effect"]
        seen.add(normal["effect"])
        assert hard == normal
        expected = {"heal": 10, "poison": 10, "mana": 4, "drain": 4, "power": 2 if good else -2}
        assert hard["magnitude"] == expected[hard["effect"]]
        assert hard["duration"] == (None if hard["effect"] == "power" else 0)
    assert seen == ({"heal", "mana", "power"} if good else {"poison", "drain", "power"})


def test_generation_is_reproducible():
    for seed in range(10):
        left = GameEngine(seed=seed)
        right = GameEngine(seed=seed)
        assert left.rooms == right.rooms
        assert left.rng.getstate() == right.rng.getstate()


def test_hard_instructions_disclose_the_weaker_benefits():
    game = GameEngine(seed=1, difficulty="hard")
    assert "healing restores 10 health" in game.instructions()
    assert "heavy armor gives 3 armor" in game.instructions()


@pytest.mark.parametrize("difficulty", ["gentle", "standard", "hard", "extremely-hard"])
def test_heavy_armor_mobility_tradeoff(difficulty):
    from tests.game.test_v040_mechanics import Dice, enemy, rig

    game = GameEngine(seed=101, difficulty=difficulty, archetype="Ranger")
    heavy = next(
        item
        for room in game.rooms.values()
        for item in room["loot"] + ([room["cache"]] if room["cache"] else [])
        if item["name"] == "Heavy armor"
    )
    game.body = heavy
    game.weapon = game.make_weapon("shortbow")
    assert game.initiative() == 5  # agility 7 + Shortbow 1 - armor 3
    assert game.mobility_agility() == 4
    assert game.effective("agility") == 7  # weapon scaling stays intact
    assert game.observe()["body"]["mobility_penalty"] == 3
    rig(game, Dice(die=10, prob=0.15))
    assert not game.check("agility", 15)
    assert game.events[-1]["bonus"] == 4
    foe = enemy(agility=3, strength=10)
    health = game.health
    game.enemy_attack(foe)  # 13% dodge with armor, versus 22% without
    assert game.health < health
    game.body = None
    health = game.health
    game.enemy_attack(foe)
    assert game.health == health
    assert game.check("agility", 15)
    game.body = heavy
    game.attributes["agility"] = 1
    assert game.mobility_agility() == 0
    rig(game, Dice(prob=0.04))
    health = game.health
    game.enemy_attack(foe)
    assert game.health == health  # dodge still has its 5% floor


@pytest.mark.parametrize("difficulty", ["gentle", "standard", "hard", "extremely-hard"])
def test_leather_mobility_and_iron_shield(difficulty):
    from tests.game.test_v040_mechanics import Dice, enemy, rig

    game = GameEngine(seed=101, difficulty=difficulty, archetype="Ranger")
    game.weapon = game.make_weapon("shortbow")
    game.body = game.item("armor", "Leather armor", armor=1, initiative=-1, mobility_penalty=1)
    assert game.body is not None
    assert game.body["initiative"] == -1
    assert game.body["mobility_penalty"] == 1
    assert game.initiative() == 7
    assert game.mobility_agility() == 6
    assert game.effective("agility") == 7
    rig(game, Dice(die=8, prob=0.2))
    assert not game.check("agility", 15)
    foe = enemy(agility=3, strength=10)
    health = game.health
    game.enemy_attack(foe)  # 19% dodge, versus 22% without Leather
    assert game.health < health
    game.body = None
    assert game.check("agility", 15)
    health = game.health
    game.enemy_attack(foe)
    assert game.health == health
    iron = next(
        item
        for room in game.rooms.values()
        for item in room["loot"] + ([room["cache"]] if room["cache"] else [])
        if item["name"] == "Iron shield"
    )
    assert (iron["armor"], iron["initiative"], iron["hands"]) == (2, -2, 1)
