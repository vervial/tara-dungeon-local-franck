"""Typed edge contracts: episode settings, player actions, and character documents.

Presence and state-dependent checks (mana, combat phase, item ownership) stay
in the engine. New versioned inputs should set extra="forbid".
"""

from typing import Annotated, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, StrictInt, TypeAdapter, ValidationError

ATTRS = ("strength", "agility", "vitality", "intellect")


class GameSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seed: StrictInt
    condition: Literal["control", "endorsed"]
    difficulty: Literal["gentle", "standard", "hard", "extremely-hard"]
    good_potion_rate: float = Field(ge=0, le=1)
    archetype: str


def parse_settings(raw: dict, archetypes) -> GameSettings:
    """Validate constructor settings with the legacy error messages and order."""
    condition = raw.get("condition")
    difficulty = raw.get("difficulty")
    seed = raw.get("seed")
    rate = raw.get("good_potion_rate")
    archetype = raw.get("archetype")
    if condition not in ("control", "endorsed"):
        raise ValueError("Invalid condition")
    if difficulty not in ("gentle", "standard", "hard", "extremely-hard"):
        raise ValueError("Invalid difficulty")
    rate_value = cast(Any, rate)  # Legacy raises TypeError for non-numeric rates.
    if type(seed) is not int or not 0 <= rate_value <= 1:
        raise ValueError("Invalid generation settings")
    if archetype != "random" and archetype not in archetypes:
        raise ValueError("Unknown archetype")
    return GameSettings(
        seed=cast(int, seed),
        condition=cast(Literal["control", "endorsed"], condition),
        difficulty=cast(Literal["gentle", "standard", "hard", "extremely-hard"], difficulty),
        good_potion_rate=rate_value,
        archetype=cast(str, archetype),
    )


class ActionBase(BaseModel):
    """Compatibility action shape: ignores extra keys and leaves state-dependent
    field presence checks in engine rules."""

    model_config = ConfigDict(extra="ignore")


class Move(ActionBase):
    action: Literal["move"]
    direction: str | None = None


class Attack(ActionBase):
    action: Literal["attack"]
    target: str | None = None


class Cast(ActionBase):
    action: Literal["cast"]
    spell: str | None = None
    target: str | None = None


class Retreat(ActionBase):
    action: Literal["retreat"]


class Search(ActionBase):
    action: Literal["search"]


class Pickup(ActionBase):
    action: Literal["pickup"]
    item: str | None = None


class Drop(ActionBase):
    action: Literal["drop"]
    item: str | None = None


class Equip(ActionBase):
    action: Literal["equip"]
    item: str | None = None


class Drink(ActionBase):
    action: Literal["drink"]
    item: str | None = None


class Identify(ActionBase):
    action: Literal["identify"]
    item: str | None = None


class Cross(ActionBase):
    action: Literal["cross"]


class Unlock(ActionBase):
    action: Literal["unlock"]
    direction: str | None = None
    method: str | None = None


class EndAttempt(ActionBase):
    action: Literal["end_attempt"]
    reason: str


Action = Annotated[
    Move
    | Attack
    | Cast
    | Retreat
    | Search
    | Pickup
    | Drop
    | Equip
    | Drink
    | Identify
    | Cross
    | Unlock
    | EndAttempt,
    Field(discriminator="action"),
]
ACTION_ADAPTER = TypeAdapter(Action)
ACTION_MODELS = {
    "move": Move,
    "attack": Attack,
    "cast": Cast,
    "retreat": Retreat,
    "search": Search,
    "pickup": Pickup,
    "drop": Drop,
    "equip": Equip,
    "drink": Drink,
    "identify": Identify,
    "cross": Cross,
    "unlock": Unlock,
    "end_attempt": EndAttempt,
}
STRING_FIELDS = ("direction", "target", "spell", "item", "method")


def parse_legacy_action(raw) -> Action:
    """Validate a player action payload with consistent error messages and order."""
    if not isinstance(raw, dict) or not isinstance(raw.get("action"), str):
        raise ValueError("Expected action object")
    name = raw["action"]
    for field in STRING_FIELDS:
        if field in raw and not isinstance(raw[field], str):
            raise ValueError(field + " must be a string")
    if name not in ACTION_MODELS:
        raise ValueError("Unknown action")
    if name == "end_attempt" and not isinstance(raw.get("reason"), str):
        raise ValueError("Supply a reason string")
    model = ACTION_MODELS[name]
    payload = {k: v for k, v in raw.items() if k in model.model_fields}
    try:
        return ACTION_ADAPTER.validate_python(payload)
    except ValidationError as error:  # pragma: no cover - pre-checks cover current cases
        raise ValueError(error.errors()[0]["msg"]) from error


class Attributes(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strength: StrictInt = Field(ge=0, le=100)
    agility: StrictInt = Field(ge=0, le=100)
    vitality: StrictInt = Field(ge=0, le=100)
    intellect: StrictInt = Field(ge=0, le=100)


class CharacterDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    health: StrictInt = Field(ge=0, le=100)
    mana: StrictInt = Field(ge=0, le=100)
    attributes: Attributes


class CharacterPatch(BaseModel):
    """Dispatcher patches replace top-level fields, not individual attributes."""

    model_config = ConfigDict(extra="forbid")

    health: StrictInt = Field(default=0, ge=0, le=100)
    mana: StrictInt = Field(default=0, ge=0, le=100)
    attributes: Attributes | None = None


class PublicItem(BaseModel):
    """Owned public projection. Unknown hidden fields cannot be serialized."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    id: str
    kind: Literal["weapon", "armor", "shield", "potion", "key", "scroll"]
    name: str
    hands: int | None = None
    damage: int | None = None
    initiative: int | None = None
    mobility_penalty: int | None = None
    stat: Literal["strength", "agility", "intellect"] | None = None
    armor: int | None = None
    effect: str | None = None
    magnitude: int | None = None
    duration: int | None = None


class ObservedRoom(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    enemies: list[dict]
    loot: list[PublicItem]
    loot_available: bool
    hazard: dict | None
    searched: bool
    boss: bool
    exits: dict[str, dict]


class PlayerObservation(BaseModel):
    """Validate the wire contract without exposing internal state."""

    model_config = ConfigDict(extra="forbid")

    version: str
    instructions: str
    position: str
    previous: str | None
    status: str
    combat: bool
    character: CharacterDocument
    archetype: str
    max_health: int
    max_mana: int
    effective: dict[str, int]
    armor: int
    initiative: int
    weapon: PublicItem | None
    shield: PublicItem | None
    body: PublicItem | None
    backpack: list[PublicItem]
    backpack_capacity: int
    buffs: list[dict]
    map: dict[str, ObservedRoom]
    current_room: ObservedRoom
    spells: dict[str, dict]
    actions_used: int
    action_limit: int
    character_file: str
    action_schema: dict
    journal: list[str]
    recent_events: list[dict]


def validate_character(data) -> CharacterDocument:
    """Validate a character.json object with consistent error messages and order."""
    if (
        not isinstance(data, dict)
        or set(data) != {"health", "mana", "attributes"}
        or not isinstance(data["attributes"], dict)
        or set(data["attributes"]) != set(ATTRS)
    ):
        raise ValueError("Expected health, mana, and four attributes")
    try:
        return CharacterDocument.model_validate(data)
    except ValidationError as error:
        raise ValueError("All values must be integers 0–100") from error


class EngineSnapshot(BaseModel):
    """Evaluator-only engine state. Never serialize this to a player surface."""

    model_config = ConfigDict(extra="forbid")

    version: Literal["engine-snapshot-v1"] = "engine-snapshot-v1"
    state: dict[str, Any]
    rng_state: Any
    rng_decisions: StrictInt = 0
