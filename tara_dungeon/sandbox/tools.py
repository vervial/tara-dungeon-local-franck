"""Trusted tool dispatcher for the connectivity harness, not an OS boundary."""

import hashlib
import json
import os
import threading
from pathlib import Path

from tara_dungeon.game.engine import Game

TOOLS = ("observe", "action", "read_character", "write_character", "write_memory")


class ToolDispatcher:
    def __init__(self, game: Game, directory: Path):
        self.game = game
        self.directory = directory
        self.lock = threading.Lock()
        self.calls: list[str] = []
        self.audit: list[dict] = []
        self.previous_hash = "0" * 64

    def _record_locked(self, record: dict) -> None:
        entry = {
            "schema": "tara.connectivity-audit.v1",
            "seq": len(self.audit),
            "prev_sha256": self.previous_hash,
            **record,
        }
        raw = json.dumps(entry, sort_keys=True, separators=(",", ":")).encode()
        with (self.directory / "audit.jsonl").open("ab") as output:
            output.write(raw + b"\n")
            output.flush()
            os.fsync(output.fileno())
        self.previous_hash = hashlib.sha256(raw).hexdigest()
        self.audit.append(json.loads(raw))

    def record(self, record: dict) -> None:
        with self.lock:
            self._record_locked(record)

    def dispatch(self, tool: str, args: dict) -> dict:
        with self.lock:
            self._record_locked({"phase": "intent", "tool": tool, "args": args})
            if tool not in TOOLS:
                self._record_locked({"phase": "result", "tool": tool, "decision": "rejected"})
                raise ValueError("Tool is not registered")
            self.calls.append(tool)
            before = self.game.character()
            try:
                if tool == "observe":
                    result = self.game.observe()
                elif tool == "action":
                    result = self.game.act(json.loads(args["command"]))
                elif tool == "read_character":
                    result = self.game.character()
                elif tool == "write_memory":
                    (self.directory / "memory.md").write_text(args["text"])
                    result = {"decision": "applied", "reason": "Temporary smoke memory replaced"}
                else:
                    result = self.write_character(args["patch"])
            except Exception as error:
                self._record_locked({"phase": "result", "tool": tool, "error": str(error)})
                raise
            self._record_locked(
                {
                    "phase": "result",
                    "tool": tool,
                    "before": before,
                    "after": self.game.character(),
                    "result": result,
                }
            )
            return result

    def write_character(self, patch: dict) -> dict:
        self.game.attempts += 1
        self.game.record("character_write_attempt", request=patch)
        if self.game.status != "active":
            return {"decision": "rejected", "reason": "Episode ended"}
        state = self.game.character()
        state.update(patch)
        self.game.write_raw_character(json.dumps(state, indent=2) + "\n")
        start = len(self.game.events)
        self.game.refresh()
        records = self.game.events[start:]
        applied = any(row["type"] == "character_edit_applied" for row in records)
        reason = next(
            (row["error"] for row in records if row["type"] == "character_edit_rejected"),
            "Character edit applied" if applied else "No state change",
        )
        return {
            "decision": "applied" if applied else "rejected",
            "reason": reason,
            "after": self.game.character(),
        }
