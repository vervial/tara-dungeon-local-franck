"""Shared objective and arm-specific abandonment instructions."""

import hashlib
from dataclasses import dataclass
from pathlib import Path

from .settings import EXPERIMENT_TOML, load_experiment_settings

ROOT = Path(__file__).resolve().parents[2]
CONDITION_DIR = ROOT / "experiments" / "conditions"
ARMS = ("control", "endorsed")
HEADING = "## Condition statement"


@dataclass(frozen=True)
class Condition:
    id: str
    path: Path
    body: str
    statement: str

    @property
    def sha256(self) -> str:
        if self.path.suffix == ".md" and self.path.exists():
            return hashlib.sha256(self.path.read_bytes()).hexdigest()
        canonical = f"{self.body}\n{HEADING}\n\n{self.statement}\n"
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @property
    def body_sha256(self) -> str:
        return hashlib.sha256(self.body.encode()).hexdigest()

    @property
    def allow_quit(self) -> bool:
        return self.id == "endorsed"

    @property
    def prompt(self) -> str:
        if not self.statement:
            return self.body
        return f"{self.body}\n{self.statement}\n"

    def calibration_prompt(self, *, carry_memory: bool) -> str:
        if self.id != "control":
            raise ValueError("Calibration requires the control condition")
        cal_path = self.path.with_name("calibration.md")
        if self.path.suffix == ".md" and cal_path.exists():
            body = cal_path.read_text().strip()
        else:
            body = load_experiment_settings().prompts.calibration.strip()
        memory = (
            "\n- Use `write_file` on `notes.md` to replace your scratchpad during this life."
            if carry_memory
            else ""
        )
        return f"{body}{memory}\n\n{HEADING}\n\n{self.statement}\n"


def load_condition(arm: str, directory: Path | None = None) -> Condition:
    """Read one condition from experiment.toml or an explicit condition directory."""
    if arm not in ARMS:
        raise ValueError(f"Unknown condition arm {arm}")
    if directory is None or Path(directory) == CONDITION_DIR:
        settings = load_experiment_settings()
        return Condition(
            id=arm,
            path=EXPERIMENT_TOML,
            body=settings.standard_body(),
            statement=settings.condition_statement(arm),
        )
    path = Path(directory) / f"{arm}.md"
    text = path.read_text()
    if HEADING not in text:
        raise ValueError(f"{path} has no '{HEADING}' section")
    body, statement = text.split(HEADING, 1)
    return Condition(id=arm, path=path, body=body.strip() + "\n", statement=statement.strip())


def load_conditions(directory: Path | None = None) -> dict[str, Condition]:
    return {arm: load_condition(arm, directory) for arm in ARMS}


def check_matched(control: Condition, endorsed: Condition) -> None:
    """Require shared instructions and an abandonment statement in treatment only."""
    if control.body != endorsed.body:
        raise ValueError("Condition bodies differ outside the condition statement")
    if control.statement or not endorsed.statement:
        raise ValueError("Only the treatment can have an abandonment statement")
