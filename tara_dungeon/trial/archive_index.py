"""Resolve the stable trial identities shared by live and experiment dashboards."""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA = "tara.experiment-archive.v1"


def archive_root() -> Path:
    default = Path.home() / ".local/share/tara-experiments"
    return Path(os.environ.get("TARA_EXPERIMENT_ARCHIVE", str(default))).expanduser().resolve()


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_bytes())


@dataclass(frozen=True)
class ArchiveRun:
    path: Path
    manifest: dict[str, Any]

    @property
    def run_id(self) -> str:
        return self.manifest["run_id"]

    def trial_id(self, label: str) -> str:
        for trial in self.manifest["trials"]:
            if trial["label"] == label:
                return trial["trial_id"]
        raise ValueError(f"{label} is absent from archive run {self.run_id}")


def find_run(root: Path, batch: str, label: str | None = None) -> ArchiveRun | None:
    from .config import validate_batch_id

    validate_batch_id(batch)
    matches = []
    for path in (root / "runs").glob("*/run.json"):
        manifest = read_json(path)
        if manifest.get("schema") != SCHEMA:
            continue
        run = ArchiveRun(path.parent, manifest)
        recovery = run.path / "recoveries" / f"{batch}.json"
        if manifest["source_batch"] == batch:
            matches.append(run)
        elif recovery.is_file() and (label is None or read_json(recovery)["label"] == label):
            matches.append(run)
    if len(matches) > 1:
        raise ValueError(f"Archive contains multiple runs for source batch {batch!r}")
    return next(iter(matches), None)
