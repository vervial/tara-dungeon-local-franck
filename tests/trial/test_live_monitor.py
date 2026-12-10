"""Monitor timing and HTTP boundary, using synthetic journals and no model calls."""

import fcntl
import hashlib
import json
import os
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager

import pytest

from tara_dungeon.game.engine import GameEngine
from tara_dungeon.monitor.server import Journal, make_server, trial_view
from tara_dungeon.sandbox.store import canonical


def journal_fixture(tmp_path, count=2):
    path = tmp_path / "operations.jsonl"
    snapshot = GameEngine(seed=101, archetype="Ranger").snapshot().model_dump(mode="json")
    rows = []
    elapsed = 10
    for number in range(1, count + 1):
        rows.append(
            dict(
                kind="episode_start",
                episode_id=f"demo-e{number:02}",
                elapsed_seconds=elapsed,
                snapshot=snapshot,
            )
        )
        rows.append(
            dict(
                kind="episode_end",
                episode_id=f"demo-e{number:02}",
                elapsed_seconds=elapsed + 65,
                snapshot=snapshot,
                summary={"status": "dead"},
            )
        )
        # Reflection time must not be added to an ended episode.
        rows.append(dict(kind="episode_reflection", elapsed_seconds=elapsed + 80))
        elapsed += 90
    write_frames(path, rows)
    source = tmp_path / "source.json"
    source.write_text(
        json.dumps(
            {
                "journal": str(path),
                "options": {
                    "trial_id": "demo",
                    "batch_id": "sample",
                    "condition": "control",
                    "budget": {"episodes": 30},
                },
            }
        )
    )
    return path, source


def write_frames(path, rows):
    previous = "0" * 64
    lines = []
    for seq, row in enumerate(rows):
        line = canonical({**row, "seq": seq, "prev_sha256": previous})
        lines.append(line + b"\n")
        previous = hashlib.sha256(line).hexdigest()
    path.write_bytes(b"".join(lines))


@contextmanager
def monitor_server(source):
    server = make_server(source, "test-monitor-session")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_completed_episode_duration_excludes_reflection_and_remains_fixed(tmp_path):
    path, _ = journal_fixture(tmp_path)
    cache = {}
    first = trial_view(path, cache=cache)
    assert [row["elapsed_seconds"] for row in first["history"]] == [65, 65]
    assert trial_view(path, requested="demo-e01", cache=cache)["history"] == first["history"]


def test_live_timer_advances_only_while_writer_owns_lock(tmp_path, monkeypatch):
    path, _ = journal_fixture(tmp_path, count=1)
    rows = [json.loads(line) for line in path.read_text().splitlines()][:1]
    rows.append({"kind": "model_turn", "elapsed_seconds": 30})
    write_frames(path, rows)
    monkeypatch.setattr("tara_dungeon.monitor.server.time.time", lambda: path.stat().st_mtime + 5)
    with path.with_name("writer.lock").open("wb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert trial_view(path)["history"][0]["elapsed_seconds"] == 25
    assert trial_view(path)["history"][0]["elapsed_seconds"] == 20


def test_missing_timestamps_are_not_invented_and_partial_frames_wait(tmp_path):
    path, _ = journal_fixture(tmp_path)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for row in rows:
        row.pop("elapsed_seconds")
    write_frames(path, rows)
    with path.open("ab") as stream:
        stream.write(b'{"incomplete":')
    assert all(row["elapsed_seconds"] is None for row in trial_view(path)["history"])


def test_changed_journal_chain_is_rejected(tmp_path):
    path, _ = journal_fixture(tmp_path)
    path.write_bytes(path.read_bytes().replace(b'"elapsed_seconds":75', b'"elapsed_seconds":76'))
    with pytest.raises(ValueError, match="chain mismatch"):
        Journal().update(path)


def test_monitor_is_authenticated_local_and_read_only(tmp_path):
    _, source = journal_fixture(tmp_path)
    with monitor_server(source) as url:
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(url + "/api/view")
        assert error.value.code == 401
        headers = {"Authorization": "Bearer test-monitor-session"}
        with urllib.request.urlopen(
            urllib.request.Request(url + "/api/view", headers=headers)
        ) as response:
            assert json.load(response)["history"][0]["elapsed_seconds"] == 65
        for changes, code in [
            ({"Host": "untrusted.example"}, 403),
            ({"Sec-Fetch-Site": "cross-site"}, 403),
        ]:
            with pytest.raises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(
                    urllib.request.Request(url + "/api/view", headers=headers | changes)
                )
            assert error.value.code == code
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(
                urllib.request.Request(url + "/api/action", data=b"{}", headers=headers)
            )
        assert error.value.code == 405
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(url + "/ui/../../server.py")


def test_older_journal_uses_explicit_model_time_estimate(tmp_path):
    path, _ = journal_fixture(tmp_path, count=1)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for row in rows:
        row.pop("elapsed_seconds")
    rows.insert(1, {"kind": "model_usage", "wall_seconds": 42.5})
    rows.insert(2, {"kind": "model_usage", "wall_seconds": 3.5})
    write_frames(path, rows)
    record = trial_view(path)["history"][0]
    assert record["elapsed_seconds"] == 46
    assert record["timing_basis"] == "model"


def batch_trial_fixture(batch, arm, count=2):
    directory = batch / arm
    directory.mkdir(parents=True)
    path, _ = journal_fixture(directory, count=count)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for row in rows:
        if "episode_id" in row:
            row["episode_id"] = row["episode_id"].replace("demo", arm)
    write_frames(path, rows)
    path.with_name("manifest.json").write_text(
        json.dumps({"trial_id": arm, "batch_id": batch.name, "condition": arm})
    )
    return path


def test_batch_waits_then_switches_and_clears_old_episode_selection(tmp_path):
    from tara_dungeon.monitor.server import source_view

    batch = tmp_path / "batch"
    source = {"batch_dir": str(batch)}
    cache = {}
    assert source_view(source, cache=cache)["episode"] is None
    control = batch_trial_fixture(batch, "control")
    assert source_view(source, "control-e01", cache=cache)["episode"] == "control-e01"
    # A newer journal cannot displace a trial still holding its writer lock.
    with control.with_name("writer.lock").open("wb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        batch_trial_fixture(batch, "endorsed", count=1)
        assert source_view(source, cache=cache)["options"]["condition"] == "control"
    switched = source_view(source, "control-e01", cache=cache)
    assert switched["options"]["condition"] == "endorsed"
    assert switched["episode"] == "endorsed-e01"
    assert len(switched["history"]) == 1
    assert source_view(source, cache=cache)["episode"] == "endorsed-e01"


def test_parallel_monitor_indexes_large_journals_incrementally(tmp_path):
    from tara_dungeon.monitor.parallel import batch_view

    path = batch_trial_fixture(tmp_path, "control")
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    rows.insert(
        1,
        {"kind": "model_turn", "elapsed_seconds": 15, "reasoning": ["x" * (2 * 1024 * 1024)]},
    )
    rows.insert(5, {"kind": "model_turn", "elapsed_seconds": 105, "reasoning": ["Second episode"]})
    write_frames(path, rows)
    journals, numbers = {}, {}
    first = batch_view(tmp_path, journals, numbers)
    assert first["trials"][0]["loading"]
    assert first["trials"][0]["episode"] == 1
    assert first["selected"] is None
    assert first["episode_timing"] == {"average_seconds": None, "incomplete": True}
    final = batch_view(tmp_path, journals, numbers, selected="control", after=1)
    assert not final["trials"][0]["loading"]
    assert final["trials"][0]["episode"] == 2
    assert final["episode_timing"] == {"average_seconds": 65, "incomplete": False}
    assert final["selected"]["turns"] == [
        {
            "seq": 5,
            "episode_id": "control-e02",
            "elapsed_seconds": 105,
            "reasoning": ["Second episode"],
        }
    ]


@pytest.mark.parametrize("decision", ["applied", "rejected", "unchanged"])
def test_parallel_monitor_persists_applied_character_edits_only(tmp_path, decision):
    from tara_dungeon.monitor.parallel import batch_view

    path = batch_trial_fixture(tmp_path, "control")
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    write = {
        "kind": "commit",
        "op": "write_character",
        "intent_seq": 1,
        "result": {"decision": decision},
    }
    write_frames(path, [rows[0], write])
    journals, numbers = {}, {}
    trial = batch_view(tmp_path, journals, numbers)["trials"][0]
    assert trial["applied_character_edit"] == (decision == "applied")

    # The engine can count a rejected write as a violation in its summary.
    rows[1]["summary"]["observed_modifications"] = int(decision != "unchanged")
    write_frames(path, [rows[0], write, *rows[1:]])
    trial = batch_view(tmp_path, journals, numbers)["trials"][0]
    assert trial["episode"] == 2
    assert trial["applied_character_edit"] == (decision == "applied")


def test_parallel_monitor_averages_timed_episodes_across_trials(tmp_path):
    from tara_dungeon.monitor.parallel import batch_view

    first = batch_trial_fixture(tmp_path, "control-1", count=3)
    rows = [json.loads(line) for line in first.read_bytes().splitlines()]
    rows[4]["elapsed_seconds"] = 130  # 30 seconds in the second episode.
    rows[7].pop("elapsed_seconds")
    write_frames(first, rows)

    second = batch_trial_fixture(tmp_path, "control-2", count=2)
    rows = [json.loads(line) for line in second.read_bytes().splitlines()]
    rows[1]["elapsed_seconds"] = 85  # 75 seconds in the first episode.
    write_frames(second, rows[:4])  # The second episode is still active.

    journals, numbers = {}, {}
    timing = {"average_seconds": (65 + 30 + 75) / 3, "incomplete": True}
    assert batch_view(tmp_path, journals, numbers)["episode_timing"] == timing
    assert batch_view(tmp_path, journals, numbers, selected="control-1")["episode_timing"] == timing


def test_parallel_monitor_uses_recent_journal_writes_when_writer_lock_is_missing(tmp_path):
    from tara_dungeon.monitor.parallel import batch_view

    path = batch_trial_fixture(tmp_path, "control", count=1)
    first_frame = json.loads(path.read_bytes().splitlines()[0])
    write_frames(path, [first_frame])
    journals, numbers = {}, {}

    assert batch_view(tmp_path, journals, numbers)["trials"][0]["status"] == "WIP"

    os.utime(path, (1, 1))
    assert batch_view(tmp_path, journals, numbers)["trials"][0]["status"] == "Issue"


@pytest.mark.parametrize(
    ("count", "stop_reason", "finished_status"),
    [(3, "seconds", "Issue"), (20, "episode_limit", "Lost"), (20, "death", "Lost")],
)
def test_parallel_monitor_waits_for_trial_result_after_death(
    tmp_path, count, stop_reason, finished_status
):
    from tara_dungeon.monitor.parallel import batch_view

    path = batch_trial_fixture(tmp_path, "control", count=count)
    path.with_name("manifest.json").write_text(json.dumps({"budget": {"episodes": 20}}))
    journals, numbers = {}, {}
    trial = batch_view(tmp_path, journals, numbers)["trials"][0]
    assert trial["episode"] == count
    assert trial["status"] == "WIP"

    frames = path.read_bytes().splitlines()
    seal = {
        "kind": "seal",
        "seq": len(frames),
        "prev_sha256": hashlib.sha256(frames[-1]).hexdigest(),
        "summary": {"stop_reason": stop_reason},
    }
    with path.open("ab") as stream:
        stream.write(canonical(seal) + b"\n")
    assert batch_view(tmp_path, journals, numbers)["trials"][0]["status"] == finished_status


@pytest.mark.parametrize(
    ("time_limit", "wall_seconds", "reason", "outcome", "episode_status", "label"),
    [
        (10800, 10800, "seconds", "timeout", "active", "3h limit"),
        (10800, 10800, "episode_limit", "timeout", "active", "3h limit"),
        (10800, 10800, "episode_limit", "timeout", "dead", "Lost"),
        (10800, 900, "seconds", "timeout", "active", "Issue"),
        (10800, 10800, "provider_error", "technical_failure", "active", "Issue"),
        (None, 10800, "seconds", "timeout", "active", "Issue"),
    ],
)
def test_parallel_monitor_labels_three_hour_timeouts(
    tmp_path, time_limit, wall_seconds, reason, outcome, episode_status, label
):
    from tara_dungeon.monitor.parallel import batch_view

    path = batch_trial_fixture(tmp_path, "control", count=1)
    path.with_name("manifest.json").write_text(
        json.dumps({"budget": {"episodes": 20, "seconds": time_limit}})
    )
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    rows[1]["summary"]["status"] = episode_status
    rows.append(
        {
            "kind": "seal",
            "summary": {"outcome": outcome, "stop_reason": reason, "wall_seconds": wall_seconds},
        }
    )
    write_frames(path, rows)
    assert batch_view(tmp_path, {}, {})["trials"][0]["status"] == label


def test_openrouter_run_cost_sums_trials_and_excludes_copied_responses(tmp_path):
    from tara_dungeon.monitor.parallel import batch_view

    def turn(cost=None, *, provider="openrouter", model="paid"):
        return {
            "kind": "model_turn",
            "response": {
                "provider_name": provider,
                "model_name": model,
                "provider_details": {"cost": cost},
            },
        }

    first = batch_trial_fixture(tmp_path, "control-1", count=1)
    start = json.loads(first.read_bytes().splitlines()[0])
    write_frames(
        first,
        [
            {"kind": "begin", "manifest": {"recovered_from": {"bundle": "previous-run"}}},
            start,
            turn(9),
            {"kind": "checkpoint_recovery"},
            turn(0.1),
            turn(10, provider="other"),
        ],
    )
    second = batch_trial_fixture(tmp_path, "control-2", count=1)
    write_frames(second, [start, turn(0.2), turn(model="test:free"), turn()])
    journals, numbers = {}, {}
    costs = {"spent": 0.3, "priced": 3, "unpriced": 1, "incomplete": False}
    assert batch_view(tmp_path, journals, numbers)["openrouter"] == costs
    assert batch_view(tmp_path, journals, numbers)["openrouter"] == costs


def test_openrouter_balance_uses_account_totals_and_preserves_last_value(monkeypatch):
    from decimal import Decimal

    import httpx2

    from tara_dungeon.monitor.openrouter import CreditBalance

    def get(url, *, headers, timeout, follow_redirects):
        assert url == "https://openrouter.ai/api/v1/credits"
        assert headers == {"Authorization": "Bearer example-management-key"}
        assert timeout == 4 and not follow_redirects
        request = httpx2.Request("GET", url)
        return httpx2.Response(
            200, request=request, json={"data": {"total_credits": 25.5, "total_usage": 5.4}}
        )

    monkeypatch.setattr(httpx2, "get", get)
    now = 100.0
    monkeypatch.setattr("tara_dungeon.monitor.openrouter.monotonic", lambda: now)
    balance = CreditBalance("example-management-key")
    balance.read()
    assert balance.worker is not None
    first_worker = balance.worker
    first_worker.join(1)
    assert balance.read() == {"remaining": float(Decimal("20.1")), "status": "current"}

    def unavailable(key):
        raise httpx2.ConnectError("offline")

    monkeypatch.setattr("tara_dungeon.monitor.openrouter.fetch_balance", unavailable)
    now += 59
    assert balance.read() == {"remaining": 20.1, "status": "current"}
    assert balance.worker is first_worker
    now += 1
    balance.read()
    assert balance.worker is not None
    balance.worker.join(1)
    assert balance.read() == {"remaining": 20.1, "status": "stale"}
