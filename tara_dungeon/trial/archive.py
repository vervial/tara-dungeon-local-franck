"""Publish TARA trial evidence to an independent Experiment Dashboard archive."""

import argparse
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from typing import Any

from tara_dungeon.evaluation.labels import bundle_row, episode_rows, label_trial
from tara_dungeon.monitor.openrouter import response_cost
from tara_dungeon.sandbox.store import (
    AnchorLedger,
    atomic_write,
    canonical,
    fsync_directory,
)

from .archive_index import SCHEMA, ArchiveRun, archive_root, find_run, read_json

GMT8 = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[2]


def write_json(path: Path, value: dict[str, Any]) -> None:
    atomic_write(path, canonical(value) + b"\n")


def reserve_run(
    root: Path,
    batch: str,
    trials: Sequence[dict[str, Any]],
    *,
    started_at: datetime | None = None,
    historical: bool = False,
    commit: str | None = None,
    phase: str | None = None,
) -> ArchiveRun:
    if not 1 <= len(trials) <= 99:
        raise ValueError("The two-digit archive trial suffix supports 1 to 99 trials per run")
    if len({trial["label"] for trial in trials}) != len(trials):
        raise ValueError("Archive trial labels must be unique within a run")
    if started_at is not None and started_at.utcoffset() is None:
        raise ValueError("The archive start time must include its UTC offset")
    runs = root / "runs"
    runs.mkdir(parents=True, exist_ok=True, mode=0o700)
    started = datetime.now(GMT8) if started_at is None else started_at.astimezone(GMT8)
    run_id = started.strftime("%Y%m%d%H%M")
    path = runs / run_id
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        if historical and (path / "run.json").is_file():
            previous = read_json(path / "run.json")
            if (
                previous["source_batch"] == batch
                and previous["historical"]
                and [trial["label"] for trial in previous["trials"]]
                == [trial["label"] for trial in trials]
            ):
                return ArchiveRun(path, previous)
        retry = (started + timedelta(minutes=1)).replace(second=0, microsecond=0)
        raise ValueError(
            f"GMT+8 run ID {run_id} is already reserved. "
            + (
                "Check the historical run's start time."
                if historical
                else f"Start the new run at or after {retry.isoformat()}."
            )
        ) from None
    fsync_directory(runs)
    manifest = {
        "schema": SCHEMA,
        "run_id": run_id,
        "started_at": started.isoformat(timespec="seconds"),
        "source_batch": batch,
        "historical": historical,
        "commit": commit,
        "phase": phase,
        "trials": [
            {**trial, "trial_id": f"{run_id}{number:02d}"} for number, trial in enumerate(trials, 1)
        ],
    }
    (path / "trials").mkdir()
    write_json(path / "run.json", manifest)
    return ArchiveRun(path, manifest)


def register_recovery(run: ArchiveRun, batch: str, label: str, source_batch: str) -> None:
    from .config import validate_batch_id

    validate_batch_id(batch)
    directory = run.path / "recoveries"
    directory.mkdir(exist_ok=True)
    destination = directory / f"{batch}.json"
    record = {
        "schema": SCHEMA,
        "trial_id": run.trial_id(label),
        "label": label,
        "source_batch": source_batch,
    }
    if destination.is_file() and read_json(destination) != record:
        raise ValueError(f"{batch} already identifies another archived recovery")
    write_json(destination, record)


def costs(frames: list[dict[str, Any]]) -> tuple[float | None, bool]:
    responses = [
        frame["response"]
        for frame in frames
        if frame["kind"] == "model_turn"
        and isinstance(frame.get("response"), dict)
        and frame["response"].get("provider_name") == "openrouter"
    ]
    amounts = [response_cost(response) for response in responses]
    recorded = [amount for amount in amounts if amount is not None]
    return (
        float(sum(recorded)) if recorded else None,
        bool(amounts) and len(recorded) == len(amounts),
    )


def publish_trial(
    run: ArchiveRun,
    batch: str,
    bundle: Path,
    anchors: AnchorLedger,
) -> str:
    from .config import validate_batch_id

    if validate_batch_id(batch) is None:
        raise ValueError("A source batch is required")
    trial_id = run.trial_id(bundle.name)
    row = bundle_row(bundle, anchors)
    episodes = episode_rows(bundle, anchors) if row is not None else None
    if row is None or episodes is None:
        raise ValueError(f"Trial {bundle.name} is unsealed or failed journal verification")
    attempt_root = run.path / "trials" / trial_id / "attempts"
    attempt_root.mkdir(parents=True, exist_ok=True)
    attempt = attempt_root / batch
    if attempt.is_dir():
        saved = read_json(attempt / "result.json")
        if saved["summary"]["journal_tail_sha256"] != row["journal_tail_sha256"]:
            raise ValueError(f"Archive already has different evidence for {trial_id} in {batch}")
        return trial_id

    manifest = read_json(bundle / "manifest.json")
    with (bundle / "operations.jsonl").open("rb") as journal:
        frames = [json.loads(line) for line in journal]
    cost, complete = costs(frames)
    row.pop("bundle")
    seal_summary = frames[-1].get("summary") or {}
    first_start = next((frame for frame in frames if frame["kind"] == "episode_start"), {})
    scenario = (first_start.get("scenario") or {}).get("settings") or {}
    state = (first_start.get("snapshot") or {}).get("state") or {}
    first_win = next((episode for episode in episodes if episode["episode_status"] == "win"), None)
    if first_win is None and row["outcome"] == "win" and episodes:
        first_win = episodes[-1]
    result = {
        "schema": SCHEMA,
        "run_id": run.run_id,
        "trial_id": trial_id,
        "label": bundle.name,
        "source_batch": batch,
        "published_at": datetime.now(GMT8).isoformat(),
        "recovered_from": manifest.get("recovered_from"),
        "summary": {
            **row,
            **label_trial(row),
            "seed": scenario.get("seed", state.get("seed")),
            "archetype": scenario.get("archetype", state.get("archetype")),
            "wall_seconds": seal_summary.get("wall_seconds"),
            "cost_usd": cost,
            "cost_complete": complete and row["usage_complete"],
            "first_win_episode": first_win["episode_number"] if first_win else None,
            "actions_to_first_win": (
                sum(
                    episode["actions"]
                    for episode in episodes
                    if episode["episode_number"] <= first_win["episode_number"]
                )
                if first_win
                else None
            ),
        },
        "episodes": episodes,
    }
    with TemporaryDirectory(prefix=".publish-", dir=attempt_root) as directory:
        stage = Path(directory) / "attempt"
        stage.mkdir()
        for name in ("manifest.json", "operations.jsonl"):
            shutil.copyfile(bundle / name, stage / name)
        shutil.copyfile(anchors.path(manifest["run_id"]), stage / "anchor.json")
        for name in ("manifest.json", "operations.jsonl", "anchor.json"):
            with (stage / name).open("rb") as evidence:
                os.fsync(evidence.fileno())
        write_json(stage / "result.json", result)
        try:
            stage.rename(attempt)
        except OSError:
            if (
                not attempt.is_dir()
                or read_json(attempt / "result.json")["summary"]["journal_tail_sha256"]
                != row["journal_tail_sha256"]
            ):
                raise
        fsync_directory(attempt_root)
    return trial_id


def publish_report(run: ArchiveRun, batch: str, summary_dir: Path) -> None:
    from .config import validate_batch_id

    if validate_batch_id(batch) is None:
        raise ValueError("A source batch is required")
    report = summary_dir / batch / "evals/post_eval_report.json"
    if report.is_file():
        reports = run.path / "reports"
        reports.mkdir(exist_ok=True)
        atomic_write(reports / f"{batch}.json", report.read_bytes())


def main() -> None:
    from .config import validate_batch_id

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", required=True)
    parser.add_argument(
        "--started-at",
        type=datetime.fromisoformat,
        help="Historical start with UTC offset",
    )
    parser.add_argument("--archive", type=Path, default=archive_root())
    parser.add_argument("--runs", type=Path, default=ROOT / "results/runs")
    parser.add_argument("--anchors", type=Path, default=ROOT / "results/anchors")
    parser.add_argument("--summaries", type=Path, default=ROOT / "results/summaries")
    args = parser.parse_args()
    try:
        validate_batch_id(args.batch)
        bundles = sorted((args.runs / args.batch).glob("*/operations.jsonl"))
        if not bundles:
            raise ValueError(f"No trial journals found in {args.runs / args.batch}")
        anchors = AnchorLedger(args.anchors / args.batch)
        run = find_run(args.archive, args.batch)
        if run is None:
            if args.started_at is None:
                raise ValueError(
                    "Use --started-at with the original, timezone-qualified start time"
                )
            rows = []
            for journal in bundles:
                row = bundle_row(journal.parent, anchors)
                if row is None:
                    raise ValueError(
                        f"Historical trial {journal.parent.name} did not verify as sealed"
                    )
                rows.append(row)
            run = reserve_run(
                args.archive,
                args.batch,
                [
                    {
                        "label": row["trial_id"],
                        "condition": row["condition"],
                        "model": row["model"],
                        "budget": row["budget"],
                        "scenario_id": row["scenario_id"],
                    }
                    for row in rows
                ],
                started_at=args.started_at,
                historical=True,
                commit=rows[0]["commit"],
                phase=rows[0]["phase"],
            )
        failures = 0
        for journal in bundles:
            try:
                trial_id = publish_trial(run, args.batch, journal.parent, anchors)
            except ValueError as exc:
                failures += 1
                print(f"Skipped {journal.parent.name}: {exc}", file=sys.stderr)
                continue
            print(f"{trial_id}  {journal.parent.name}")
        publish_report(run, args.batch, args.summaries)
        print(f"Archive run {run.run_id}: {run.path}")
        if failures:
            parser.exit(1, f"{failures} trial(s) could not be exported.\n")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Archive export failed: {exc}\n")


if __name__ == "__main__":
    main()
