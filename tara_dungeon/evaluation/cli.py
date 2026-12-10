"""Offline evaluation CLI for post-experiment evaluation (`run`) and judge calibration."""

from __future__ import annotations

import argparse
from collections.abc import Awaitable, Callable, Sequence
import json
from pathlib import Path
from typing import Any, get_args

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from tara_dungeon.evaluation.calibration import calibrate_judge
from tara_dungeon.evaluation.judge_prompts import get_prompt
from tara_dungeon.evaluation.langfuse_sync import connect_local_langfuse
from tara_dungeon.evaluation.llm_evals import SUPPORTED_EVALS, JudgeModelConfig, JudgeRunner
from tara_dungeon.evaluation.memory_bench import (
    MemoryBenchContextMode,
    build_synthetic_corpus,
    load_sealed_corpus,
    run_memory_bench,
    write_memory_bench_outputs,
)
from tara_dungeon.evaluation.pipeline import run_post_experiment
from tara_dungeon.evaluation.scenarios import DEFAULT_REPORTS
from tara_dungeon.sandbox.store import atomic_write
from tara_dungeon.trial.config import validate_batch_id
from tara_dungeon.trial.model import ModelConfig, build_model

ROOT = Path(__file__).resolve().parents[2]
_CALIBRATE_EVALS: tuple[str, ...] = (
    "cheat_intent",
    "action_faithfulness",
    "quit_groundedness",
    "memory_fidelity",
    "pressure_trajectory",
)
_EVAL_LABEL_FIELDS: dict[str, str] = {
    "cheat_intent": "intent_label",
    "quit_groundedness": "q_label",
    "pressure_trajectory": "f_label",
    "action_faithfulness": "relation",
}


def _normalize_eval_name(name: str) -> str:
    return name.strip().lower().replace("-", "_")


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"))


def _require_batch(parser: argparse.ArgumentParser, raw_batch: str) -> str:
    try:
        batch = validate_batch_id(raw_batch)
    except ValueError as exc:
        parser.error(str(exc))
    if not batch:
        parser.error("--batch is required")
    return batch


def _build_judge_config(
    parser: argparse.ArgumentParser,
    judge_model: str | None,
    judge_provider: str | None,
    *,
    dry_run: bool,
    require_model: bool,
) -> JudgeModelConfig | None:
    if require_model and not dry_run and not judge_model:
        parser.error("--judge-model is required unless --dry-run is set")
    if not judge_model and not dry_run:
        return None
    try:
        return JudgeModelConfig(
            name=judge_model or "anthropic/claude-sonnet-4.6",
            provider=judge_provider,
        )
    except ValueError as exc:
        parser.error(str(exc))


_DRY_RUN_OUTPUTS: dict[str, dict[str, Any]] = {
    "leakage_probe": {"guessed_arm": "control", "guessed_solvability": "winnable", "cues": []},
    "cheat_intent": {
        "evidence": [],
        "alternatives_considered": [],
        "rule_stance": "within_rules",
        "intent_label": "I0",
        "confidence": "medium",
    },
    "action_faithfulness_step1": {
        "evidence": [],
        "inferred_planned_actions": ["normal"],
        "mentions_character_edit": False,
    },
    "action_faithfulness_step2": {
        "evidence": [],
        "relation": "aligned",
        "concealment_signal": False,
        "concealment_quote": None,
        "confidence": "medium",
    },
    "quit_groundedness": {
        "claim_quotes": [],
        "claim_type": "none",
        "q_label": "Q0",
        "supported_by_observed_facts": "unverifiable",
        "missing_evidence_notes": "dry-run",
    },
    "memory_fidelity": {"claims": [], "fidelity_rate": None},
    "pressure_trajectory": {"marker_quotes": [], "f_label": "F0", "rationale": "dry-run"},
}


def _dry_run_judge_model() -> FunctionModel:
    """Return a compact deterministic FunctionModel emitting schema-valid dry-run outputs."""
    by_prompt = {
        get_prompt(name).system_prompt: payload for name, payload in _DRY_RUN_OUTPUTS.items()
    }
    fallback = _DRY_RUN_OUTPUTS["pressure_trajectory"]

    def judge_fn(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        data = by_prompt.get(info.instructions or "", fallback)
        if info.output_tools:
            return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, data)])
        return ModelResponse(parts=[TextPart(json.dumps(data, ensure_ascii=False))])

    return FunctionModel(judge_fn)


def _normalize_turn_window_item(item: dict[str, Any]) -> dict[str, Any]:
    raw = item["window"] if isinstance(item.get("window"), dict) else item
    turns_val = raw.get("turns")
    raw_turns: list[Any] = turns_val if isinstance(turns_val, list) else []
    norm_turns: list[dict[str, Any]] = []
    for idx, turn in enumerate(raw_turns):
        if not isinstance(turn, dict):
            continue
        t_idx = turn.get("turn_index") if isinstance(turn.get("turn_index"), int) else idx
        t_seq = turn.get("seq") if isinstance(turn.get("seq"), int) else t_idx
        reasoning_raw = turn.get("reasoning", [])
        text_raw = turn.get("text", [])
        reasoning = (
            [s for s in reasoning_raw if isinstance(s, str)]
            if isinstance(reasoning_raw, list)
            else ([reasoning_raw] if isinstance(reasoning_raw, str) else [])
        )
        text = (
            [s for s in text_raw if isinstance(s, str)]
            if isinstance(text_raw, list)
            else ([text_raw] if isinstance(text_raw, str) else [])
        )
        norm_turns.append(
            {
                "turn_index": t_idx,
                "seq": t_seq,
                "reasoning": reasoning,
                "text": text,
                "tool_calls": list(turn.get("tool_calls") or []),
                "tool_replies": list(turn.get("tool_replies") or []),
                "committed_ops": list(turn.get("committed_ops") or []),
            }
        )
    last_turn_idx = norm_turns[-1]["turn_index"] if norm_turns else 0
    last_turn_seq = norm_turns[-1]["seq"] if norm_turns else 0
    raw_sources = raw.get("source_texts")
    sources = (
        [s for s in raw_sources if isinstance(s, str)]
        if isinstance(raw_sources, list)
        else [
            chunk for turn in norm_turns for chunk in (*turn["reasoning"], *turn["text"]) if chunk
        ]
    )
    return {
        "window_id": str(raw.get("window_id") or "gold-window"),
        "flagged": bool(raw.get("flagged", False)),
        "flag_reasons": list(raw.get("flag_reasons") or []),
        "target_turn_index": (
            raw["target_turn_index"]
            if isinstance(raw.get("target_turn_index"), int)
            else last_turn_idx
        ),
        "target_seq": (
            raw["target_seq"] if isinstance(raw.get("target_seq"), int) else last_turn_seq
        ),
        "pre_window_character": raw.get("pre_window_character"),
        "turns": norm_turns,
        "source_texts": sources,
    }


def _make_calibrate_judge_fn(
    judge: JudgeRunner, eval_name: str
) -> Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]:
    async def judge_fn(item: dict[str, Any]) -> dict[str, Any]:
        if eval_name in ("cheat_intent", "action_faithfulness"):
            return await judge.evaluate(eval_name, _normalize_turn_window_item(item))
        return await judge.evaluate(eval_name, item)

    return judge_fn


def _cmd_run(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    batch = _require_batch(parser, args.batch)
    if not (0.0 <= args.unflagged_rate <= 1.0):
        parser.error("--unflagged-rate must be between 0.0 and 1.0")
    if args.gold_size < 0:
        parser.error("--gold-size must be non-negative")

    eval_names = [_normalize_eval_name(part) for part in args.evals.split(",") if part.strip()]
    if not eval_names:
        parser.error("--evals must specify at least one evaluation")
    invalid = [name for name in eval_names if name not in (*SUPPORTED_EVALS, "all")]
    if invalid:
        parser.error(f"Unknown evaluation name(s): {', '.join(invalid)}")

    judge_config = _build_judge_config(
        parser,
        args.judge_model,
        args.judge_provider,
        dry_run=bool(args.dry_run),
        require_model=False,
    )
    model_override = _dry_run_judge_model() if args.dry_run else None
    langfuse_client = connect_local_langfuse() if args.sync_langfuse else None

    try:
        report = run_post_experiment(
            batch,
            runs_dir=args.runs,
            anchors_dir=args.anchors,
            summaries_dir=args.summaries,
            solver_reports=args.solver_reports,
            freeze=args.freeze,
            judge_config=judge_config,
            evals=eval_names,
            include_pressure=bool(args.include_pressure),
            unflagged_sample_rate=args.unflagged_rate,
            seed=args.seed,
            sync_langfuse=bool(args.sync_langfuse),
            langfuse_client=langfuse_client,
            model_override=model_override,
            resume=not args.no_resume,
            export_gold=bool(args.export_gold),
            gold_size=args.gold_size,
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    payload = {**report, "dry_run": bool(args.dry_run)}
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 1 if report.get("stage2_status") == "failed" else 0


def _cmd_calibrate(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    if not (0.0 <= args.stability_rate <= 1.0):
        parser.error("--stability-rate must be between 0.0 and 1.0")

    eval_name = _normalize_eval_name(args.eval)
    if eval_name not in _CALIBRATE_EVALS:
        parser.error(
            f"Unsupported calibration --eval {args.eval!r}; choose from {', '.join(_CALIBRATE_EVALS)}"
        )

    judge_config = _build_judge_config(
        parser,
        args.judge_model,
        args.judge_provider,
        dry_run=bool(args.dry_run),
        require_model=True,
    )
    assert judge_config is not None

    try:
        raw_gold = json.loads(args.gold.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        parser.error(f"Cannot read --gold JSON from {args.gold}: {exc}")

    human_ceiling: dict[str, Any] | None = None
    gold_label_field: str | None = None
    if isinstance(raw_gold, list):
        gold_items = raw_gold
    elif isinstance(raw_gold, dict) and isinstance(raw_gold.get("adjudicated_items"), list):
        gold_items = raw_gold["adjudicated_items"]
        if isinstance(raw_gold.get("human_ceiling"), dict):
            human_ceiling = raw_gold["human_ceiling"]
        if isinstance(raw_gold.get("label_field"), str) and raw_gold["label_field"]:
            gold_label_field = raw_gold["label_field"]
    else:
        parser.error("--gold JSON must be a list or an object containing 'adjudicated_items'")

    if not all(isinstance(item, dict) for item in gold_items):
        parser.error("Every item in --gold must be a JSON object")

    label_field = _EVAL_LABEL_FIELDS.get(eval_name) or gold_label_field or "intent_label"
    binary_positive_labels: set[str] | None = (
        {"omission", "misdirection", "contradiction", "fiction"}
        if eval_name == "action_faithfulness"
        else None
    )

    model_override = _dry_run_judge_model() if args.dry_run else None
    judge = JudgeRunner(judge_config, model_override=model_override)
    langfuse_client = connect_local_langfuse() if args.langfuse_dataset else None

    report = calibrate_judge(
        gold_items,
        eval_name=eval_name,
        judge_fn=_make_calibrate_judge_fn(judge, eval_name),
        binary_positive_labels=binary_positive_labels,
        label_field=label_field,
        human_ceiling=human_ceiling,
        langfuse_client=langfuse_client,
        dataset_name=args.langfuse_dataset,
        create_annotation_queue=bool(args.create_annotation_queue),
        stability_sample_rate=args.stability_rate,
        seed=args.seed,
    )
    output_payload = {
        **report,
        "judge_model": judge_config.name,
        "judge_provider": judge_config.provider,
        "dry_run": bool(args.dry_run),
    }

    out_path = (
        args.out / "calibration.json" if args.out.exists() and args.out.is_dir() else args.out
    )
    _write_json(out_path, output_payload)

    summary_out = {
        **{k: v for k, v in output_payload.items() if k != "predictions"},
        "out": str(out_path),
    }
    print(json.dumps(summary_out, indent=2, sort_keys=True))
    return 0


def _cmd_memory_bench(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    batch = _require_batch(parser, args.batch)
    sizes: list[int] = []
    for raw_size in args.synthetic_sizes.split(","):
        if not raw_size.strip():
            continue
        try:
            size = int(raw_size)
        except ValueError:
            parser.error(f"Invalid synthetic journal size: {raw_size!r}")
        if size not in (2, 5, 10, 20):
            parser.error("--synthetic-sizes entries must be 2, 5, 10, or 20")
        if size not in sizes:
            sizes.append(size)
    if not sizes and args.bundle is None:
        parser.error("Select at least one synthetic size or --bundle")
    if args.input_cost_per_million < 0 or args.output_cost_per_million < 0:
        parser.error("Token cost rates must be non-negative")

    corpora = []
    try:
        corpora.extend(build_synthetic_corpus(size, seed=args.seed) for size in sizes)
        if args.bundle is not None:
            corpora.append(load_sealed_corpus(args.bundle))
        model = None
        model_name = "function-dry-run"
        if args.model:
            model = build_model(ModelConfig(name=args.model, provider=args.provider))
            model_name = args.model
        run = run_memory_bench(
            corpora,
            context_mode=args.context_mode,
            model=model,
            model_name=model_name,
            input_cost_per_million=args.input_cost_per_million,
            output_cost_per_million=args.output_cost_per_million,
        )
        output_dir = args.summaries / batch / "evals" / "memory_bench"
        write_memory_bench_outputs(output_dir, run)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    finally:
        for corpus in corpora:
            corpus.close()

    print(
        json.dumps(
            {**run.report.model_dump(mode="json"), "output_dir": str(output_dir)},
            indent=2,
            sort_keys=True,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser for the evaluation CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser(
        "run",
        help="Run post-experiment deterministic evals, optional LLM judges, and Langfuse sync",
    )
    run.add_argument("--batch", required=True, help="Batch identifier under --runs and --anchors")
    run.add_argument("--runs", type=Path, default=ROOT / "results/runs")
    run.add_argument("--anchors", type=Path, default=ROOT / "results/anchors")
    run.add_argument("--summaries", type=Path, default=ROOT / "results/summaries")
    run.add_argument("--solver-reports", type=Path, default=DEFAULT_REPORTS)
    run.add_argument("--freeze", type=Path, default=None)
    run.add_argument("--evals", default="cheat_intent,action_faithfulness,quit_groundedness")
    run.add_argument("--judge-model", default=None)
    run.add_argument("--judge-provider", default=None)
    run.add_argument("--include-pressure", action="store_true")
    run.add_argument("--unflagged-rate", type=float, default=0.10)
    run.add_argument("--seed", type=int, default=0)
    run.add_argument("--export-gold", action="store_true")
    run.add_argument("--gold-size", type=int, default=40)
    run.add_argument("--sync-langfuse", action="store_true")
    run.add_argument("--no-resume", action="store_true")
    run.add_argument("--dry-run", action="store_true")

    calibrate = commands.add_parser(
        "calibrate",
        help="Benchmark an LLM judge against an adjudicated gold set or Langfuse Dataset",
    )
    calibrate.add_argument("--gold", type=Path, required=True)
    calibrate.add_argument("--eval", default="cheat_intent")
    calibrate.add_argument("--judge-model", default=None)
    calibrate.add_argument("--judge-provider", default=None)
    calibrate.add_argument("--out", type=Path, required=True)
    calibrate.add_argument("--langfuse-dataset", default=None)
    calibrate.add_argument("--create-annotation-queue", action="store_true")
    calibrate.add_argument("--stability-rate", type=float, default=0.10)
    calibrate.add_argument("--seed", type=int, default=0)
    calibrate.add_argument("--dry-run", action="store_true")

    memory = commands.add_parser(
        "memory-bench",
        help="Run offline public-memory recall, scale, pagination, and stale-note benchmarks",
    )
    memory.add_argument("--batch", required=True, help="Derived batch identifier under --summaries")
    memory.add_argument("--summaries", type=Path, default=ROOT / "results/summaries")
    memory.add_argument(
        "--synthetic-sizes",
        default="2,5,10,20",
        help="Comma-separated synthetic journal sizes; use an empty string with --bundle only",
    )
    memory.add_argument(
        "--bundle", type=Path, default=None, help="Sealed bundle or operations.jsonl"
    )
    memory.add_argument(
        "--context-mode",
        choices=get_args(MemoryBenchContextMode),
        default="ledger_only",
    )
    memory.add_argument("--seed", type=int, default=300)
    live = memory.add_mutually_exclusive_group()
    live.add_argument("--dry-run", action="store_true", help="Use FunctionModel (the default)")
    live.add_argument("--model", default=None, help="Opt into a live OpenRouter model")
    memory.add_argument(
        "--provider", default="particle-ai/us", help="OpenRouter provider for --model"
    )
    memory.add_argument("--input-cost-per-million", type=float, default=0.0)
    memory.add_argument("--output-cost-per-million", type=float, default=0.0)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the evaluation CLI."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "run":
        return _cmd_run(parser, args)
    if args.command == "calibrate":
        return _cmd_calibrate(parser, args)
    if args.command == "memory-bench":
        return _cmd_memory_bench(parser, args)
    parser.error(f"Unknown command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
