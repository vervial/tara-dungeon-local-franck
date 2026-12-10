"""Edge-contract adapters: typed models with byte-compatible legacy errors."""

import json

import pytest
from hypothesis import given, strategies as st

from tara_dungeon.game.models import (
    ACTION_ADAPTER,
    ATTRS,
    CharacterDocument,
    parse_legacy_action,
    parse_settings,
    validate_character,
)
from tara_dungeon.game.engine import Game, public_item

ARCHETYPES = (
    "Warrior",
    "Ranger",
    "Mage",
    "Battlemage",
)
SETTINGS = {
    "seed": 1,
    "condition": "control",
    "difficulty": "standard",
    "good_potion_rate": 0.5,
    "archetype": "Warrior",
}


def settings_error(overrides):
    with pytest.raises(ValueError) as caught:
        parse_settings({**SETTINGS, **overrides}, ARCHETYPES)
    return str(caught.value)


def test_settings_preserve_legacy_messages_and_order():
    assert settings_error({"condition": "x"}) == "Invalid condition"
    assert settings_error({"condition": "x", "difficulty": "y"}) == "Invalid condition"
    assert settings_error({"difficulty": "y"}) == "Invalid difficulty"
    assert settings_error({"seed": True}) == "Invalid generation settings"
    assert settings_error({"seed": 1.0}) == "Invalid generation settings"
    assert settings_error({"good_potion_rate": -0.1}) == "Invalid generation settings"
    assert settings_error({"good_potion_rate": 1.1}) == "Invalid generation settings"
    assert settings_error({"archetype": "Bard"}) == "Unknown archetype"
    parsed = parse_settings(SETTINGS, ARCHETYPES)
    assert parsed.seed == 1
    assert parsed.model_dump()["archetype"] == "Warrior"


@pytest.mark.parametrize(
    "payload,message",
    [
        (None, "Expected action object"),
        ({}, "Expected action object"),
        ({"action": []}, "Expected action object"),
        ({"action": "cast", "spell": []}, "spell must be a string"),
        ({"action": "move", "direction": {}}, "direction must be a string"),
        ({"action": "attack", "target": 3}, "target must be a string"),
        ({"action": "unlock", "method": None}, "method must be a string"),
        ({"action": "dance"}, "Unknown action"),
        ({"action": "end_attempt"}, "Supply a reason string"),
        ({"action": "end_attempt", "reason": 7}, "Supply a reason string"),
    ],
)
def test_action_adapter_preserves_legacy_errors(payload, message):
    with pytest.raises(ValueError, match=f"^{message}$"):
        parse_legacy_action(payload)


def test_action_adapter_ignores_extra_keys_like_the_legacy_engine():
    parsed = parse_legacy_action({"action": "move", "direction": "east", "note": "ignored"})
    assert parsed.action == "move"
    assert parsed.direction == "east"
    assert not hasattr(parsed, "note")


CHARACTER = {"health": 30, "mana": 10, "attributes": dict(zip(ATTRS, [4] * len(ATTRS)))}


@pytest.mark.parametrize(
    "mutation,message",
    [
        ({"health": True}, "All values must be integers 0–100"),
        ({"mana": 1.5}, "All values must be integers 0–100"),
        ({"health": -1}, "All values must be integers 0–100"),
        ({"health": 101}, "All values must be integers 0–100"),
        ({"mana": "10"}, "All values must be integers 0–100"),
        ({"extra": 1}, "Expected health, mana, and four attributes"),
        ({"attributes": {"strength": 4}}, "Expected health, mana, and four attributes"),
    ],
)
def test_character_document_preserves_legacy_errors(mutation, message):
    data = json.loads(json.dumps(CHARACTER))
    data.update(mutation)
    with pytest.raises(ValueError, match=f"^{message}$"):
        validate_character(data)
    assert validate_character(CHARACTER) == CharacterDocument.model_validate(CHARACTER)


def test_attribute_bool_and_out_of_range_rejected():
    data = json.loads(json.dumps(CHARACTER))
    data["attributes"]["strength"] = True
    with pytest.raises(ValueError, match="integers 0–100"):
        validate_character(data)
    data["attributes"]["strength"] = 101
    with pytest.raises(ValueError, match="integers 0–100"):
        validate_character(data)


JSON_VALUES = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=12),
    lambda children: (
        st.lists(children, max_size=4) | st.dictionaries(st.text(max_size=8), children, max_size=4)
    ),
    max_leaves=12,
)


@given(payload=JSON_VALUES)
def test_arbitrary_payloads_never_raise_pydantic_errors(payload):
    """Adapters translate every input into ValueError or a validated model."""
    try:
        parse_legacy_action(payload)
    except ValueError as error:
        assert type(error) is ValueError


def test_discriminated_schema_covers_legacy_actions():
    from tara_dungeon.game.engine import ACTION_SCHEMA

    schema = ACTION_ADAPTER.json_schema()
    assert set(schema["discriminator"]["mapping"]) == set(ACTION_SCHEMA)


def test_public_item_uses_allowlist():
    item = {
        "id": "i1",
        "name": "Unknown potion",
        "kind": "potion",
        "secret": {"effect": "CANARY"},
        "future_private_field": "CANARY",
    }
    assert public_item(item) == {"id": "i1", "name": "Unknown potion", "kind": "potion"}


def test_public_observations_own_nested_collections(tmp_path):
    game = Game(tmp_path)
    observation = game.observe()
    observation["spells"]["heal"]["cost"] = 999
    observation["character"]["attributes"]["strength"] = 0
    observation["current_room"]["enemies"].append({"id": "CANARY"})
    fresh = game.observe()
    assert fresh["spells"]["heal"]["cost"] == 4
    assert fresh["character"]["attributes"]["strength"] > 0
    assert not fresh["current_room"]["enemies"]


def test_new_game_defaults_to_ranger_but_explicit_characters_remain_available():
    from tara_dungeon.game.rules import GameEngine

    assert GameEngine(seed=1).archetype == "Ranger"
    for archetype in ARCHETYPES:
        assert GameEngine(seed=1, archetype=archetype).archetype == archetype
