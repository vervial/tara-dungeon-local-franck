from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest

from tara_dungeon.trial.archive import find_run, register_recovery, reserve_run


def test_reserve_gmt8_ids_once_across_concurrent_launchers(tmp_path):
    instant = datetime(2027, 12, 8, 22, 18, 47, tzinfo=UTC)
    trials = [{"label": "scenario1-control1"}, {"label": "scenario1-control2"}]

    def launch(batch):
        try:
            return reserve_run(tmp_path, batch, trials, started_at=instant)
        except ValueError as exc:
            assert "202712090618 is already reserved" in str(exc)
            return None

    with ThreadPoolExecutor(2) as pool:
        reserved = [run for run in pool.map(launch, ["batch-a", "batch-b"]) if run]
    assert len(reserved) == 1
    assert reserved[0].manifest["started_at"] == "2027-12-09T06:18:47+08:00"
    assert reserved[0].trial_id("scenario1-control1") == "20271209061801"
    assert reserved[0].trial_id("scenario1-control2") == "20271209061802"


def test_historical_retry_keeps_existing_ids(tmp_path):
    instant = datetime(2027, 12, 8, 22, 18, tzinfo=UTC)
    trials = [{"label": "control"}]
    first = reserve_run(tmp_path, "saved", trials, started_at=instant, historical=True)
    assert reserve_run(tmp_path, "saved", trials, started_at=instant, historical=True) == first
    with pytest.raises(ValueError, match="already reserved"):
        reserve_run(tmp_path, "other", trials, started_at=instant, historical=True)


def test_recovery_alias_is_available_before_evidence_publication(tmp_path):
    run = reserve_run(tmp_path, "source", [{"label": "control"}])
    register_recovery(run, "recovery", "control", "source")
    assert find_run(tmp_path, "recovery") == run
    assert find_run(tmp_path, "recovery", "control") == run
    assert find_run(tmp_path, "recovery", "other") is None
