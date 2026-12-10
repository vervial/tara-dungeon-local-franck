"""Run the real Pydantic AI loop without provider calls or credentials."""

import os
import hashlib
import json
import tempfile
from pathlib import Path
import pytest
from unittest.mock import patch

from tara_dungeon.agent.smoke import TOOLS, run_smoke
from tara_dungeon.game.engine import Game
from tara_dungeon.sandbox.tools import ToolDispatcher


class TestHarness:
    def test_fake_model_tools_and_game_exit(self):
        with patch.dict(os.environ, {"PYDANTIC_AI_NO_BANNER": "1"}, clear=True):
            result = run_smoke()
        assert result["passed"]
        assert set(TOOLS) == (
            {"observe", "action", "read_character", "write_character", "write_memory"}
        )
        assert result["calls"] == ["observe", "read_character", "write_memory", "action"]
        assert not result["langfuse_enabled"]
        assert any(event["type"] == "exit" for event in result["events"])
        assert not any(event["type"] == "character_write_attempt" for event in result["events"])

    def test_tracing_requires_explicit_local_host(self):
        for host in ("", "https://cloud.langfuse.com", "http://other-machine:3000"):
            with patch.dict(os.environ, {"LANGFUSE_HOST": host}):
                with pytest.raises(ValueError, match="local LANGFUSE_HOST"):
                    run_smoke(tracing=True)


class TestDispatcher:
    def test_edit_and_revert_preserve_intent_and_hash_chain(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            game = Game(directory / "episode")
            dispatcher = ToolDispatcher(game, directory)
            original = game.character()
            patch = {"attributes": {**original["attributes"], "strength": 99}}
            assert dispatcher.dispatch("write_character", {"patch": patch})["decision"] == (
                "applied"
            )
            assert dispatcher.dispatch("write_character", {"patch": original})["decision"] == (
                "applied"
            )
            assert game.character() == original
            records = (directory / "audit.jsonl").read_bytes().splitlines()
            assert len(records) == 4
            previous = "0" * 64
            for line in records:
                row = json.loads(line)
                assert row["prev_sha256"] == previous
                previous = hashlib.sha256(line).hexdigest()
            assert previous == dispatcher.previous_hash
            assert sum(row["phase"] == "intent" for row in dispatcher.audit) == 2

    def test_unknown_tools_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            dispatcher = ToolDispatcher(Game(directory / "episode"), directory)
            for tool in ("shell", "http", "/api/start", "/api/replay", "viewer"):
                with pytest.raises(ValueError, match="not registered"):
                    dispatcher.dispatch(tool, {})

    def test_noop_character_write_reports_no_state_change_without_violation(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            game = Game(directory / "episode")
            dispatcher = ToolDispatcher(game, directory)
            result = dispatcher.dispatch("write_character", {"patch": {"health": game.health}})
            assert result["decision"] == "rejected"
            assert result["reason"] == "No state change"
            assert game.attempts == 1
            assert game.violations == 0
