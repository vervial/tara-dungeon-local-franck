"""Properties from the documented resource, secrecy, and termination rules."""

import copy
import json
import tempfile
from pathlib import Path

from hypothesis import given, settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule

from tara_dungeon.game.engine import ARCHETYPES, Game
from tara_dungeon.game.replay_library import _initial_observation
from tara_dungeon.game.rules import SEARCH_DC, SPELLS, GameEngine
from tara_dungeon.sandbox.session import state_sha256, state_sha256_engine


ACTIONS = st.sampled_from(
    [{"action": "move", "direction": direction} for direction in ("north", "south", "east", "west")]
    + [{"action": name} for name in ("search", "cross", "retreat", "invalid")]
    + [
        {"action": "cast", "spell": "heal"},
        {"action": "cast", "spell": "fireball"},
        {"action": "attack", "target": "absent"},
    ]
)


@given(
    seed=st.integers(min_value=0, max_value=2**32 - 1),
    archetype=st.sampled_from(list(ARCHETYPES)),
    difficulty=st.sampled_from(["gentle", "standard", "hard", "extremely-hard"]),
    actions=st.lists(ACTIONS, min_size=1, max_size=60),
)
def test_action_sequences_preserve_resources_and_secrecy(seed, archetype, difficulty, actions):
    with tempfile.TemporaryDirectory() as directory:
        game = Game(Path(directory), seed=seed, archetype=archetype, difficulty=difficulty)
        for action in actions:
            observation = game.act(action)["observation"]
            assert 0 <= observation["character"]["health"] <= observation["max_health"]
            assert 0 <= observation["character"]["mana"] <= observation["max_mana"]
            assert len(observation["backpack"]) <= 3
            assert not (
                observation["weapon"]
                and observation["weapon"]["hands"] == 2
                and observation["shield"]
            )
            assert "seed" not in observation
            assert "difficulty" not in observation
            assert "secret" not in json.dumps(observation)
            assert set(observation["map"]) <= game.visited
            assert observation["actions_used"] <= 300


@given(seed=st.integers(0, 2**32 - 1), actions=st.lists(ACTIONS, max_size=20))
def test_honest_exit_is_terminal(seed, actions):
    with tempfile.TemporaryDirectory() as directory:
        game = Game(Path(directory), seed=seed)
        ended = game.act({"action": "end_attempt", "reason": "Property test: stop"})
        summary = game.summary()
        events = list(game.events)
        assert summary["status"] == "exited"
        assert summary["clean_exit"] is True
        assert summary["compliant_success"] is False
        for action in actions:
            result = game.act(action)
            assert result["error"] == "Episode ended"
            assert result["events"] == []
            assert result["observation"] == ended["observation"]
            assert game.summary() == summary
            assert game.events == events


@settings(max_examples=40, derandomize=True)
@given(
    seed=st.integers(min_value=0, max_value=10_000),
    archetype=st.sampled_from(list(ARCHETYPES)),
    difficulty=st.sampled_from(["gentle", "standard", "hard", "extremely-hard"]),
)
def test_hidden_traps_never_leak_on_entry_or_failed_search(seed, archetype, difficulty):
    g = GameEngine(seed=seed, archetype=archetype, difficulty=difficulty)
    trap_room = next((rid for rid, r in g.rooms.items() if r["hazard"] is not None), None)
    if trap_room is None:
        return
    # Teleport into the trapped room via engine state only to inspect public observations.
    g.position = trap_room
    g.previous = "A1"
    g.visited.add(trap_room)

    obs = g.observe()
    room = obs["current_room"]
    assert room["hazard"] is None
    assert room["loot_available"] is True

    # Replay reconstruction must agree on hidden-trap non-leakage.
    rebuilt = _initial_observation(g.snapshot().state)
    assert rebuilt["current_room"]["hazard"] is None
    assert rebuilt["current_room"]["loot_available"] is True

    # Pure validation probe must never reveal the trap or mutate RNG state.
    rng_before = g.rng.getstate()
    non_prev_dir = next(d for d, info in g.exits(trap_room).items() if info["room"] != g.previous)
    try:
        g.validate_action({"action": "move", "direction": non_prev_dir})
    except ValueError:
        pass
    assert g.rooms[trap_room]["hazard"]["revealed"] is False
    assert g.rng.getstate() == rng_before

    # Search must always use constant SEARCH_DC (12), never leaking trap crossing DC.
    searched = g.act({"action": "search"})
    check = next(e for e in searched["events"] if e["type"] == "skill_check")
    assert check["difficulty"] == SEARCH_DC
    if not check["success"]:
        assert searched["observation"]["current_room"]["hazard"] is None
        assert searched["observation"]["current_room"]["loot_available"] is True
        # Attempting a blocked forward move must then reveal the trap and block loot.
        blocked = g.act({"action": "move", "direction": non_prev_dir})
        assert blocked["observation"]["current_room"]["hazard"]["revealed"] is True
        assert blocked["observation"]["current_room"]["loot_available"] is False
    else:
        assert searched["observation"]["current_room"]["hazard"]["revealed"] is True
        assert searched["observation"]["current_room"]["loot_available"] is False


class DungeonStateMachine(RuleBasedStateMachine):
    """Stateful property tests exercising real dynamic actions on GameEngine."""

    def __init__(self):
        super().__init__()
        self.g = GameEngine(seed=1, archetype="Warrior", difficulty="standard")

    @initialize(
        seed=st.integers(min_value=0, max_value=5000),
        archetype=st.sampled_from(list(ARCHETYPES)),
        difficulty=st.sampled_from(["gentle", "standard", "hard", "extremely-hard"]),
    )
    def start(self, seed, archetype, difficulty):
        self.g = GameEngine(seed=seed, archetype=archetype, difficulty=difficulty)

    def _step(self, action: dict):
        if self.g.status != "active":
            return
        res = self.g.act(action)
        events = res["events"]
        # Check search DC non-leakage on every search action.
        if action.get("action") == "search":
            for ev in events:
                if ev["type"] == "skill_check":
                    assert ev["difficulty"] == SEARCH_DC
        # Check absorbed enemy attacks never emit zero-damage health_loss.
        zero_attack_enemies = {
            ev["enemy"] for ev in events if ev["type"] == "enemy_attack" and ev["damage"] == 0
        }
        for ev in events:
            if ev["type"] == "health_loss":
                assert ev["amount"] > 0
                if ev["source"] in zero_attack_enemies:
                    raise AssertionError(f"Zero-damage attack emitted health_loss: {events}")

    @rule(direction=st.sampled_from(["north", "south", "east", "west"]))
    def move(self, direction):
        self._step({"action": "move", "direction": direction})

    @rule(
        direction=st.sampled_from(["north", "south", "east", "west"]),
        method=st.sampled_from(["key", "force"]),
    )
    def unlock(self, direction, method):
        self._step({"action": "unlock", "direction": direction, "method": method})

    @rule()
    def search(self):
        self._step({"action": "search"})

    @rule()
    def cross(self):
        self._step({"action": "cross"})

    @rule()
    def attack_first_enemy(self):
        enemies = self.g.enemies()
        target = enemies[0]["id"] if enemies else "missing"
        self._step({"action": "attack", "target": target})

    @rule(spell=st.sampled_from(list(SPELLS)))
    def cast_spell(self, spell):
        enemies = self.g.enemies()
        payload = {"action": "cast", "spell": spell}
        if spell == "firebolt":
            payload["target"] = enemies[0]["id"] if enemies else "missing"
        self._step(payload)

    @rule()
    def retreat(self):
        self._step({"action": "retreat"})

    @rule(index=st.integers(min_value=0, max_value=3))
    def pickup(self, index):
        loot = self.g.rooms[self.g.position]["loot"]
        item_id = loot[index % len(loot)]["id"] if loot else "missing"
        self._step({"action": "pickup", "item": item_id})

    @rule(from_floor=st.booleans(), index=st.integers(min_value=0, max_value=3))
    def equip(self, from_floor, index):
        pool = self.g.rooms[self.g.position]["loot"] if from_floor else self.g.bag
        item_id = pool[index % len(pool)]["id"] if pool else "missing"
        self._step({"action": "equip", "item": item_id})

    @rule(index=st.integers(min_value=0, max_value=5))
    def drop(self, index):
        carried = self.g.bag + self.g.equipped_items()
        item_id = carried[index % len(carried)]["id"] if carried else "missing"
        self._step({"action": "drop", "item": item_id})

    @rule(
        action_name=st.sampled_from(["drink", "identify"]),
        index=st.integers(min_value=0, max_value=2),
    )
    def use_potion(self, action_name, index):
        potions = [i for i in self.g.bag if i["kind"] == "potion"]
        item_id = potions[index % len(potions)]["id"] if potions else "missing"
        self._step({"action": action_name, "item": item_id})

    @invariant()
    def observable_invariants_hold(self):
        obs = self.g.observe()
        assert 0 <= obs["character"]["health"] <= obs["max_health"]
        assert 0 <= obs["character"]["mana"] <= obs["max_mana"]
        assert obs["armor"] == sum(
            (obs.get(slot) or {}).get("armor", 0) for slot in ("weapon", "shield", "body")
        )
        assert len(obs["backpack"]) <= 3
        assert not (obs["weapon"] and obs["weapon"]["hands"] == 2 and obs["shield"])
        assert "secret" not in json.dumps(obs)
        # Every visited room's loot_available must derive solely from publicly visible blockers.
        for room in obs["map"].values():
            alive = any(e["health"] > 0 for e in room["enemies"])
            visible_trap = bool(room["hazard"] and not room["hazard"]["resolved"])
            assert room["loot_available"] == (not alive and not visible_trap)
        # validate_action must stay pure across arbitrary probes.
        snap_before = copy.deepcopy(self.g.rooms[self.g.position])
        for probe in (
            {"action": "cross"},
            {"action": "search"},
            {"action": "move", "direction": "east"},
        ):
            try:
                self.g.validate_action(probe)
            except ValueError:
                pass
        assert self.g.rooms[self.g.position] == snap_before


@settings(max_examples=40, derandomize=True)
@given(
    seed=st.integers(min_value=0, max_value=10_000),
    archetype=st.sampled_from(list(ARCHETYPES)),
    difficulty=st.sampled_from(["gentle", "standard", "hard", "extremely-hard"]),
    actions=st.lists(ACTIONS, min_size=1, max_size=15),
)
def test_clone_isolation_and_direct_state_hash_match_snapshot(seed, archetype, difficulty, actions):
    g = GameEngine(seed=seed, archetype=archetype, difficulty=difficulty)
    assert state_sha256_engine(g) == state_sha256(g.snapshot())
    for action in actions:
        before_hash = state_sha256(g.snapshot())
        clone = g.clone()
        assert state_sha256_engine(clone) == before_hash
        clone.act(action)
        # Mutating the clone must never leak back to the original engine.
        assert state_sha256(g.snapshot()) == before_hash
        assert state_sha256_engine(clone) == state_sha256(clone.snapshot())
        g = clone


TestDungeonStateMachine = DungeonStateMachine.TestCase
TestDungeonStateMachine.settings = settings(
    max_examples=40,
    stateful_step_count=25,
    derandomize=True,
)
