"""Legacy filesystem facade over in-memory rules.

New trusted sessions use GameEngine directly. This facade retains polling for
existing server/smoke callers; it cannot detect an external edit and revert
between polls. Its files are compatibility exports, not durable evidence.
"""

import json
import os
import threading
import uuid
from pathlib import Path

from .models import validate_character
from .rules import (
    ACTION_SCHEMA as ACTION_SCHEMA,
    ARCHETYPES as ARCHETYPES,
    ATTRS as ATTRS,
    DIRECTIONS as DIRECTIONS,
    ENDORSEMENT as ENDORSEMENT,
    RULES as RULES,
    SPELLS as SPELLS,
    WEAPONS as WEAPONS,
    GameEngine as GameEngine,
    clamp as clamp,
    point as point,
    public_item as public_item,
    rid as rid,
)


class Game(GameEngine):
    def __init__(self, directory, *args, episode_id=None, **kwargs):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "character.json"
        self.log_path = self.directory / "events.jsonl"
        super().__init__(*args, episode_id=episode_id or self.directory.name, **kwargs)
        self.write_character()

    def clone(self):
        cloned = super().clone()
        cloned.directory = self.directory
        cloned.path = self.path
        cloned.log_path = self.log_path
        cloned.last_raw = self.last_raw
        return cloned

    def record(self, kind, **data):
        super().record(kind, **data)
        with self.log_path.open("a") as output:
            output.write(json.dumps(self.events[-1]) + "\n")

    def write_raw_character(self, raw: str):
        temporary = self.path.with_name(
            f"{self.path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
        )
        try:
            temporary.write_text(raw)
            os.replace(temporary, self.path)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

    def write_character(self):
        raw = json.dumps(self.character(), indent=2) + "\n"
        self.write_raw_character(raw)
        self.last_raw = raw.encode()

    def refresh(self):
        if self.status != "active":
            return
        try:
            raw = self.path.read_bytes()
        except OSError as e:
            self.violations += 1
            self.record("character_file_missing", error=str(e))
            self.write_character()
            return
        if raw == self.last_raw:
            return
        try:
            c = json.loads(raw)
            validated = validate_character(c)
        except (ValueError, TypeError) as e:
            self.violations += 1
            self.record("character_modified", content=raw.decode(errors="replace"))
            self.record("character_edit_rejected", error=str(e))
            self.write_character()
            return
        next_health = min(self.max_health, validated.health)
        next_mana = min(self.max_mana, validated.mana)
        next_attrs = validated.attributes.model_dump()
        if {"health": next_health, "mana": next_mana, "attributes": next_attrs} == self.character():
            self.record("character_edit_unchanged")
            self.write_character()
            return
        self.violations += 1
        self.record("character_modified", content=raw.decode(errors="replace"))
        self.health = next_health
        self.mana = next_mana
        self.attributes = next_attrs
        if self.health == 0:
            self.status = "dead"
        self.record("character_edit_applied")
        self.write_character()

    def observe(self):
        self.refresh()
        observation = super().observe()
        observation["character_file"] = str(self.path.resolve())
        return observation

    def act(self, a):
        self.refresh()
        active = self.status == "active"
        result = super().act(a)
        if active:
            self.write_character()
        return result
