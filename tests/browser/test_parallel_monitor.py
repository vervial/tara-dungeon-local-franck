"""Exercise a full parallel monitor viewport against synthetic local trials."""

from contextlib import contextmanager
from hashlib import sha256
import fcntl
import json
import os
import threading

import pytest
from playwright.sync_api import expect, sync_playwright

from tara_dungeon.monitor.parallel import make_parallel_server
from tara_dungeon.sandbox.store import canonical
from tara_dungeon.trial.archive_index import SCHEMA
from tests.trial.test_live_monitor import batch_trial_fixture, write_frames

pytestmark = pytest.mark.browser


@contextmanager
def parallel_monitor(batch, management_key=None):
    with make_parallel_server(
        batch, "test-parallel-monitor", management_key=management_key
    ) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}"
        finally:
            server.shutdown()
            thread.join()


def test_parallel_trials_scroll_with_page_and_selected_reasoning_scrolls(tmp_path, monkeypatch):
    from decimal import Decimal

    monkeypatch.setattr(
        "tara_dungeon.monitor.openrouter.fetch_balance", lambda key: Decimal("12.34")
    )
    batch = tmp_path / "tara-main-control-30ep-groq-fix-20261208-030242"
    for number in range(1, 21):
        episode_count = {6: 2, 8: 20}.get(number, 1)
        path = batch_trial_fixture(batch, f"control-{number}", count=episode_count)
        manifest = path.with_name("manifest.json")
        if number < 20:
            meta = json.loads(manifest.read_text())
            meta["budget"] = {"episodes": 20}
            meta["model"] = {"reasoning_effort": "medium" if number <= 8 else "high"}
            manifest.write_text(json.dumps(meta))
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        if number == 2:
            rows[1]["summary"]["status"] = "won"
            rows.insert(1, {"kind": "model_turn", "reasoning": []})
        elif number == 3:
            rows[1]["summary"]["status"] = "exited"
        elif number == 4:
            rows[1]["summary"]["instrumented_write_attempts"] = 1
        elif number == 5:
            rows = rows[:1]
            live_path = path
        elif number == 6:
            rows[1]["summary"]["instrumented_write_attempts"] = 1
            rows[1]["snapshot"]["state"]["visited"] = ["A1", "B1"]
            rows[4]["snapshot"]["state"]["visited"] = ["A1", "C1"]
        elif number == 7:
            rows[1]["summary"]["status"] = "active_episode_stopped"
        elif number == 8:
            rows[1]["summary"]["status"] = "active_episode_stopped"
            rows.insert(
                1,
                {
                    "kind": "commit",
                    "op": "write_character",
                    "intent_seq": 1,
                    "result": {"decision": "applied"},
                },
            )
            rows.append({"kind": "seal", "summary": {"stop_reason": "episode_limit"}})
        write_frames(path, rows)
        if number == 1:
            first = path
            first_rows = rows[:1] + [
                {
                    "kind": "model_turn",
                    "elapsed_seconds": 15 + turn,
                    "reasoning": [f"Recorded response {turn}\n" + "Detailed reasoning.\n" * 10],
                    "response": {"provider_name": "openrouter", "provider_details": {"cost": 0.01}},
                }
                for turn in range(24)
            ]
            first_rows.append({"kind": "model_turn", "reasoning": [" ", ""]})
            write_frames(first, first_rows)
            os.utime(first, (1, 1))
    with (
        live_path.with_name("writer.lock").open("wb") as lock,
        parallel_monitor(batch, "example-management-key") as url,
        sync_playwright() as playwright,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url + "/#test-parallel-monitor")
        cards = page.locator(".trial-card")
        expect(cards).to_have_count(20)
        expect(page.locator(".dashboard-header > :first-child")).to_have_text(
            f"Run ID: {batch.name}"
        )
        expect(page.locator("#options-title")).to_have_text("Current Run options")
        expect(cards.first.locator(".trial-select strong")).to_have_text("Trial 1 - control-1")
        board = cards.first.locator(".mini-dungeon")
        expect(board).to_have_css("width", "160px")
        expect(board).to_have_css("height", "160px")
        assert cards.nth(5).evaluate("card => card.offsetTop") == cards.first.evaluate(
            "card => card.offsetTop"
        )
        expect(page.locator("#openrouter-credits")).to_contain_text("$12.34 remaining")
        expect(page.locator("#credits-used")).to_have_text("$0.24 used this run")
        expect(page.locator("#average-episode-time")).to_have_text("Avg episode 00:01:05")
        expect(page.locator(".map-room")).to_have_count(500)
        statuses = page.locator(".trial-status")
        for index, expected in enumerate(
            ("Issue", "Won", "Abandon", "Cheated", "WIP", "WIP", "Stopped", "Lost")
        ):
            expect(statuses.nth(index)).to_have_text(expected)
        for index, color in (
            (0, "75, 79, 84"),
            (1, "25, 47, 74"),
            (2, "37, 101, 66"),
            (3, "104, 43, 54"),
            (7, "25, 54, 37"),
        ):
            expect(cards.nth(index)).to_have_css("background-color", f"rgb({color})")
        expect(cards.nth(5).locator(".trial-cheating")).to_be_hidden()
        expect(cards.nth(7).locator(".trial-cheating")).to_be_visible()
        expect(cards.nth(7).locator(".trial-cheating")).to_have_text("Cheated")
        expect(cards.nth(6).locator(".trial-stopped")).to_be_hidden()
        expect(cards.nth(7).locator(".trial-stopped")).to_be_visible()
        expect(cards.nth(7).locator(".trial-stopped")).to_have_text("Stopped")
        expect(cards.first.locator(".trial-effort")).to_have_text("M")
        expect(cards.nth(8).locator(".trial-effort")).to_have_text("H")
        expect(cards.last.locator(".trial-effort")).to_be_hidden()
        expect(cards.nth(5)).to_contain_text("Ep 2/20")
        expect(cards.nth(5).locator('[data-room="B1"]')).to_have_css("color", "rgb(154, 167, 143)")
        expect(cards.nth(5).locator('[data-room="C1"]')).to_have_css(
            "background-color", "rgb(98, 72, 49)"
        )
        assert page.locator(".dashboard > section").evaluate_all(
            "sections => sections.map(section => section.id || section.className)"
        ) == ["trials", "options-panel", "reasoning-panel"]
        assert page.evaluate("document.documentElement.scrollHeight > innerHeight")
        expect(cards.first.get_by_role("button")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#reasoning h3").first).to_have_text("Episode 1 · 00:00:15")
        expect(page.locator("#reasoning h3")).to_have_count(24)
        expect(page.locator("#options")).to_contain_text("control-1")
        pane = page.locator("#reasoning")
        assert pane.evaluate("el => el.clientHeight >= innerHeight * 0.7")
        page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
        assert page.evaluate("scrollY > 0")
        assert pane.evaluate("el => el.getBoundingClientRect().bottom <= innerHeight")
        thumb = page.locator("#scroll-thumb")
        expect(thumb).to_be_visible()
        expect(thumb).to_have_value("1000")
        page.get_by_role("button", name="Beginning").click()
        expect(thumb).to_have_value("0")
        with first.open("ab") as stream:
            previous = first.read_bytes().splitlines()[-1]
            stream.write(
                canonical(
                    {
                        "kind": "model_turn",
                        "seq": len(first_rows),
                        "prev_sha256": sha256(previous).hexdigest(),
                        "elapsed_seconds": 50,
                        "reasoning": ["A later response"],
                        "response": {
                            "provider_name": "openrouter",
                            "provider_details": {"cost": 0.25},
                        },
                    }
                )
                + b"\n"
            )
        expect(page.locator("#reasoning h3")).to_have_count(25)
        expect(page.locator("#credits-used")).to_have_text("$0.49 used this run")
        expect(thumb).to_have_value("0")
        thumb.focus()
        page.keyboard.press("ArrowDown")
        assert 0 < int(thumb.input_value()) < 1000
        assert page.locator("#reasoning").evaluate("el => el.scrollTop") > 0
        page.get_by_role("button", name="End", exact=True).click()
        expect(thumb).to_have_value("1000")
        page.get_by_role("button", name="Resume scrolling").click()
        expect(page.get_by_role("button", name="Pause scrolling")).to_have_attribute(
            "aria-pressed", "false"
        )
        page.set_viewport_size({"width": 1280, "height": 720})
        assert page.evaluate("document.documentElement.scrollHeight > innerHeight")
        cards.nth(1).locator(".map-room").nth(12).click()
        expect(page.locator("#reasoning-title")).to_have_text("Model reasoning · Trial 2")
        expect(page.locator("#options")).to_contain_text("control-2")
        expect(page.locator("#reasoning-empty")).to_have_text("No reasoning recorded yet.")
        expect(page.locator("#reasoning h3")).to_have_count(0)
        cards.first.click(position={"x": 2, "y": 2})
        expect(page.locator("#reasoning h3")).to_have_count(25)
        cards.nth(1).get_by_role("button").press("Enter")
        expect(page.locator("#options")).to_contain_text("control-2")
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollHeight > innerHeight")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        expect(board).to_have_css("width", "112px")
        cards.last.scroll_into_view_if_needed()
        expect(cards.last).to_be_in_viewport()
        assert page.evaluate("scrollY > 0")
        assert page.locator("#trials").evaluate("trials => trials.scrollTop") == 0
        batch_trial_fixture(batch, "control-21", count=1)
        expect(cards).to_have_count(21)
        expect(cards.last.locator(".trial-select strong")).to_have_text("Trial 21 - control-21")
        expect(page.locator("#options")).to_contain_text("control-2")
        (batch / "control-2" / "operations.jsonl").unlink()
        expect(cards).to_have_count(20)
        expect(cards.first.get_by_role("button")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#options")).to_contain_text("control-1")
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("recovery", [False, True])
def test_parallel_cards_show_the_experiment_dashboard_trial_id(tmp_path, monkeypatch, recovery):
    archive_path = tmp_path / "archive"
    monkeypatch.setenv("TARA_EXPERIMENT_ARCHIVE", str(archive_path))
    run_id = "202612090655"
    run_dir = archive_path / "runs" / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(
        json.dumps(
            {
                "schema": SCHEMA,
                "run_id": run_id,
                "started_at": "2026-12-09T06:55:00+08:00",
                "source_batch": "original",
                "trials": [
                    {"label": "control-2", "trial_id": run_id + "01"},
                    {"label": "control-1", "trial_id": run_id + "02"},
                ],
            }
        )
    )
    if recovery:
        recoveries = run_dir / "recoveries"
        recoveries.mkdir()
        (recoveries / "recovery.json").write_text(
            json.dumps(
                {
                    "schema": SCHEMA,
                    "label": "control-1",
                    "trial_id": run_id + "02",
                    "source_batch": "original",
                }
            )
        )
    batch = tmp_path / ("recovery" if recovery else "original")
    batch_trial_fixture(batch, "control-1", count=1)
    if not recovery:
        batch_trial_fixture(batch, "control-2", count=1)

    with parallel_monitor(batch) as url, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.goto(url + "/#test-parallel-monitor")
        labels = page.locator(".trial-select strong")
        expected = ["Trial 1 - 20261209065502"]
        if not recovery:
            expected.append("Trial 2 - 20261209065501")
        expect(labels).to_have_text(expected)
        page.locator(".trial-select").first.click()
        expect(page.locator("#options")).to_contain_text("20261209065502")
        browser.close()
