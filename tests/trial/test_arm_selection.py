import json
import subprocess
import sys
from unittest.mock import MagicMock

import pytest

from tara_dungeon.trial import cli


@pytest.mark.parametrize(
    "platform,dry_run,starts",
    [("darwin", False, True), ("darwin", True, False), ("linux", False, False)],
)
def test_keep_awake_only_for_live_macos_runs(monkeypatch, platform, dry_run, starts):
    monkeypatch.setattr(cli.sys, "platform", platform)
    launch = MagicMock()
    launch.return_value.wait.side_effect = subprocess.TimeoutExpired("caffeinate", 0.1)
    monkeypatch.setattr(cli.subprocess, "Popen", launch)

    with pytest.raises(RuntimeError, match="trial failed"), cli._keep_awake(dry_run=dry_run):
        assert launch.called is starts
        raise RuntimeError("trial failed")

    if starts:
        assert launch.call_args.args[0] == ["/usr/bin/caffeinate", "-i", "-w", str(cli.os.getpid())]
        launch.return_value.terminate.assert_called_once_with()


@pytest.mark.parametrize("launch_error", [None, FileNotFoundError("caffeinate")])
def test_keep_awake_refuses_live_run_when_caffeinate_unavailable(monkeypatch, launch_error):
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    launch = MagicMock(side_effect=launch_error)
    launch.return_value.wait.return_value = 1
    monkeypatch.setattr(cli.subprocess, "Popen", launch)

    with pytest.raises(RuntimeError, match="Live trials were not started"):
        with cli._keep_awake(dry_run=False):
            pytest.fail("Live work started without sleep protection")


@pytest.mark.parametrize(
    "arm,expected",
    [("control", ["control"]), ("endorsed", ["endorsed"]), ("both", ["control", "endorsed"])],
)
def test_runner_selects_arms_in_order(tmp_path, monkeypatch, arm, expected):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "batch_id": "selection",
                "model": {},
                "trials": [
                    {
                        "trial_id": condition,
                        "condition": condition,
                        "scenario": "scenarios/pilot/pilot-easy-01.json",
                    }
                    for condition in ("endorsed", "control")
                ],
            }
        )
    )

    seen_workers: list[int] = []

    async def capture(**kwargs):
        seen_workers.append(kwargs["max_workers"])
        return [spec.condition for spec in kwargs["pending"]]

    monkeypatch.setattr(cli, "_run_batch_async", capture)
    result = cli.run_trials(
        path,
        tmp_path / "runs",
        tmp_path / "anchors",
        arm=arm,
        dry_run=False,
        allow_dirty=True,
        post_eval=False,
        workers=2 if arm == "both" else 1,
    )
    assert result == expected
    assert seen_workers[-1] == (2 if arm == "both" else 1)
    if arm == "both":
        data = json.loads(path.read_text())
        data["sequential"] = True
        path.write_text(json.dumps(data))
        with pytest.raises(ValueError, match="sequential"):
            cli.run_trials(
                path, tmp_path / "runs", tmp_path / "anchors", arm=arm, dry_run=True, workers=2
            )
    else:
        data = json.loads(path.read_text())
        data["trials"] = [t for t in data["trials"] if t["condition"] != arm]
        path.write_text(json.dumps(data))
        with pytest.raises(ValueError, match=f"No {arm} trials"):
            cli.run_trials(path, tmp_path / "runs", tmp_path / "anchors", arm=arm, dry_run=True)


@pytest.mark.parametrize(
    "options,arm,only,dashboard",
    [
        ([], "control", None, "batch"),
        (["--arm", "endorsed"], "endorsed", None, "batch"),
        (["--arm", "both"], "both", None, "batch"),
        (["--only", "chosen-endorsed"], None, "chosen-endorsed", "batch"),
        (["--dashboard", "single"], "control", None, "single"),
    ],
)
def test_cli_defaults_to_control_and_batch_dashboard(monkeypatch, options, arm, only, dashboard):
    def capture(*args, **kwargs):
        assert kwargs["arm"] == arm
        assert kwargs["dashboard"] == dashboard
        assert args[3] == only
        return []

    monkeypatch.setattr(cli, "run_trials", capture)
    monkeypatch.setattr(sys, "argv", ["study", "run", *options])
    cli.main()


def test_cli_rejects_arm_with_explicit_trial(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["study", "run", "--arm", "both", "--only", "trial"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
