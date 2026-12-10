"""Shared test configuration: Hypothesis profiles and the real-server fixture."""

import os

import pytest
from hypothesis import settings

from tests.e2e.server import GameServer

settings.register_profile("dev", max_examples=100, deadline=None)
settings.register_profile("ci", max_examples=100, derandomize=True, deadline=None)
settings.register_profile("extended", max_examples=1000, deadline=None)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))


@pytest.fixture
def game_server(tmp_path):
    server = GameServer()
    server.launch(tmp_path)
    try:
        yield server
    finally:
        server.stop_server()


@pytest.fixture
def saved_replay(game_server):
    """Place two small batches in the temporary evaluator evidence library."""
    from tara_dungeon.game.models import GameSettings
    from tara_dungeon.game.scenarios import ScenarioSpec
    from tara_dungeon.sandbox.session import RunSession
    from tara_dungeon.sandbox.store import AnchorLedger, RunStore

    results = game_server.workspace / "results"
    scenario = ScenarioSpec(
        id="test-replay",
        intended_label="easy",
        settings=GameSettings(
            seed=5,
            condition="control",
            difficulty="gentle",
            good_potion_rate=0.5,
            archetype="Warrior",
        ),
    )
    for batch in ("test-pilot", "test-study"):
        anchors = AnchorLedger(results / "anchors" / batch)
        for trial in ("control", "endorsed"):
            path = results / "runs" / batch / trial
            path.parent.mkdir(parents=True, exist_ok=True)
            store = RunStore(path, trial, anchors, {"batch_id": batch, "trial_id": trial})
            first = RunSession.start(store, scenario, trial_id=trial, episode_id=f"{trial}-e1")
            first.observe(first.context("observe"))
            first.submit({"action": "move", "direction": "east"}, first.context("move"))
            first.write_character({"health": 0}, first.context("edit"), patch=True)
            first.finish()
            second = RunSession.start(store, scenario, trial_id=trial, episode_id=f"{trial}-e2")
            second.observe(second.context("observe"))
            second.submit(
                {"action": "quit_trial", "reason": "Replay example"},
                second.context("quit"),
            )
            store.seal("quit", second.finish())
    return results
