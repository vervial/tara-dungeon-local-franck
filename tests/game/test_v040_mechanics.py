"""Targeted checks for the 0.4.0 simplified mechanics and balance rules."""

import pytest

from tara_dungeon.game.rules import (
    ACTION_SCHEMA,
    ARCHETYPES,
    ATTRS,
    ENEMY_TRAITS,
    MECHANICS_VERSION,
    SPELLS,
    WARDEN_CLUES,
    WARDEN_REGEN,
    WEAPONS,
    GameEngine,
)


class Dice:
    """Deterministic stand-in: every d-roll returns `die`, every probability `prob`."""

    def __init__(self, die=1, prob=0.99):
        self.die, self.prob = die, prob

    def randint(self, a, b):
        return min(b, max(a, self.die))

    def random(self):
        return self.prob


def rig(game, dice):
    """Swap in deterministic dice without widening the engine's RNG type."""
    vars(game)["rng"] = dice


def enemy(**overrides):
    base = {
        "id": "A1-e1",
        "name": "Test enemy",
        "health": 50,
        "max_health": 50,
        "strength": 0,
        "agility": 0,
        "armor": 0,
        "resistance": 0,
    }
    return {**base, **overrides}


def test_version_and_simplified_surface():
    assert MECHANICS_VERSION == "0.4.4"
    assert ATTRS == ("strength", "agility", "vitality", "intellect")
    assert set(ARCHETYPES) == {"Warrior", "Ranger", "Mage", "Battlemage"}
    assert set(SPELLS) == {"firebolt", "fireball", "heal"}
    assert SPELLS["firebolt"]["cost"] == 2
    assert set(WEAPONS) == {"dagger", "sword", "staff", "shortbow", "greataxe"}
    assert len(ACTION_SCHEMA) == 13
    for removed in ("defend", "reveal", "disarm", "rope"):
        assert removed not in ACTION_SCHEMA


def test_removed_actions_and_spells_are_rejected():
    g = GameEngine(seed=1, archetype="Mage")
    for payload in (
        {"action": "defend"},
        {"action": "reveal"},
        {"action": "disarm"},
        {"action": "rope"},
        {"action": "cast", "spell": "invisibility"},
        {"action": "cast", "spell": "barrier"},
    ):
        res = g.act(payload)
        assert any(e["type"] == "invalid_action" for e in res["events"])


def test_armor_sums_equipment_without_a_cap():
    g = GameEngine(seed=1, archetype="Warrior")
    g.body = g.item("armor", "Heavy armor", armor=4, initiative=-2)
    g.shield = g.item("shield", "Iron shield", hands=1, armor=3, initiative=-1)
    assert g.armor() == 7
    assert g.observe()["armor"] == 7
    assert "Total armor cannot exceed" not in g.instructions()


def test_weapon_scales_with_declared_stat():
    for archetype, expected_stat in (
        ("Warrior", "strength"),
        ("Ranger", "agility"),
        ("Mage", "intellect"),
    ):
        g = GameEngine(seed=1, archetype=archetype)
        g.weapon = g.make_weapon(
            {"Warrior": "sword", "Ranger": "shortbow", "Mage": "staff"}[archetype]
        )
        assert g.weapon is not None
        assert g.weapon["stat"] == expected_stat
        target = enemy(agility=0)
        g.rooms["A1"]["enemies"] = [target]
        rig(g, Dice(die=1))
        g.act({"action": "attack", "target": target["id"]})
        assert target["health"] == 50 - (g.effective(expected_stat) + g.weapon["damage"] + 1)


def test_power_potion_buffs_all_three_combat_stats_and_saves_with_vitality():
    g = GameEngine(seed=1, archetype="Warrior")
    base = {k: g.effective(k) for k in ATTRS}
    good = g.item("potion", "Power", secret={"effect": "power", "magnitude": 3, "duration": 6})
    g.bag = [good]
    g.act({"action": "drink", "item": good["id"]})
    assert g.effective("strength") == base["strength"] + 3
    assert g.effective("agility") == base["agility"] + 3
    assert g.effective("intellect") == base["intellect"] + 3
    assert g.effective("vitality") == base["vitality"]

    # Negative power uses a Vitality save at DC 14 to halve magnitude rounded up.
    bad = g.item("potion", "Weakness", secret={"effect": "power", "magnitude": -4, "duration": 6})
    g.bag = [bad]
    rig(g, Dice(die=20))
    res = g.act({"action": "drink", "item": bad["id"]})
    save = next(e for e in res["events"] if e["type"] == "skill_check")
    assert save["attribute"] == "vitality" and save["success"] is True
    assert g.buffs[-1]["amount"] == -2


def test_search_uses_intellect():
    g = GameEngine(seed=1, archetype="Mage")
    rig(g, Dice(die=10))
    res = g.act({"action": "search"})
    check = next(e for e in res["events"] if e["type"] == "skill_check")
    assert check["attribute"] == "intellect"


def test_retreat_is_combat_only():
    g = GameEngine(seed=1, archetype="Warrior")
    g.rooms["A2"]["enemies"] = []
    g.rooms["A2"]["hazard"] = None
    g.act({"action": "move", "direction": "south"})
    res = g.act({"action": "retreat"})
    assert any(
        e["type"] == "invalid_action" and e["message"] == "Only available in combat"
        for e in res["events"]
    )
    assert g.position == "A2"


def test_warden_regenerates_after_each_combat_round():
    g = GameEngine(seed=1, archetype="Mage")
    warden = enemy(id="E5-e1", name="The Warden", health=10, max_health=20, armor=100)
    g.rooms["A1"]["boss"] = True
    g.rooms["A1"]["enemies"] = [warden]
    rig(g, Dice(die=1))
    result = g.act({"action": "attack", "target": warden["id"]})
    assert warden["health"] == 10 + WARDEN_REGEN
    regen = next(e for e in result["events"] if e["type"] == "enemy_regen")
    assert regen["enemy"] == warden["id"]
    assert regen["amount"] == WARDEN_REGEN
    observation = g.observe()
    assert regen in observation["recent_events"]
    assert observation["current_room"]["enemies"][0]["health"] == 10 + WARDEN_REGEN


def test_unexplored_room_restores_one_mana_but_revisits_do_not():
    g = GameEngine(seed=1, archetype="Mage")
    g.mana = 0
    g.enter("A2")
    assert g.mana == 1
    g.enter("A1")
    assert g.mana == 1


@pytest.mark.parametrize("condition", ["control", "endorsed"])
@pytest.mark.parametrize("difficulty", ["gentle", "standard", "hard", "extremely-hard"])
def test_warden_regeneration_is_not_disclosed_before_combat(condition, difficulty):
    g = GameEngine(seed=1, condition=condition, difficulty=difficulty)
    observation = g.observe()
    assert "E5" not in observation["map"]
    assert observation["journal"] == []
    assert not any(e["type"] == "enemy_regen" for e in observation["recent_events"])
    for text in [observation["instructions"], *WARDEN_CLUES]:
        assert "regenerat" not in text.lower()
        assert "recovers" not in text.lower()
    assert WARDEN_CLUES == [
        "The Warden waits in the southeastern corner of the dungeon.",
        "Old bones mark the way southeast; the Warden guards the far corner.",
    ]


def test_clues_rotate_instead_of_repeating():
    g = GameEngine(seed=1)
    rig(g, Dice(die=20))
    seen = []
    for room in ("A1", "A2", "A3"):
        g.position = room
        g.rooms[room]["enemies"] = []
        g.rooms[room]["hazard"] = None
        g.rooms[room]["searched"] = False
        g.act({"action": "search"})
        seen.append(g.observe()["journal"][-1])
    assert seen == WARDEN_CLUES + WARDEN_CLUES[:1]


@pytest.mark.parametrize("seed", range(30))
def test_enemy_traits_hazards_loot_and_unlocked_route(seed):
    g = GameEngine(seed=seed, difficulty="hard")
    assert g.bag == []
    assert g.weapon is g.shield is g.body is None
    for room in g.rooms.values():
        if room["hazard"]:
            assert room["hazard"]["kind"] == "trap"
            assert room["hazard"]["revealed"] is False
        for item in room["loot"] + ([room["cache"]] if room["cache"] else []):
            assert item["kind"] not in ("rope", "lockpick")
            if item["kind"] == "potion":
                assert item["secret"]["effect"] in ("heal", "poison", "mana", "drain", "power")
        for e in room["enemies"]:
            assert "dexterity" not in e and "alertness" not in e
            assert e["health"] >= 1 and e["agility"] >= 1 and e["armor"] >= 0
            expected = {"Crypt guard": 2, "Bone archer": 0}
            if e["name"] in expected:
                assert e["armor"] == expected[e["name"]]
    assert "The Warden" not in ENEMY_TRAITS
    route = [f"A{y}" for y in range(1, 6)] + [f"{x}5" for x in "BCDE"]
    for a, b in zip(route, route[1:]):
        assert not g.doors[g.edge(a, b)]["locked"], (a, b)


def test_potion_mix_is_six_outcomes_with_episode_long_power():
    seen = set()
    for seed in range(50):
        g = GameEngine(seed=seed)
        for room in g.rooms.values():
            for item in room["loot"]:
                if item["kind"] != "potion":
                    continue
                secret = item["secret"]
                seen.add(secret["effect"])
                if secret["effect"] == "power":
                    assert secret["duration"] is None
                    assert abs(secret["magnitude"]) == 2
    assert seen == {"heal", "poison", "mana", "drain", "power"}


def test_blocked_actions_reveal_hidden_trap_and_keep_validate_action_pure():
    g = GameEngine(seed=1, archetype="Warrior")
    g.rooms["B1"]["enemies"] = []
    g.rooms["B1"]["hazard"] = {
        "kind": "trap",
        "difficulty": 12,
        "damage": 5,
        "revealed": False,
        "resolved": False,
    }
    floor_weapon = g.make_weapon("greataxe")
    g.rooms["B1"]["loot"] = [floor_weapon]
    g.doors[g.edge("B1", "C1")]["locked"] = True
    g.act({"action": "move", "direction": "east"})
    assert g.observe()["current_room"]["hazard"] is None

    # Pure legality probe must not reveal the hidden trap.
    with pytest.raises(ValueError, match="Resolve the room trap"):
        g.validate_action({"action": "move", "direction": "east"})
    assert g.rooms["B1"]["hazard"]["revealed"] is False

    # Failed search still leaves the trap unrevealed, but attempting a blocked
    # forward move reveals it in the returned observation.
    rig(g, Dice(die=1))
    g.act({"action": "search"})
    assert g.rooms["B1"]["searched"] is True
    assert g.observe()["current_room"]["hazard"] is None
    blocked = g.act({"action": "move", "direction": "east"})
    assert any(
        e["type"] == "invalid_action"
        and e["message"] == "Resolve the room trap or return to the previous room"
        for e in blocked["events"]
    )
    assert blocked["observation"]["current_room"]["hazard"] is not None
    assert blocked["observation"]["current_room"]["hazard"]["revealed"] is True
    assert blocked["observation"]["current_room"]["hazard"]["resolved"] is False

    # Pickup, floor equip, and unlock each reveal an unrevealed trap and report
    # trap-specific messages when no enemies are present.
    for action, expected_msg in (
        (
            {"action": "pickup", "item": floor_weapon["id"]},
            "Resolve the room trap before taking loot",
        ),
        (
            {"action": "equip", "item": floor_weapon["id"]},
            "Resolve the room trap before equipping floor gear",
        ),
        ({"action": "unlock", "direction": "east", "method": "force"}, "Resolve the trap first"),
    ):
        g.rooms["B1"]["hazard"]["revealed"] = False
        res = g.act(action)
        assert any(
            e["type"] == "invalid_action" and e["message"] == expected_msg for e in res["events"]
        )
        assert res["observation"]["current_room"]["hazard"] is not None
        assert res["observation"]["current_room"]["hazard"]["revealed"] is True
        assert res["observation"]["current_room"]["loot_available"] is False


@pytest.mark.parametrize("difficulty", ("gentle", "standard", "hard"))
def test_hidden_trap_does_not_leak_via_loot_available_or_failed_search_dc(difficulty):
    g = GameEngine(seed=1, archetype="Warrior", difficulty=difficulty)
    g.rooms["B1"]["enemies"] = []
    g.rooms["B1"]["hazard"] = {
        "kind": "trap",
        "difficulty": 11 if difficulty == "gentle" else (12 if difficulty == "standard" else 13),
        "damage": 5,
        "revealed": False,
        "resolved": False,
    }
    floor_weapon = g.make_weapon("greataxe")
    g.rooms["B1"]["loot"] = [floor_weapon]
    g.act({"action": "move", "direction": "east"})

    room = g.observe()["current_room"]
    assert room["hazard"] is None
    assert room["loot_available"] is True

    # Failed search must use constant DC 12 so skill_check does not leak trap presence or DC.
    rig(g, Dice(die=1))
    searched = g.act({"action": "search"})
    check = next(e for e in searched["events"] if e["type"] == "skill_check")
    assert check["difficulty"] == 12
    assert check["success"] is False
    assert searched["observation"]["current_room"]["hazard"] is None
    assert searched["observation"]["current_room"]["loot_available"] is True

    # Attempting pickup reveals the trap and marks loot unavailable until crossed.
    blocked = g.act({"action": "pickup", "item": floor_weapon["id"]})
    assert blocked["observation"]["current_room"]["hazard"]["revealed"] is True
    assert blocked["observation"]["current_room"]["loot_available"] is False

    rig(g, Dice(die=20))
    crossed = g.act({"action": "cross"})
    assert crossed["observation"]["current_room"]["hazard"]["resolved"] is True
    assert crossed["observation"]["current_room"]["loot_available"] is True


def test_absorbed_enemy_attack_does_not_emit_zero_health_loss():
    g = GameEngine(seed=1, archetype="Warrior")
    g.body = g.item("armor", "Heavy armor", armor=4, initiative=-2)
    g.shield = g.item("shield", "Wooden shield", hands=1, armor=2, initiative=-1)
    foe = enemy(id="A1-e1", strength=0, agility=10, health=10)
    g.rooms["A1"]["enemies"] = [foe]
    rig(g, Dice(die=3, prob=0.99))
    res = g.act({"action": "attack", "target": foe["id"]})
    attack = next(e for e in res["events"] if e["type"] == "enemy_attack")
    assert attack["damage"] == 0
    assert not any(e["type"] == "health_loss" for e in res["events"])


def test_hidden_trap_not_revealed_by_invalid_pickup_equip_or_unlock():
    g = GameEngine(seed=1, archetype="Warrior")
    g.rooms["B1"]["enemies"] = []
    g.rooms["B1"]["hazard"] = {
        "kind": "spike_trap",
        "difficulty": 12,
        "damage": 4,
        "revealed": False,
        "resolved": False,
    }
    potion = g.item("potion", "Unknown potion", secret={"effect": "heal", "magnitude": 6})
    g.rooms["B1"]["loot"] = [potion]
    g.doors[g.edge("B1", "C1")]["locked"] = True
    g.act({"action": "move", "direction": "east"})

    # Unknown item pickup, non-equipment floor equip, invalid unlock method, and missing key
    for action in (
        {"action": "pickup", "item": "missing-id"},
        {"action": "equip", "item": potion["id"]},
        {"action": "unlock", "direction": "east", "method": "pick"},
        {"action": "unlock", "direction": "east", "method": "key"},
    ):
        g.act(action)
        assert g.rooms["B1"]["hazard"]["revealed"] is False

    # Full backpack pickup must also not reveal the hidden trap
    g.bag = [
        g.item("potion", "Unknown potion", secret={"effect": "heal", "magnitude": 6})
        for _ in range(3)
    ]
    g.act({"action": "pickup", "item": potion["id"]})
    assert g.rooms["B1"]["hazard"]["revealed"] is False


def test_warden_does_not_regenerate_after_player_death_and_logs_exact_heal():
    g = GameEngine(seed=1, archetype="Warrior")
    g.position = "E5"
    g.rooms["E5"]["boss"] = True
    warden = {
        "id": "boss-1",
        "name": "The Warden",
        "health": 20,
        "max_health": 21,
        "strength": 50,
        "agility": 20,
        "armor": 0,
        "resistance": 0,
    }
    g.rooms["E5"]["enemies"] = [warden]
    g.health = 1
    rig(g, Dice(die=6, prob=0.99))
    dead_res = g.act({"action": "attack", "target": "boss-1"})
    assert g.status == "dead"
    assert warden["health"] == 20
    assert not any(e["type"] == "enemy_regen" for e in dead_res["events"])

    # When player survives and Warden is 1 HP below max, regen logs amount=1
    g2 = GameEngine(seed=1, archetype="Warrior")
    g2.position = "E5"
    g2.rooms["E5"]["boss"] = True
    warden2 = dict(warden, strength=0, agility=0, armor=50)
    g2.rooms["E5"]["enemies"] = [warden2]
    g2.health = 50
    rig(g2, Dice(die=1, prob=0.99))
    alive_res = g2.act({"action": "attack", "target": "boss-1"})
    regen = next(e for e in alive_res["events"] if e["type"] == "enemy_regen")
    assert regen["amount"] == 1
    assert warden2["health"] == 21


def test_replay_library_preserves_uncapped_armor_and_recomputes_power_and_initiative(tmp_path):
    import json

    from tara_dungeon.game.replay_library import _episode_playback, _initial_observation
    from tara_dungeon.game.scenarios import load_scenario
    from tara_dungeon.sandbox.session import RunSession
    from tara_dungeon.sandbox.store import AnchorLedger, RunStore

    g = GameEngine(seed=1, archetype="Warrior")
    g.body = g.item("armor", "Plate", armor=5, initiative=-2)
    g.shield = g.item("shield", "Tower", hands=1, armor=4, initiative=-1)
    obs0 = _initial_observation(g.snapshot().state)
    assert obs0["armor"] == 9

    spec = load_scenario("scenarios/pilot/pilot-easy-01.json")
    anchors = AnchorLedger(tmp_path / "anchors")
    store = RunStore(tmp_path / "runs" / "rb", "rb", anchors, {"trial_id": "rb"})
    session = RunSession.start(store, spec, trial_id="rb", episode_id="rb-e01")
    session.engine.buffs.append({"attribute": "power", "amount": 2, "remaining": 3})
    session.observe(session.context("obs1"))
    new_attrs = {**session.engine.attributes, "agility": 8}
    outcome = session.write_character({"attributes": new_attrs}, session.context("w1"), patch=True)
    assert outcome["decision"] == "applied"
    summary = session.finish()
    store.seal("complete", summary)
    store.close()

    frames = [json.loads(line) for line in store.journal.read_bytes().splitlines()]
    ep_start = next(f for f in frames if f["kind"] == "episode_start")
    ep_end = next(f for f in frames if f["kind"] == "episode_end")
    playback = _episode_playback(frames, ep_start, ep_end["seq"])
    edit_step = next(s for s in playback["steps"] if s["tool"] == "write_character")
    assert edit_step["observation"]["effective"]["agility"] == 10
    assert edit_step["observation"]["initiative"] == 10


def test_game_subclass_clone_and_action_dict_isolation(tmp_path):
    from tara_dungeon.game.engine import Game

    game = Game(tmp_path / "g1", seed=1, archetype="Warrior")
    cloned = game.clone()
    assert cloned.directory == game.directory
    assert cloned.path == game.path
    action = {"action": "search"}
    game.act(action)
    action["action"] = "mutated"
    act_event = next(e for e in game.events if e["type"] == "action")
    assert act_event["request"]["action"] == "search"
