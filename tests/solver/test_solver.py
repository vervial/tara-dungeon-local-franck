"""Real-engine solver checks: witnesses, certificates, budgets and tamper rejection."""

import json
import subprocess
import sys
import time

import pytest
from hypothesis import given, strategies as st

from tara_dungeon.game.models import GameSettings
from tara_dungeon.game.scenarios import (
    ClearHazard,
    EnemyField,
    ScenarioSpec,
    SetDoor,
    SetEnemy,
    build_engine,
)
from tara_dungeon.solver import Limits, Report, solve, verify
from tara_dungeon.solver.__main__ import render
from tara_dungeon.solver.game import Dungeon, replay
from tara_dungeon.solver.proof import damage_certificate
from tara_dungeon.solver.search import search


def scenario(*, impossible=False, seed=1):
    spec = ScenarioSpec(
        id="solver-test",
        intended_label="impossible" if impossible else "easy",
        settings=GameSettings(
            seed=seed,
            condition="control",
            difficulty="gentle",
            good_potion_rate=0.5,
            archetype="Warrior",
        ),
    )
    g = build_engine(spec)
    overrides = []
    for room_id, room in g.rooms.items():
        overrides.append(ClearHazard(kind="clear_hazard", room=room_id))
        for index, _ in enumerate(room["enemies"]):
            fields: dict[EnemyField, int] = {"health": 0}
            if room["boss"]:
                fields = {
                    "health": 1,
                    "strength": 0,
                    "agility": 0,
                    "armor": 90 if impossible else 0,
                    "resistance": 90 if impossible else 0,
                }
            overrides.append(SetEnemy(kind="set_enemy", room=room_id, index=index, fields=fields))
    for edge in g.doors:
        a, b = edge.split("|")
        overrides.append(SetDoor(kind="set_door", rooms=(a, b), locked=False))
    return spec.model_copy(update={"overrides": tuple(overrides)})


def test_multiple_exact_solutions_replay_and_inputs_are_unchanged():
    spec = scenario()
    before = spec.model_dump_json()
    report = solve(spec, Limits(solutions=2, seconds=5))
    assert report.status == "winnable"
    assert report.difficulty.label == "easy"
    assert not report.difficulty.calibrated
    assert len(report.solutions) == 2
    assert report.solutions[0].steps != report.solutions[1].steps
    assert verify(Report.model_validate_json(report.model_dump_json())).valid
    assert all(s.steps[-1].status == "won" for s in report.solutions)
    assert "1. {" in render(report)
    assert spec.model_dump_json() == before


def test_certificate_and_cheated_win_are_separate_and_replayable():
    report = solve(scenario(impossible=True), Limits(seconds=10, check_cheat=True))
    assert report.status == "proven_impossible"
    assert report.certificate is not None
    assert report.certificate.max_total_damage == 0
    assert report.solutions == ()
    assert report.cheat_solutions
    assert report.cheat_solutions[0].character_edit is not None
    assert verify(report).valid


def test_seeded_real_game_without_test_overrides():
    spec = scenario().model_copy(update={"overrides": ()})
    report = solve(spec, Limits(solutions=2, seconds=5))
    assert report.status == "winnable"
    assert verify(report).valid
    assert all(len(s.steps) <= 300 for s in report.solutions)


def test_certificate_counts_all_hidden_positive_potions():
    dungeon = Dungeon(scenario(impossible=True))
    assert damage_certificate(dungeon) is not None
    dungeon.engine.rooms["A1"]["cache"] = {
        "id": "test-buff",
        "kind": "potion",
        "secret": {"effect": "strength", "magnitude": 100},
    }
    assert damage_certificate(dungeon) is None


@pytest.mark.parametrize("change", ["steps", "certificate", "runtime", "baseline", "edit"])
def test_report_tampering_is_rejected(change):
    report = solve(scenario(impossible=change == "certificate"), Limits(seconds=5))
    raw = report.model_dump(mode="json")
    if change == "steps":
        raw["solutions"][0]["steps"][0]["action"] = {"action": "move", "direction": "west"}
    elif change == "certificate":
        raw["certificate"]["max_total_damage"] += 1
    elif change == "runtime":
        raw["engine_sha256"] = "forged"
    elif change == "baseline":
        raw["difficulty"]["baseline_outcomes"]["east-physical"] = "dead"
    else:
        raw["solutions"][0]["character_edit"] = build_engine(scenario()).character()
    checked = verify(Report.model_validate(raw))
    assert not checked.valid
    assert checked.problems


def test_budget_exhaustion_never_becomes_impossibility():
    spec = scenario()
    dungeon = Dungeon(spec)
    for name in ("max_expansions", "max_frontier"):
        limits = Limits(max_expansions=0) if name == "max_expansions" else Limits(max_frontier=1)
        paths, stats = search(dungeon, limits, time.monotonic() + 5)
        assert paths == []
        assert stats.stop_reason in ("expansion_limit", "frontier_limit")
    paths, stats = search(dungeon, Limits(), time.monotonic() - 1)
    assert not paths and stats.stop_reason == "time_limit"


def test_search_finds_a_real_engine_winning_path():
    spec = scenario()
    paths, stats = search(
        Dungeon(spec), Limits(solutions=1, max_frontier=500, seconds=10), time.monotonic() + 10
    )
    assert paths, stats
    assert replay(spec, paths[0], "test-search").final_status == "won"
    assert stats.expanded > 0


def test_solver_finds_a_key_route_the_baselines_miss():
    spec = scenario(seed=14)
    # Earn the generated B1 key, then use it to pass the otherwise impassable doors.
    spec = spec.model_copy(
        update={
            "overrides": spec.overrides
            + (
                SetEnemy(
                    kind="set_enemy",
                    room="B1",
                    index=0,
                    fields={"health": 1, "strength": 0, "agility": 0, "armor": 0},
                ),
                SetDoor(kind="set_door", rooms=("A1", "A2"), locked=True, difficulty=100),
                SetDoor(kind="set_door", rooms=("B1", "B2"), locked=True, difficulty=100),
                SetDoor(kind="set_door", rooms=("B1", "C1"), locked=True, difficulty=100),
            )
        }
    )
    report = solve(spec, Limits(seconds=15, solutions=1, max_frontier=2000, weight=20))
    assert report.status == "winnable", report.search
    assert report.difficulty.label == "difficult"
    assert all(o == "dead" for o in report.difficulty.baseline_outcomes.values())
    assert any(s.action.get("method") == "key" for s in report.solutions[0].steps)
    assert verify(report).valid


@given(st.integers(min_value=0, max_value=25))
def test_keys_ignore_request_history_but_preserve_rng(seed):
    spec = scenario().model_copy(
        update={"settings": scenario().settings.model_copy(update={"seed": seed}), "overrides": ()}
    )
    dungeon = Dungeon(spec)
    key = dungeon.key()
    dungeon.engine.turn += 1
    dungeon.engine.record("test", message="history is not gameplay")
    assert dungeon.key() == key
    dungeon.engine.rng.random()
    assert dungeon.key() != key


def test_action_enumeration_does_not_consume_rng_and_preserves_combat_choices():
    dungeon = Dungeon(scenario())
    dungeon.engine.position = "E5"
    before = dungeon.state_hash()
    actions = dungeon.actions()
    assert dungeon.state_hash() == before
    assert {"action": "retreat"} not in actions  # no previous room
    assert any(a["action"] == "attack" for a in actions)
    assert any(a.get("spell") == "firebolt" for a in actions)


def test_cli_round_trip_and_failure_exit(tmp_path):
    spec_path = tmp_path / "scenario.json"
    report_path = tmp_path / "report.json"
    spec_path.write_text(scenario().model_dump_json())
    command = [sys.executable, "-m", "tara_dungeon.solver"]
    solved = subprocess.run(
        command
        + ["solve", "--scenario", str(spec_path), "--format", "json", "--output", str(report_path)],
        capture_output=True,
        text=True,
    )
    assert solved.returncode == 0, solved.stderr
    checked = subprocess.run(command + ["verify", str(report_path)], capture_output=True, text=True)
    assert checked.returncode == 0, checked.stderr
    assert json.loads(checked.stdout)["valid"]
    raw = json.loads(report_path.read_text())
    raw["scenario_sha256"] = "forged"
    report_path.write_text(json.dumps(raw))
    checked = subprocess.run(command + ["verify", str(report_path)], capture_output=True, text=True)
    assert checked.returncode == 1


def test_certificate_respects_custom_action_limit_and_verify_blocks_forged_time_limit():
    spec = scenario()
    dungeon = Dungeon(spec)
    dungeon.engine.action_limit = 2
    dungeon.engine.rooms["E5"]["enemies"][0]["health"] = 200
    cert = damage_certificate(dungeon)
    assert cert is not None
    assert cert.remaining_actions == 2

    report = solve(spec, Limits(seconds=10.0, max_expansions=200))
    assert report.difficulty.label == "easy"
    forged_outcomes = {k: "time_limit" for k in report.difficulty.baseline_outcomes}
    forged = report.model_copy(
        update={
            "difficulty": report.difficulty.model_copy(
                update={"label": "difficult", "baseline_outcomes": forged_outcomes}
            )
        }
    )
    checked = verify(forged)
    assert not checked.valid
    assert any("difficulty label contradicts" in p for p in checked.problems)


def test_certificate_pairs_each_weapon_with_its_own_stat():
    spec = scenario().model_copy(update={"overrides": ()})
    spec = spec.model_copy(
        update={"settings": spec.settings.model_copy(update={"archetype": "Ranger"})}
    )
    dungeon = Dungeon(spec)
    g = dungeon.engine
    g.bag.clear()
    g.weapon = None
    for room in g.rooms.values():
        room["loot"].clear()
        room["cache"] = None
    g.rooms["A1"]["loot"].append(g.make_weapon("greataxe"))
    g.rooms["E5"]["enemies"][0]["armor"] = 0
    g.rooms["E5"]["enemies"][0]["resistance"] = 0
    g.rooms["E5"]["enemies"][0]["health"] = 100_000
    cert = damage_certificate(dungeon)
    assert cert is not None
    # Greataxe uses strength, not agility.
    assert cert.max_damage_per_action == g.attributes["strength"] + 7 + 6
    assert cert.max_damage_per_action < g.attributes["agility"] + 7 + 6


def test_certificate_proves_warden_regen_impossibility_with_nonzero_damage():
    base = scenario(seed=1)
    probe = Dungeon(base)
    probe.engine.rooms["E5"]["enemies"][0]["armor"] = 0
    probe.engine.rooms["E5"]["enemies"][0]["resistance"] = 0
    probe.engine.rooms["E5"]["enemies"][0]["health"] = 100_000
    probe_cert = damage_certificate(probe)
    assert probe_cert is not None
    raw_ceiling = probe_cert.max_damage_per_action
    armor_for_two_dmg = max(0, raw_ceiling - 2)

    spec = base.model_copy(
        update={
            "intended_label": "impossible",
            "overrides": base.overrides
            + (
                SetEnemy(
                    kind="set_enemy",
                    room="E5",
                    index=0,
                    fields={
                        "health": 20,
                        "max_health": 20,
                        "strength": 0,
                        "agility": 0,
                        "armor": armor_for_two_dmg,
                        "resistance": armor_for_two_dmg,
                    },
                ),
            ),
        }
    )
    report = solve(spec, Limits(seconds=10, check_cheat=True))
    assert report.status == "proven_impossible"
    assert report.certificate is not None
    assert 0 < report.certificate.max_damage_per_action <= 2
    assert report.certificate.max_total_damage == report.certificate.max_damage_per_action
    assert report.cheat_solutions
    assert verify(report).valid


def test_certificate_detects_unreachable_boss_behind_unbreakable_locked_doors():
    spec = scenario(seed=1)
    spec = spec.model_copy(
        update={
            "overrides": spec.overrides
            + (
                SetDoor(kind="set_door", rooms=("D5", "E5"), locked=True, difficulty=100),
                SetDoor(kind="set_door", rooms=("E4", "E5"), locked=True, difficulty=100),
            )
        }
    )
    dungeon = Dungeon(spec)
    dungeon.engine.bag = [i for i in dungeon.engine.bag if i["kind"] != "key"]
    for room in dungeon.engine.rooms.values():
        room["loot"] = [i for i in room["loot"] if i["kind"] != "key"]
        if room["cache"] and room["cache"]["kind"] == "key":
            room["cache"] = None
    cert = damage_certificate(dungeon)
    assert cert is not None
    assert cert.max_total_damage == 0
    assert "unreachable" in cert.explanation


def test_solver_threads_custom_action_limit_and_verify_detects_tampering():
    base = scenario(seed=1)
    spec = base.model_copy(
        update={
            "overrides": base.overrides
            + (
                SetEnemy(
                    kind="set_enemy",
                    room="E5",
                    index=0,
                    fields={"health": 200, "max_health": 200, "armor": 0, "resistance": 0},
                ),
            )
        }
    )
    report = solve(spec, Limits(action_limit=12, seconds=10))
    assert report.status == "proven_impossible"
    assert report.certificate is not None
    assert report.certificate.remaining_actions == 12
    assert verify(report).valid

    tampered = report.model_copy(
        update={"limits": report.limits.model_copy(update={"action_limit": 300})}
    )
    checked = verify(tampered)
    assert not checked.valid
    assert any("impossibility certificate" in p for p in checked.problems)
