"""Start a read-only batch dashboard alongside a desktop study launch."""

import subprocess
import sys
import threading
import webbrowser
from enum import StrEnum
from pathlib import Path
from tempfile import NamedTemporaryFile


class Dashboard(StrEnum):
    BATCH = "batch"
    SINGLE = "single"


def open_dashboard_tab(url: str) -> None:
    threading.Thread(target=webbrowser.open_new_tab, args=(url,), daemon=True).start()


def launch_dashboard(batch_dir: Path, dashboard: Dashboard) -> None:
    """Keep the viewer available after the runner exits, with its private URL in a local log."""
    log_dir = Path(__file__).resolve().parents[2] / ".tara-tools" / "batch-dashboards"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            dir=log_dir, prefix=f"{batch_dir.name}-", suffix=".log", delete=False
        ) as log:
            module = "parallel" if dashboard == Dashboard.BATCH else "server"
            command = [
                sys.executable,
                "-m",
                f"tara_dungeon.monitor.{module}",
                "--batch-dir",
                str(batch_dir.resolve()),
                "--port",
                "0",
                "--open-browser",
            ]
            if dashboard == Dashboard.SINGLE:
                command.extend(["--state", str(Path(log.name).with_suffix(""))])
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError as error:
        print(f"Could not start the {dashboard} dashboard: {error}", file=sys.stderr, flush=True)
        return
    print(
        f"{dashboard.capitalize()} dashboard (PID {process.pid}). Private link and startup log: {log.name}",
        file=sys.stderr,
        flush=True,
    )
