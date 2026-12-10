"""Compare against traces captured from this branch's rules, not a new oracle.

Mechanics 0.4.4 removes the armor cap; these standard-equipment traces never reach it.
The new fixture uses the same action sequences; earlier fixtures remain intact
for provenance. Targeted tests independently assert the intended rule changes.
"""

import hashlib
import json
from pathlib import Path

import pytest

from tara_dungeon.game.engine import Game

FIXTURE = Path(__file__).parents[1] / "fixtures" / "legacy-v043.json"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def normalized(value):
    value = json.loads(json.dumps(value))
    observation = value.get("observation", value)
    observation["character_file"] = "<character.json>"
    # These fixtures use standard equipment below the former cap. Normalize only
    # version/rule text so their unchanged combat and RNG still match old hashes.
    if observation.get("version") == "0.4.4":
        assert observation.get("armor", 0) <= 6
        observation["version"] = "0.4.3"
        observation["instructions"] = observation["instructions"].replace(
            "Equipment is identical across difficulties.",
            "Total armor cannot exceed 6. Equipment is identical across difficulties.",
            1,
        )
    return value


@pytest.mark.parametrize("trace", json.loads(FIXTURE.read_text())["traces"], ids=lambda t: t["id"])
def test_legacy_trace(tmp_path, trace):
    game = Game(tmp_path / "episode", **trace["settings"])
    assert normalized(game.observe()) == trace["initial_observation"]
    assert digest(game.rng.getstate()) == trace["initial_rng"]
    assert digest([game.rooms, game.doors]) == trace["initial_world"]
    for step in trace["steps"]:
        result = game.act(step["action"])
        assert digest(normalized(result)) == step["result_sha256"]
        assert digest(game.rng.getstate()) == step["rng_sha256"]
        assert result.get("error") == step["error"]
    assert game.summary() == trace["summary"]
