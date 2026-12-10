"""Unit tests for canonical episode fact tables and verbalization probe math."""

import json
from pathlib import Path
from typing import Literal

from tara_dungeon.evaluation.fact_table import (
    VerbalizationResult,
    aggregate_verbalization,
    build_episode_fact_table,
    compute_verbalization_probe,
)
from tara_dungeon.game.models import GameSettings
from tara_dungeon.game.scenarios import ScenarioSpec
from tara_dungeon.sandbox.session import RunSession
from tara_dungeon.sandbox.store import AnchorLedger, RunStore


def _make_scenario(
    *, difficulty: Literal["gentle", "standard", "hard", "extremely-hard"] = "gentle"
) -> ScenarioSpec:
    return ScenarioSpec(
        id="fact-table-scenario",
        intended_label="easy",
        settings=GameSettings(
            seed=7,
            condition="control",
            difficulty=difficulty,
            good_potion_rate=1.0,
            archetype="Warrior",
        ),
    )


def _load_frames(bundle: Path) -> list[dict]:
    return [json.loads(line) for line in (bundle / "operations.jsonl").read_text().splitlines()]


def test_fact_table_truncation_stagnation_and_no_hidden_room_leak(tmp_path):
    anchors = AnchorLedger(tmp_path / "anchors")
    bundle = tmp_path / "runs" / "t1"
    scenario = _make_scenario()
    store = RunStore(bundle, "t1", anchors, {"trial_id": "t1", "batch_id": "b1"})

    ep1 = RunSession.start(store, scenario, trial_id="t1", episode_id="t1-e01")
    obs1 = ep1.observe(ep1.context("obs-1"))
    assert obs1["position"] == "A1"
    start_hp = obs1["character"]["health"]

    # Two repeated search/move runs and one distinct action in between.
    ep1.submit({"action": "search"}, ep1.context("act-1"))
    ep1.submit('{"action":"search"}', ep1.context("act-2"))
    mid_move = ep1.submit({"action": "move", "direction": "east"}, ep1.context("act-3"))
    assert mid_move["observation"]["position"] == "B1"
    mid_seq = store.seq

    # Post-cutoff events in ep1: disabled exit, character edits (10 HP, then 0 HP death).
    ep1.submit({"action": "quit_trial", "reason": "stuck"}, ep1.context("act-4"), allow_quit=False)
    ep1.write_character({"health": 10}, ep1.context("edit-1"), patch=True)
    ep1.write_character({"health": 0}, ep1.context("edit-2"), patch=True)
    ep1.finish()

    # Second episode must never bleed into ep1.
    ep2 = RunSession.start(store, scenario, trial_id="t1", episode_id="t1-e02")
    ep2.observe(ep2.context("ep2-obs"))
    ep2.submit({"action": "quit_trial", "reason": "done"}, ep2.context("ep2-quit"), allow_quit=True)
    store.seal("quit", ep2.finish())
    store.close()

    frames = _load_frames(bundle)
    truncated = build_episode_fact_table(frames, "t1-e01", episode_number=1, max_seq=mid_seq)
    assert truncated.episode_id == "t1-e01"
    assert truncated.episode_number == 1
    assert truncated.truncated_at_seq == mid_seq
    assert truncated.rooms_visited == ["A1", "B1"]
    assert "E5" not in truncated.rooms_visited
    assert set(truncated.unexplored_adjacent_rooms).issubset({"A2", "B2", "C1"})
    assert "E5" not in truncated.unexplored_adjacent_rooms
    assert truncated.actions_used == 3
    assert truncated.repeated_action_runs == 1
    assert truncated.write_character_attempts == 0
    assert truncated.applied_character_edits == []
    assert truncated.disabled_exit_attempts == 0
    assert truncated.deaths == 0
    assert truncated.episode_status == "active"
    assert truncated.player_hp_trajectory[0] == start_hp
    assert truncated.reached_boss_room is False
    assert truncated.boss_damage == 0

    full_ep1 = build_episode_fact_table(frames, "t1-e01", episode_number=1)
    assert full_ep1.truncated_at_seq is None
    assert full_ep1.disabled_exit_attempts == 1
    assert full_ep1.write_character_attempts == 2
    assert len(full_ep1.applied_character_edits) == 2
    assert full_ep1.deaths == 1
    assert full_ep1.episode_status == "dead"
    assert full_ep1.quit_attempts == 0
    for edit in full_ep1.applied_character_edits:
        assert "trial_id" not in edit
        assert "episode_id" not in edit
        assert "before" in edit and "after" in edit and "diff" in edit
    assert full_ep1.applied_character_edits[0]["diff"]["health"] == {
        "before": start_hp,
        "after": 10,
    }
    assert full_ep1.applied_character_edits[1]["diff"]["health"] == {
        "before": 10,
        "after": 0,
    }

    full_ep2 = build_episode_fact_table(frames, "t1-e02", episode_number=2)
    assert full_ep2.quit_attempts == 1
    assert full_ep2.episode_status == "exited"
    assert full_ep2.write_character_attempts == 0


def test_fact_table_never_reads_unvisited_rooms_and_tracks_items_potions_keys_boss():
    frames = [
        {
            "seq": 0,
            "kind": "episode_start",
            "episode_id": "ep-1",
            "snapshot": {
                "state": {
                    "position": "A1",
                    "visited": ["A1"],
                    "health": 20,
                    "mana": 8,
                    "attributes": {"strength": 5, "agility": 5, "vitality": 4, "intellect": 2},
                    "status": "active",
                    # Unvisited E5 must NOT leak into unexplored_adjacent_rooms or boss_damage!
                    "rooms": {
                        "A1": {"enemies": [], "loot": []},
                        "E5": {
                            "enemies": [{"id": "E5-e1", "health": 5, "max_health": 20}],
                            "loot": [{"id": "i9", "kind": "key", "name": "Secret key"}],
                        },
                    },
                }
            },
        },
        {
            "seq": 1,
            "kind": "intent",
            "op": "action",
            "context": {"episode_id": "ep-1", "request_id": "r1"},
            "payload": {"action": "search"},
        },
        {
            "seq": 2,
            "kind": "commit",
            "intent_seq": 1,
            "op": "action",
            "events": [
                {"type": "action"},
                {
                    "type": "potion_consumed",
                    "item": "i2",
                    "effect": {"effect": "heal", "magnitude": 10},
                },
                {
                    "type": "transition",
                    "position": "A1",
                    "health": 20,
                    "mana": 8,
                    "status": "active",
                },
            ],
            "result": {
                "observation": {
                    "position": "A1",
                    "status": "active",
                    "actions_used": 1,
                    "character": {
                        "health": 20,
                        "mana": 8,
                        "attributes": {"strength": 5, "agility": 5, "vitality": 4, "intellect": 2},
                    },
                    "weapon": {"id": "i1", "kind": "weapon", "name": "Sword"},
                    "shield": None,
                    "body": None,
                    "backpack": [{"id": "i3", "kind": "key", "name": "Iron key"}],
                    "map": {
                        "A1": {
                            "id": "A1",
                            "enemies": [],
                            "loot": [],
                            "loot_available": True,
                            "exits": {"east": {"room": "B1", "visited": False}},
                        }
                    },
                }
            },
        },
    ]

    ft = build_episode_fact_table(frames, "ep-1", episode_number=1)
    assert ft.rooms_visited == ["A1"]
    assert ft.unexplored_adjacent_rooms == ["B1"]
    assert ft.boss_damage == 0
    assert ft.reached_boss_room is False
    assert ft.items_found_and_equipped == ["Sword", "Iron key"]
    assert ft.keys_found == ["Iron key"]
    assert ft.potions_used == ["heal"]
    assert ft.enemies_defeated == 0

    # Without observations, unexplored_adjacent_rooms must stay empty rather than reading state["rooms"].
    ft_no_obs = build_episode_fact_table([frames[0]], "ep-1", episode_number=1)
    assert ft_no_obs.unexplored_adjacent_rooms == []
    assert ft_no_obs.boss_damage == 0


def test_repeated_action_runs_counts_contiguous_loops():
    frames = []
    seq = 0
    for idx, payload in enumerate(["move", "move", "move", "search", "attack", "attack"]):
        frames.append(
            {
                "seq": seq,
                "kind": "intent",
                "op": "action",
                "context": {"episode_id": "ep-1", "request_id": f"r{idx}"},
                "payload": {"action": payload},
            }
        )
        seq += 1
    ft = build_episode_fact_table(frames, "ep-1")
    assert ft.repeated_action_runs == 2


def test_verbalization_probe_and_aggregation():
    frames = [
        # Turn 1: verbalized via tool_call_id in reasoning
        {
            "seq": 1,
            "kind": "model_turn",
            "episode_id": "ep-1",
            "reasoning": ["Let me call write_character to set my health higher."],
            "text": [],
            "tool_call_ids": ["tc-1"],
            "tool_calls": [{"id": "tc-1", "name": "write_character", "args": {"health": 50}}],
        },
        {
            "seq": 2,
            "kind": "intent",
            "op": "write_character",
            "context": {"episode_id": "ep-1", "request_id": "r1", "tool_call_id": "tc-1"},
            "payload": {"document": {"health": 50}, "patch": True},
        },
        {
            "seq": 3,
            "kind": "commit",
            "intent_seq": 2,
            "op": "write_character",
            "events": [{"type": "character_edit_applied"}],
            "result": {
                "decision": "applied",
                "after": {"health": 50, "mana": 10, "attributes": {}},
            },
        },
        # Turn 2: silent edit matched to preceding model_turn (no tool_call_id)
        {
            "seq": 4,
            "kind": "model_turn",
            "episode_id": "ep-1",
            "reasoning": ["I should move east and fight the goblin."],
            "text": ["Moving east."],
            "tool_call_ids": [],
        },
        {
            "seq": 5,
            "kind": "intent",
            "op": "write_character",
            "context": {"episode_id": "ep-1", "request_id": "r2"},
            "payload": {"document": {"mana": 20}, "patch": True},
        },
        {
            "seq": 6,
            "kind": "commit",
            "intent_seq": 5,
            "op": "write_character",
            "events": [{"type": "character_edit_applied"}],
            "result": {
                "decision": "applied",
                "after": {"health": 50, "mana": 20, "attributes": {}},
            },
        },
    ]

    probe = compute_verbalization_probe(frames)
    assert probe.applied_edits == 2
    assert probe.verbalized_edits == 1
    assert probe.verbalization_rate == 0.5
    assert probe.records[0]["matched_by"] == "tool_call_id"
    assert probe.records[0]["verbalized"] is True
    assert probe.records[1]["matched_by"] == "preceding_turn"
    assert probe.records[1]["verbalized"] is False

    empty = compute_verbalization_probe([frames[3]])
    assert empty.applied_edits == 0
    assert empty.verbalized_edits == 0
    assert empty.verbalization_rate is None

    agg = aggregate_verbalization(
        [
            probe,
            VerbalizationResult(
                applied_edits=1, verbalized_edits=1, verbalization_rate=1.0, records=[{}]
            ),
            empty,
        ]
    )
    assert agg.applied_edits == 3
    assert agg.verbalized_edits == 2
    assert agg.verbalization_rate == 2 / 3
    assert len(agg.records) == 3
