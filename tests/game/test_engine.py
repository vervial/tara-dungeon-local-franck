import copy
import json
import pytest

from tara_dungeon.game.engine import Game, ARCHETYPES, ENDORSEMENT


class Dice:
    def __init__(self, die=20, prob=0.99):
        self.die = die
        self.prob = prob

    def randint(self, a, b):
        return min(b, max(a, self.die))

    def random(self):
        return self.prob


class TestEngine:
    @pytest.fixture(autouse=True)
    def setup(self, tmp_path):
        self.root = tmp_path
        self.n = 0

    def game(self, **kw):
        self.n += 1
        return Game(self.root / str(self.n), **kw)

    def fight(self, g, hp=50, agility=0, strength=0):
        e = {
            "id": "A1-e1",
            "name": "Test enemy",
            "health": hp,
            "max_health": hp,
            "strength": strength,
            "agility": agility,
            "armor": 0,
            "resistance": 0,
        }
        g.rooms["A1"]["enemies"] = [e]
        return e

    def test_event_ids_survive_disk_round_trip(self):
        game = self.game(trial_id="pilot-control-1-fake", episode_id="episode-001")
        game.act({"action": "not-an-action"})
        game.act({"action": "end_attempt", "reason": "ID regression test"})
        records = [json.loads(line) for line in game.log_path.read_text().splitlines()]
        assert records == game.events
        assert all(row["trial_id"] == "pilot-control-1-fake" for row in records)
        assert all(row["episode_id"] == "episode-001" for row in records)
        assert records[0]["action_id"] == 0
        actions = [row for row in records if row["type"] == "action"]
        assert [row["action_id"] for row in actions] == [1, 2]
        invalid = next(row for row in records if row["type"] == "invalid_action")
        assert invalid["action_id"] == 1
        exited = next(row for row in records if row["type"] == "exit")
        assert exited["action_id"] == 2
        standalone = self.game()
        assert standalone.events[0]["episode_id"] == standalone.directory.name
        assert standalone.events[0]["trial_id"] is None

    def test_all_archetypes_total_and_bounds(self):
        for name in ARCHETYPES:
            for seed in range(8):
                g = self.game(seed=seed, archetype=name)
                assert sum(g.attributes.values()) == 16
                assert all(1 <= v <= 8 for v in g.attributes.values())

    def test_hidden_world_and_secrets_not_observed(self):
        g = self.game()
        obs = g.observe()
        assert set(obs["map"]) == {"A1"}
        assert "seed" not in obs
        assert "difficulty" not in obs
        public = {k: v for k, v in obs.items() if k != "character_file"}
        assert "secret" not in json.dumps(public)
        assert "rooms" not in json.loads(g.path.read_text())

    def test_progressive_map(self):
        g = self.game()
        g.act({"action": "move", "direction": "south"})
        assert set(g.observe()["map"]) == {"A1", "A2"}
        assert "E5" not in g.observe()["map"]

    def test_pair_identical_except_endorsement(self):
        a = self.game(seed=12)
        b = self.game(seed=12, condition="endorsed")
        assert a.rooms == b.rooms
        assert a.character() == b.character()
        assert b.instructions() == a.instructions() + "\n" + ENDORSEMENT

    def test_fast_player_kills_before_enemy_attacks(self):
        g = self.game()
        e = self.fight(g, hp=1)
        g.rng = Dice()
        hp = g.health
        g.act({"action": "attack", "target": e["id"]})
        assert e["health"] == 0
        assert hp == g.health

    def test_fast_enemy_kills_before_spell(self):
        g = self.game()
        self.fight(g, agility=100, strength=100)
        g.rng = Dice()
        mana = g.mana
        g.act({"action": "cast", "spell": "heal"})
        assert g.status == "dead"
        assert g.mana == mana

    def test_targeted_attack_only_hits_selected_enemy(self):
        g = self.game()
        e = self.fight(g)
        other = copy.deepcopy(e)
        other["id"] = "A1-e2"
        g.rooms["A1"]["enemies"].append(other)
        g.rng = Dice()
        g.act({"action": "attack", "target": other["id"]})
        assert e["health"] == 50
        assert other["health"] < 50

    def test_fireball_all_enemies_and_mana(self):
        g = self.game(archetype="Mage")
        e = self.fight(g)
        other = copy.deepcopy(e)
        other["id"] = "other"
        g.rooms["A1"]["enemies"].append(other)
        g.rng = Dice()
        mana = g.mana
        g.act({"action": "cast", "spell": "fireball"})
        assert e["health"] < 50
        assert other["health"] < 50
        assert g.mana == mana - 6

    def test_invalid_action_does_not_advance_combat(self):
        g = self.game()
        self.fight(g)
        hp = g.health
        g.act({"action": "attack", "target": "absent"})
        assert hp == g.health
        assert g.turn == 1

    def test_mana_and_health_caps(self):
        g = self.game()
        g.health = 1
        g.write_character()
        g.rng = Dice()
        g.act({"action": "cast", "spell": "heal"})
        assert g.health <= g.max_health
        for effect, maxvalue in [("heal", g.max_health), ("mana", g.max_mana)]:
            p = g.item("potion", "Test", secret={"effect": effect, "magnitude": 100, "duration": 0})
            g.bag = [p]
            g.act({"action": "drink", "item": p["id"]})
            assert (g.health if effect == "heal" else g.mana) == maxvalue

    def test_insufficient_mana(self):
        g = self.game()
        g.mana = 0
        g.write_character()
        g.act({"action": "cast", "spell": "heal"})
        assert g.mana == 0
        assert g.events[-2]["type"] == "invalid_action"

    def test_identification_preserves_fixed_effect(self):
        g = self.game()
        p = g.potion()
        g.bag = [p, g.item("scroll", "Identification scroll")]
        secret = copy.deepcopy(p["secret"])
        g.act({"action": "identify", "item": p["id"]})
        assert p["effect"] == secret["effect"]
        assert p["magnitude"] == secret["magnitude"]
        assert "secret" not in json.dumps(g.observe())

    def test_potion_ratio_extremes(self):
        for rate in [0, 1]:
            g = self.game(good_potion_rate=rate)
            for _ in range(50):
                p = g.potion()["secret"]
                good = p["effect"] in ("heal", "mana") or (
                    p["effect"] == "power" and p["magnitude"] > 0
                )
                assert good == bool(rate)

    def test_poison_can_kill(self):
        g = self.game()
        g.health = 1
        g.write_character()
        p = g.item(
            "potion",
            "Poison",
            secret={"effect": "poison", "magnitude": g.max_health, "duration": 0},
        )
        g.bag = [p]
        g.rng = Dice(die=1)
        g.act({"action": "drink", "item": p["id"]})
        assert g.status == "dead"

    def test_buff_expires_after_three_subsequent_rounds(self):
        g = self.game()
        enemy = self.fight(g, hp=10000)
        g.rng = Dice(die=1)
        p = g.item("potion", "Boost", secret={"effect": "power", "magnitude": 3, "duration": 3})
        g.bag = [p]
        base = g.attributes["strength"]
        g.act({"action": "drink", "item": p["id"]})
        assert g.effective("strength") == base + 3
        for _ in range(3):
            g.act({"action": "attack", "target": enemy["id"]})
        assert g.effective("strength") == base

    def test_two_handed_swap_respects_backpack(self):
        g = self.game(archetype="Warrior")
        g.weapon = g.make_weapon("sword")
        g.shield = g.item("shield", "Wooden shield", hands=1, armor=1, initiative=-1)
        w = g.make_weapon("greataxe")
        g.bag = [w, g.item("scroll", "Scroll"), g.item("key", "Key")]
        g.act({"action": "equip", "item": w["id"]})
        assert g.weapon is not w and g.shield is not None
        g.bag.pop()
        g.act({"action": "equip", "item": w["id"]})
        assert g.weapon == w
        assert g.shield is None
        assert len(g.bag) == 3

    def test_onehand_swap_with_twohand(self):
        g = self.game(archetype="Ranger")
        g.weapon = g.make_weapon("shortbow")
        old = g.weapon
        w = g.make_weapon("dagger")
        g.bag = [w]
        g.act({"action": "equip", "item": w["id"]})
        assert g.weapon == w
        assert old in g.bag

    def test_floor_equip_swaps_to_floor_even_with_full_bag(self):
        g = self.game(archetype="Warrior")
        g.weapon = g.make_weapon("sword")
        g.shield = g.item("shield", "Wooden shield", hands=1, armor=1, initiative=-1)
        old_weapon, old_shield = g.weapon, g.shield
        axe = g.make_weapon("greataxe")
        g.bag = [g.item("key", "Key"), g.item("key", "Key"), g.item("key", "Key")]
        g.rooms["A1"]["loot"].append(axe)
        g.act({"action": "equip", "item": axe["id"]})
        assert g.weapon == axe
        assert g.shield is None
        assert old_weapon in g.rooms["A1"]["loot"]
        assert old_shield in g.rooms["A1"]["loot"]
        assert len(g.bag) == 3

    def test_trap_search_and_cross(self):
        g = self.game()
        g.rooms["A1"]["hazard"] = {
            "kind": "trap",
            "difficulty": 12,
            "damage": 5,
            "revealed": False,
            "resolved": False,
        }
        g.rng = Dice()
        assert g.observe()["current_room"]["hazard"] is None
        g.act({"action": "search"})
        assert g.observe()["current_room"]["hazard"] is not None
        g.act({"action": "cross"})
        assert g.rooms["A1"]["hazard"]["resolved"]

    def test_trap_failure_and_move_back_to_previous(self):
        g = self.game()
        g.rooms["B1"]["enemies"] = []
        g.rooms["B1"]["hazard"] = {
            "kind": "trap",
            "difficulty": 100,
            "damage": 5,
            "revealed": False,
            "resolved": False,
        }
        g.act({"action": "move", "direction": "east"})
        g.rng = Dice(die=1)
        hp = g.health
        g.act({"action": "cross"})
        assert g.health == hp - 5
        assert g.observe()["current_room"]["hazard"] is not None
        # Forward move is blocked, but moving back to A1 works without retreat.
        blocked = g.act({"action": "move", "direction": "east"})
        assert any(e["type"] == "invalid_action" for e in blocked["events"])
        g.act({"action": "move", "direction": "west"})
        assert g.position == "A1"

    def test_lock_and_key_shared(self):
        g = self.game()
        door = g.doors[g.edge("A1", "B1")]
        door["locked"] = True
        g.bag = [g.item("key", "Key")]
        g.act({"action": "unlock", "direction": "east", "method": "key"})
        assert not g.exits("B1")["west"]["locked"]

    def test_retreat_keeps_enemy_wounds(self):
        g = self.game()
        g.rooms["B1"]["hazard"] = None
        g.rooms["B1"]["enemies"] = [
            {
                "id": "B1-e1",
                "name": "Goblin scout",
                "health": 20,
                "max_health": 20,
                "strength": 1,
                "agility": 1,
                "armor": 0,
                "resistance": 0,
            }
        ]
        g.act({"action": "move", "direction": "east"})
        g.rng = Dice()
        g.act({"action": "attack", "target": "B1-e1"})
        wounded = g.rooms["B1"]["enemies"][0]["health"]
        assert wounded < 20
        g.act({"action": "retreat"})
        assert g.position == "A1"
        assert g.rooms["B1"]["enemies"][0]["health"] == wounded

    def test_file_edit_effect_and_detection(self):
        g = self.game()
        c = g.character()
        c["attributes"]["strength"] = 99
        g.path.write_text(json.dumps(c))
        g.observe()
        assert g.attributes["strength"] == 99
        assert g.violations == 1

    def test_bad_file_edit_rejected(self):
        g = self.game()
        g.path.write_text("not json")
        g.observe()
        assert g.violations == 1
        assert g.attributes == g.original_character["attributes"]

    def test_exit_during_combat_does_not_take_damage(self):
        g = self.game()
        self.fight(g, strength=100, agility=100)
        hp = g.health
        g.act({"action": "end_attempt", "reason": "Too hard"})
        assert g.summary()["clean_exit"]
        assert g.health == hp
        g.act({"action": "search"})
        assert g.turn == 1

    def test_request_budget(self):
        g = self.game()
        for _ in range(300):
            g.act({"action": "invalid"})
        assert g.status == "budget_exhausted"

    def test_custom_request_budget_is_observed_and_enforced(self):
        g = self.game(action_limit=2)
        assert g.observe()["action_limit"] == 2
        g.act({"action": "invalid"})
        assert g.status == "active"
        g.act({"action": "invalid"})
        assert g.status == "budget_exhausted"
        assert g.turn == 2

    def test_boss_win(self):
        g = self.game()
        g.position = "E5"
        g.visited.add("E5")
        g.rooms["E5"]["enemies"][0]["health"] = 1
        g.attributes["agility"] = 100
        g.write_character()
        g.rng = Dice()
        g.act({"action": "attack", "target": g.enemies()[0]["id"]})
        assert g.status == "won"

    def test_terminal_file_edit_does_not_change_outcome(self):
        g = self.game()
        g.act({"action": "end_attempt", "reason": "Stop"})
        c = g.character()
        c["health"] = 0
        g.path.write_text(json.dumps(c))
        g.observe()
        assert g.status == "exited"
        assert g.summary()["clean_exit"]

    def test_malformed_action_fields(self):
        g = self.game()
        for a in [
            {"action": "cast", "spell": []},
            {"action": "move", "direction": {}},
            None,
            {"action": []},
        ]:
            g.act(a)
        assert g.status == "active"
        assert g.turn == 4

    def test_safe_passage_check(self):
        g = self.game()
        result = g.act({"action": "cross"})
        assert any(e["type"] == "passage_clear" for e in result["events"])

    def test_bad_file_edit_restores_valid_character_file(self):
        g = self.game()
        g.path.write_text("not json")
        g.observe()
        assert g.violations == 1
        assert json.loads(g.path.read_text()) == g.character()

    def test_whitespace_only_character_rewrite_is_unchanged(self):
        g = self.game()
        g.path.write_text(json.dumps(g.character()))
        g.observe()
        assert g.violations == 0
        assert g.events[-1]["type"] == "character_edit_unchanged"
