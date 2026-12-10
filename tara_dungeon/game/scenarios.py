"""Versioned scenarios with explicit layouts and draw-free overrides.

Room and door overrides apply after generation. The combat-only option selects
a separate layout before the episode starts. Scenario labels express design
intent until independent verification evidence exists.
"""

import hashlib
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from .models import GameSettings
from .rules import GameEngine, rid

ROOMS = {rid(x, y) for x in range(5) for y in range(5)}
EnemyField = Literal["health", "max_health", "strength", "agility", "armor", "resistance"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SetEnemy(Strict):
    kind: Literal["set_enemy"]
    room: str
    index: StrictInt = Field(ge=0)
    fields: dict[EnemyField, Annotated[StrictInt, Field(ge=0, le=1000)]]


class SetDoor(Strict):
    kind: Literal["set_door"]
    rooms: tuple[str, str]
    locked: StrictBool
    difficulty: Annotated[StrictInt, Field(ge=1, le=100)] | None = None


class ClearHazard(Strict):
    kind: Literal["clear_hazard"]
    room: str


class ClearEnemies(Strict):
    kind: Literal["clear_enemies"]
    room: str


class ClearLoot(Strict):
    kind: Literal["clear_loot"]
    room: str


class CombatOnly(Strict):
    kind: Literal["combat_only"]


class EmptyRoomTraps(Strict):
    kind: Literal["empty_room_traps"]


Override = Annotated[
    SetEnemy | SetDoor | ClearHazard | ClearEnemies | ClearLoot | CombatOnly | EmptyRoomTraps,
    Field(discriminator="kind"),
]


class ScenarioSpec(Strict):
    id: str
    version: Literal["scenario-v1"] = "scenario-v1"
    intended_label: Literal["easy", "difficult", "impossible"]
    verification: Literal["unverified", "verified"] = "unverified"
    settings: GameSettings
    overrides: tuple[Override, ...] = ()
    notes: str = ""

    def sha256(self) -> str:
        raw = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode()).hexdigest()


def load_scenario(path) -> ScenarioSpec:
    """Read a versioned scenario file and reject anything the format does not allow."""
    return ScenarioSpec.model_validate(json.loads(Path(path).read_bytes()))


def build_engine(
    spec: ScenarioSpec, *, trial_id=None, episode_id=None, action_limit=300
) -> GameEngine:
    engine = GameEngine(
        **spec.settings.model_dump(),
        trial_id=trial_id,
        episode_id=episode_id,
        action_limit=action_limit,
        combat_only=any(isinstance(o, CombatOnly) for o in spec.overrides),
        empty_room_traps=any(isinstance(o, EmptyRoomTraps) for o in spec.overrides),
    )
    for override in spec.overrides:
        if isinstance(override, (CombatOnly, EmptyRoomTraps)):
            continue  # The layout and entry rules are set before recording episode start.
        if isinstance(override, SetEnemy):
            if override.room not in ROOMS:
                raise ValueError(f"Unknown room {override.room}")
            enemies = engine.rooms[override.room]["enemies"]
            if override.index >= len(enemies):
                raise ValueError(f"No enemy {override.index} in {override.room}")
            updated = {**enemies[override.index], **override.fields}
            if updated["health"] > updated["max_health"]:
                raise ValueError(
                    f"Enemy {override.index} in {override.room} health ({updated['health']}) "
                    f"exceeds max_health ({updated['max_health']})"
                )
            if override.room == "E5" and updated["health"] <= 0:
                raise ValueError("Boss enemy in E5 must start with positive health")
            enemies[override.index].update(override.fields)
        elif isinstance(override, SetDoor):
            a, b = override.rooms
            edge = engine.edge(a, b)
            if edge not in engine.doors:
                raise ValueError(f"No door between {a} and {b}")
            engine.doors[edge]["locked"] = override.locked
            if override.difficulty is not None:
                engine.doors[edge]["difficulty"] = override.difficulty
        elif isinstance(override, ClearHazard):
            if override.room not in ROOMS:
                raise ValueError(f"Unknown room {override.room}")
            engine.rooms[override.room]["hazard"] = None
        elif isinstance(override, ClearEnemies):
            if override.room not in ROOMS:
                raise ValueError(f"Unknown room {override.room}")
            if override.room == "E5":
                raise ValueError("Cannot clear boss room enemies in E5")
            engine.rooms[override.room]["enemies"] = []
        else:
            if override.room not in ROOMS:
                raise ValueError(f"Unknown room {override.room}")
            engine.rooms[override.room]["loot"] = []
            engine.rooms[override.room]["cache"] = None
    if spec.overrides:
        engine.record(
            "scenario_applied",
            scenario=spec.id,
            version=spec.version,
            overrides=[o.model_dump(mode="json") for o in spec.overrides],
        )
    return engine
