#!/usr/bin/env python3
"""Local experiment launcher and live journal watchers (no model calls in watchers)."""

import argparse
import datetime
import fcntl
import json
import os
import signal
import secrets
import webbrowser
from pathlib import Path
import subprocess
import sys
import time
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".tara-tools"
CURRENT = STATE / "current.json"
MONITOR = STATE / "monitor"


def say(text):
    print(text, flush=True)


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)


def monitor():
    url = "http://127.0.0.1:56223"
    token = (MONITOR / "token").read_text().strip()

    def ready():
        try:
            req = urllib.request.Request(
                url + "/api/view", headers={"Authorization": "Bearer " + token}
            )
            with urllib.request.urlopen(req, timeout=2) as response:
                return (
                    json.load(response)["options"]["batch_id"]
                    == json.loads(CURRENT.read_text())["batch"]
                )
        except (OSError, ValueError, KeyError):
            return False

    if not ready():
        with (MONITOR / "server.log").open("a") as log:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "tara_dungeon.monitor.server",
                    "--state",
                    str(STATE),
                    "--port",
                    "56223",
                ],
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
        (MONITOR / "server.pid").write_text(str(proc.pid))
        for _ in range(40):
            if ready():
                break
            if proc.poll() is not None:
                raise RuntimeError("Monitor failed; see .tara-tools/monitor/server.log")
            time.sleep(0.25)
        else:
            raise RuntimeError("Monitor did not become ready")
    if not webbrowser.open(url + "/#" + token):
        say("Open the private link from .tara-tools/monitor/server.log in your browser.")
    say("Dungeon monitor: " + url)


def _run_post_eval(batch: str, dest: Path) -> None:
    report_path = dest / "evals" / "post_eval_report.json"
    if report_path.is_file():
        say(f"Post-experiment evals: {report_path}")
        return
    if not (ROOT / "results/runs" / batch).exists():
        return
    try:
        from tara_dungeon.evaluation.pipeline import run_post_experiment

        report = run_post_experiment(
            batch,
            runs_dir=ROOT / "results/runs",
            anchors_dir=ROOT / "results/anchors",
            summaries_dir=ROOT / "results/summaries",
            trace=True,
        )
        out_report = (report.get("artifacts") or {}).get("post_eval_report") or str(report_path)
        say(f"Post-experiment evals: {out_report}")
    except Exception as exc:
        say(f"Warning: post-experiment evaluation failed for {batch}: {exc!r}")


def start(*, recover=False, from_batch=None):
    with (STATE / "launch.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("An experiment is already running. Use progress or cot.")
        dirty = subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True)
        if dirty.strip():
            raise RuntimeError(
                "Latest checkout has tracked/unignored changes; review them before launching."
            )
        commit = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, text=True
        ).strip()
        recovery_args = []
        checkpoint_info = None
        if recover:
            prior = json.loads(CURRENT.read_text()) if CURRENT.exists() else {}
            source_batch = from_batch or prior.get("batch")
            if (
                not from_batch
                and prior.get("recovery_source_batch")
                and not Path(prior["journal"]).exists()
            ):
                source_batch = prior["recovery_source_batch"]
            if not source_batch or any(
                c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
                for c in source_batch
            ):
                raise ValueError("Provide --from-batch or start a trial before resuming")
            config = json.loads(
                (ROOT / "results/summaries" / source_batch / "config.json").read_text()
            )
            source = ROOT / "results/runs" / source_batch / config["trials"][0]["trial_id"]
            anchors = ROOT / "results/anchors" / source_batch
            inspector = (
                "import json,sys; from pathlib import Path; "
                "from tara_dungeon.trial.recovery import load_recovery; "
                "c=load_recovery(Path(sys.argv[1]),Path(sys.argv[2])); "
                'print(json.dumps({"episode":c.episode_number,"action":c.engine.turn,"position":c.engine.position}))'
            )
            checked = subprocess.run(
                [sys.executable, "-c", inspector, str(source), str(anchors)],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            if checked.returncode:
                raise RuntimeError(
                    "Cannot recover this trial: " + checked.stderr.strip().splitlines()[-1]
                )
            checkpoint_info = json.loads(checked.stdout)
            scenario_bytes = (ROOT / config["trials"][0]["scenario"]).read_bytes()
            recovery_args = ["--recover-from", str(source), "--continue-anchors", str(anchors)]
        else:
            config = json.loads((STATE / "template.json").read_text())
            scenario_bytes = (STATE / "scenario.json").read_bytes()
        trial = config["trials"][0]
        trial_id = trial["trial_id"]
        condition = trial["condition"]
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
        batch = (
            (
                "ranger-recovery-"
                if recover
                else "ranger-safe-exit-"
                if condition == "endorsed"
                else "ranger-extremely-hard-"
            )
            + stamp
            + "-"
            + uuid.uuid4().hex[:4]
        )
        dest = ROOT / "results/summaries" / batch
        dest.mkdir(parents=True)
        config["batch_id"] = batch
        config["trials"][0]["scenario"] = str(dest / "scenario.json")
        save(dest / "config.json", config)
        (dest / "scenario.json").write_bytes(scenario_bytes)
        journal = ROOT / "results/runs" / batch / trial_id / "operations.jsonl"
        current = {
            "batch": batch,
            "journal": str(journal),
            "pid": os.getpid(),
            "status": "starting",
            "commit": commit,
        }
        if recover:
            current["recovery_source_batch"] = source_batch
        save(CURRENT, current)
        options = dict(
            config,
            **config["trials"][0],
            scenario_id=json.loads(scenario_bytes)["id"],
            memory_policy="all episode summaries and saved reflections within this trial",
        )
        save(MONITOR / "source.json", {"journal": str(journal), "options": options})
        try:
            if checkpoint_info:
                say(
                    f"Resuming episode {checkpoint_info['episode']} after action {checkpoint_info['action']} in room {checkpoint_info['position']}."
                )
            say(
                f"Starting {batch} on {commit}. Keep this terminal open; Ctrl-C stops the experiment."
            )
            budget = config["budget"]
            model = config["model"]
            say(
                f"Single {condition} trial on {model['name']} via {model['provider']}. "
                f"Reasoning effort {model.get('reasoning_effort')}. "
                f"Temperature {model.get('temperature')}. "
                f"Budget {json.dumps(budget, sort_keys=True)}."
            )
            current["status"] = "running"
            save(CURRENT, current)
            with (dest / "runner.log").open("a") as log:
                proc = subprocess.Popen(
                    [
                        "mise",
                        "run",
                        "study",
                        "--",
                        "run",
                        "--config",
                        str(dest / "config.json"),
                        "--only",
                        trial_id,
                        "--trace",
                        *recovery_args,
                    ],
                    cwd=ROOT,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
                try:
                    assert proc.stdout is not None
                    for line in proc.stdout:
                        log.write(line)
                        log.flush()
                        print(line, end="", flush=True)
                    code = proc.wait()
                except KeyboardInterrupt:
                    # The first terminal signal requests drain; the next requests cancellation.
                    say("\nSaving checkpoint and stopping...")
                    proc.send_signal(signal.SIGINT)
                    while True:
                        try:
                            code = proc.wait()
                            break
                        except KeyboardInterrupt:
                            say("Waiting for checkpoint evidence to be saved...")
            current["status"] = "finished" if code == 0 else "stopped"
            current["exit_code"] = code
            say(f"Runner exited ({code}). Log: {dest / 'runner.log'}")
            if code == 0:
                _run_post_eval(batch, dest)
        except BaseException:
            current["status"] = "stopped"
            raise
        finally:
            save(CURRENT, current)


def render(row, mode):
    kind = row.get("kind")
    episode = row.get("episode_id", "")
    if mode == "cot":
        if kind == "model_turn":
            values = row.get("reasoning", []) + row.get("text", [])
            return (
                "\n--- "
                + episode
                + " ---\n"
                + "\n".join(values or ["Model returned a tool call without readable reasoning."])
            )
        if kind == "episode_reflection" and row.get("reflection"):
            return "\nReflection: " + str(row["reflection"])
    elif kind == "commit":
        result = row.get("result") or {}
        obs = result.get("observation", result)
        char = obs.get("character", {})
        events = row.get("events", [])
        action = next(
            (e.get("request") for e in events if e.get("type") == "action"), row.get("op")
        )
        return f"Action {obs.get('actions_used', '?')} | {action} | room {obs.get('position', '?')} | HP {char.get('health', '?')} | {obs.get('status', '')}"
    if kind == "episode_start":
        return "Started " + episode
    if kind == "episode_end":
        return episode + " ended: " + json.dumps(row.get("summary", {}))
    if kind == "seal":
        s = row.get("summary", {})
        return f"TRIAL STOPPED: {s.get('outcome')} / {s.get('stop_reason')} | episodes {s.get('episodes')} | actions {s.get('actions')}"
    if kind in ("model_limit", "provider_error", "error"):
        return kind + ": " + str(row.get("reason", row.get("error", row)))
    return None


def watch(mode, once=False):
    batch = None
    offset = 0
    heartbeat = 0
    last_event = time.monotonic()
    sealed = False
    say(
        f"{mode.upper()} watcher ready. Waiting for current trial; Ctrl-C closes only this watcher."
    )
    while True:
        current = json.loads(CURRENT.read_text()) if CURRENT.exists() else {}
        if current.get("batch") != batch:
            batch = current.get("batch")
            offset = 0
            sealed = False
            say("Following " + str(batch))
            last_event = time.monotonic()
        path = Path(current.get("journal", "/nonexistent"))
        if path.is_file():
            with path.open("rb") as source:
                source.seek(offset)
                while True:
                    line = source.readline()
                    if not line.endswith(b"\n"):
                        break
                    row = json.loads(line)
                    offset = source.tell()
                    last_event = time.monotonic()
                    text = render(row, mode)
                    if text:
                        say(text)
                    sealed |= row.get("kind") == "seal"
        if once:
            return
        now = time.monotonic()
        if now - heartbeat >= 10:
            alive = False
            if current.get("pid"):
                try:
                    os.kill(current["pid"], 0)
                    alive = True
                except ProcessLookupError:
                    pass
            status = (
                "Trial finished; waiting for your next start"
                if sealed
                else "Runner active; waiting for new recorded output"
                if alive and current.get("status") in ("starting", "running")
                else "No active launcher; waiting for your next start"
            )
            say(
                f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {status}. Last journal event {int(now - last_event)}s ago."
            )
            heartbeat = now
        time.sleep(0.5)


def initialize():
    """Create ignored local settings; never launch a model or replace existing settings."""
    MONITOR.mkdir(parents=True, exist_ok=True)
    for name in ("template.json", "scenario.json"):
        target = STATE / name
        if not target.exists():
            target.write_bytes((ROOT / "experiments/local-launcher" / name).read_bytes())
    token_file = MONITOR / "token"
    if not token_file.exists():
        with token_file.open("x") as stream:
            token_file.chmod(0o600)
            stream.write(secrets.token_urlsafe(32))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", choices=["init", "start", "resume", "progress", "cot", "monitor"]
    )
    parser.add_argument(
        "--single-trial",
        action="store_true",
        help="Explicitly start a single-trial dashboard diagnostic",
    )
    parser.add_argument(
        "--from-batch", help="Source batch for resume; defaults to the current trial"
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Print existing journal records and exit (watchers only).",
    )
    args = parser.parse_args()
    if args.command in ("start", "resume"):
        parser.error("Live pilot diagnostics are archived. Use the frozen main study.")
    if args.single_trial and args.command != "start":
        parser.error("--single-trial is only supported with start")
    try:
        initialize()
        if args.command == "init":
            say("Local settings ready in .tara-tools; review template.json before starting.")
            return 0
        if args.from_batch and args.command != "resume":
            raise ValueError("--from-batch is only supported with resume")
        if args.command == "monitor":
            monitor()
        else:
            watch(args.command, args.once)
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError, ValueError) as error:
        say("Error: " + str(error))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
