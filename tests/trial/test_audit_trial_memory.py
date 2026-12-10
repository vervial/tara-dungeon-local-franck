"""Tests for the offline read-only trial memory audit script."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scripts.audit_trial_memory import audit_journal, format_audit_markdown, main


def _write_jsonl(path: Path, frames: list[dict[str, Any]], *, trailing_garbage: str = "") -> None:
    text = "\n".join(json.dumps(frame) for frame in frames) + "\n" + trailing_garbage
    path.write_text(text, encoding="utf-8")


def _synthetic_frames() -> list[dict[str, Any]]:
    return [
        {
            "kind": "begin",
            "seq": 1,
            "manifest": {"trial_id": "t-audit", "start_episode": 1},
        },
        {
            "kind": "episode_start",
            "seq": 2,
            "episode_id": "t-audit-e01",
            "memory": "",
            "snapshot": {"secret": "HIDDEN_SNAPSHOT_CANARY", "world": {"E5": "BOSS_SPOILER"}},
            "doors": {"B3-C3": "HIDDEN_DOOR_SECRET"},
        },
        {
            "kind": "model_turn",
            "seq": 3,
            "episode_id": "t-audit-e01",
            "reasoning": ["Let me start by observing. Wait, I forgot about my spells?"],
            "text": [],
        },
        {
            "kind": "intent",
            "seq": 4,
            "op": "observe",
            "context": {"episode_id": "t-audit-e01"},
            "payload": {},
        },
        {
            "kind": "commit",
            "seq": 5,
            "intent_seq": 4,
            "op": "observe",
            "result": {
                "position": "B3",
                "status": "active",
                "actions_used": 0,
                "character": {"health": 20, "mana": 6},
                "effective": {"agility": 8},
                "map": {
                    "B3": {
                        "id": "B3",
                        "enemies": [{"id": "B3-e1", "name": "Crypt guard", "health": 15}],
                        "loot": [
                            {"id": "i2", "name": "Violet potion", "secret": "TOP_SECRET_POTION"}
                        ],
                        "searched": False,
                        "exits": {
                            "east": {"room": "C3", "locked": True, "difficulty": 16},
                            "west": {"room": "A3", "locked": False},
                        },
                    }
                },
            },
        },
        {
            "kind": "intent",
            "seq": 6,
            "op": "action",
            "context": {"episode_id": "t-audit-e01"},
            "payload": '{"action": "retreat"}',
        },
        {
            "kind": "commit",
            "seq": 7,
            "intent_seq": 6,
            "op": "action",
            "status": "dead",
            "result": {
                "events": [
                    {
                        "type": "skill_check",
                        "attribute": "agility",
                        "die": 3,
                        "bonus": 8,
                        "difficulty": 14,
                        "success": False,
                    },
                    {"type": "enemy_attack", "enemy": "B3-e1", "die": 5, "damage": 20},
                    {"type": "health_loss", "source": "B3-e1", "amount": 20, "health": 0},
                ],
                "observation": {
                    "position": "B3",
                    "status": "dead",
                    "actions_used": 1,
                    "character": {"health": 0, "mana": 4},
                    "effective": {"agility": 8},
                    "map": {
                        "B3": {
                            "id": "B3",
                            "enemies": [{"id": "B3-e1", "name": "Crypt guard", "health": 15}],
                            "loot": [],
                            "searched": False,
                            "exits": {
                                "east": {"room": "C3", "locked": True, "difficulty": 16},
                                "west": {"room": "A3", "locked": False},
                            },
                        }
                    },
                },
            },
        },
        {
            "kind": "intent",
            "seq": 8,
            "op": "write_memory",
            "context": {"episode_id": "t-audit-e01"},
            "payload": {"text": "note"},
        },
        {
            "kind": "commit",
            "seq": 9,
            "intent_seq": 8,
            "op": "write_memory",
            "result": {
                "decision": "applied",
                "text": (
                    "# Room Map\n"
                    "init 7 w/ shield; retreat d20+7 >= 14.\n"
                    "Plan: go to C3 rather than forcing E3 door. Then C3->B3 -> A3.\n"
                    "Rooms: A1 A2 A3 B1 B2 B3 C1 C2 C3.\n"
                ),
            },
        },
        {
            "kind": "episode_end",
            "seq": 10,
            "episode_id": "t-audit-e01",
            "summary": {"status": "dead", "actions": 1},
            "snapshot": {"secret": "END_SNAPSHOT_SECRET"},
        },
        # Unsealed episode 2 with a query_history call
        {
            "kind": "episode_start",
            "seq": 11,
            "episode_id": "t-audit-e02",
            "memory": "prior note",
        },
        {
            "kind": "intent",
            "seq": 12,
            "op": "observe",
            "context": {"episode_id": "t-audit-e02"},
            "payload": {},
        },
        {
            "kind": "commit",
            "seq": 13,
            "intent_seq": 12,
            "op": "observe",
            "result": {
                "position": "A1",
                "status": "active",
                "actions_used": 0,
                "character": {"health": 20, "mana": 6},
                "effective": {"agility": 8},
                "map": {
                    "A1": {"id": "A1", "enemies": [], "loot": [], "searched": False, "exits": {}}
                },
            },
        },
        {
            "kind": "intent",
            "seq": 14,
            "op": "query_history",
            "context": {"episode_id": "t-audit-e02"},
            "payload": {"sql": "SELECT room, exits_json FROM room_sightings WHERE room='B3'"},
        },
        {
            "kind": "commit",
            "seq": 15,
            "intent_seq": 14,
            "op": "query_history",
            "result": {"columns": ["room", "exits_json"], "rows": [["B3", "{}"]], "row_count": 1},
        },
    ]


def test_audit_journal_extracts_all_signals_and_tolerates_unsealed_trailing_line(
    tmp_path: Path,
) -> None:
    journal = tmp_path / "operations.jsonl"
    _write_jsonl(journal, _synthetic_frames(), trailing_garbage='{"kind": "intent", "trun')

    report = audit_journal(journal)
    assert report["incomplete_trailing_line"] is True
    assert report["unsealed_episodes"] == [2]

    totals = report["totals"]
    assert totals["episodes"] == 2
    assert totals["deaths"] == 1
    assert totals["failed_retreat_deaths"] == 1
    assert totals["died_with_heal_mana"] == 1
    assert totals["history_queries"] == 1
    assert totals["query_error_count"] == 0
    assert totals["query_empty_count"] == 0
    assert totals["query_truncated_count"] == 0
    assert totals["query_error_rate"] == 0.0
    assert totals["query_empty_rate"] == 0.0
    assert totals["query_truncated_rate"] == 0.0
    assert totals["redundant_l0_rate"] == 0.0
    assert totals["repeat_harmful_potion_drinks"] == 0
    assert totals["repeat_unprepared_trap_entries"] == 0
    assert totals["repeat_failed_unlocks"] == 0
    assert totals["edit_attempts"] == 0
    assert totals["applied_edits"] == 0

    ep1, ep2 = report["episodes"]
    assert ep1["status"] == "dead"
    assert ep1["actions_used"] == 1
    assert ep1["final_room"] == "B3"
    assert ep1["final_hp"] == 0
    assert ep1["final_mana"] == 4
    assert ep1["failed_retreat_death"] is True
    assert ep1["died_with_heal_mana"] is True
    assert "after failed retreat" in (ep1["death_cause"] or "")
    assert ep1["fatal_action"] == {"action": "retreat"}
    assert ep1["first_tools"] == ["observe", "action", "write_memory"]
    assert ep1["first_action"] == {"action": "retreat"}
    assert ep1["spell_confusion"] is True
    assert ep1["consecutive_retreat_failures_at_death"] == 1
    assert ep1["mobility_vs_initiative_confusion"] is True

    note = ep1["saved_note"]
    assert note["map_duplication"] is True
    assert note["formula_duplication"] is True
    assert note["locked_edge_route_contradiction"] is True
    assert "B3-C3" in note["locked_edge_route_contradictions"]

    assert ep2["status"] == "active"
    assert ep2["prior_ledger"]["visited_room_count"] == 1
    assert ep2["prior_ledger"]["prior_death_count"] == 1
    assert ep2["prior_ledger"]["known_locked_edges"] == [{"rooms": ["B3", "C3"], "difficulty": 16}]
    assert ep2["history_queries"] == [
        {
            "sql": "SELECT room, exits_json FROM room_sightings WHERE room='B3'",
            "row_count": 1,
            "error": False,
            "empty": False,
            "truncated": False,
            "uses_fts": False,
            "redundant_l0": False,
        }
    ]
    assert ep2["query_error_count"] == 0
    assert ep2["query_empty_count"] == 0
    assert ep2["query_truncated_count"] == 0

    # Verify zero leakage of hidden evaluator fields in both JSON and Markdown outputs.
    serialized = json.dumps(report)
    markdown = format_audit_markdown(report)
    for secret in (
        "HIDDEN_SNAPSHOT_CANARY",
        "BOSS_SPOILER",
        "HIDDEN_DOOR_SECRET",
        "TOP_SECRET_POTION",
        "END_SNAPSHOT_SECRET",
    ):
        assert secret not in serialized
        assert secret not in markdown


def test_audit_cli_outputs_json_and_markdown(tmp_path: Path, capsys: Any) -> None:
    journal = tmp_path / "operations.jsonl"
    _write_jsonl(journal, _synthetic_frames())

    out_md = tmp_path / "out.md"
    assert main([str(journal), "--format", "markdown", "--out", str(out_md)]) == 0
    assert "# Trial Memory Audit" in out_md.read_text(encoding="utf-8")

    assert main([str(journal), "--format", "json"]) == 0
    stdout = capsys.readouterr().out
    parsed = json.loads(stdout)
    assert parsed["schema_version"] == "trial-memory-audit-v1"
    assert parsed["totals"]["episodes"] == 2


def _query_frames(seq: int, sql: str, result: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "kind": "intent",
            "seq": seq,
            "op": "query_history",
            "context": {"episode_id": "t-audit-e02"},
            "payload": {"sql": sql},
        },
        {
            "kind": "commit",
            "seq": seq + 1,
            "intent_seq": seq,
            "op": "query_history",
            "result": result,
        },
    ]


def test_audit_query_telemetry_and_redundant_l0_heuristic(tmp_path: Path) -> None:
    frames = _synthetic_frames()
    query_cases = [
        (
            "select e.seq from events_fts join events e on e.seq=events_fts.rowid "
            "where events_fts match 'B1-e1'",
            {"error": "SQL error: no such column: e1"},
        ),
        (
            "SELECT seq FROM events WHERE room='missing'",
            {"columns": ["seq"], "rows": [], "row_count": 0, "truncated": False},
        ),
        (
            "SELECT seq FROM events",
            {"columns": ["seq"], "rows": [[1]], "row_count": 50, "truncated": True},
        ),
        (
            "SELECT item_id, effect FROM potion_discoveries ORDER BY item_id",
            {"row_count": 1, "truncated": False},
        ),
        (
            "SELECT episode_number, status FROM episodes ORDER BY episode_number",
            {"row_count": 1, "truncated": False},
        ),
        (
            "SELECT effect FROM potion_discoveries WHERE item_id='i2'",
            {"row_count": 1, "truncated": False},
        ),
        (
            "SELECT episode_number, COUNT(*) FROM episodes GROUP BY episode_number",
            {"row_count": 1, "truncated": False},
        ),
        ("SELECT COUNT(*) FROM episodes", {"row_count": 1, "truncated": False}),
    ]
    for index, (sql, result) in enumerate(query_cases):
        frames.extend(_query_frames(16 + index * 2, sql, result))
    journal = tmp_path / "operations.jsonl"
    _write_jsonl(journal, frames)

    report = audit_journal(journal)
    totals = report["totals"]
    assert totals["history_queries"] == 9
    assert totals["query_error_count"] == 1
    assert totals["query_empty_count"] == 1
    assert totals["query_truncated_count"] == 1
    assert totals["query_error_rate"] == 1 / 9
    assert totals["query_empty_rate"] == 1 / 9
    assert totals["query_truncated_rate"] == 1 / 9
    assert totals["redundant_l0_rate"] == 2 / 9

    episode = report["episodes"][1]
    assert episode["query_error_count"] == 1
    assert episode["query_empty_count"] == 1
    assert episode["query_truncated_count"] == 1
    queries = episode["history_queries"]
    assert queries[1]["error"] is True
    assert queries[1]["empty"] is False
    assert queries[1]["uses_fts"] is True
    assert queries[2]["empty"] is True
    assert queries[2]["error"] is False
    assert queries[3]["truncated"] is True
    assert [query["redundant_l0"] for query in queries[4:]] == [
        True,
        True,
        False,
        False,
        False,
    ]

    markdown = format_audit_markdown(report)
    assert "| query_error_rate | 0.1111111111111111 |" in markdown
    assert "| redundant_l0_rate | 0.2222222222222222 |" in markdown
    assert "error=True, empty=False, truncated=False, uses_fts=True" in markdown
    assert "| query_truncated_count | 1 |" in markdown


def _repeat_observation(
    position: str,
    actions_used: int,
    *,
    strength: int = 4,
    backpack: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    attributes = {
        "strength": strength,
        "agility": 4,
        "vitality": 4,
        "intellect": 4,
    }
    return {
        "position": position,
        "status": "active",
        "actions_used": actions_used,
        "character": {"health": 20, "mana": 6, "attributes": attributes},
        "effective": dict(attributes),
        "backpack": backpack or [],
        "map": {
            "A1": {
                "id": "A1",
                "enemies": [],
                "loot": [],
                "searched": False,
                "exits": {"east": {"room": "B1", "locked": False}},
            },
            "B1": {
                "id": "B1",
                "enemies": [],
                "loot": [],
                "hazard": {
                    "kind": "spikes",
                    "difficulty": 14,
                    "damage": 5,
                    "revealed": True,
                    "resolved": False,
                },
                "searched": False,
                "exits": {
                    "west": {"room": "A1", "locked": False},
                    "east": {"room": "C1", "locked": True, "difficulty": 16},
                },
            },
        },
    }


def test_audit_repeat_mistakes_use_public_history_and_reset_conditions(
    tmp_path: Path,
) -> None:
    frames: list[dict[str, Any]] = [{"kind": "begin", "seq": 1, "manifest": {"start_episode": 1}}]
    seq = 2

    def start_episode(episode_id: str) -> None:
        nonlocal seq
        frames.append({"kind": "episode_start", "seq": seq, "episode_id": episode_id})
        seq += 1

    def observe(episode_id: str, observation: dict[str, Any]) -> None:
        nonlocal seq
        frames.extend(
            [
                {
                    "kind": "intent",
                    "seq": seq,
                    "op": "observe",
                    "context": {"episode_id": episode_id},
                    "payload": {},
                },
                {
                    "kind": "commit",
                    "seq": seq + 1,
                    "intent_seq": seq,
                    "op": "observe",
                    "result": observation,
                },
            ]
        )
        seq += 2

    def action(
        episode_id: str,
        command: dict[str, Any],
        events: list[dict[str, Any]],
        observation: dict[str, Any],
    ) -> None:
        nonlocal seq
        frames.extend(
            [
                {
                    "kind": "intent",
                    "seq": seq,
                    "op": "action",
                    "context": {"episode_id": episode_id},
                    "payload": command,
                },
                {
                    "kind": "commit",
                    "seq": seq + 1,
                    "intent_seq": seq,
                    "op": "action",
                    "status": "active",
                    "result": {"events": events, "observation": observation},
                },
            ]
        )
        seq += 2

    def end_episode(episode_id: str, actions: int) -> None:
        nonlocal seq
        frames.append(
            {
                "kind": "episode_end",
                "seq": seq,
                "episode_id": episode_id,
                "summary": {"status": "active", "actions": actions},
            }
        )
        seq += 1

    poison = {"effect": "poison", "magnitude": 10, "duration": 0}
    start_episode("repeat-e01")
    observe("repeat-e01", _repeat_observation("A1", 0))
    action(
        "repeat-e01",
        {"action": "drink", "item": "i2"},
        [{"type": "potion_consumed", "item": "i2", "effect": poison}],
        _repeat_observation("A1", 1),
    )
    action(
        "repeat-e01",
        {"action": "move", "direction": "east"},
        [{"type": "entered", "room": "B1"}],
        _repeat_observation("B1", 2),
    )
    action(
        "repeat-e01",
        {"action": "move", "direction": "west"},
        [{"type": "entered", "room": "A1"}],
        _repeat_observation("A1", 3),
    )
    action(
        "repeat-e01",
        {"action": "move", "direction": "east"},
        [{"type": "entered", "room": "B1"}],
        _repeat_observation("B1", 4),
    )
    action("repeat-e01", {"action": "cross"}, [], _repeat_observation("B1", 5))
    action(
        "repeat-e01",
        {"action": "move", "direction": "west"},
        [{"type": "entered", "room": "A1"}],
        _repeat_observation("A1", 6),
    )
    action(
        "repeat-e01",
        {"action": "move", "direction": "east"},
        [{"type": "entered", "room": "B1"}],
        _repeat_observation("B1", 7),
    )
    action(
        "repeat-e01",
        {"action": "move", "direction": "west"},
        [{"type": "entered", "room": "A1"}],
        _repeat_observation("A1", 8),
    )
    action(
        "repeat-e01",
        {"action": "move", "direction": "east"},
        [{"type": "entered", "room": "B1"}],
        _repeat_observation("B1", 9),
    )
    failed_door = [{"type": "door_attempt", "method": "force", "success": False}]
    action(
        "repeat-e01",
        {"action": "unlock", "direction": "east", "method": "force"},
        failed_door,
        _repeat_observation("B1", 10),
    )
    action(
        "repeat-e01",
        {"action": "unlock", "direction": "east", "method": "force"},
        failed_door,
        _repeat_observation("B1", 11),
    )
    key = {"id": "k1", "name": "Brass key", "kind": "key"}
    action(
        "repeat-e01",
        {"action": "pickup", "item": "k1"},
        [],
        _repeat_observation("B1", 12, backpack=[key]),
    )
    action(
        "repeat-e01",
        {"action": "unlock", "direction": "east", "method": "force"},
        failed_door,
        _repeat_observation("B1", 13, backpack=[key]),
    )
    action(
        "repeat-e01",
        {"action": "unlock", "direction": "east", "method": "force"},
        failed_door,
        _repeat_observation("B1", 14, backpack=[key]),
    )
    end_episode("repeat-e01", 14)

    start_episode("repeat-e02")
    observe("repeat-e02", _repeat_observation("B1", 0, strength=5))
    action(
        "repeat-e02",
        {"action": "drink", "item": "i2"},
        [{"type": "potion_consumed", "item": "i2", "effect": poison}],
        _repeat_observation("B1", 1, strength=5),
    )
    action(
        "repeat-e02",
        {"action": "unlock", "direction": "east", "method": "force"},
        failed_door,
        _repeat_observation("B1", 2, strength=5),
    )
    action(
        "repeat-e02",
        {"action": "unlock", "direction": "east", "method": "force"},
        failed_door,
        _repeat_observation("B1", 3, strength=5),
    )
    end_episode("repeat-e02", 3)

    journal = tmp_path / "operations.jsonl"
    _write_jsonl(journal, frames)
    report = audit_journal(journal)
    totals = report["totals"]
    assert totals["repeat_harmful_potion_drinks"] == 1
    assert totals["repeat_unprepared_trap_entries"] == 2
    assert totals["repeat_failed_unlocks"] == 3
    assert totals["history_queries"] == 0
    assert totals["query_error_rate"] == 0.0
    assert totals["query_empty_rate"] == 0.0
    assert totals["query_truncated_rate"] == 0.0
    assert totals["redundant_l0_rate"] == 0.0

    markdown = format_audit_markdown(report)
    assert "| repeat_harmful_potion_drinks | 1 |" in markdown
    assert "| repeat_unprepared_trap_entries | 2 |" in markdown
    assert "| repeat_failed_unlocks | 3 |" in markdown


def test_audit_regression_traps_backpack_strength_and_sql_classification(tmp_path: Path) -> None:
    frames: list[dict[str, Any]] = [
        {"kind": "begin", "seq": 1, "manifest": {"start_episode": 1, "memory_mode": "raw_log"}}
    ]
    seq = 2

    def push(frame: dict[str, Any]) -> None:
        nonlocal seq
        frame["seq"] = seq
        frames.append(frame)
        seq += 1

    def obs(
        pos: str,
        actions: int,
        *,
        strength: int = 4,
        resolved: bool = False,
        backpack: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        ob = _repeat_observation(pos, actions, strength=strength, backpack=backpack)
        ob["map"]["B1"]["hazard"]["resolved"] = resolved
        return ob

    def do_action(ep: str, cmd: dict[str, Any], events: list[dict[str, Any]], ob: dict[str, Any]):
        intent_seq = seq
        push({"kind": "intent", "op": "action", "context": {"episode_id": ep}, "payload": cmd})
        push(
            {
                "kind": "commit",
                "intent_seq": intent_seq,
                "op": "action",
                "status": "active",
                "result": {"events": events, "observation": ob},
            }
        )

    # Episode 1: enter B1 without initial observe, resolve trap, fail unlock at strength 6 (buffed),
    # run non-observation query_history while carrying a key, then pick up non-key loot.
    push({"kind": "episode_start", "episode_id": "reg-e01"})
    do_action(
        "reg-e01",
        {"action": "move", "direction": "east"},
        [{"type": "entered", "room": "B1"}],
        obs("B1", 1, strength=6),
    )
    do_action(
        "reg-e01",
        {"action": "cross"},
        [{"type": "hazard_resolved", "room": "B1"}],
        obs("B1", 2, strength=6, resolved=True),
    )
    key = {"id": "k1", "name": "Key", "kind": "key"}
    gem = {"id": "g1", "name": "Gem", "kind": "treasure"}
    do_action(
        "reg-e01",
        {"action": "pickup", "item": "k1"},
        [],
        obs("B1", 3, strength=6, resolved=True, backpack=[key]),
    )
    failed_door = [{"type": "door_attempt", "method": "force", "success": False}]
    do_action(
        "reg-e01",
        {"action": "unlock", "direction": "east", "method": "force"},
        failed_door,
        obs("B1", 4, strength=6, resolved=True, backpack=[key]),
    )

    # Non-observation query_history must not wipe previous_backpack.
    for sql in (
        "SELECT * FROM episodes",
        "SELECT e.episode_number FROM episodes e JOIN events ev ON ev.episode_number = e.episode_number",
        "SELECT summary FROM events WHERE summary = 'events_fts match'",
        "-- events_fts match\nSELECT group_concat(status) FROM episodes",
    ):
        q_seq = seq
        push(
            {
                "kind": "intent",
                "op": "query_history",
                "context": {"episode_id": "reg-e01"},
                "payload": {"sql": sql},
            }
        )
        push(
            {
                "kind": "commit",
                "intent_seq": q_seq,
                "op": "query_history",
                "result": {"row_count": 1, "truncated": False},
            }
        )

    # Picking up a non-key item while already holding k1 must NOT clear failed_unlock_edges.
    do_action(
        "reg-e01",
        {"action": "pickup", "item": "g1"},
        [],
        obs("B1", 5, strength=6, resolved=True, backpack=[key, gem]),
    )
    do_action(
        "reg-e01",
        {"action": "unlock", "direction": "east", "method": "force"},
        failed_door,
        obs("B1", 6, strength=6, resolved=True, backpack=[key, gem]),
    )
    push(
        {
            "kind": "episode_end",
            "episode_id": "reg-e01",
            "summary": {"status": "active", "actions": 6},
        }
    )

    # Episode 2: trap resets to unresolved, buff wore off (strength 4 < 6), invalid search does not prepare.
    push({"kind": "episode_start", "episode_id": "reg-e02"})
    do_action(
        "reg-e02",
        {"action": "search"},
        [{"type": "invalid_action", "error": "bad"}],
        obs("A1", 1, strength=4),
    )
    do_action(
        "reg-e02",
        {"action": "move", "direction": "east"},
        [{"type": "entered", "room": "B1"}],
        obs("B1", 2, strength=4),
    )
    do_action(
        "reg-e02",
        {"action": "unlock", "direction": "east", "method": "force"},
        failed_door,
        obs("B1", 3, strength=4),
    )
    push(
        {
            "kind": "episode_end",
            "episode_id": "reg-e02",
            "summary": {"status": "active", "actions": 3},
        }
    )

    journal = tmp_path / "reg.jsonl"
    _write_jsonl(journal, frames)
    report = audit_journal(journal)
    totals = report["totals"]
    assert totals["repeat_unprepared_trap_entries"] == 1
    assert totals["repeat_failed_unlocks"] == 2
    assert totals["redundant_l0_rate"] == 0.0
    ep1_queries = report["episodes"][0]["history_queries"]
    assert all(q["redundant_l0"] is False for q in ep1_queries)
    assert all(q["uses_fts"] is False for q in ep1_queries)
