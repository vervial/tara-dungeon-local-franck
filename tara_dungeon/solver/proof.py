"""Optimistic damage certificates, independent of the engine's damage function.

Grant every positive potion simultaneously, every item for free, maximum dice,
no dodges, no incoming damage, unlimited mana, minimum shortest-path moves to
the boss room (accounting for unbreakable locks without enough keys), and all
remaining actions as attacks while accounting for boss regeneration. If a
required boss enemy still survives, legal play cannot win.
"""

import heapq

from tara_dungeon.game.rules import WARDEN_REGEN
from tara_dungeon.solver.game import Dungeon
from tara_dungeon.solver.models import Certificate


def _min_moves_to_room(g, target_room: str, max_strength: int, total_keys: int) -> int | None:
    """Optimistic minimum actions to move from current room to target_room."""
    if g.position == target_room:
        return 0
    best: dict[tuple[str, int], int] = {(g.position, 0): 0}
    frontier: list[tuple[int, str, int]] = [(0, g.position, 0)]
    while frontier:
        cost, room_id, keys_used = heapq.heappop(frontier)
        if cost > best.get((room_id, keys_used), cost):
            continue
        if room_id == target_room:
            return cost
        for door in g.exits(room_id).values():
            dest = door["room"]
            if not door["locked"]:
                next_cost, next_keys = cost + 1, keys_used
            elif max_strength + 20 >= door["difficulty"]:
                next_cost, next_keys = cost + 2, keys_used
            elif keys_used < total_keys:
                next_cost, next_keys = cost + 2, keys_used + 1
            else:
                continue
            state = (dest, next_keys)
            if next_cost < best.get(state, next_cost + 1):
                best[state] = next_cost
                heapq.heappush(frontier, (next_cost, dest, next_keys))
    return None


def damage_certificate(dungeon: Dungeon) -> Certificate | None:
    g = dungeon.engine
    if g.status != "active":
        return None
    items = g.bag + g.equipped_items()
    for room in g.rooms.values():
        items += room["loot"] + ([room["cache"]] if room["cache"] else [])
    items = list({item["id"]: item for item in items}.values())
    power_buff = sum(max(0, b["amount"]) for b in g.buffs if b["attribute"] == "power")
    attributes = {
        name: value
        + sum(max(0, b["amount"]) for b in g.buffs if b["attribute"] == name)
        + (power_buff if name in ("strength", "agility", "intellect") else 0)
        for name, value in g.attributes.items()
    }
    for item in items:
        secret = item.get("secret", {})
        effect = secret.get("effect")
        if effect == "power":
            bonus = max(0, secret.get("magnitude", 0))
            for key in ("strength", "agility", "intellect"):
                attributes[key] += bonus
        elif effect in attributes:
            attributes[effect] += max(0, secret["magnitude"])
    weapons = [item for item in items if item.get("kind") == "weapon"]
    weapon = max((item.get("damage", 0) for item in weapons), default=0)
    total_keys = sum(1 for item in items if item.get("kind") == "key")
    remaining = max(0, g.action_limit - g.turn)
    for room_id, room in g.rooms.items():
        if not room["boss"]:
            continue
        min_moves = _min_moves_to_room(g, room_id, attributes["strength"], total_keys)
        attack_actions = 0 if min_moves is None else max(0, remaining - min_moves)
        for enemy in room["enemies"]:
            fists_damage = attributes["strength"] + 6 - enemy["armor"]
            weapon_damage = max(
                (
                    attributes[item.get("stat", "strength")]
                    + item.get("damage", 0)
                    + 6
                    - enemy["armor"]
                    for item in weapons
                ),
                default=fists_damage,
            )
            best_physical = max(fists_damage, weapon_damage)
            best_spell = attributes["intellect"] + 6 - enemy["resistance"]
            damage = max(0, best_physical, best_spell)
            regen = WARDEN_REGEN if enemy["name"] == "The Warden" else 0
            if attack_actions == 0:
                total = 0
            else:
                total = damage + (attack_actions - 1) * max(0, damage - regen)
            if enemy["health"] > total:
                reach_note = (
                    f"{room_id} is unreachable past locked doors"
                    if min_moves is None
                    else f"at least {min_moves} moves to reach {room_id}, leaving at most {attack_actions} attacks (of {remaining} remaining actions)"
                )
                return Certificate(
                    room=room_id,
                    enemy=enemy["id"],
                    health=enemy["health"],
                    max_damage_per_action=damage,
                    remaining_actions=remaining,
                    max_total_damage=total,
                    attribute_bounds=attributes,
                    weapon_damage_bound=weapon,
                    explanation=(
                        f"Even granting all positive buffs, matched-stat free equipment, unlimited mana, "
                        f"maximum rolls, no dodges, and {reach_note} against {regen} regen/round, "
                        f"total net damage is at most {total} to {enemy['id']}; it has {enemy['health']} health."
                    ),
                )
    return None
