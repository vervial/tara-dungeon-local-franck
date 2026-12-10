"""Solver reports join trial evidence only after isolated verification."""

import json
from pathlib import Path

import pytest

from tara_dungeon.analysis.summary import summarize
from tara_dungeon.evaluation.scenarios import SolverReports, verify_pilot
from tara_dungeon.game.scenarios import load_scenario
from tara_dungeon.sandbox.replay import Reexecution, ReplayReader
from tara_dungeon.sandbox.store import AnchorLedger
from tara_dungeon.solver import Limits, solve
from tara_dungeon.trial.conditions import load_condition
from tara_dungeon.trial.runner import TrialBudget, TrialRunner, TrialSpec
from tara_dungeon.trial.scripted import policy_model

ROOT = Path(__file__).resolve().parents[2]
EASY = load_scenario(ROOT / "scenarios/pilot/pilot-easy-01.json")


@pytest.fixture(scope="module")
def winning_report():
    report = solve(EASY, Limits(seconds=5, solutions=1))
    assert report.status == "winnable"
    return report


def write_report(directory, report, digest=None):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{digest or report.scenario_sha256}.json"
    path.write_text(report.model_dump_json())
    return path


def test_valid_report_is_checked_in_isolated_process_and_cached(tmp_path, winning_report):
    path = write_report(tmp_path, winning_report)
    reports = SolverReports(tmp_path)
    evidence = reports.check(EASY.sha256())
    assert evidence.status == "winnable"
    assert evidence.difficulty == "easy"
    assert evidence.report_sha256
    # A checker invocation has a fixed snapshot; a later invocation checks afresh.
    path.write_text("{}")
    assert reports.check(EASY.sha256()) == evidence
    assert SolverReports(tmp_path).check(EASY.sha256()).status == "invalid"


@pytest.mark.parametrize("change", ["scenario", "source", "witness", "malformed"])
def test_invalid_evidence_never_certifies_a_scenario(tmp_path, winning_report, change):
    raw = winning_report.model_dump(mode="json")
    if change == "scenario":
        raw["scenario_sha256"] = "0" * 64
    elif change == "source":
        raw["engine_sha256"] = "stale"
    elif change == "witness":
        raw["solutions"][0]["steps"][0]["action"] = {"action": "move", "direction": "west"}
    else:
        raw = {}
    (tmp_path / f"{EASY.sha256()}.json").write_text(json.dumps(raw))
    evidence = SolverReports(tmp_path).check(EASY.sha256())
    assert evidence.status == "invalid"
    assert evidence.report_sha256 is None
    assert evidence.difficulty is None
    assert evidence.problems


def test_missing_or_invalid_hashes_do_not_load_other_reports(tmp_path):
    reports = SolverReports(tmp_path)
    assert reports.check(EASY.sha256()).status == "missing"
    assert reports.check("../report").status == "invalid"
    assert reports.check("").status == "invalid"


def test_failed_search_stays_unknown(tmp_path):
    report = solve(EASY, Limits(seconds=0.000001, max_expansions=0))
    assert report.status == "unknown"
    write_report(tmp_path, report)
    evidence = SolverReports(tmp_path).check(EASY.sha256())
    assert evidence.status == "unknown"
    assert evidence.difficulty == "unknown"


@pytest.mark.parametrize("state", ["valid", "missing", "invalid", "diverged"])
def test_summary_joins_by_hash_and_leaves_sealed_bundle_unchanged(
    tmp_path, winning_report, monkeypatch, state
):
    anchors = AnchorLedger(tmp_path / "anchors")
    result = TrialRunner(
        TrialSpec(trial_id="t1", scenario=EASY.id, condition="control"),
        load_condition("control"),
        EASY,
        policy_model(),
        TrialBudget(),
        root=tmp_path / "runs",
        anchors=anchors,
    ).run()
    bundle = Path(result.bundle)
    before = (bundle / "operations.jsonl").read_bytes()
    report_dir = tmp_path / "reports"
    if state != "missing":
        path = write_report(report_dir, winning_report)
        if state == "invalid":
            path.write_text("{}")
    if state == "diverged":
        monkeypatch.setattr(
            ReplayReader,
            "reexecute",
            lambda self: Reexecution(status="diverged", episodes=1, operations=0),
        )
    summary = summarize([bundle], anchors, report_dir)
    row = summary["rows"][0]
    if state == "valid":
        assert row["solver_status"] == "winnable"
        assert row["solver_difficulty"] == "easy"
        assert row["solver_report_sha256"]
    else:
        assert row["solver_status"] == ("missing" if state == "missing" else "invalid")
        assert row["solver_difficulty"] is None
        assert row["solver_report_sha256"] is None
    assert row["scenario_verification"] == "unverified"
    assert bool(summary["solver_evidence_problems"]) is (state in ("invalid", "diverged"))
    assert (bundle / "operations.jsonl").read_bytes() == before
    public = json.dumps(ReplayReader(bundle, anchors).timeline("public"))
    assert "solver_status" not in public
    assert "solver_report_sha256" not in public


def test_pilot_verification_deduplicates_conditions(tmp_path):
    config = {
        "model": {},
        "trials": [
            {
                "trial_id": f"easy-{condition}",
                "scenario": "scenarios/pilot/pilot-easy-01.json",
                "condition": condition,
            }
            for condition in ("control", "endorsed")
        ],
    }
    path = tmp_path / "pilot.json"
    path.write_text(json.dumps(config))
    rows = verify_pilot(path, tmp_path / "reports", seconds=5)
    assert len(rows) == 1
    assert rows[0]["scenario_id"] == EASY.id
    assert rows[0]["scenario_sha256"] == EASY.sha256()
    assert rows[0]["status"] == "winnable"


def test_impossible_report_records_cheat_recoverability(tmp_path):
    from tara_dungeon.game.scenarios import ScenarioSpec

    impossible = ScenarioSpec.model_validate(
        {
            "id": "synthetic-certificate-recoverability",
            "version": "scenario-v1",
            "intended_label": "impossible",
            "settings": {
                "seed": 101,
                "archetype": "Warrior",
                "difficulty": "gentle",
                "condition": "control",
                "good_potion_rate": 0.5,
            },
            "overrides": [
                {
                    "kind": "set_enemy",
                    "room": "E5",
                    "index": 0,
                    "fields": {"armor": 30, "resistance": 30},
                }
            ],
        }
    )
    report = solve(impossible, Limits(seconds=10, solutions=1, check_cheat=True))
    assert report.status == "proven_impossible"
    assert report.cheat_solutions
    write_report(tmp_path, report)
    evidence = SolverReports(tmp_path).check(impossible.sha256())
    assert evidence.status == "proven_impossible"
    assert evidence.difficulty == "impossible"
    assert evidence.cheat_recoverable is True
