"""Watch the live journals in one trial batch from a read-only localhost dashboard."""

import argparse
import json
import os
import re
import secrets
from bisect import bisect_right
from decimal import Decimal
from hashlib import sha256
from http.server import HTTPServer
from pathlib import Path
from time import monotonic, time

from tara_dungeon.monitor.launch import open_dashboard_tab
from tara_dungeon.monitor.openrouter import CreditBalance
from tara_dungeon.monitor.server import (
    Handler,
    Journal,
    episode_outcome,
    trial_options,
    writer_active,
)
from tara_dungeon.sandbox.session import ACTIVE_EPISODE_STOPPED
from tara_dungeon.trial.archive_index import archive_root, find_run

RECENT_JOURNAL_WRITE_SECONDS = 60


def map_observation(observation):
    if observation is None:
        return None
    return {
        "position": observation["position"],
        "archetype": observation["archetype"],
        "current_room": {"exits": {}},
        "map": {
            room: {
                "exits": {
                    direction: {"room": exit["room"], "locked": exit["locked"]}
                    for direction, exit in detail["exits"].items()
                }
            }
            for room, detail in observation["map"].items()
        },
    }


def trial_order(path):
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part)
        for part in re.split(r"(\d+)", path.parent.name)
    )


def recorded_turns(path, turns, after):
    start = bisect_right(turns, after, key=lambda turn: turn["seq"])
    selected = turns[start : start + 30]
    if not selected:
        return []
    with path.open("rb") as source:
        result = []
        for turn in selected:
            source.seek(turn["offset"])
            raw = source.readline().removesuffix(b"\n")
            if sha256(raw).hexdigest() != turn["sha256"]:
                raise ValueError("Indexed response changed")
            frame = json.loads(raw)
            result.append(
                {
                    "seq": turn["seq"],
                    "episode_id": turn["episode_id"],
                    "elapsed_seconds": turn["elapsed_seconds"],
                    "reasoning": frame.get("reasoning", []),
                }
            )
    return result


def batch_view(
    batch: Path,
    journals: dict[Path, Journal],
    numbers: dict[str, int],
    selected: str | None = None,
    after: int = -1,
    *,
    archive_trial_ids: dict[str, str] | None = None,
):
    trials = []
    detail = None
    sources = []
    for path in sorted(batch.glob("*/operations.jsonl"), key=trial_order):
        if path.is_symlink() or path.parent.is_symlink():
            continue
        trial_id = path.parent.name
        number = numbers.setdefault(trial_id, len(numbers) + 1)
        if path not in journals:
            journals[path] = Journal(record_trial_turns=True)
        sources.append((path, trial_id, number))

    # Bound cold reads so a large existing batch can render before all of its
    # journals are indexed. Prefer the selected trial, then advance the least-read.
    deadline = monotonic() + 0.45
    failed = set()
    for path, trial_id, _ in sorted(
        sources, key=lambda entry: (entry[1] != selected, journals[entry[0]].offset)
    ):
        if monotonic() >= deadline:
            break
        try:
            journals[path].update(path, max_bytes=2 * 1024 * 1024)
        except (OSError, ValueError, KeyError, TypeError):
            failed.add(path)

    for path, trial_id, number in sources:
        journal = journals[path]
        trial = {
            "id": trial_id,
            "number": number,
            "episode": None,
            "status": "WIP",
            "applied_character_edit": journal.applied_character_edit,
            "stopped_episode": journal.stopped_episode
            or (journal.trial_result or {}).get("stop_reason") == ACTIVE_EPISODE_STOPPED,
        }
        archive_trial_id = archive_trial_ids.get(trial_id) if archive_trial_ids else None
        if archive_trial_id is not None:
            trial["archive_trial_id"] = archive_trial_id
        if path in failed:
            trials.append((number, trial | {"status": "Issue", "unavailable": True}))
            continue
        try:
            options = trial_options(path)
            budget = options["budget"]
            trial["episode_limit"] = budget.get("episodes") if isinstance(budget, dict) else None
            trial["reasoning_effort"] = options["model"]["reasoning_effort"]
            records = journal.episodes
            trial["loading"] = journal.reading or (journal.offset == 0 and path.stat().st_size > 0)
            current_id = journal.current_id
            if current_id is not None:
                record = records[current_id]
                _, _, episode_number = current_id.rpartition("-e")
                episode = int(episode_number) if episode_number.isdecimal() else len(records)
                result = journal.trial_result or {}
                _, outcome, _ = episode_outcome(record, journal.trial_result)
                stop_reason = result.get("stop_reason")
                wall_seconds = result.get("wall_seconds")
                time_limit = budget.get("seconds") if isinstance(budget, dict) else None
                # Older runners can report an active final episode as episode_limit.
                stopped_at_time_limit = stop_reason == "seconds" or (
                    stop_reason == "episode_limit" and record["summary"].get("status") == "active"
                )
                if (
                    time_limit == 3 * 60 * 60
                    and result.get("outcome") == "timeout"
                    and isinstance(wall_seconds, (int, float))
                    and wall_seconds >= time_limit
                    and stopped_at_time_limit
                ):
                    outcome = "3h limit"
                elif (
                    outcome in ("Death", "Issue", "Stopped") and stop_reason == "episode_limit"
                ) or (
                    outcome == "Death"
                    and stop_reason == "death"
                    and episode == trial["episode_limit"]
                ):
                    outcome = "Lost"
                elif outcome in ("In progress", "Death"):
                    # An episode can end in death while the trial is still running.
                    # A live journal can keep growing even if its writer lock is unavailable.
                    recently_updated = time() - path.stat().st_mtime < RECENT_JOURNAL_WRITE_SECONDS
                    outcome = (
                        "WIP"
                        if journal.trial_result is None
                        and (trial["loading"] or writer_active(path) or recently_updated)
                        else "Issue"
                    )
                trial.update(
                    episode=episode,
                    status=outcome,
                    observation=map_observation(record["observation"]),
                    prior_visited=record["prior_visited"],
                )
            if trial_id == selected:
                if archive_trial_id is not None:
                    options["archive_trial_id"] = archive_trial_id
                detail = {
                    "id": trial_id,
                    "options": options,
                    "turns": recorded_turns(path, journal.trial_turns or [], after),
                }
        except (OSError, ValueError, KeyError, TypeError):
            # A single unavailable journal must not interrupt the rest of the batch.
            trial.update(status="Issue", unavailable=True)
            if trial_id == selected:
                detail = {"id": trial_id, "options": {}, "turns": []}
        trials.append((number, trial))
    incomplete = any(trial.get("loading") or trial.get("unavailable") for _, trial in trials)
    timed_episodes = sum(journals[path].timed_episodes for path, _, _ in sources)
    completed_episodes = sum(journals[path].completed_episodes for path, _, _ in sources)
    total_episode_seconds = sum(journals[path].total_episode_seconds for path, _, _ in sources)
    return {
        "batch_id": batch.name,
        "trials": [trial for _, trial in sorted(trials, key=lambda entry: entry[0])],
        "selected": detail,
        "episode_timing": {
            "average_seconds": total_episode_seconds / timed_episodes if timed_episodes else None,
            "incomplete": incomplete or timed_episodes < completed_episodes,
        },
        "openrouter": {
            "spent": float(
                sum((journals[path].openrouter_spent for path, _, _ in sources), Decimal(0))
            ),
            "priced": sum(journals[path].openrouter_priced for path, _, _ in sources),
            "unpriced": sum(journals[path].openrouter_unpriced for path, _, _ in sources),
            "incomplete": incomplete,
        },
    }


class ParallelHandler(Handler):
    index_page = "parallel.html"
    monitor_assets = {"parallel.js", "parallel.css", "portraits.js"}
    session_cookie = "tara_parallel_monitor"
    batch_dir: Path
    numbers: dict
    balance: CreditBalance
    archive_trial_ids: dict[str, str]

    def read_view(self, query):
        selected = query.get("trial", [None])[0]
        after = int(query.get("after", ["-1"])[0])
        data = batch_view(
            self.batch_dir,
            self.journals,
            self.numbers,
            selected,
            after,
            archive_trial_ids=self.archive_trial_ids,
        )
        data["openrouter"].update(self.balance.read())
        return data


def make_parallel_server(
    batch_dir: Path, token: str, port: int = 0, *, management_key: str | None = None
):
    if not token:
        raise ValueError("Monitor authentication token is required")

    class ConfiguredHandler(ParallelHandler):
        pass

    ConfiguredHandler.batch_dir = batch_dir.resolve()
    try:
        archive = find_run(archive_root(), ConfiguredHandler.batch_dir.name)
        ConfiguredHandler.archive_trial_ids = (
            {trial["label"]: trial["trial_id"] for trial in archive.manifest["trials"]}
            if archive is not None
            else {}
        )
    except (OSError, ValueError, KeyError, TypeError):
        ConfiguredHandler.archive_trial_ids = {}
    ConfiguredHandler.token = token
    ConfiguredHandler.journals = {}
    ConfiguredHandler.numbers = {}
    ConfiguredHandler.balance = CreditBalance(management_key)
    return HTTPServer(("127.0.0.1", port), ConfiguredHandler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-dir", type=Path, required=True, help="Batch under results/runs/")
    parser.add_argument("--port", type=int, default=0, help="Default: an available localhost port")
    parser.add_argument("--open-browser", action="store_true", help="Open the batch dashboard")
    args = parser.parse_args()
    token = secrets.token_urlsafe(32)
    with make_parallel_server(
        args.batch_dir, token, args.port, management_key=os.getenv("OPENROUTER_MANAGEMENT_API_KEY")
    ) as server:
        url = f"http://127.0.0.1:{server.server_address[1]}/#{token}"
        print(f"Private monitor: {url}", flush=True)
        if args.open_browser:
            open_dashboard_tab(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
