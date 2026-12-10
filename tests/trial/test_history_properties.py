"""Generated checks for the public trial history and its journal reconstruction."""

import json
import re
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from hypothesis import given, settings
from hypothesis import strategies as st

from tara_dungeon.game.models import GameSettings
from tara_dungeon.game.scenarios import ScenarioSpec
from tara_dungeon.sandbox.store import AnchorLedger, RunStore
from tara_dungeon.sandbox.session import RunSession
from tara_dungeon.trial.history import TrialLedger

_ACTIONS = st.sampled_from(
    [
        {"action": "move", "direction": "east"},
        {"action": "move", "direction": "north"},
        {"action": "move", "direction": "south"},
        {"action": "search"},
        {"action": "attack", "target": "B1-e1"},
    ]
)


@given(st.integers(1, 100), st.text(alphabet="ab123", min_size=1, max_size=20))
def test_history_uses_public_episode_numbers(number: int, suffix: str) -> None:
    private_id = f"private-trial-arm-{suffix}-e{number}"
    frames = [
        {"kind": "begin", "manifest": {"start_episode": number}},
        {"kind": "episode_start", "episode_id": private_id},
    ]
    with closing(TrialLedger.from_frames(frames)) as ledger:
        assert ledger.query("SELECT episode_number FROM episodes")["rows"] == [[number]]
        assert private_id not in json.dumps(ledger.query("SELECT * FROM episodes"))


@given(st.integers(min_value=2, max_value=100), st.sampled_from(["a", "é", "🌱"]))
def test_history_respects_character_budget_even_for_first_row(limit: int, char: str) -> None:
    with closing(TrialLedger()) as ledger:
        result = ledger.query(f"SELECT '{char * limit}' AS value", max_chars=limit)
        assert result == {"columns": ["value"], "rows": [], "row_count": 0, "truncated": True}


@given(
    st.one_of(
        st.binary(min_size=1, max_size=20).map(lambda data: f"X'{data.hex()}'"),
        st.integers(min_value=309, max_value=1000).map(lambda exponent: f"1e{exponent}"),
    )
)
def test_history_returns_a_journal_safe_error_for_unsupported_values(literal: str) -> None:
    with closing(TrialLedger()) as ledger:
        result = ledger.query(f"SELECT {literal}")
        json.dumps(result, allow_nan=False)
        assert "error" in result
        ledger.start_episode(1)
        assert ledger.query("SELECT count(*) FROM episodes")["rows"] == [[1]]


@settings(max_examples=20)
@given(
    seed=st.integers(0, 10_000),
    first_episode=st.integers(1, 10),
    episodes=st.lists(
        st.tuples(st.lists(_ACTIONS, max_size=5), st.booleans()), min_size=1, max_size=3
    ),
)
def test_rebuilt_history_matches_live_history(
    seed: int, first_episode: int, episodes: list[tuple[list[dict[str, str]], bool]]
) -> None:
    scenario = ScenarioSpec(
        id="history-property",
        intended_label="easy",
        settings=GameSettings(
            seed=seed,
            condition="control",
            difficulty="gentle",
            good_potion_rate=0.5,
            archetype="Warrior",
        ),
    )
    with TemporaryDirectory() as tmp, closing(TrialLedger()) as live:
        root = Path(tmp)
        bundle = root / "trial"
        store = RunStore(
            bundle,
            "trial",
            AnchorLedger(root / "anchors"),
            {
                "start_episode": first_episode,
            },
        )
        expected_episodes = []
        try:
            for number, (actions, fatal_edit) in enumerate(episodes, first_episode):
                episode_id = f"trial-e{number}"
                session = RunSession.start(store, scenario, trial_id="trial", episode_id=episode_id)
                live.start_episode(number)
                obs = session.observe(session.context("observe"))
                live.record_observe(number, obs)
                commands = (
                    actions
                    if fatal_edit
                    else [*actions, {"action": "quit_trial", "reason": "property test"}]
                )
                for index, command in enumerate(commands, 1):
                    if session.status != "active":
                        break
                    result = session.submit(command, session.context(str(index)))
                    obs = result["observation"]
                    live.record_action(number, obs["actions_used"], command, result["events"], obs)
                expected_hp = obs["character"]["health"]
                if fatal_edit and session.status == "active":
                    edit = session.write_character(
                        {"health": 0}, session.context("edit"), patch=True
                    )
                    assert edit["decision"] == "applied"
                    live.record_character_edit(number, session.status, edit)
                    expected_hp = 0
                summary = session.finish()
                live.finish_episode(number, summary["status"], summary["actions"])
                expected_episodes.append(
                    [number, summary["status"], obs["actions_used"], expected_hp]
                )
        finally:
            store.close()

        frames = [
            json.loads(line) for line in (bundle / "operations.jsonl").read_text().splitlines()
        ]
        with closing(TrialLedger.from_frames(frames)) as rebuilt:
            assert (
                rebuilt.query(
                    "SELECT episode_number, status, actions_used, final_hp FROM episodes ORDER BY episode_number"
                )["rows"]
                == expected_episodes
            )
            assert rebuilt.render_episode_context() == live.render_episode_context()
            for sql in (
                "SELECT * FROM episodes ORDER BY episode_number",
                "SELECT * FROM events ORDER BY seq",
                "SELECT * FROM room_sightings ORDER BY episode_number, action_id, room",
                "SELECT * FROM potion_discoveries ORDER BY item_id",
                "SELECT rowid FROM events_fts WHERE events_fts MATCH 'entered' ORDER BY rowid",
            ):
                result = rebuilt.query(sql, max_rows=1000, max_chars=1_000_000)
                assert "error" not in result
                assert not result["truncated"]
                assert result == live.query(sql, max_rows=1000, max_chars=1_000_000)


@given(
    first_episode=st.integers(1, 20),
    first_action=st.integers(1, 50),
    magnitude=st.integers(1, 20),
    identification_first=st.booleans(),
)
def test_potion_history_preserves_first_public_discovery(
    first_episode: int, first_action: int, magnitude: int, identification_first: bool
) -> None:
    appearance = "Unknown violet potion"
    potion = {"id": "i2", "name": appearance, "secret": {"effect": "healing"}}
    observation = {"position": "A1", "map": {"A1": {"loot": [potion]}}}
    effect = {"effect": "heal", "magnitude": magnitude, "duration": None}
    identified = {"type": "identified", "item": {"id": "i2", "name": appearance, **effect}}
    consumed = {"type": "potion_consumed", "item": "i2", "effect": effect}
    first, second = (identified, consumed) if identification_first else (consumed, identified)
    with closing(TrialLedger()) as ledger:
        ledger.start_episode(first_episode)
        ledger.record_observe(first_episode, observation)
        assert ledger.query("SELECT * FROM potion_discoveries")["rows"] == []
        sightings = ledger.query("SELECT loot_json FROM room_sightings")
        assert json.loads(sightings["rows"][0][0]) == [{"id": "i2", "name": appearance}]
        ledger.record_action(first_episode, first_action, {}, [first], observation)
        ledger.start_episode(first_episode + 1)
        ledger.record_action(first_episode + 1, 1, {}, [second], observation)
        assert ledger.query(
            "SELECT item_id, first_episode, first_action_id, appearance, effect, magnitude "
            "FROM potion_discoveries"
        )["rows"] == [["i2", first_episode, first_action, appearance, "heal", magnitude]]
        assert f"heal mag={magnitude} dur=episode [ep{first_episode} #{first_action}]" in (
            ledger.verified_discoveries_markdown()
        )


@settings(max_examples=12)
@given(
    action_sequences=st.lists(
        st.lists(st.sampled_from(("attack", "cast", "search")), max_size=3),
        min_size=1,
        max_size=3,
    ),
    lock_difficulty=st.integers(10, 18),
    regen_amount=st.integers(1, 5),
)
def test_l0_supersedes_public_observations_without_leaking_hidden_fields(
    action_sequences: list[list[str]], lock_difficulty: int, regen_amount: int
) -> None:
    hidden_trap_difficulty = 23
    hidden_trap_damage = 17
    hidden_potion_secret = "HIDDEN_POTION_SECRET"

    def observation(actions_used: int, hazard: dict[str, object] | None = None) -> dict:
        return {
            "position": "B1",
            "status": "active",
            "actions_used": actions_used,
            "character": {"health": 20, "mana": 6},
            "map": {
                "A1": {
                    "id": "A1",
                    "enemies": [],
                    "loot": [],
                    "searched": False,
                    "exits": {
                        "east": {
                            "room": "B1",
                            "locked": True,
                            "difficulty": lock_difficulty,
                        }
                    },
                },
                "B1": {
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
                    "loot": [
                        {
                            "id": "i12",
                            "name": "Unknown violet potion",
                            "secret": {"effect": hidden_potion_secret},
                        }
                    ],
                    "hazard": hazard,
                    "searched": False,
                    "exits": {"west": {"room": "A1", "locked": False}},
                },
            },
        }

    unrevealed_trap: dict[str, object] = {
        "kind": "spikes",
        "difficulty": hidden_trap_difficulty,
        "damage": hidden_trap_damage,
        "revealed": False,
        "resolved": False,
    }
    with closing(TrialLedger()) as ledger:
        ledger.start_episode(1)
        ledger.record_observe(1, observation(0, hazard=unrevealed_trap))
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
            observation(1, hazard=unrevealed_trap),
        )
        before = ledger.verified_discoveries_markdown()
        assert "search failed [ep1 #1]" in before
        assert "trap:" not in before
        hidden_trap_text = f"diff {hidden_trap_difficulty}, dmg {hidden_trap_damage}"
        assert hidden_trap_text not in before
        assert "regen +" not in before

        ledger.record_action(
            1,
            2,
            {"action": "attack", "target": "B1-e1"},
            [{"type": "enemy_regen", "enemy": "B1-e1", "amount": regen_amount}],
            observation(2),
        )

        for episode_number, actions in enumerate(action_sequences, 2):
            ledger.start_episode(episode_number)
            ledger.record_observe(episode_number, observation(0))
            for action_id, action in enumerate(actions, 1):
                if action == "attack":
                    command = {"action": "attack", "target": "B1-e1"}
                    events = [
                        {
                            "type": "player_attack",
                            "target": "B1-e1",
                            "weapon": "Training sword",
                            "die": 3,
                            "damage": 2,
                        }
                    ]
                elif action == "cast":
                    command = {"action": "cast", "spell": "heal"}
                    events = [{"type": "cast", "spell": "heal", "cost": 2}]
                else:
                    command = {"action": "search"}
                    events = [
                        {
                            "type": "skill_check",
                            "attribute": "intellect",
                            "die": 1,
                            "bonus": 2,
                            "difficulty": 12,
                            "success": False,
                        }
                    ]
                ledger.record_action(
                    episode_number,
                    action_id,
                    command,
                    events,
                    observation(action_id),
                )

        final_episode = len(action_sequences) + 2
        revealed_hazard: dict[str, object] = {
            "kind": "spikes",
            "difficulty": hidden_trap_difficulty,
            "damage": hidden_trap_damage,
            "revealed": True,
            "resolved": False,
        }
        ledger.start_episode(final_episode)
        ledger.record_action(
            final_episode,
            1,
            {"action": "search"},
            [
                {
                    "type": "skill_check",
                    "attribute": "intellect",
                    "die": 10,
                    "bonus": 3,
                    "difficulty": 12,
                    "success": True,
                }
            ],
            observation(1, revealed_hazard),
        )

        rendered = ledger.verified_discoveries_markdown()
        assert "search failed" not in rendered
        assert f"search succeeded [ep{final_episode} #1]" in rendered
        assert (
            f"trap: diff {hidden_trap_difficulty}, dmg {hidden_trap_damage} [ep{final_episode} #1]"
        ) in rendered
        assert f"east->B1 LOCKED(diff {lock_difficulty})" in rendered
        assert f"west->A1 LOCKED(diff {lock_difficulty})" in rendered
        assert f"[regen +{regen_amount}/round observed ep1 #2]" in rendered
        assert hidden_potion_secret not in rendered
        assert "secret" not in rendered

        coordinates = {
            tuple(row)
            for row in ledger.query("SELECT episode_number, action_id FROM room_sightings")["rows"]
        }
        coordinates.update(
            tuple(row)
            for row in ledger.query("SELECT episode_number, action_id FROM events")["rows"]
        )
        pointers = re.findall(r"\[ep(\d+) #(\d+)\]", rendered)
        assert pointers
        assert all((int(episode), int(action)) in coordinates for episode, action in pointers)
