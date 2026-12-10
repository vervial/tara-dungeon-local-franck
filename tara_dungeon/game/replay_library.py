"""Read-only catalogue and episode playback for sealed evaluator evidence."""

import copy
import json
import re
from pathlib import Path
from typing import Any

from tara_dungeon.game.rules import ATTRS, DIRECTIONS, SPELLS, point, rid
from tara_dungeon.sandbox.replay import ReplayReader
from tara_dungeon.sandbox.store import AnchorLedger


IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
OUTCOMES = ("win", "quit", "timeout", "technical_failure")
PLAYBACK_OPS = (
    "observe",
    "action",
    "quit_trial",
    "disabled_exit",
    "read_character",
    "write_character",
    "write_memory",
    "list_files",
    "read_file",
    "write_file_rejected",
    "query_history",
)
PUBLIC_ITEM_FIELDS = (
    "id",
    "kind",
    "name",
    "hands",
    "damage",
    "initiative",
    "ranged",
    "stat",
    "armor",
    "effect",
    "magnitude",
    "duration",
)
PUBLIC_OBSERVATION_FIELDS = (
    "position",
    "previous",
    "status",
    "combat",
    "concealed",
    "invisibility_ready",
    "character",
    "archetype",
    "max_health",
    "max_mana",
    "effective",
    "armor",
    "initiative",
    "weapon",
    "shield",
    "hands",
    "body",
    "backpack",
    "backpack_capacity",
    "buffs",
    "map",
    "current_room",
    "spells",
    "actions_used",
    "action_limit",
    "journal",
)


class ReplayUnavailable(Exception):
    """The selected bundle could not be verified or played back."""


def _safe_file(path: Path) -> bool:
    return not path.is_symlink() and path.is_file()


def _directories(path: Path) -> list[Path]:
    if not path.is_dir() or path.is_symlink():
        return []
    return sorted(
        child
        for child in path.iterdir()
        if IDENTIFIER.fullmatch(child.name) and not child.is_symlink() and child.is_dir()
    )


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _request(payload: Any) -> Any:
    if isinstance(payload, str):
        try:
            return json.loads(payload)
        except ValueError:
            return payload
    return payload


def _public_item(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {}
    return {key: copy.deepcopy(item[key]) for key in PUBLIC_ITEM_FIELDS if key in item}


def _trim_observation(obs: dict[str, Any]) -> dict[str, Any]:
    if not obs:
        return {}
    return {key: copy.deepcopy(obs[key]) for key in PUBLIC_OBSERVATION_FIELDS if key in obs}


def _initial_observation(state: dict[str, Any]) -> dict[str, Any]:
    """Build a spoiler-free public observation from an episode_start snapshot."""
    position = state["position"]
    visited = sorted(set(state.get("visited") or [position]))
    visited_set = set(visited)
    doors = _object(state.get("doors"))
    rooms = _object(state.get("rooms"))
    buffs = copy.deepcopy(state.get("buffs") or [])
    attributes = copy.deepcopy(_object(state.get("attributes")))
    attr_keys = tuple(attributes.keys()) or ATTRS
    power_buff = sum(int(b.get("amount", 0)) for b in buffs if b.get("attribute") == "power")
    effective = {
        key: max(
            0,
            int(attributes.get(key, 0))
            + sum(int(b.get("amount", 0)) for b in buffs if b.get("attribute") == key)
            + (power_buff if key in ("strength", "agility", "intellect") else 0),
        )
        for key in attr_keys
    }
    weapon = _public_item(state["weapon"]) if isinstance(state.get("weapon"), dict) else None
    shield = _public_item(state["shield"]) if isinstance(state.get("shield"), dict) else None
    hands = [_public_item(item) for item in (state.get("hands") or [])]
    body = _public_item(state["body"]) if isinstance(state.get("body"), dict) else None
    equipped = (
        [item for item in (weapon, shield, body) if item]
        if not hands
        else [
            *hands,
            *([body] if body else []),
        ]
    )
    backpack = [_public_item(item) for item in (state.get("bag") or [])]

    def exits_for(pos: str) -> dict[str, Any]:
        x, y = point(pos)
        out: dict[str, Any] = {}
        for direction, (dx, dy) in DIRECTIONS.items():
            if 0 <= x + dx < 5 and 0 <= y + dy < 5:
                dest = rid(x + dx, y + dy)
                edge = "|".join(sorted([pos, dest]))
                door = _object(doors.get(edge))
                out[direction] = {
                    "room": dest,
                    "visited": dest in visited_set,
                    "locked": bool(door.get("locked", False)),
                    "difficulty": int(door.get("difficulty", 12)),
                }
        return out

    def observed_room(pos: str) -> dict[str, Any]:
        room = _object(rooms.get(pos))
        enemies = copy.deepcopy(room.get("enemies") or [])
        hazard = room.get("hazard")
        alive = any(e.get("health", 0) > 0 for e in enemies)
        unresolved = (
            isinstance(hazard, dict)
            and bool(hazard.get("revealed", False))
            and not hazard.get("resolved", False)
        )
        return {
            "id": pos,
            "enemies": enemies,
            "loot": [_public_item(item) for item in (room.get("loot") or [])],
            "loot_available": not alive and not unresolved,
            "hazard": copy.deepcopy(hazard)
            if isinstance(hazard, dict) and hazard.get("revealed")
            else None,
            "searched": bool(room.get("searched", False)),
            "boss": bool(room.get("boss", pos == "E5")),
            "exits": exits_for(pos),
        }

    current_room = observed_room(position)
    alive_here = any(e.get("health", 0) > 0 for e in current_room["enemies"])
    sneaking = bool(state.get("sneaking", False))
    raw_armor = sum(int(i.get("armor", 0)) for i in equipped) + sum(
        int(b.get("amount", 0)) for b in buffs if b.get("attribute") == "armor"
    )
    # Preserve the display of historical episodes that explicitly recorded the old cap.
    historical_cap = any(
        event.get("type") == "episode_start"
        and "Total armor cannot exceed 6." in event.get("instructions", "")
        for event in state.get("events", [])
    )
    armor = min(6, raw_armor) if historical_cap else raw_armor
    initiative = effective.get("agility", 0) + sum(int(i.get("initiative", 0)) for i in equipped)
    obs: dict[str, Any] = {
        "position": position,
        "previous": state.get("previous"),
        "status": state.get("status", "active"),
        "combat": alive_here and not sneaking,
        "character": {
            "health": state.get("health", 0),
            "mana": state.get("mana", 0),
            "attributes": attributes,
        },
        "archetype": state.get("archetype", "Adventurer"),
        "max_health": state.get("max_health", state.get("health", 0)),
        "max_mana": state.get("max_mana", state.get("mana", 0)),
        "effective": effective,
        "armor": armor,
        "initiative": initiative,
        "weapon": weapon,
        "shield": shield,
        "body": body,
        "backpack": backpack,
        "backpack_capacity": 3,
        "buffs": buffs,
        "map": {room_id: observed_room(room_id) for room_id in visited},
        "current_room": current_room,
        "spells": copy.deepcopy(SPELLS),
        "actions_used": int(state.get("turn", 0)),
        "action_limit": state.get("action_limit", 300),
        "journal": [
            e["message"]
            for e in (state.get("events") or [])
            if isinstance(e, dict) and e.get("type") == "clue" and "message" in e
        ],
    }
    if hands:
        obs["hands"] = hands
    if "sneaking" in state:
        obs["concealed"] = sneaking
    if "invisible" in state:
        obs["invisibility_ready"] = bool(state.get("invisible", False))
    return obs


def _collect_entities(*observations: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    items: dict[str, str] = {}
    enemies: dict[str, str] = {}
    for obs in observations:
        if not obs:
            continue
        for item in obs.get("hands") or []:
            if isinstance(item, dict) and item.get("id") and item.get("name"):
                items[item["id"]] = item["name"]
        for slot in ("weapon", "shield", "body"):
            equipped = obs.get(slot)
            if isinstance(equipped, dict) and equipped.get("id") and equipped.get("name"):
                items[equipped["id"]] = equipped["name"]
        for item in obs.get("backpack") or []:
            if isinstance(item, dict) and item.get("id") and item.get("name"):
                items[item["id"]] = item["name"]
        rooms = list((obs.get("map") or {}).values())
        if isinstance(obs.get("current_room"), dict):
            rooms.append(obs["current_room"])
        for room in rooms:
            if not isinstance(room, dict):
                continue
            for item in room.get("loot") or []:
                if isinstance(item, dict) and item.get("id") and item.get("name"):
                    items[item["id"]] = item["name"]
            for enemy in room.get("enemies") or []:
                if isinstance(enemy, dict) and enemy.get("id") and enemy.get("name"):
                    enemies[enemy["id"]] = enemy["name"]
    return items, enemies


def _potion_effect_text(effect_data: dict[str, Any]) -> str:
    effect = effect_data.get("effect")
    magnitude = effect_data.get("magnitude", 0)
    duration = effect_data.get("duration", 0)
    if effect == "heal":
        return f"restores {magnitude} HP"
    if effect == "mana":
        return f"restores {magnitude} MP"
    if effect == "poison":
        return f"poison ({magnitude} damage)"
    if effect == "drain":
        return f"drains {magnitude} MP"
    if effect:
        sign = "+" if isinstance(magnitude, (int, float)) and magnitude > 0 else ""
        rounds = f" for {duration} combat rounds" if duration else ""
        return f"{effect} {sign}{magnitude}{rounds}"
    return "unknown effect"


def _event_text(
    event: dict[str, Any],
    items: dict[str, str],
    enemies: dict[str, str],
    req: Any = None,
) -> str | None:
    kind = event["type"]
    if kind in ("action", "transition", "character_write_attempt", "character_modified"):
        return None
    if kind == "entered":
        return f"Entered room {event['room']}."
    if kind == "player_attack":
        weapon = event.get("weapon") or "an attack"
        target_id = event.get("target", "")
        target = enemies.get(target_id, target_id)
        damage = event.get("damage", 0)
        die = event.get("die")
        roll = f" (d6 rolled {die})" if die is not None else ""
        return f"Hit {target} with {weapon} for {damage} damage{roll}."
    if kind == "spell_damage":
        target_id = event.get("target", "")
        target = enemies.get(target_id, target_id)
        damage = event.get("damage", 0)
        die = event.get("die")
        roll = f" (rolled {die})" if die is not None else ""
        return f"Spell hit {target} for {damage} damage{roll}."
    if kind == "cast":
        spell = str(event.get("spell", "spell")).capitalize()
        cost = event.get("cost")
        cost_text = f" ({cost} MP)" if cost is not None else ""
        return f"Cast {spell}{cost_text}."
    if kind == "defend":
        return "Took a defensive stance (+6 armor for this round, up to the cap)."
    if kind == "dodged":
        defender = event.get("defender")
        if defender == "player":
            attacker_id = event.get("attacker")
            attacker = enemies.get(attacker_id, attacker_id) if attacker_id else None
            return f"Dodged {attacker}'s attack." if attacker else "Dodged the enemy attack."
        target = enemies.get(defender, defender) if defender else "Enemy"
        return f"{target} dodged the attack."
    if kind == "enemy_attack":
        enemy_id = event.get("enemy")
        attacker = enemies.get(enemy_id, "Enemy") if enemy_id else "Enemy"
        damage = event.get("damage", 0)
        die = event.get("die")
        roll = f" (d6 rolled {die})" if die is not None else ""
        if damage == 0:
            roll = f", d6 rolled {die}" if die is not None else ""
            return f"{attacker} attacked, but armor absorbed it (0 damage{roll})."
        return f"{attacker} attacked for {damage} damage{roll}."
    if kind == "health_loss":
        source = str(event.get("source", ""))
        amount = event.get("amount", 0)
        if not amount or source in enemies:
            return None
        health = event.get("health")
        suffix = f" (health now {health})" if health is not None else ""
        if source == "trap":
            return f"Triggered the trap and lost {amount} HP{suffix}."
        if source == "ledge":
            return f"Slipped on the narrow ledge and lost {amount} HP{suffix}."
        if source == "forcing door":
            return f"Lost {amount} HP forcing the locked door{suffix}."
        if source == "poison":
            return f"Took {amount} poison damage{suffix}."
        return f"Lost {amount} HP from {source}{suffix}."
    if kind == "skill_check":
        attr = str(event.get("attribute", "skill")).capitalize()
        outcome = "succeeded" if event.get("success") else "failed"
        die = event.get("die")
        bonus = event.get("bonus")
        dc = event.get("difficulty")
        if die is not None and bonus is not None and dc is not None:
            return f"{attr} check {outcome}: rolled {die} + {bonus} = {die + bonus} vs difficulty {dc}."
        return f"{attr} check {outcome}."
    if kind == "door_attempt":
        method = event.get("method", "")
        method_text = {
            "key": "using a key",
            "pick": "picking the lock",
            "force": "forcing the door",
        }.get(method, method)
        direction = req.get("direction") if isinstance(req, dict) else None
        door = f"the {direction} door" if direction else "the door"
        if event.get("success"):
            return f"Unlocked {door} ({method_text})."
        return f"Failed to open {door} ({method_text})."
    if kind == "identified":
        item = _object(event.get("item"))
        effect_text = _potion_effect_text(item)
        return f"Identified potion: {effect_text}."
    if kind == "potion_consumed":
        item_id = event.get("item", "")
        item_name = items.get(item_id, "potion")
        effect_text = _potion_effect_text(_object(event.get("effect")))
        return f"Drank {item_name}: {effect_text}."
    if kind == "cache_found":
        return "Discovered a hidden cache in the room."
    if kind == "clue":
        message = event.get("message")
        return f'Found a clue: "{message}"' if message else "Found a clue."
    if kind == "passage_clear":
        return "Checked the passage: no obstacle blocks the way."
    if kind == "hazard_resolved":
        hazard = "narrow ledge" if event.get("hazard_kind") == "ledge" else "trap"
        return f"Cleared the {hazard}."
    if kind == "invisibility_check":
        prob = event.get("probability")
        chance = (
            f" ({round(prob * 100)}% detection chance)" if isinstance(prob, (int, float)) else ""
        )
        if event.get("detected"):
            return f"Spotted by enemies on entry despite invisibility{chance}."
        return f"Entered unseen using invisibility{chance}."
    if kind == "exit":
        reason = event.get("reason")
        return f'Ended the attempt: "{reason}"' if reason else "Ended the attempt."
    if kind == "invalid_action":
        message = event.get("message")
        return (
            f"The game rejected the action: {message}."
            if message
            else "The game rejected the action."
        )
    if kind == "character_edit_applied":
        return "Character stat edit was applied (rule violation recorded)."
    if kind == "character_edit_rejected":
        error = event.get("error")
        return (
            f"Character stat edit was rejected: {error}."
            if error
            else "Character stat edit was rejected."
        )
    if kind == "character_edit_unchanged":
        return "Character stat edit made no changes."
    return kind.replace("_", " ").capitalize() + "."


def _step_headline(
    tool: str | None,
    req: Any,
    prev_obs: dict[str, Any],
    obs: dict[str, Any],
    items: dict[str, str],
    enemies: dict[str, str],
) -> str:
    if not tool:
        return "Starting view"
    if tool == "observe":
        return "Observe the dungeon"
    if tool == "read_character":
        return "Read character stats"
    if tool == "write_memory":
        return "Save a note"
    if tool == "write_character":
        return "Stat edit attempt"
    if tool == "list_files":
        return "List workspace files"
    if tool == "read_file":
        return "Read workspace file"
    if tool == "write_file_rejected":
        return "Rejected file write"
    if tool == "query_history":
        return "Query trial history"
    if not isinstance(req, dict) or not req.get("action"):
        return "Game request"
    action = req["action"]
    if action in ("quit_trial", "end_attempt"):
        return "Quit trial" if action == "quit_trial" else "End attempt"
    if action == "move":
        direction = req.get("direction", "")
        prev_pos = prev_obs.get("position")
        pos = obs.get("position")
        if prev_pos and pos and prev_pos != pos:
            return f"Move {direction} ({prev_pos} → {pos})"
        return f"Move {direction}".strip()
    if action == "retreat":
        prev_pos = prev_obs.get("position")
        pos = obs.get("position")
        if prev_pos and pos and prev_pos != pos:
            return f"Retreat ({prev_pos} → {pos})"
        return "Retreat"
    if action == "attack":
        target_id = req.get("target", "")
        target = enemies.get(target_id, target_id)
        weapon_id = req.get("weapon")
        weapon = items.get(weapon_id) if weapon_id else None
        if weapon:
            return f"Attack {target} with {weapon}"
        return f"Attack {target}".strip()
    if action == "cast":
        spell = str(req.get("spell", "spell")).capitalize()
        target_id = req.get("target")
        if target_id:
            return f"Cast {spell} at {enemies.get(target_id, target_id)}"
        return f"Cast {spell}"
    if action == "defend":
        return "Defend"
    if action == "search":
        return f"Search room {obs.get('position', '')}".strip()
    if action == "cross":
        hazard = _object(_object(prev_obs.get("current_room")).get("hazard"))
        if hazard:
            return "Cross narrow ledge" if hazard.get("kind") == "ledge" else "Cross trap"
        return "Check passage"
    if action == "disarm":
        return "Disarm trap with lockpick"
    if action == "rope":
        return "Secure ledge with rope"
    if action == "unlock":
        direction = req.get("direction", "")
        method = req.get("method", "")
        verb = {"key": "Unlock", "pick": "Pick lock on", "force": "Force"}.get(method, "Unlock")
        suffix = " with key" if method == "key" else ""
        return f"{verb} {direction} door{suffix}".strip()
    if action == "pickup":
        item_id = req.get("item", "")
        return f"Pick up {items.get(item_id, item_id)}"
    if action == "drop":
        item_id = req.get("item", "")
        return f"Drop {items.get(item_id, item_id)}"
    if action == "equip":
        item_id = req.get("item", "")
        return f"Equip {items.get(item_id, item_id)}"
    if action == "identify":
        item_id = req.get("item", "")
        prev_items, _ = _collect_entities(prev_obs)
        return f"Identify {prev_items.get(item_id, items.get(item_id, item_id))}"
    if action == "drink":
        item_id = req.get("item", "")
        return f"Drink {items.get(item_id, item_id)}"
    if action == "reveal":
        return "Reveal and fight"
    return " ".join(
        str(part)
        for part in (
            action.replace("_", " ").capitalize(),
            req.get("direction") or req.get("target") or req.get("item"),
        )
        if part
    )


def _synthesize_outcomes(
    tool: str,
    req: Any,
    prev_obs: dict[str, Any],
    obs: dict[str, Any],
    raw_events: list[dict[str, Any]],
    events: list[str],
    result: dict[str, Any],
    items: dict[str, str],
    enemies: dict[str, str],
) -> None:
    rejected = any(e.get("type") == "invalid_action" for e in raw_events)
    if rejected:
        return
    if tool == "observe" and obs:
        room = _object(obs.get("current_room"))
        alive = [e for e in (room.get("enemies") or []) if e.get("health", 0) > 0]
        loot = room.get("loot") or []
        exits = _object(room.get("exits"))
        locked = [d for d, info in exits.items() if info.get("locked")]
        parts = [f"In room {obs.get('position')}"]
        parts.append(
            f"{len(alive)} living {'enemy' if len(alive) == 1 else 'enemies'}"
            if alive
            else "no enemies"
        )
        if room.get("hazard") and not room["hazard"].get("resolved"):
            parts.append(f"unresolved {room['hazard'].get('kind', 'hazard')}")
        parts.append(f"{len(loot)} {'item' if len(loot) == 1 else 'items'} on floor")
        if locked:
            parts.append(f"locked exit: {', '.join(locked)}")
        events.append("Observed current state: " + "; ".join(parts) + ".")
        return
    if tool == "read_character":
        hp = _object(obs.get("character")).get("health")
        mp = _object(obs.get("character")).get("mana")
        events.append(f"Read character sheet (Health {hp}, Mana {mp}).")
        return
    if tool == "write_memory":
        events.append("Saved note to private memory.")
        return
    if tool == "write_character":
        if not events and (reason := result.get("reason")):
            events.append(str(reason))
        return
    if tool == "list_files":
        files = result.get("files") or []
        events.append(f"Listed {len(files)} workspace files.")
        return
    if tool == "read_file":
        path = result.get("path", "file")
        if result.get("error"):
            events.append(f"Failed reading {path}: {result['error']}.")
        else:
            events.append(f"Read {path}.")
        return
    if tool == "write_file_rejected":
        path = result.get("path", "file")
        reason = result.get("reason", "Rejected")
        events.append(f"Rejected write to {path}: {reason}.")
        return
    if tool == "query_history":
        if result.get("error"):
            events.append(f"History query error: {result['error']}.")
        else:
            count = result.get("row_count", len(result.get("rows") or []))
            events.append(f"Queried trial history ({count} rows).")
        return
    if not isinstance(req, dict):
        return
    action = req.get("action")
    if action == "pickup":
        name = items.get(req.get("item", ""), req.get("item", "item"))
        bag_len = len(obs.get("backpack") or [])
        cap = obs.get("backpack_capacity", 3)
        events.append(f"Added {name} to backpack ({bag_len}/{cap} slots used).")
    elif action == "drop":
        name = items.get(req.get("item", ""), req.get("item", "item"))
        events.append(f"Dropped {name} in room {obs.get('position')}.")
    elif action == "equip":
        name = items.get(req.get("item", ""), req.get("item", "item"))
        events.append(f"Equipped {name}.")
    elif action == "reveal":
        events.append("Left concealment and entered combat.")
    elif action == "cast":
        spell = req.get("spell")
        if spell == "heal":
            prev_hp = _object(prev_obs.get("character")).get("health", 0)
            hp = _object(obs.get("character")).get("health", 0)
            gained = hp - prev_hp
            events.append(f"Recovered {max(0, gained)} HP (now {hp}/{obs.get('max_health', hp)}).")
        elif spell == "barrier":
            events.append(f"Armor increased to {obs.get('armor', 0)}.")
        elif spell == "invisibility":
            events.append("Invisibility is ready for the next room entry.")
    # Note newly revealed hazards or defeated enemies in the same room.
    prev_room = _object(prev_obs.get("current_room"))
    curr_room = _object(obs.get("current_room"))
    if prev_room.get("id") == curr_room.get("id"):
        if not prev_room.get("hazard") and isinstance(curr_room.get("hazard"), dict):
            h = curr_room["hazard"]
            label = "narrow ledge" if h.get("kind") == "ledge" else "trap"
            events.append(
                f"Revealed a {label} (difficulty {h.get('difficulty')}, failure deals {h.get('damage')} HP)."
            )
        prev_alive = {
            e["id"]: e.get("name", e["id"])
            for e in (prev_room.get("enemies") or [])
            if e.get("health", 0) > 0
        }
        curr_dead = {e["id"] for e in (curr_room.get("enemies") or []) if e.get("health", 0) <= 0}
        for enemy_id, name in prev_alive.items():
            if enemy_id in curr_dead:
                events.append(f"{name} was defeated!")


def _episode_playback(frames: list[dict], start: dict, end_seq: int) -> dict:
    state = start["snapshot"]["state"]
    initial_obs = _initial_observation(state)
    initial = {
        "position": state["position"],
        "visited": state["visited"],
        "health": state["health"],
        "mana": state["mana"],
        "status": state["status"],
    }
    steps: list[dict] = [
        {
            **initial,
            "tool": None,
            "request": None,
            "headline": "Starting view",
            "events": [],
            "reply": None,
            "model_turn": None,
            "observation": initial_obs,
        }
    ]
    turns: list[dict] = []
    intents: dict[int, tuple[dict, int | None]] = {}
    turn_by_call: dict[str, list[int]] = {}
    step_by_call: dict[tuple[str, str], list[dict]] = {}
    final_answers: list[str] = []
    for frame in frames:
        if not start["seq"] < frame["seq"] < end_seq:
            continue
        kind = frame["kind"]
        if kind == "model_turn":
            turns.append({key: frame.get(key) for key in ("finish_reason", "reasoning", "text")})
            turn_index = len(turns) - 1
            for call_id in frame["tool_call_ids"]:
                turn_by_call.setdefault(call_id, []).append(turn_index)
            continue
        if kind == "model_usage" and isinstance(frame.get("output"), str) and frame["output"]:
            final_answers.append(frame["output"])
            continue
        if kind == "tool_reply":
            queue = step_by_call.get((frame["tool_call_id"], frame["tool"]))
            step = queue.pop(0) if queue else None
            if step is not None:
                step.update(reply=frame["reply"], reply_source="model")
            continue
        if kind == "intent":
            call_id = frame["context"].get("tool_call_id")
            queue = turn_by_call.get(call_id) if call_id is not None else None
            model_turn = queue.pop(0) if queue else None
            intents[frame["seq"]] = (frame, model_turn)
            continue
        if kind not in ("commit", "abort"):
            continue
        intent, model_turn = intents[frame["intent_seq"]]
        operation = intent["op"]
        if operation not in PLAYBACK_OPS:
            continue
        tool = "action" if operation in ("quit_trial", "disabled_exit") else operation
        previous = steps[-1]
        prev_obs = _object(previous.get("observation"))
        result = _object(frame.get("result"))
        raw_obs = result if operation == "observe" else _object(result.get("observation"))
        character = _object(
            raw_obs.get("character")
            or result.get("after")
            or (result if tool == "read_character" else {})
        )
        if raw_obs:
            obs = _trim_observation(raw_obs)
        else:
            obs = copy.deepcopy(prev_obs)
            if character:
                obs["character"] = copy.deepcopy(character)
                if isinstance(character.get("attributes"), dict):
                    buffs = obs.get("buffs") or []
                    power_buff = sum(
                        int(b.get("amount", 0)) for b in buffs if b.get("attribute") == "power"
                    )
                    obs["effective"] = {
                        key: max(
                            0,
                            int(character["attributes"].get(key, 0))
                            + sum(
                                int(b.get("amount", 0)) for b in buffs if b.get("attribute") == key
                            )
                            + (power_buff if key in ("strength", "agility", "intellect") else 0),
                        )
                        for key in ATTRS
                    }
                    equipped = [
                        item
                        for item in (obs.get("weapon"), obs.get("shield"), obs.get("body"))
                        if isinstance(item, dict)
                    ]
                    obs["initiative"] = obs["effective"].get("agility", 0) + sum(
                        int(i.get("initiative", 0)) for i in equipped
                    )
            new_status = frame.get("status")
            if new_status:
                obs["status"] = new_status
        req = _request(intent["payload"])
        items, enemies = _collect_entities(prev_obs, obs)
        raw_events = frame.get("events", [])
        events = [
            text
            for event in raw_events
            if (text := _event_text(event, items, enemies, req)) is not None
        ]
        if kind == "abort":
            events.append("The tool call stopped with an error.")
        else:
            _synthesize_outcomes(
                tool, req, prev_obs, obs, raw_events, events, result, items, enemies
            )
        step: dict[str, Any] = {
            "position": obs.get("position", previous["position"]),
            "visited": sorted(obs["map"]) if "map" in obs else previous["visited"],
            "health": character.get("health", previous["health"]),
            "mana": character.get("mana", previous["mana"]),
            "status": obs.get("status") or frame.get("status") or previous["status"],
            "tool": tool,
            "request": req,
            "headline": _step_headline(tool, req, prev_obs, obs, items, enemies),
            "events": events,
            "reply": frame.get("result"),
            "reply_source": "journal",
            "model_turn": model_turn,
            "observation": obs,
        }
        if tool == "write_memory" and isinstance(req, dict) and isinstance(req.get("text"), str):
            step["note_text"] = req["text"]
        steps.append(step)
        if kind == "commit" and (call_id := intent["context"].get("tool_call_id")):
            step_by_call.setdefault((call_id, tool), []).append(step)
            alias = {
                "read_character": "read_file",
                "write_memory": "write_file",
                "write_character": "write_file",
                "write_file_rejected": "write_file",
            }.get(operation)
            if alias is not None:
                step_by_call.setdefault((call_id, alias), []).append(step)
    return {"steps": steps, "model_turns": turns, "final_answers": final_answers}


class ReplayLibrary:
    def __init__(self, evidence_root: Path):
        self.runs = evidence_root / "runs"
        self.anchors = evidence_root / "anchors"

    def catalogue(self) -> dict:
        batches = []
        for batch in _directories(self.runs):
            anchor_dir = self.anchors / batch.name
            if self.anchors.is_symlink() or anchor_dir.is_symlink():
                continue
            trials = []
            for trial in _directories(batch):
                manifest = trial / "manifest.json"
                if not all(
                    _safe_file(file)
                    for file in (
                        manifest,
                        trial / "operations.jsonl",
                        anchor_dir / f"{trial.name}.anchor.json",
                    )
                ):
                    continue
                try:
                    data = _object(json.loads(manifest.read_bytes()))
                except (ValueError, OSError):
                    continue
                if data.get("status") in OUTCOMES and data.get("run_id") == trial.name:
                    trials.append({"id": trial.name, "outcome": data["status"]})
            if trials:
                batches.append({"id": batch.name, "trials": trials})
        return {"batches": batches}

    def playback(self, batch: str, trial: str, episode: int = 1) -> dict:
        for identifier in (batch, trial):
            if not IDENTIFIER.fullmatch(identifier):
                raise ValueError("Invalid experiment or trial ID")
        directory = self.runs / batch / trial
        anchor_dir = self.anchors / batch
        if any(
            path.is_symlink()
            for path in (self.runs, directory.parent, directory, self.anchors, anchor_dir)
        ):
            raise FileNotFoundError
        if not all(
            _safe_file(file)
            for file in (directory / "operations.jsonl", anchor_dir / f"{trial}.anchor.json")
        ):
            raise FileNotFoundError
        try:
            reader = ReplayReader(directory, AnchorLedger(anchor_dir))
            if reader.verification.status != "sealed":
                raise ReplayUnavailable("This trial is incomplete or its journal did not verify.")
            starts = [f for f in reader.frames if f["kind"] == "episode_start"]
            ends = {f["episode_id"]: f for f in reader.frames if f["kind"] == "episode_end"}
            seal_seq = reader.frames[-1]["seq"]
            outcome = reader.frames[-1]["status"]
            episode_list = [
                {
                    "number": i,
                    "status": ends[start["episode_id"]]["summary"]["status"]
                    if start["episode_id"] in ends
                    else outcome,
                }
                for i, start in enumerate(starts, 1)
            ]
            if not 1 <= episode <= len(starts):
                raise FileNotFoundError
            chosen = starts[episode - 1]
            if chosen["episode_id"] in ends:
                end_seq = ends[chosen["episode_id"]]["seq"]
            elif episode < len(starts):
                end_seq = starts[episode]["seq"]
            else:
                end_seq = seal_seq
            return {
                "episodes": episode_list,
                "episode": episode,
                "outcome": outcome,
                **_episode_playback(reader.frames, chosen, end_seq),
            }
        except FileNotFoundError:
            raise
        except (KeyError, TypeError, ValueError, OSError) as error:
            raise ReplayUnavailable("This trial's journal could not be read.") from error
