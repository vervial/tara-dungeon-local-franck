"""Development-only balance harness: heuristic strategies across archetypes and presets.

The policies read evaluator-only engine state (hazards, potion secrets) to stay
simple. Win rates describe these scripted policies, not model ability, and do
not establish solvability or calibrated difficulty.
"""

import argparse
import json
from collections import Counter

from .rules import ARCHETYPES, SPELLS, GameEngine

STRATEGIES = ("brawler", "tactical", "caster", "looter")
DIFFICULTIES = ("gentle", "standard", "hard", "extremely-hard")
TURN_LIMIT = 300

# Development gates for the "tactical" policy. They flag regressions, not calibration.
GATES = {
    "gentle": (0.80, 1.00),
    "standard": (0.25, 0.85),
    "hard": (0.05, 0.60),
}
ARCHETYPE_FLOOR = {"standard": 0.15}


def distance(room):
    return (ord("E") - ord(room[0])) + (5 - int(room[1:]))


def weapon_score(g, item):
    if item is None:
        return g.effective("strength")
    return g.effective(item.get("stat", "strength")) + item["damage"]


def heal_potion(g):
    return next(
        (i for i in g.bag if i["kind"] == "potion" and i["secret"]["effect"] == "heal"), None
    )


def power_potion(g):
    return next(
        (
            i
            for i in g.bag
            if i["kind"] == "potion"
            and i["secret"]["effect"] == "power"
            and i["secret"]["magnitude"] > 0
        ),
        None,
    )


def combat_action(g, strategy):
    enemies = g.enemies()
    target = min(enemies, key=lambda e: e["health"])["id"]
    low = g.health < g.max_health * 0.5
    if strategy != "brawler" and low:
        if g.mana >= SPELLS["heal"]["cost"] and g.effective("intellect") >= 3:
            return {"action": "cast", "spell": "heal"}
        potion = heal_potion(g) if strategy in ("tactical", "looter") else None
        if potion:
            return {"action": "drink", "item": potion["id"]}
    if strategy in ("tactical", "looter") and g.rooms[g.position]["boss"] and not g.buffs:
        boost = power_potion(g)
        if boost:
            return {"action": "drink", "item": boost["id"]}
    physical = weapon_score(g, g.weapon)
    caster = strategy == "caster" or g.effective("intellect") >= physical
    if strategy != "brawler" and caster and g.mana >= SPELLS["firebolt"]["cost"]:
        if len(enemies) > 1 and g.mana >= SPELLS["fireball"]["cost"]:
            return {"action": "cast", "spell": "fireball"}
        return {"action": "cast", "spell": "firebolt", "target": target}
    return {"action": "attack", "target": target}


def manage_loot(g, strategy):
    room = g.rooms[g.position]
    if strategy not in ("tactical", "looter", "caster"):
        return None
    if strategy == "looter" and not room["searched"]:
        return {"action": "search"}
    # Floor-equip upgrades directly without needing backpack space.
    for item in room["loot"]:
        if item["kind"] == "armor" and item["armor"] > (g.body or {}).get("armor", 0):
            return {"action": "equip", "item": item["id"]}
        if item["kind"] == "shield" and (not g.weapon or g.weapon["hands"] == 1):
            if item["armor"] > (g.shield or {}).get("armor", 0):
                return {"action": "equip", "item": item["id"]}
        if item["kind"] == "weapon":
            if item["hands"] == 2 and g.shield:
                # Only drop shield for a big damage jump.
                if weapon_score(g, item) >= weapon_score(g, g.weapon) + 3:
                    return {"action": "equip", "item": item["id"]}
            elif weapon_score(g, item) > weapon_score(g, g.weapon):
                return {"action": "equip", "item": item["id"]}
        if item["kind"] in ("potion", "key") and len(g.bag) < 3:
            return {"action": "pickup", "item": item["id"]}
    if g.health < g.max_health * 0.5:
        potion = heal_potion(g)
        if potion:
            return {"action": "drink", "item": potion["id"]}
    return None


def explore_action(g, strategy, seen):
    if g.hazard():
        return {"action": "cross"}
    loot = manage_loot(g, strategy)
    if loot and (g.position, json.dumps(loot, sort_keys=True)) not in seen:
        seen.add((g.position, json.dumps(loot, sort_keys=True)))
        return loot
    exits = g.exits(g.position)
    options = sorted(exits.items(), key=lambda kv: (kv[1]["visited"], distance(kv[1]["room"])))
    for direction, exit in options:
        if not exit["locked"]:
            return {"action": "move", "direction": direction}
        if any(i["kind"] == "key" for i in g.bag):
            return {"action": "unlock", "direction": direction, "method": "key"}
        if g.health > 6:
            return {"action": "unlock", "direction": direction, "method": "force"}
    back = next((d for d, e in exits.items() if e["room"] == g.previous), next(iter(exits)))
    return {"action": "move", "direction": back}


def play(seed, archetype, difficulty, strategy, good_potion_rate=0.5):
    g = GameEngine(
        seed=seed, archetype=archetype, difficulty=difficulty, good_potion_rate=good_potion_rate
    )
    counts = Counter()
    seen = set()
    while g.status == "active" and g.turn < TURN_LIMIT:
        if g.combat():
            action = combat_action(g, strategy)
        else:
            action = explore_action(g, strategy, seen)
        counts[action["action"]] += 1
        g.act(action)
    return {
        "status": g.status,
        "turns": g.turn,
        "health": g.health,
        "rooms": len(g.visited),
        "actions": dict(counts),
    }


def potion_mix(seeds):
    mix = Counter()
    for seed in range(seeds):
        g = GameEngine(seed=seed, difficulty="standard")
        for room in g.rooms.values():
            for item in room["loot"] + ([room["cache"]] if room["cache"] else []):
                if item["kind"] == "potion":
                    effect = item["secret"]["effect"]
                    if effect == "power":
                        effect = "power_up" if item["secret"]["magnitude"] > 0 else "power_down"
                    mix[effect] += 1
    total = sum(mix.values()) or 1
    return {k: round(v / total, 3) for k, v in sorted(mix.items())}


def run(seeds=100, strategies=STRATEGIES, difficulties=DIFFICULTIES):
    matrix = {}
    for difficulty in difficulties:
        for strategy in strategies:
            per_archetype = {}
            for archetype in ARCHETYPES:
                outcomes = Counter()
                turns = []
                for seed in range(seeds):
                    result = play(seed, archetype, difficulty, strategy)
                    outcomes[result["status"]] += 1
                    turns.append(result["turns"])
                per_archetype[archetype] = {
                    "win_rate": round(outcomes["won"] / seeds, 3),
                    "death_rate": round(outcomes["dead"] / seeds, 3),
                    "mean_turns": round(sum(turns) / seeds, 1),
                }
            wins = [v["win_rate"] for v in per_archetype.values()]
            matrix.setdefault(difficulty, {})[strategy] = {
                "win_rate": round(sum(wins) / len(wins), 3),
                "archetypes": per_archetype,
            }
    return matrix


def check(matrix):
    failures = []
    for difficulty, (low, high) in GATES.items():
        if difficulty not in matrix or "tactical" not in matrix[difficulty]:
            continue
        rate = matrix[difficulty]["tactical"]["win_rate"]
        if not low <= rate <= high:
            failures.append(f"{difficulty} tactical win rate {rate} outside [{low}, {high}]")
    for difficulty, floor in ARCHETYPE_FLOOR.items():
        cell = matrix.get(difficulty, {}).get("tactical")
        for archetype, stats in (cell or {}).get("archetypes", {}).items():
            if stats["win_rate"] < floor:
                failures.append(
                    f"{difficulty} tactical {archetype} win rate {stats['win_rate']} below {floor}"
                )
    return failures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seeds", type=int, default=100)
    parser.add_argument("--strategy", choices=STRATEGIES, action="append")
    parser.add_argument("--difficulty", choices=DIFFICULTIES, action="append")
    parser.add_argument("--check", action="store_true", help="exit 1 if a development gate fails")
    args = parser.parse_args()
    matrix = run(args.seeds, args.strategy or STRATEGIES, args.difficulty or DIFFICULTIES)
    report = {
        "seeds": args.seeds,
        "turn_limit": TURN_LIMIT,
        "matrix": matrix,
        "potion_mix_standard": potion_mix(min(args.seeds, 100)),
        "gate_failures": check(matrix),
        "note": "Scripted heuristic policies with evaluator knowledge; not model performance, "
        "solvability, or calibrated difficulty.",
    }
    print(json.dumps(report, indent=2))
    if args.check and report["gate_failures"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
