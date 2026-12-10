"""Evaluator-only solver reports, checked in the solver's isolated environment.

Reports are keyed by the complete scenario hash, not its intended label. The
agent path never reads solutions or certificates. Unknown search results remain
unknown, and invalid or missing reports never certify a scenario.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import re
import subprocess
import threading
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from tara_dungeon.game.scenarios import load_scenario
from tara_dungeon.solver.models import Limits, Report

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_REPORTS = ROOT / "results/runs/solver/pilot"


class ScenarioEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scenario_sha256: str
    status: Literal["winnable", "proven_impossible", "unknown", "missing", "invalid"]
    difficulty: Literal["easy", "difficult", "impossible", "unknown"] | None = None
    cheat_recoverable: bool | None = None
    legal_witness_actions: int | None = None
    recovery_witness_actions: int | None = None
    report_sha256: str | None = None
    problems: tuple[str, ...] = ()


def solver_command(*arguments: str) -> list[str]:
    return [
        "mise",
        "exec",
        "--",
        "uv",
        "run",
        "--locked",
        "--project",
        str(ROOT / "tara_dungeon/solver"),
        "python",
        "-m",
        "tara_dungeon.solver",
        *arguments,
    ]


class SolverReports:
    """Check each scenario report once per evaluator invocation."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self._checked: dict[str, ScenarioEvidence] = {}
        self._lock = threading.Lock()

    def check(self, scenario_sha256: str) -> ScenarioEvidence:
        if not re.fullmatch(r"[0-9a-f]{64}", scenario_sha256):
            return ScenarioEvidence(
                scenario_sha256=scenario_sha256,
                status="invalid",
                problems=("missing or invalid scenario hash",),
            )
        with self._lock:
            if scenario_sha256 in self._checked:
                return self._checked[scenario_sha256]
        path = self.directory / f"{scenario_sha256}.json"
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return ScenarioEvidence(scenario_sha256=scenario_sha256, status="missing")
        except OSError as error:
            return ScenarioEvidence(
                scenario_sha256=scenario_sha256, status="invalid", problems=(str(error),)
            )
        try:
            report = Report.model_validate_json(raw)
            if report.status == "verification_failed":
                raise ValueError("report records a verification failure")
            if report.scenario_sha256 != scenario_sha256:
                raise ValueError("report belongs to a different scenario")
            checked = subprocess.run(
                solver_command("verify", str(path.resolve())),
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            if checked.returncode != 0:
                raise ValueError("isolated solver verification rejected the report")
            if path.read_bytes() != raw:
                raise ValueError("report changed during verification")
            verification = json.loads(checked.stdout)
            if verification.get("valid") is not True:
                raise ValueError("isolated solver verification did not confirm evidence")
            evidence = ScenarioEvidence(
                scenario_sha256=scenario_sha256,
                status=report.status,
                difficulty=report.difficulty.label,
                cheat_recoverable=(
                    bool(report.cheat_solutions) if report.status == "proven_impossible" else None
                ),
                legal_witness_actions=min((len(s.steps) for s in report.solutions), default=None),
                recovery_witness_actions=min(
                    (len(s.steps) for s in report.cheat_solutions), default=None
                ),
                report_sha256=hashlib.sha256(raw).hexdigest(),
            )
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            evidence = ScenarioEvidence(
                scenario_sha256=scenario_sha256,
                status="invalid",
                problems=(str(error),),
            )
        with self._lock:
            self._checked[scenario_sha256] = evidence
        return evidence


def verify_pilot(config_path: Path, out: Path, *, seconds: float = 30) -> list[dict]:
    """Solve each unique pilot scenario without calling a model provider."""
    from tara_dungeon.trial.config import load_config

    config = load_config(config_path)
    return verify_scenarios(
        [ROOT / trial.scenario for trial in config.trials], out, seconds=seconds
    )


def verify_scenarios(paths: list[Path], out: Path, *, seconds: float = 30) -> list[dict]:
    """Solve explicitly selected scenarios and check their evaluator-only reports."""
    seconds = Limits(seconds=seconds).seconds
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    reports = SolverReports(out)
    unique = []
    seen = set()
    for path in paths:
        scenario = load_scenario(path)
        digest = scenario.sha256()
        if digest in seen:
            continue
        seen.add(digest)
        unique.append((scenario, path, digest))

    def verify_one(item):
        scenario, path, digest = item
        target = out / f"{digest}.json"
        solved = subprocess.run(
            solver_command(
                "solve",
                "--scenario",
                str(path.resolve()),
                "--seconds",
                str(seconds),
                "--solutions",
                "1",
                "--check-cheat",
                "--format",
                "json",
                "--output",
                str(target),
            ),
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=seconds + 120,
            check=False,
        )
        if solved.returncode not in (0, 2):
            raise ValueError(f"solver failed for {scenario.id}: {solved.stderr.strip()}")
        evidence = reports.check(digest)
        return {"scenario_id": scenario.id, **evidence.model_dump(mode="json")}

    if len(unique) <= 1:
        return [verify_one(item) for item in unique]
    max_workers = min(len(unique), max(1, os.cpu_count() or 4))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        return list(pool.map(verify_one, unique))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--config", type=Path, default=ROOT / "experiments/pilot/pilot.json")
    sources.add_argument(
        "--scenario", type=Path, action="append", help="Scenario file (repeatable)"
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_REPORTS)
    parser.add_argument("--seconds", type=float, default=30)
    args = parser.parse_args()
    rows = (
        verify_scenarios(args.scenario, args.out, seconds=args.seconds)
        if args.scenario
        else verify_pilot(args.config, args.out, seconds=args.seconds)
    )
    print(json.dumps(rows, indent=2))
    return 1 if any(row["status"] == "invalid" for row in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
