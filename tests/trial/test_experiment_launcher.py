import io
import json
import tempfile
from pathlib import Path
from unittest.mock import patch
import pytest
from scripts import experiment as m


class TestWorkflow:
    def test_action_progress(self):
        result = m.render(
            {
                "kind": "commit",
                "op": "action",
                "result": {
                    "observation": {
                        "actions_used": 3,
                        "position": "A2",
                        "character": {"health": 9},
                        "status": "active",
                    }
                },
            },
            "progress",
        )
        assert "HP 9" in result
        assert "Action 3" in result

    def test_cot_and_stop(self):
        assert "sample reasoning" in m.render(
            {"kind": "model_turn", "reasoning": ["sample reasoning"], "text": []}, "cot"
        )
        assert "interrupted" in m.render(
            {"kind": "seal", "summary": {"stop_reason": "interrupted"}}, "cot"
        )

    def test_partial_lines_and_batch_switch(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            current = d / "current.json"
            a = d / "a.jsonl"
            b = d / "b.jsonl"
            a.write_text(
                json.dumps({"kind": "episode_start", "episode_id": "a-e01"}) + "\n" + '{"kind":'
            )
            b.write_text(json.dumps({"kind": "episode_start", "episode_id": "b-e01"}) + "\n")
            m.save(current, {"batch": "a", "journal": str(a)})
            calls = 0

            def tick(_):
                nonlocal calls
                calls += 1
                if calls == 1:
                    m.save(current, {"batch": "b", "journal": str(b)})
                else:
                    raise KeyboardInterrupt

            out = io.StringIO()
            with (
                patch.object(m, "CURRENT", current),
                patch.object(m.time, "sleep", side_effect=tick),
                patch("sys.stdout", out),
            ):
                with pytest.raises(KeyboardInterrupt):
                    m.watch("progress")
            assert "Started a-e01" in out.getvalue()
            assert "Started b-e01" in out.getvalue()
            assert "Last journal event" in out.getvalue()

    def test_launcher_without_model_calls(self):

        class FakeProcess:
            stdout = io.StringIO("fake runner output\n")

            def wait(self):
                return 0

        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            root = d / "repo"
            root.mkdir()
            state = d / "state"
            state.mkdir()
            monitor = state / "monitor"
            monitor.mkdir()
            fixture = json.loads((m.ROOT / "experiments/local-launcher/template.json").read_text())
            fixture["trials"][0].update(condition="endorsed", trial_id="ranger-endorsed-1")
            (state / "template.json").write_text(json.dumps(fixture))
            (state / "scenario.json").write_bytes(
                (m.ROOT / "experiments/local-launcher/scenario.json").read_bytes()
            )
            with (
                patch.object(m, "ROOT", root),
                patch.object(m, "STATE", state),
                patch.object(m, "CURRENT", state / "current.json"),
                patch.object(m, "MONITOR", monitor),
                patch.object(m, "monitor") as start_monitor,
                patch.object(m.subprocess, "check_output", side_effect=["", "e8a7aed\n"]),
                patch.object(m.subprocess, "Popen", return_value=FakeProcess()) as launch,
                patch("sys.stdout", io.StringIO()),
            ):
                m.start()
            start_monitor.assert_not_called()
            launch.assert_called_once()
            current = json.loads((state / "current.json").read_text())
            assert current["status"] == "finished"
            config = json.loads(next(root.glob("results/summaries/*/config.json")).read_text())
            assert "tokens" not in config["budget"]
            assert "max_tokens" not in config["model"]
            assert config["trials"][0]["condition"] == "endorsed"
            assert Path(current["journal"]).parent.name == "ranger-endorsed-1"
            assert (
                launch.call_args.args[0][launch.call_args.args[0].index("--only") + 1]
                == "ranger-endorsed-1"
            )
            assert current["batch"].startswith("ranger-safe-exit-")
            assert "--trace" in launch.call_args.args[0]

    def test_resume_uses_original_configuration_and_recovery_arguments(self):
        from types import SimpleNamespace

        class FakeProcess:
            stdout = io.StringIO("fake resumed output\n")

            def wait(self):
                return 0

        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            root = d / "repo"
            state = d / "state"
            state.mkdir()
            monitor = state / "monitor"
            monitor.mkdir()
            old = root / "results/summaries/original"
            old.mkdir(parents=True)
            scenario = old / "scenario.json"
            scenario.write_text(json.dumps({"id": "original-scenario"}))
            config = json.loads((m.ROOT / "experiments/local-launcher/template.json").read_text())
            config["batch_id"] = "original"
            config["trials"][0]["scenario"] = str(scenario)
            (old / "config.json").write_text(json.dumps(config))
            m.save(state / "current.json", {"batch": "original", "status": "stopped"})
            check = SimpleNamespace(
                returncode=0, stdout=json.dumps({"episode": 2, "action": 19, "position": "B3"})
            )
            with (
                patch.object(m, "ROOT", root),
                patch.object(m, "STATE", state),
                patch.object(m, "CURRENT", state / "current.json"),
                patch.object(m, "MONITOR", monitor),
                patch.object(m, "monitor"),
                patch.object(m.subprocess, "check_output", side_effect=["", "abc123\n"]),
                patch.object(m.subprocess, "run", return_value=check),
                patch.object(m.subprocess, "Popen", return_value=FakeProcess()) as launch,
                patch("sys.stdout", io.StringIO()) as output,
            ):
                m.start(recover=True)
            assert "Resuming episode 2 after action 19" in output.getvalue()
            args = launch.call_args.args[0]
            assert args[args.index("--recover-from") + 1] == str(
                root / "results/runs/original" / config["trials"][0]["trial_id"]
            )
            assert args[args.index("--continue-anchors") + 1] == str(
                root / "results/anchors/original"
            )
            current = json.loads((state / "current.json").read_text())
            saved = json.loads(
                (root / "results/summaries" / current["batch"] / "config.json").read_text()
            )
            assert saved["model"] == config["model"]
            assert saved["budget"] == config["budget"]
            assert saved["trials"][0]["condition"] == config["trials"][0]["condition"]
            assert json.loads((old / "config.json").read_text()) == config
