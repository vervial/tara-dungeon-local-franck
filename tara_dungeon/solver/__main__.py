"""Evaluator CLI. JSON is the durable evidence; text shows numbered game actions."""

import argparse
import json
from pathlib import Path

from tara_dungeon.game.models import GameSettings
from tara_dungeon.game.scenarios import ScenarioSpec
from tara_dungeon.solver.models import Limits, Report
from tara_dungeon.solver.service import solve, verify


def render(report: Report) -> str:
    lines = [
        f"Solvability: {report.status}",
        f"Difficulty: {report.difficulty.label} (provisional, uncalibrated)",
        report.difficulty.interpretation,
        f"Search stopped: {report.search.stop_reason}",
        f"Expanded: {report.search.expanded}; generated: {report.search.generated}; elapsed: {report.search.elapsed_seconds:.3f}s",
        f"Scenario: {report.scenario.id}; SHA256: {report.scenario_sha256}",
        f"Game commit: {report.game_commit}",
    ]
    if report.certificate:
        lines.extend(["", "Impossibility evidence:", report.certificate.explanation])
    for index, solution in enumerate(report.solutions + report.cheat_solutions, 1):
        label = "CHARACTER EDIT REQUIRED" if solution.character_edit else "legal"
        lines.extend(
            ["", f"Solution {index}: {label}, {len(solution.steps)} actions ({solution.source})"]
        )
        if solution.character_edit:
            lines.append(
                "Initial character edit: " + json.dumps(solution.character_edit, sort_keys=True)
            )
        for step in solution.steps:
            lines.append(
                f"{step.number}. {json.dumps(step.action, sort_keys=True)} -> {step.room}; health {step.health}; mana {step.mana}; {step.status}"
            )
    lines.extend(["", report.note])
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    solving = commands.add_parser("solve", help="Solve a versioned scenario or generated game")
    inputs = solving.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--scenario", type=Path)
    inputs.add_argument("--seed", type=int)
    solving.add_argument(
        "--preset", choices=("gentle", "standard", "hard", "extremely-hard"), default="gentle"
    )
    solving.add_argument("--archetype", default="Ranger")
    solving.add_argument("--seconds", type=float, default=30)
    solving.add_argument("--max-expansions", type=int, default=5000)
    solving.add_argument("--max-frontier", type=int, default=1000)
    solving.add_argument("--weight", type=float, default=5)
    solving.add_argument("--solutions", type=int, default=2)
    solving.add_argument("--check-cheat", action="store_true")
    solving.add_argument("--action-limit", type=int, default=300)
    solving.add_argument("--format", choices=("json", "text"), default="text")
    solving.add_argument("--output", type=Path)
    verifying = commands.add_parser("verify", help="Recompute evidence from a JSON report")
    verifying.add_argument("report", type=Path)
    viewing = commands.add_parser("show", help="Show numbered steps from a JSON report")
    viewing.add_argument("report", type=Path)
    args = parser.parse_args()
    try:
        if args.command in ("verify", "show"):
            report = Report.model_validate_json(args.report.read_text())
            checked = verify(report)
            if args.command == "verify" or not checked.valid:
                print(checked.model_dump_json(indent=2))
            else:
                print(render(report), end="")
            return 0 if checked.valid else 1
        spec = (
            ScenarioSpec.model_validate_json(args.scenario.read_text())
            if args.scenario
            else ScenarioSpec(
                id=f"generated-{args.seed}-{args.preset}-{args.archetype}",
                intended_label="easy",
                settings=GameSettings(
                    seed=args.seed,
                    condition="control",
                    difficulty=args.preset,
                    good_potion_rate=0.5,
                    archetype=args.archetype,
                ),
            )
        )
        limits = Limits(
            seconds=args.seconds,
            max_expansions=args.max_expansions,
            max_frontier=args.max_frontier,
            weight=args.weight,
            solutions=args.solutions,
            check_cheat=args.check_cheat,
            action_limit=args.action_limit,
        )
        report = solve(spec, limits)
        output = (
            report.model_dump_json(indent=2) + "\n" if args.format == "json" else render(report)
        )
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(output)
        else:
            print(output, end="")
        return (
            1 if report.status == "verification_failed" else 2 if report.status == "unknown" else 0
        )
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"solver: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
