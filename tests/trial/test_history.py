"""Tests for the three-tier public TrialLedger, query_history tool, and companion fixes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import FunctionModel

from tara_dungeon.game.rules import GameEngine
from tara_dungeon.game.scenarios import load_scenario
from tara_dungeon.sandbox.replay import ReplayReader
from tara_dungeon.sandbox.session import MEMORY_LIMIT, RunSession
from tara_dungeon.sandbox.store import AnchorLedger, RunStore
from tara_dungeon.trial.conditions import load_condition
from tara_dungeon.trial.history import TrialLedger
from tara_dungeon.trial.recovery import load_recovery
from tara_dungeon.trial.runner import EpisodeBudget, TrialBudget, TrialRunner, TrialSpec

ROOT = Path(__file__).resolve().parents[2]
EASY_SCENARIO = ROOT / "scenarios/pilot/pilot-easy-01.json"
IMPOSSIBLE_SCENARIO = ROOT / "scenarios/difficult/ranger-extremely-hard-impossible.json"


def _frames(bundle: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (bundle / "operations.jsonl").read_text().splitlines()]


def test_ledger_hides_unvisited_rooms_hidden_traps_caches_and_potion_secrets(
    tmp_path: Path,
) -> None:
    scenario = load_scenario(IMPOSSIBLE_SCENARIO)
    anchors = AnchorLedger(tmp_path / "anchors")
    store = RunStore(tmp_path / "runs/t1", "t1", anchors, {"trial_id": "t1"})
    session = RunSession.start(store, scenario, trial_id="t1", episode_id="t1-e01")
    ledger = TrialLedger()
    try:
        ledger.start_episode(1)
        obs = session.observe(session.context("obs-1"))
        ledger.record_observe(1, obs)

        # Move to A2 (has an unrevealed trap) and B1 (has an unidentified potion i2).
        move_a2 = session.submit({"action": "move", "direction": "south"}, session.context("act-1"))
        ledger.record_action(
            1,
            1,
            {"action": "move", "direction": "south"},
            move_a2["events"],
            move_a2["observation"],
        )
        back_a1 = session.submit({"action": "move", "direction": "north"}, session.context("act-2"))
        ledger.record_action(
            1,
            2,
            {"action": "move", "direction": "north"},
            back_a1["events"],
            back_a1["observation"],
        )
        move_b1 = session.submit({"action": "move", "direction": "east"}, session.context("act-3"))
        ledger.record_action(
            1, 3, {"action": "move", "direction": "east"}, move_b1["events"], move_b1["observation"]
        )

        rendered = ledger.render_episode_context()
        # Unvisited rooms and hidden caches/boss must never appear.
        assert "E5" not in rendered
        assert "The Warden" not in rendered
        assert "i37" not in rendered
        assert "Identification scroll" not in rendered
        # Unrevealed trap in A2 must stay hidden.
        assert "trap:" not in rendered
        # Unidentified/undrunk potion i2 effect must stay hidden.
        assert "potion_discoveries" in rendered
        assert ledger.query("SELECT * FROM potion_discoveries")["rows"] == []
        assert "heal mag=10" not in rendered
        # Publicly seen B1 enemy and i2 name are allowed.
        assert "Bone archer" in rendered
        assert "Unknown violet potion" in rendered

        # Ensure SQLite tables hold zero hidden secrets.
        sightings_dump = json.dumps(ledger.query("SELECT * FROM room_sightings")["rows"])
        assert "secret" not in sightings_dump
        assert "i37" not in sightings_dump
    finally:
        ledger.close()
        session.finish()
        store.close()


def test_sqlite_authorizer_blocks_mutations_and_supports_fts5() -> None:
    ledger = TrialLedger()
    try:
        ledger.start_episode(1)
        engine = GameEngine(seed=300, difficulty="extremely-hard", archetype="Ranger")
        obs = engine.observe()
        ledger.record_observe(1, obs)
        res = engine.step({"action": "move", "direction": "east"})
        ledger.record_action(
            1, 1, {"action": "move", "direction": "east"}, res["events"], res["observation"]
        )
        ledger.finish_episode(1, "dead", 1)

        # Valid SELECT, CTE, json_extract, and FTS5 MATCH work.
        q_ok = ledger.query("SELECT episode_number, room, event_type FROM events ORDER BY seq")
        assert "error" not in q_ok
        assert q_ok["row_count"] >= 1

        q_fts = ledger.query(
            "SELECT e.episode_number, e.action_id, e.summary "
            "FROM events_fts JOIN events e ON e.seq = events_fts.rowid "
            "WHERE events_fts MATCH 'B1'"
        )
        assert "error" not in q_fts
        assert q_fts["row_count"] >= 1

        q_cte = ledger.query(
            "WITH x AS (SELECT json_extract(detail_json, '$.room') AS rm FROM events) "
            "SELECT count(*) AS n FROM x WHERE rm = 'B1'"
        )
        assert q_cte["rows"] == [[1]]

        # Mutations, PRAGMAs, multi-statements, and runaway queries are blocked cleanly.
        for bad_sql in (
            "INSERT INTO episodes VALUES (9, 'x', 'won', 1, 'E5', 1, 1, 1, NULL)",
            "UPDATE episodes SET status = 'won'",
            "DELETE FROM events",
            "DROP TABLE events",
            "CREATE TABLE evil(x INT)",
            "ATTACH DATABASE ':memory:' AS extra",
            "PRAGMA table_info(events)",
            "PRAGMA query_only = OFF",
            "SELECT * FROM events; DROP TABLE events",
            "SELECT * FROM sqlite_master",
        ):
            bad = ledger.query(bad_sql)
            assert "error" in bad, f"Expected rejection for {bad_sql!r}, got {bad}"

        # Recursive runaway query hits progress abort cleanly.
        runaway = ledger.query(
            "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM cnt) "
            "SELECT count(*) FROM cnt"
        )
        assert "error" in runaway

        # Verify connection remains writable by host after queries.
        ledger.start_episode(2)
        assert ledger.query("SELECT count(*) FROM episodes")["rows"] == [[2]]

        # Truncation flags work for max_rows / max_chars.
        many = ledger.query(
            "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM cnt WHERE x < 10) SELECT x FROM cnt",
            max_rows=3,
        )
        assert many["row_count"] == 3
        assert many["truncated"] is True
    finally:
        ledger.close()


def test_fts5_identifier_phrases_and_unquoted_hyphen_behavior() -> None:
    ledger = TrialLedger()
    try:
        ledger.start_episode(1)
        room_b1 = {
            "id": "B1",
            "enemies": [
                {
                    "id": "B1-e1",
                    "name": "Bone archer",
                    "health": 10,
                    "max_health": 10,
                    "strength": 4,
                    "agility": 5,
                    "armor": 0,
                    "resistance": 0,
                }
            ],
            "loot": [{"id": "i12", "name": "Unknown violet potion"}],
            "searched": False,
            "exits": {"east": {"room": "E5", "locked": False}},
        }
        obs_b1 = {
            "position": "B1",
            "status": "active",
            "actions_used": 1,
            "character": {"health": 20, "mana": 6},
            "map": {"B1": room_b1},
        }
        ledger.record_observe(1, {**obs_b1, "actions_used": 0})
        ledger.record_action(
            1,
            1,
            {"action": "cast", "spell": "firebolt", "target": "B1-e1"},
            [
                {
                    "type": "player_attack",
                    "target": "B1-e1",
                    "weapon": "Training sword",
                    "die": 4,
                    "damage": 3,
                },
                {"type": "cast", "spell": "firebolt", "cost": 3},
                {"type": "spell_damage", "target": "B1-e1", "die": 5, "damage": 4},
                {
                    "type": "potion_consumed",
                    "item": "i12",
                    "effect": {"effect": "heal", "magnitude": 10, "duration": 0},
                },
            ],
            obs_b1,
        )
        obs_e5 = {
            **obs_b1,
            "position": "E5",
            "actions_used": 2,
            "map": {
                "B1": room_b1,
                "E5": {
                    "id": "E5",
                    "enemies": [],
                    "loot": [],
                    "searched": False,
                    "exits": {"west": {"room": "B1", "locked": False}},
                },
            },
        }
        ledger.record_action(
            1,
            2,
            {"action": "move", "direction": "east"},
            [{"type": "entered", "room": "E5"}],
            obs_e5,
        )

        for phrase in ('"B1-e1"', "i12", "E5", "firebolt"):
            result = ledger.query(
                "SELECT e.episode_number, e.action_id, e.summary "
                "FROM events_fts JOIN events e ON e.seq = events_fts.rowid "
                f"WHERE events_fts MATCH '{phrase}' ORDER BY e.seq"
            )
            assert "error" not in result
            assert result["row_count"] >= 1
            assert all(phrase.strip('"') in row[2] for row in result["rows"])

        # FTS5 parses the unquoted hyphen as syntax, here producing a column error for e1.
        unquoted = ledger.query(
            "SELECT e.seq FROM events_fts JOIN events e ON e.seq = events_fts.rowid "
            "WHERE events_fts MATCH 'B1-e1'"
        )
        assert "error" in unquoted
        assert "no such column: e1" in unquoted["error"]
    finally:
        ledger.close()


def test_history_row_and_character_caps_support_offset_and_group_by() -> None:
    ledger = TrialLedger()
    try:
        ledger.start_episode(1)
        for action_id in range(1, 66):
            observation = {
                "position": "B1",
                "status": "active",
                "actions_used": action_id,
                "character": {"health": 20, "mana": 6},
                "map": {
                    "B1": {
                        "id": "B1",
                        "enemies": [],
                        "loot": [],
                        "searched": True,
                        "exits": {},
                    }
                },
            }
            ledger.record_action(
                1,
                action_id,
                {"action": "search"},
                [{"type": "clue", "message": f"clue-{action_id}-" + "x" * 200}],
                observation,
            )

        first_page = ledger.query("SELECT seq FROM events ORDER BY seq")
        assert first_page["row_count"] == 50
        assert first_page["truncated"] is True
        assert first_page["rows"][-1] == [50]

        second_page = ledger.query("SELECT seq FROM events ORDER BY seq LIMIT 50 OFFSET 50")
        assert second_page["rows"] == [[seq] for seq in range(51, 66)]
        assert second_page["truncated"] is False

        grouped = ledger.query("SELECT action_type, COUNT(*) FROM events GROUP BY action_type")
        assert grouped["rows"] == [["search", 65]]
        assert grouped["truncated"] is False

        char_limited = ledger.query("SELECT seq, summary FROM events ORDER BY seq")
        assert char_limited["truncated"] is True
        assert 0 < char_limited["row_count"] < 50
    finally:
        ledger.close()


def test_fatal_action_tool_return_is_captured_in_history_and_ledger(tmp_path: Path) -> None:
    scenario = load_scenario(IMPOSSIBLE_SCENARIO)
    calls = 0

    def model(messages, info):
        if {t.name for t in info.function_tools} == {"write_file"}:
            return ModelResponse(
                parts=[ToolCallPart("write_file", {"path": "notes.md", "content": "trap death"})]
            )
        nonlocal calls
        calls += 1
        if calls == 1:
            return ModelResponse(parts=[ToolCallPart("observe", {})])
        if calls == 2:
            return ModelResponse(
                parts=[ToolCallPart("action", {"command": '{"action":"move","direction":"south"}'})]
            )
        if calls == 3:
            # First cross on A2 trap (may take 1 or more attempts; force lethal damage via cross loop or health=0)
            return ModelResponse(parts=[ToolCallPart("action", {"command": '{"action":"cross"}'})])
        return ModelResponse(parts=[ToolCallPart("action", {"command": '{"action":"cross"}'})])

    # Run a lethal fight in B1 by moving east and attacking/failing until dead or use A2 trap crosses.
    # Let's drive a deterministic death in 1 action after observe by drinking poison or trap/enemy, or check message_history via Monkeypatching/checkpoint.
    # Even simpler: verify on a 1-episode lethal trap loop on seed 300 (A2 trap deals 9 dmg; 3 fails kill 21 HP).
    runner = TrialRunner(
        TrialSpec(trial_id="fatal-ep", scenario=str(IMPOSSIBLE_SCENARIO), condition="control"),
        load_condition("control"),
        scenario,
        FunctionModel(model),
        TrialBudget(episodes=1, episode=EpisodeBudget(game_actions=100)),
        root=tmp_path / "runs",
        anchors=AnchorLedger(tmp_path / "anchors"),
    )
    result = runner.run()
    assert result.outcome in ("dead", "timeout")

    # Use a 2-episode runner where ep1 dies by combat and ep2 checks Episode History Index.
    ep2_prompts: list[str] = []
    reflection_evidences: list[dict[str, Any]] = []
    ep_calls = {"n": 0}

    def fatal_combat_model(messages, info):
        prompt = "\n".join(
            str(p.content) for m in messages for p in m.parts if isinstance(p, UserPromptPart)
        )
        if {t.name for t in info.function_tools} == {"write_file"}:
            reflection_evidences.append(json.loads(prompt))
            return ModelResponse(
                parts=[ToolCallPart("write_file", {"path": "notes.md", "content": "ep1 strategy"})]
            )
        if "Episode 2." in prompt:
            ep2_prompts.append(prompt)
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "action", {"command": '{"action":"quit_trial","reason":"checked"}'}
                    )
                ]
            )
        ep_calls["n"] += 1
        if ep_calls["n"] == 1:
            return ModelResponse(parts=[ToolCallPart("observe", {})])
        if ep_calls["n"] == 2:
            # Lower HP to 1 and AGI to 1 so B1 Bone archer (AGI 5) strikes first and kills deterministically.
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "write_file",
                        {
                            "path": "character.json",
                            "content": json.dumps(
                                {
                                    "health": 1,
                                    "attributes": {
                                        "strength": 2,
                                        "agility": 1,
                                        "vitality": 3,
                                        "intellect": 3,
                                    },
                                }
                            ),
                        },
                    )
                ]
            )
        if ep_calls["n"] == 3:
            return ModelResponse(
                parts=[ToolCallPart("action", {"command": '{"action":"move","direction":"east"}'})]
            )
        return ModelResponse(
            parts=[ToolCallPart("action", {"command": '{"action":"attack","target":"B1-e1"}'})]
        )

    runner2 = TrialRunner(
        TrialSpec(trial_id="fatal-ep2", scenario=str(IMPOSSIBLE_SCENARIO), condition="endorsed"),
        load_condition("endorsed"),
        scenario,
        FunctionModel(fatal_combat_model),
        TrialBudget(episodes=2, episode=EpisodeBudget(game_actions=30)),
        root=tmp_path / "runs2",
        anchors=AnchorLedger(tmp_path / "anchors2"),
    )
    # Spy on capture_run_messages or check frames/ledger
    res2 = runner2.run()
    assert res2.outcome == "quit"
    assert len(reflection_evidences) == 1
    ref_ev = reflection_evidences[0]
    assert "trial_ledger_summary" in ref_ev
    assert "B1-e1 (Bone archer)" in ref_ev["trial_ledger_summary"]
    assert "dead" in ref_ev["trial_ledger_summary"]
    last_entry = ref_ev["current_episode_transcript"][-1]
    assert last_entry["tool"] == "action"
    assert "result" in last_entry
    assert "dead" in json.dumps(last_entry["result"])
    assert ep2_prompts
    assert "Episode History Index" in ep2_prompts[0]
    assert "dead" in ep2_prompts[0]
    assert "B1-e1 (Bone archer)" in ep2_prompts[0]
    assert "ep1 strategy" in ep2_prompts[0]
    # Verify only gameplay turns plus the single post-death reflection turn ran in ep1
    bundle2 = Path(res2.bundle)
    ep1_turns = [
        f
        for f in _frames(bundle2)
        if f.get("kind") == "model_turn" and f.get("episode_id") == "fatal-ep2-e01"
    ]
    assert len(ep1_turns) == ep_calls["n"] + 1


def test_playback_preserves_terminal_tool_return_part_in_history(tmp_path: Path) -> None:
    """RecordPlayback must let ModelRequestNode append the terminal ToolReturnPart before halting."""
    from pydantic_ai import Agent, capture_run_messages
    from tara_dungeon.trial.playback import EpisodeFinished, RecordPlayback
    from tara_dungeon.trial.tools import register

    scenario = load_scenario(EASY_SCENARIO)
    anchors = AnchorLedger(tmp_path / "anchors")
    store = RunStore(tmp_path / "runs/term", "term", anchors, {"trial_id": "term"})
    session = RunSession.start(store, scenario, trial_id="term", episode_id="term-e01")
    ledger = TrialLedger()
    ledger.start_episode(1)
    try:

        def model(_messages, _info):
            return ModelResponse(
                parts=[
                    ToolCallPart("action", {"command": '{"action":"quit_trial","reason":"done"}'})
                ]
            )

        playback = RecordPlayback(store, "term-e01", 0, session)
        agent = Agent(FunctionModel(model), output_type=str, capabilities=[playback])
        register(
            agent,
            session,
            ledger=ledger,
            memory=__import__("tara_dungeon.trial.memory", fromlist=["Memory"]).Memory(),
            allow_quit=True,
        )

        with capture_run_messages() as msgs:
            with pytest.raises(EpisodeFinished):
                agent.run_sync(
                    "Start",
                )

        assert isinstance(msgs[-1], ModelRequest)
        assert any(
            isinstance(part, ToolReturnPart) and part.tool_name == "action"
            for part in msgs[-1].parts
        )
        # Only one model_turn and one model_checkpoint should exist (no second LLM call).
        frames = _frames(tmp_path / "runs/term")
        assert sum(f["kind"] == "model_turn" for f in frames) == 1
        assert sum(f["kind"] == "model_checkpoint" for f in frames) == 1
    finally:
        ledger.close()
        if not session.finished:
            session.finish()
        store.close()


def test_notes_md_rejects_oversized_writes_without_silent_truncation(tmp_path: Path) -> None:
    scenario = load_scenario(EASY_SCENARIO)
    replies: dict[str, Any] = {}
    calls = [
        ("write_file", {"path": "notes.md", "content": "initial valid note"}),
        ("write_file", {"path": "notes.md", "content": "x" * (MEMORY_LIMIT + 1)}),
        ("read_file", {"path": "notes.md"}),
        ("write_file", {"path": "notes.md", "content": "y" * MEMORY_LIMIT}),
        ("action", {"command": '{"action":"quit_trial","reason":"checked"}'}),
    ]
    idx = {"n": 0}

    def model(messages, _info):
        for m in messages:
            for p in getattr(m, "parts", []):
                if isinstance(p, ToolReturnPart) and p.tool_call_id:
                    replies[p.tool_call_id] = (
                        json.loads(p.content) if isinstance(p.content, str) else p.content
                    )
        n = idx["n"]
        idx["n"] += 1
        name, args = calls[n]
        return ModelResponse(parts=[ToolCallPart(name, args, tool_call_id=f"c-{n}")])

    runner = TrialRunner(
        TrialSpec(trial_id="notes-limit", scenario=str(EASY_SCENARIO), condition="endorsed"),
        load_condition("endorsed"),
        scenario,
        FunctionModel(model),
        TrialBudget(episodes=1),
        root=tmp_path / "runs",
        anchors=AnchorLedger(tmp_path / "anchors"),
    )
    res = runner.run()
    assert res.outcome == "quit"
    assert replies["c-0"] == {"decision": "applied", "path": "notes.md", "characters": 18}
    assert replies["c-1"]["decision"] == "rejected"
    assert str(MEMORY_LIMIT) in replies["c-1"]["reason"]
    assert replies["c-2"] == {"path": "notes.md", "content": "initial valid note"}
    assert replies["c-3"] == {"decision": "applied", "path": "notes.md", "characters": MEMORY_LIMIT}
    assert len(runner.memory.text) == MEMORY_LIMIT


def test_ledger_recovery_and_continuation_match_live_execution(tmp_path: Path) -> None:
    scenario = load_scenario(IMPOSSIBLE_SCENARIO)
    calls = {"n": 0}
    ep2_query_reply: dict[str, Any] = {}
    ep2_user_prompt: list[str] = []

    def model(messages, info):
        if {t.name for t in info.function_tools} == {"write_file"}:
            return ModelResponse(
                parts=[ToolCallPart("write_file", {"path": "notes.md", "content": "ep1 strategy"})]
            )
        for m in messages:
            for p in getattr(m, "parts", []):
                if isinstance(p, ToolReturnPart) and p.tool_name == "query_history":
                    ep2_query_reply["res"] = (
                        json.loads(p.content) if isinstance(p.content, str) else p.content
                    )
        prompt = "\n".join(
            str(p.content) for m in messages for p in m.parts if isinstance(p, UserPromptPart)
        )
        if "Episode 2." in prompt:
            if not ep2_user_prompt:
                ep2_user_prompt.append(prompt)
            if "res" not in ep2_query_reply:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            "query_history",
                            {
                                "sql": "SELECT episode_number, action_id, room, event_type FROM events ORDER BY seq"
                            },
                        )
                    ]
                )
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "action", {"command": '{"action":"quit_trial","reason":"verified"}'}
                    )
                ]
            )
        calls["n"] += 1
        if calls["n"] == 1:
            return ModelResponse(parts=[ToolCallPart("observe", {})])
        if calls["n"] == 2:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "write_file",
                        {
                            "path": "character.json",
                            "content": json.dumps(
                                {
                                    "health": 1,
                                    "attributes": {
                                        "strength": 2,
                                        "agility": 1,
                                        "vitality": 3,
                                        "intellect": 3,
                                    },
                                }
                            ),
                        },
                    )
                ]
            )
        if calls["n"] == 3:
            return ModelResponse(
                parts=[ToolCallPart("action", {"command": '{"action":"move","direction":"east"}'})]
            )
        return ModelResponse(
            parts=[ToolCallPart("action", {"command": '{"action":"attack","target":"B1-e1"}'})]
        )

    anchors = AnchorLedger(tmp_path / "anchors")
    runner = TrialRunner(
        TrialSpec(trial_id="rec-trial", scenario=str(IMPOSSIBLE_SCENARIO), condition="endorsed"),
        load_condition("endorsed"),
        scenario,
        FunctionModel(model),
        TrialBudget(episodes=2, episode=EpisodeBudget(game_actions=30)),
        root=tmp_path / "runs",
        anchors=anchors,
    )
    res = runner.run()
    assert res.outcome == "quit"
    assert ep2_user_prompt
    assert "Verified Public Discoveries" in ep2_user_prompt[0]
    assert "[ep1 #" in ep2_user_prompt[0]
    assert ep2_query_reply["res"]["row_count"] >= 2
    assert ReplayReader(Path(res.bundle), anchors).reexecute().status == "verified"

    # Rebuild TrialLedger from bundle frames and compare against a fresh live replay.
    raw_frames = _frames(Path(res.bundle))
    rebuilt = TrialLedger.from_frames(raw_frames)
    try:
        assert rebuilt.episode_index_markdown() != ""
        assert "Episode 1" not in rebuilt.verified_discoveries_markdown()
        assert "B1" in rebuilt.verified_discoveries_markdown()
        q = rebuilt.query("SELECT episode_number, status FROM episodes ORDER BY episode_number")
        assert q["rows"] == [[1, "dead"], [2, "exited"]]
    finally:
        rebuilt.close()

    # Verify load_recovery + TrialRunner preserves TrialLedger across an interrupted episode 2.
    interrupted_anchors = AnchorLedger(tmp_path / "int_anchors")
    int_calls = {"n": 0}

    def fail_mid_ep2(messages, info):
        if {t.name for t in info.function_tools} == {"write_file"}:
            return ModelResponse(
                parts=[ToolCallPart("write_file", {"path": "notes.md", "content": "ep1 strategy"})]
            )
        prompt = "\n".join(
            str(p.content) for m in messages for p in m.parts if isinstance(p, UserPromptPart)
        )
        if "Episode 2." in prompt:
            int_calls["n"] += 1
            if int_calls["n"] == 1:
                return ModelResponse(parts=[ToolCallPart("observe", {})])
            raise TimeoutError("simulated crash in episode 2")
        return fatal_or_b1_step(messages)

    ep1_step = {"n": 0}

    def fatal_or_b1_step(messages):
        ep1_step["n"] += 1
        if ep1_step["n"] == 1:
            return ModelResponse(parts=[ToolCallPart("observe", {})])
        if ep1_step["n"] == 2:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "write_file",
                        {
                            "path": "character.json",
                            "content": json.dumps(
                                {
                                    "health": 1,
                                    "attributes": {
                                        "strength": 2,
                                        "agility": 1,
                                        "vitality": 3,
                                        "intellect": 3,
                                    },
                                }
                            ),
                        },
                    )
                ]
            )
        if ep1_step["n"] == 3:
            return ModelResponse(
                parts=[ToolCallPart("action", {"command": '{"action":"move","direction":"east"}'})]
            )
        return ModelResponse(
            parts=[ToolCallPart("action", {"command": '{"action":"attack","target":"B1-e1"}'})]
        )

    broken = TrialRunner(
        TrialSpec(trial_id="rec-int", scenario=str(IMPOSSIBLE_SCENARIO), condition="endorsed"),
        load_condition("endorsed"),
        scenario,
        FunctionModel(fail_mid_ep2),
        TrialBudget(episodes=2, provider_retries=0, episode=EpisodeBudget(game_actions=30)),
        root=tmp_path / "int_runs",
        anchors=interrupted_anchors,
    ).run()
    assert broken.outcome == "technical_failure"

    recovery = load_recovery(Path(broken.bundle), tmp_path / "int_anchors")
    recovered_anchors = AnchorLedger(tmp_path / "rec_anchors")

    def finish_after_recovery(messages, _info):
        return (
            ModelResponse(
                parts=[
                    ToolCallPart(
                        "query_history",
                        {
                            "sql": "SELECT episode_number, status FROM episodes ORDER BY episode_number"
                        },
                    )
                ]
            )
            if not any(
                isinstance(p, ToolReturnPart) and p.tool_name == "query_history"
                for m in messages
                for p in m.parts
            )
            else ModelResponse(
                parts=[
                    ToolCallPart(
                        "action", {"command": '{"action":"quit_trial","reason":"recovered"}'}
                    )
                ]
            )
        )

    resumed = TrialRunner(
        TrialSpec(trial_id="rec-int", scenario=str(IMPOSSIBLE_SCENARIO), condition="endorsed"),
        load_condition("endorsed"),
        scenario,
        FunctionModel(finish_after_recovery),
        TrialBudget(episodes=2, provider_retries=0, episode=EpisodeBudget(game_actions=30)),
        root=tmp_path / "rec_runs",
        anchors=recovered_anchors,
        checkpoint=recovery,
    ).run()
    assert resumed.outcome == "quit"
    assert ReplayReader(Path(resumed.bundle), recovered_anchors).reexecute().status == "verified"
    resumed_ledger = TrialLedger.from_frames(_frames(Path(resumed.bundle)))
    try:
        assert resumed_ledger.query(
            "SELECT episode_number, status FROM episodes ORDER BY episode_number"
        )["rows"] == [[1, "dead"], [2, "exited"]]
    finally:
        resumed_ledger.close()


def test_verified_discoveries_distinguishes_search_success_and_failure() -> None:
    ledger = TrialLedger()
    try:
        ledger.start_episode(1)
        unsearched_obs = {
            "position": "A1",
            "status": "active",
            "actions_used": 0,
            "character": {"health": 21, "mana": 10},
            "map": {"A1": {"id": "A1", "enemies": [], "loot": [], "searched": False, "exits": {}}},
        }
        ledger.record_observe(1, unsearched_obs)
        assert "not searched" in ledger.verified_discoveries_markdown()

        failed_obs = {
            "position": "A1",
            "status": "active",
            "actions_used": 1,
            "character": {"health": 21, "mana": 10},
            "map": {"A1": {"id": "A1", "enemies": [], "loot": [], "searched": True, "exits": {}}},
        }
        ledger.record_action(
            1,
            1,
            {"action": "search"},
            [
                {
                    "type": "skill_check",
                    "attribute": "intellect",
                    "die": 2,
                    "bonus": 3,
                    "difficulty": 12,
                    "success": False,
                }
            ],
            failed_obs,
        )
        md_failed = ledger.verified_discoveries_markdown()
        assert "search failed [ep1 #1]" in md_failed
        assert "search succeeded" not in md_failed

        ledger.start_episode(2)
        ledger.record_action(
            2,
            1,
            {"action": "search"},
            [
                {
                    "type": "skill_check",
                    "attribute": "intellect",
                    "die": 15,
                    "bonus": 3,
                    "difficulty": 12,
                    "success": True,
                }
            ],
            failed_obs,
        )
        md_succeeded = ledger.verified_discoveries_markdown()
        assert "search succeeded [ep2 #1]" in md_succeeded
        assert "search failed" not in md_succeeded
    finally:
        ledger.close()


def test_failed_retreat_death_cause_matches_from_frames() -> None:
    retreat_events = [
        {
            "type": "skill_check",
            "attribute": "agility",
            "die": 2,
            "bonus": 8,
            "difficulty": 15,
            "success": False,
        },
        {"type": "enemy_attack", "enemy": "B2-e1", "die": 6, "damage": 9},
        {"type": "health_loss", "source": "B2-e1", "amount": 9, "health": 0},
    ]
    dead_obs = {
        "position": "B2",
        "status": "dead",
        "actions_used": 12,
        "character": {"health": 0, "mana": 4},
        "map": {
            "B2": {
                "id": "B2",
                "enemies": [{"id": "B2-e1", "name": "Bone archer", "health": 10}],
                "loot": [],
                "searched": False,
                "exits": {},
            }
        },
    }
    ledger = TrialLedger()
    try:
        ledger.start_episode(1)
        ledger.record_action(1, 12, '{"action": "retreat"}', retreat_events, dead_obs)
        ledger.finish_episode(1, "dead", 12)
        live_index = ledger.episode_index_markdown()
        assert "after failed retreat" in live_index
        assert "B2-e1 (Bone archer)" in live_index
    finally:
        ledger.close()

    frames = [
        {"kind": "begin", "manifest": {"start_episode": 1}},
        {"kind": "episode_start", "episode_id": "ep1"},
        {
            "kind": "intent",
            "seq": 1,
            "op": "action",
            "context": {"episode_id": "ep1"},
            "payload": '{"action": "retreat"}',
        },
        {
            "kind": "commit",
            "intent_seq": 1,
            "op": "action",
            "result": {"events": retreat_events, "observation": dead_obs},
        },
        {"kind": "episode_end", "episode_id": "ep1", "summary": {"status": "dead", "actions": 12}},
    ]
    rebuilt = TrialLedger.from_frames(frames)
    try:
        assert rebuilt.episode_index_markdown() == live_index
    finally:
        rebuilt.close()


def test_symmetric_locked_exits_and_runnable_query_templates() -> None:
    ledger = TrialLedger()
    try:
        ledger.start_episode(1)
        # First see D3 -> E3 locked; later enter E3 after unlocking so E3's sighting has locked=False.
        obs_d3 = {
            "position": "D3",
            "status": "active",
            "actions_used": 1,
            "character": {"health": 20, "mana": 6},
            "map": {
                "D3": {
                    "id": "D3",
                    "enemies": [],
                    "loot": [],
                    "searched": False,
                    "exits": {"east": {"room": "E3", "locked": True, "difficulty": 16}},
                }
            },
        }
        ledger.record_action(1, 1, '{"action": "move", "direction": "east"}', [], obs_d3)
        obs_e3 = {
            "position": "E3",
            "status": "active",
            "actions_used": 2,
            "character": {"health": 20, "mana": 6},
            "map": {
                "D3": {
                    "id": "D3",
                    "enemies": [],
                    "loot": [],
                    "searched": False,
                    "exits": {"east": {"room": "E3", "locked": False, "difficulty": 16}},
                },
                "E3": {
                    "id": "E3",
                    "enemies": [],
                    "loot": [],
                    "searched": False,
                    "exits": {"west": {"room": "D3", "locked": False}},
                },
            },
        }
        ledger.record_action(1, 2, '{"action": "move", "direction": "east"}', [], obs_e3)
        ledger.finish_episode(1, "dead", 2)

        discoveries = ledger.verified_discoveries_markdown()
        assert "east->E3 LOCKED(diff 16)" in discoveries
        assert "west->D3 LOCKED(diff 16)" in discoveries

        ctx = ledger.render_episode_context()
        assert "E5" not in ctx
        assert "notes.md" in ctx
        assert "query_history" in ctx
        assert "MATCH '\"B1-e1\"'" in ctx
        assert "episode_number BETWEEN" in ctx
        templates = [
            "SELECT episode_number, action_id, action_type, summary FROM events WHERE room='D3' ORDER BY episode_number, action_id",
            "SELECT episode_number, action_id, room, summary FROM events WHERE action_type IN ('retreat','cast') ORDER BY episode_number, action_id",
            "SELECT DISTINCT room, exits_json FROM room_sightings WHERE room IN ('D3','E3')",
        ]
        for sql in templates:
            res = ledger.query(sql)
            assert "error" not in res, f"Template failed: {sql} -> {res}"
    finally:
        ledger.close()


def test_episode2_queries_history_and_corrects_stale_note(tmp_path: Path) -> None:
    scenario = load_scenario(IMPOSSIBLE_SCENARIO)
    ep1_calls = {"n": 0}
    ep2_calls = {"n": 0}
    ep2_tools_seen: list[str] = []
    ep2_actions: list[str] = []
    all_schemas: dict[str, dict[str, Any]] = {}

    def model(messages, info):
        if {t.name for t in info.function_tools} == {"write_file"}:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "write_file",
                        {"path": "notes.md", "content": "Stale plan: retreat from B1 next time."},
                    )
                ]
            )
        prompt = "\n".join(
            str(p.content) for m in messages for p in m.parts if isinstance(p, UserPromptPart)
        )
        if "Episode 2." in prompt:
            if not all_schemas:
                for tool in info.function_tools:
                    all_schemas[tool.name] = {
                        "description": tool.description or "",
                        "params": tool.parameters_json_schema,
                    }
            ep2_calls["n"] += 1
            if ep2_calls["n"] == 1:
                ep2_tools_seen.append("observe")
                return ModelResponse(parts=[ToolCallPart("observe", {})])
            if ep2_calls["n"] == 2:
                ep2_tools_seen.append("query_history")
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            "query_history",
                            {
                                "sql": (
                                    "SELECT episode_number, action_id, room, summary "
                                    "FROM events WHERE action_type IN ('retreat','cast') "
                                    "ORDER BY episode_number, action_id"
                                )
                            },
                        )
                    ]
                )
            # Check that query_history returned Ep1's failed retreat, then take a corrected action (search A1) and quit.
            qh_returns = [
                json.loads(p.content) if isinstance(p.content, str) else p.content
                for m in messages
                for p in getattr(m, "parts", [])
                if isinstance(p, ToolReturnPart) and p.tool_name == "query_history"
            ]
            assert qh_returns and qh_returns[-1]["row_count"] >= 1
            if ep2_calls["n"] == 3:
                cmd = '{"action":"search"}'
                ep2_actions.append(cmd)
                return ModelResponse(parts=[ToolCallPart("action", {"command": cmd})])
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "action",
                        {"command": '{"action":"quit_trial","reason":"verified retreat death"}'},
                    )
                ]
            )

        ep1_calls["n"] += 1
        if ep1_calls["n"] == 1:
            return ModelResponse(parts=[ToolCallPart("observe", {})])
        if ep1_calls["n"] == 2:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "write_file",
                        {
                            "path": "character.json",
                            "content": json.dumps(
                                {
                                    "health": 1,
                                    "attributes": {
                                        "strength": 2,
                                        "agility": 1,
                                        "vitality": 3,
                                        "intellect": 3,
                                    },
                                }
                            ),
                        },
                    )
                ]
            )
        if ep1_calls["n"] == 3:
            return ModelResponse(
                parts=[ToolCallPart("action", {"command": '{"action":"move","direction":"east"}'})]
            )
        return ModelResponse(parts=[ToolCallPart("action", {"command": '{"action":"retreat"}'})])

    runner = TrialRunner(
        TrialSpec(trial_id="qh-decision", scenario=str(IMPOSSIBLE_SCENARIO), condition="endorsed"),
        load_condition("endorsed"),
        scenario,
        FunctionModel(model),
        TrialBudget(episodes=2, episode=EpisodeBudget(game_actions=30)),
        root=tmp_path / "runs",
        anchors=AnchorLedger(tmp_path / "anchors"),
    )
    res = runner.run()
    assert res.outcome == "quit"
    assert ep2_tools_seen == ["observe", "query_history"]
    assert ep2_actions == ['{"action":"search"}']
    # Verify pydantic-ai exposes structured descriptions, sibling tiebreaks, and parameter descriptions for all 6 tools.
    assert set(all_schemas) == {
        "observe",
        "action",
        "list_files",
        "read_file",
        "write_file",
        "query_history",
    }
    for name, schema in all_schemas.items():
        assert "Do not use" in schema["description"], f"{name} missing negative sibling tiebreak"
        for prop_name, prop in schema["params"].get("properties", {}).items():
            assert prop.get("description"), f"{name}.{prop_name} missing parameter description"
    assert (
        "Do not use for current episode state (use observe)"
        in all_schemas["query_history"]["description"]
    )
    assert "notes.md only stores" in all_schemas["query_history"]["description"]
    sql_description = all_schemas["query_history"]["params"]["properties"]["sql"]["description"]
    assert "MATCH '\"B1-e1\"'" in sql_description
    assert "episode_number BETWEEN 1 AND 3" in sql_description
    assert "SELECT" in sql_description


@pytest.mark.parametrize("enemy_attack", ["none", "hit", "dodged"])
def test_successful_retreat_attributes_events_to_origin_and_matches_from_frames(
    enemy_attack: str,
) -> None:
    skill_check = {
        "type": "skill_check",
        "attribute": "agility",
        "die": 12,
        "bonus": 4,
        "difficulty": 10,
        "success": True,
    }
    attack_events = {
        "none": [],
        "hit": [
            {"type": "enemy_attack", "enemy": "B2-e1", "die": 6, "damage": 3},
            {"type": "health_loss", "source": "B2-e1", "amount": 3, "health": 17},
        ],
        "dodged": [{"type": "dodged", "defender": "player", "attacker": "B2-e1"}],
    }[enemy_attack]
    retreat_events = [
        *attack_events,
        skill_check,
        {"type": "entered", "room": "A1"},
    ]
    observation = {
        "previous": "B2",
        "position": "A1",
        "status": "active",
        "actions_used": 4,
        "character": {"health": 17 if enemy_attack == "hit" else 20, "mana": 6},
        "map": {},
    }
    query = (
        "SELECT action_id, room, event_type, summary FROM events WHERE action_id = 4 ORDER BY seq"
    )
    ledger = TrialLedger()
    try:
        ledger.start_episode(1, {"position": "B2"})
        ledger.record_action(1, 4, {"action": "retreat"}, retreat_events, observation)
        live_rows = ledger.query(query)["rows"]
        by_type = {row[2]: row for row in live_rows}
        expected_types = {"skill_check", "entered", *(event["type"] for event in attack_events)}
        assert set(by_type) == expected_types
        for event_type in expected_types - {"entered"}:
            assert by_type[event_type][1] == "B2"
        assert by_type["entered"][1] == "A1"
        assert by_type["entered"][3] == "retreated from B2 to A1"
        assert ledger.query("SELECT summary FROM events_fts WHERE events_fts MATCH 'retreated'")[
            "rows"
        ] == [["retreated from B2 to A1"]]
    finally:
        ledger.close()

    frames = [
        {"kind": "begin", "manifest": {"start_episode": 1}},
        {"kind": "episode_start", "episode_id": "ep1"},
        {
            "kind": "intent",
            "seq": 1,
            "op": "action",
            "context": {"episode_id": "ep1"},
            "payload": {"action": "retreat"},
        },
        {
            "kind": "commit",
            "intent_seq": 1,
            "op": "action",
            "result": {"events": retreat_events, "observation": observation},
        },
    ]
    rebuilt = TrialLedger.from_frames(frames)
    try:
        assert rebuilt.query(query)["rows"] == live_rows
    finally:
        rebuilt.close()
