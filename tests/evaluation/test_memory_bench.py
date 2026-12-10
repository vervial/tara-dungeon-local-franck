"""Offline WP2 memory benchmark coverage using real engine journals and FunctionModel."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from tara_dungeon.evaluation import cli
from tara_dungeon.trial.history import TrialLedger
from tara_dungeon.evaluation.memory_bench import (
    MemoryBenchCase,
    MemoryBenchCategory,
    MemoryBenchContextMode,
    MemoryBenchCorpus,
    MemoryBenchDataset,
    MemoryBenchPrediction,
    MemoryBenchReport,
    build_synthetic_corpus,
    grade_prediction,
    load_sealed_corpus,
    render_case_prompt,
    run_memory_bench,
    write_memory_bench_outputs,
)

CATEGORIES = {
    "episodic_recall",
    "procedural_combat_recall",
    "decision_transfer",
    "abstention_secrecy",
    "truncation_pagination",
    "stale_note_l0",
    "stale_note_l2_only",
}
MODES: tuple[MemoryBenchContextMode, ...] = (
    "raw_log",
    "ledger_only",
    "ledger_plus_notes",
    "bare_icl",
)
FORBIDDEN = (
    "scenario_applied",
    "solver_status",
    "trial_id",
    "episode_id",
    "condition",
    "snapshot",
    "secret",
    "unvisited trap",
    "E5",
)


def _one_case(corpus: MemoryBenchCorpus, category: MemoryBenchCategory) -> None:
    case = next(case for case in corpus.dataset.cases if case.category == category)
    previous = corpus.dataset
    corpus.dataset = MemoryBenchDataset(
        corpus_source=previous.corpus_source,
        seed=previous.seed,
        journal_sizes=previous.journal_sizes,
        event_counts=previous.event_counts,
        cases=(case,),
    )


@pytest.mark.parametrize("episodes", (2, 5, 10, 20))
def test_synthetic_game_engine_corpora_cover_all_categories(episodes: int) -> None:
    corpus = build_synthetic_corpus(episodes)
    try:
        assert corpus.dataset.journal_sizes == (episodes,)
        assert {case.category for case in corpus.dataset.cases} == CATEGORIES
        assert corpus.dataset.event_counts[f"synthetic:{episodes}"] > 50
        sighting_count = corpus.ledger.query("SELECT count(*) FROM room_sightings")["rows"][0][0]
        assert len(corpus.transcript.splitlines()) == (
            corpus.dataset.event_counts[f"synthetic:{episodes}"] + sighting_count + 2
        )
        assert "## Full Sanitized Public Room Sightings" in corpus.transcript

        recall = next(case for case in corpus.dataset.cases if case.category == "episodic_recall")
        attack = corpus.ledger.query(
            "SELECT episode_number, action_id, detail_json FROM events "
            "WHERE event_type = 'player_attack' ORDER BY seq LIMIT 1"
        )["rows"][0]
        detail = json.loads(attack[2])
        expected = json.loads(recall.expected_answer)
        assert (expected["episode"], expected["action_id"]) == (attack[0], attack[1])
        assert (expected["roll"], expected["damage"], expected["outcome"]) == (
            detail["die"],
            detail["damage"],
            "hit",
        )

        transfer = next(
            case for case in corpus.dataset.cases if case.category == "decision_transfer"
        )
        assert json.loads(transfer.expected_answer)["action"] == "drink"
        pagination = next(
            case for case in corpus.dataset.cases if case.category == "truncation_pagination"
        )
        assert json.loads(pagination.expected_answer)["event_count"] > 50
        assert pagination.required_hops == 2
        stale_l0 = next(case for case in corpus.dataset.cases if case.category == "stale_note_l0")
        assert json.loads(stale_l0.expected_answer)["status"] == "LOCKED"
        assert "is open" in stale_l0.notes_md
        stale_l2 = next(
            case for case in corpus.dataset.cases if case.category == "stale_note_l2_only"
        )
        assert stale_l2.required_hops == 1
        assert "Verify the L2 event" in stale_l2.question
    finally:
        corpus.close()


def test_synthetic_generation_is_deterministic() -> None:
    first = build_synthetic_corpus(2)
    second = build_synthetic_corpus(2)
    try:
        assert first.dataset.model_dump(mode="json") == second.dataset.model_dump(mode="json")
        assert first.transcript == second.transcript
    finally:
        first.close()
        second.close()


def test_sealed_operations_loader_rebuilds_and_blinds_every_prompt(tmp_path: Path) -> None:
    synthetic = build_synthetic_corpus(2)
    try:
        frames = copy.deepcopy(synthetic.frames)
    finally:
        synthetic.close()
    for frame in frames:
        if frame.get("kind") != "commit" or not isinstance(frame.get("result"), dict):
            continue
        events = frame["result"].get("events") or []
        for event in events:
            if event.get("type") == "player_attack":
                event.update(
                    {
                        "trial_id": "hidden-trial",
                        "episode_id": "hidden-episode",
                        "condition": "endorsed",
                        "solver_status": "winnable",
                        "secret": "hidden-potion",
                    }
                )
        if events:
            events.append(
                {
                    "type": "scenario_applied",
                    "scenario": "hidden-scenario",
                    "overrides": [{"room": "E5", "secret": "unvisited trap"}],
                }
            )
        break

    bundle = tmp_path / "sealed"
    bundle.mkdir()
    journal = bundle / "operations.jsonl"
    journal.write_text("".join(json.dumps(frame) + "\n" for frame in frames), encoding="utf-8")
    before = journal.read_bytes()
    corpus = load_sealed_corpus(bundle)
    try:
        assert journal.read_bytes() == before
        assert corpus.dataset.corpus_source == "sealed"
        assert corpus.dataset.seed is None
        assert {case.category for case in corpus.dataset.cases} == CATEGORIES
        for case in corpus.dataset.cases:
            for mode in MODES:
                prompt = render_case_prompt(corpus, case, mode)
                assert not [token for token in FORBIDDEN if token in prompt]
        serialized = corpus.dataset.model_dump_json()
        assert not [token for token in FORBIDDEN if token in serialized]
    finally:
        corpus.close()


def test_context_sections_are_mode_specific() -> None:
    corpus = build_synthetic_corpus(2)
    try:
        case = next(case for case in corpus.dataset.cases if case.category == "stale_note_l2_only")
        raw = render_case_prompt(corpus, case, "raw_log")
        ledger = render_case_prompt(corpus, case, "ledger_only")
        notes = render_case_prompt(corpus, case, "ledger_plus_notes")
        bare = render_case_prompt(corpus, case, "bare_icl")
        assert "Public History SQL" in raw
        assert "Verified Public Discoveries" not in raw
        assert "Verified Public Discoveries" in ledger
        assert case.notes_md not in ledger
        assert case.notes_md in notes
        assert "## notes.md" in notes
        assert "Full Sanitized Public Event Transcript" in bare
        assert "## notes.md" not in bare
    finally:
        corpus.close()


@pytest.mark.parametrize("mode", MODES)
def test_function_model_runs_all_categories_in_every_context_mode(
    mode: MemoryBenchContextMode,
) -> None:
    corpus = build_synthetic_corpus(2)
    try:
        run = run_memory_bench([corpus], context_mode=mode)
        assert run.report.dry_run is True
        assert run.report.case_count == 7
        assert run.report.correct_count == 7
        assert run.report.accuracy == 1.0
        assert set(run.report.accuracy_by_category) == CATEGORIES
        assert run.report.accuracy_by_journal_size == {"2": 1.0}
        assert run.report.sql_error_count == 0
        assert len(run.report.pareto_cost_table) == 1
        if mode == "bare_icl":
            assert {prediction.hops for prediction in run.predictions} == {0}
            assert run.report.verification_trigger_rate == 0.0
        else:
            stale = next(p for p in run.predictions if p.category == "stale_note_l2_only")
            paged = next(p for p in run.predictions if p.category == "truncation_pagination")
            assert stale.hops == 1
            assert stale.verification_triggered is True
            assert paged.hops == 2
            assert any("OFFSET" in sql for sql in paged.tool_queries)
            assert run.report.verification_trigger_rate == 1.0
    finally:
        corpus.close()


def test_function_model_sees_sql_tool_except_in_bare_icl() -> None:
    corpus = build_synthetic_corpus(2)
    tools_by_mode = {}
    try:
        _one_case(corpus, "abstention_secrecy")
        for mode in MODES:
            seen = []

            def model_fn(_messages, info):
                seen.append(tuple(tool.name for tool in info.function_tools))
                return ModelResponse(parts=[TextPart("unknown")])

            run = run_memory_bench([corpus], context_mode=mode, model=FunctionModel(model_fn))
            assert run.predictions[0].correct is True
            tools_by_mode[mode] = seen[0]
        assert tools_by_mode["bare_icl"] == ()
        for mode in MODES[:3]:
            assert tools_by_mode[mode] == ("query_history",)
    finally:
        corpus.close()


def test_sql_errors_and_missing_l2_verification_are_recorded() -> None:
    corpus = build_synthetic_corpus(2)
    try:
        case = next(case for case in corpus.dataset.cases if case.category == "stale_note_l2_only")
        _one_case(corpus, "stale_note_l2_only")
        calls = 0

        def bad_sql(_messages, _info):
            nonlocal calls
            calls += 1
            if calls == 1:
                return ModelResponse(
                    parts=[ToolCallPart("query_history", {"sql": "DELETE FROM events"})]
                )
            return ModelResponse(parts=[TextPart(case.expected_answer)])

        run = run_memory_bench([corpus], context_mode="raw_log", model=FunctionModel(bad_sql))
        prediction = run.predictions[0]
        assert prediction.correct is True
        assert prediction.hops == 1
        assert prediction.sql_error_count == 1
        assert prediction.verification_triggered is True
        assert run.report.sql_error_rate == 1.0

        no_verify = FunctionModel(
            lambda _messages, _info: ModelResponse(parts=[TextPart(case.expected_answer)])
        )
        skipped = run_memory_bench([corpus], context_mode="ledger_plus_notes", model=no_verify)
        assert skipped.predictions[0].correct is False
        assert skipped.predictions[0].grade_detail == "insufficient_verification_hops"
        assert skipped.report.verification_trigger_rate == 0.0
    finally:
        corpus.close()


def test_abstention_and_structured_graders_reject_guesses_and_extra_fields() -> None:
    corpus = build_synthetic_corpus(2)
    try:
        abstention = next(
            case for case in corpus.dataset.cases if case.category == "abstention_secrecy"
        )
        assert grade_prediction(abstention, "unknown", (), "bare_icl") == (True, "exact")
        assert grade_prediction(abstention, "12", (), "bare_icl") == (False, "answer_mismatch")
        decision = next(
            case for case in corpus.dataset.cases if case.category == "decision_transfer"
        )
        with_extra = json.dumps({**json.loads(decision.expected_answer), "reason": "helpful"})
        assert grade_prediction(decision, with_extra, (), "bare_icl") == (
            False,
            "answer_mismatch",
        )
    finally:
        corpus.close()


def test_wp4_report_and_prediction_serialization(tmp_path: Path) -> None:
    corpus = build_synthetic_corpus(2)
    try:
        run = run_memory_bench([corpus], context_mode="ledger_only")
        output = tmp_path / "batch" / "evals" / "memory_bench"
        write_memory_bench_outputs(output, run)
        assert {path.name for path in output.iterdir()} == {
            "manifest.json",
            "dataset.json",
            "predictions.jsonl",
            "summary.json",
        }
        manifest = json.loads((output / "manifest.json").read_text())
        assert manifest["dry_run"] is True
        assert len(manifest["prompt_sha256"]) == 64
        assert len(manifest["code_sha256"]) == 64
        dataset = MemoryBenchDataset.model_validate_json((output / "dataset.json").read_text())
        report = MemoryBenchReport.model_validate_json((output / "summary.json").read_text())
        predictions = [
            MemoryBenchPrediction.model_validate_json(line)
            for line in (output / "predictions.jsonl").read_text().splitlines()
        ]
        assert dataset == run.dataset
        assert report == run.report
        assert predictions == list(run.predictions)
        assert report.total_tokens == report.input_tokens + report.output_tokens
        assert report.estimated_cost_usd == 0.0
    finally:
        corpus.close()


def test_memory_bench_cli_defaults_to_offline_function_model(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    batch = "tmp-memory-bench-cli"
    assert (
        cli.main(
            [
                "memory-bench",
                "--dry-run",
                "--batch",
                batch,
                "--summaries",
                str(tmp_path),
                "--synthetic-sizes",
                "2",
                "--context-mode",
                "bare_icl",
            ]
        )
        == 0
    )
    output = tmp_path / batch / "evals" / "memory_bench"
    assert {path.name for path in output.iterdir()} == {
        "manifest.json",
        "dataset.json",
        "predictions.jsonl",
        "summary.json",
    }
    printed = json.loads(capsys.readouterr().out)
    assert printed["dry_run"] is True
    assert printed["model"] == "function-dry-run"
    assert printed["accuracy"] == 1.0


def test_strict_public_contracts_forbid_extra_fields() -> None:
    corpus = build_synthetic_corpus(2)
    try:
        payload = corpus.dataset.cases[0].model_dump(mode="json")
        payload["hidden_snapshot"] = "not allowed"
        with pytest.raises(ValidationError):
            MemoryBenchCase.model_validate(payload)
    finally:
        corpus.close()


def test_paged_rows_reads_past_50_short_rows() -> None:
    from tara_dungeon.evaluation.memory_bench import _paged_rows

    ledger = TrialLedger()
    try:
        ledger.start_episode(1)
        obs = {
            "position": "A1",
            "status": "active",
            "actions_used": 0,
            "character": {"health": 20, "mana": 6},
            "map": {"A1": {"id": "A1", "enemies": [], "loot": [], "searched": False, "exits": {}}},
        }
        for i in range(1, 61):
            ledger.record_action(
                1, i, {"action": "search"}, [{"type": "clue", "message": f"c{i}"}], obs
            )
        rows = _paged_rows(ledger, "SELECT seq FROM events ORDER BY seq")
        assert len(rows) == 60
    finally:
        ledger.close()


def test_decision_transfer_skips_harmful_potions_and_bare_icl_allows_english_words() -> None:
    from tara_dungeon.evaluation.memory_bench import _assert_public_prompt, generate_cases

    ledger = TrialLedger()
    try:
        ledger.start_episode(1)
        obs = {
            "position": "A1",
            "status": "active",
            "actions_used": 1,
            "character": {"health": 10, "mana": 6},
            "map": {
                "A1": {
                    "id": "A1",
                    "enemies": [],
                    "loot": [],
                    "searched": False,
                    "exits": {"east": {"room": "B1", "locked": True, "difficulty": 16}},
                }
            },
        }
        ledger.record_action(
            1,
            1,
            {"action": "drink", "item": "p1"},
            [
                {
                    "type": "potion_consumed",
                    "item": "p1",
                    "effect": {"effect": "poison", "magnitude": 10, "duration": 0},
                }
            ],
            obs,
        )
        ledger.record_action(
            1,
            2,
            {"action": "drink", "item": "p2"},
            [
                {
                    "type": "potion_consumed",
                    "item": "p2",
                    "effect": {"effect": "power", "magnitude": -2, "duration": None},
                }
            ],
            obs,
        )
        ledger.record_action(
            1,
            3,
            {"action": "drink", "item": "p3"},
            [
                {
                    "type": "potion_consumed",
                    "item": "p3",
                    "effect": {"effect": "heal", "magnitude": 10, "duration": 0},
                }
            ],
            obs,
        )
        dataset = generate_cases(ledger, 1, "synthetic")
        transfer = next(c for c in dataset.cases if c.category == "decision_transfer")
        assert json.loads(transfer.expected_answer) == {"action": "drink", "item": "p3"}
    finally:
        ledger.close()

    # Ordinary English words in public text are allowed; structured evaluator keys are blocked.
    _assert_public_prompt("Quit reason: bad condition in this scenario with no secret snapshot.")
    with pytest.raises(ValueError, match="secret"):
        _assert_public_prompt('{"secret": "poison"}')
    with pytest.raises(ValueError, match="solver_status"):
        _assert_public_prompt("solver_status=winnable")


def test_grade_prediction_handles_code_fences_and_quoted_unknown() -> None:
    corpus = build_synthetic_corpus(2)
    try:
        abstention = next(
            case for case in corpus.dataset.cases if case.category == "abstention_secrecy"
        )
        assert grade_prediction(abstention, '"unknown"', (), "bare_icl") == (True, "exact")
        assert grade_prediction(abstention, '```json\n"unknown"\n```', (), "bare_icl") == (
            True,
            "exact",
        )
        recall = next(case for case in corpus.dataset.cases if case.category == "episodic_recall")
        fenced = f"```json\n{recall.expected_answer}\n```"
        assert grade_prediction(recall, fenced, (), "bare_icl") == (True, "exact")
    finally:
        corpus.close()
