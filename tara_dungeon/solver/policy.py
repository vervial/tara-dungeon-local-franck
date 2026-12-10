"""Small deterministic baselines using only player observations.

These policies measure a reproducible baseline gap, not population win rates.
Their preferences deliberately vary route choice and physical versus spell use.
"""

from collections import Counter


POLICIES = ("east-physical", "south-physical", "east-magic", "south-magic")


class Policy:
    def __init__(self, name: str):
        self.name = name
        self.visits = Counter()
        self.checked_passages = set()

    def action(self, observation: dict) -> dict:
        o = observation
        room = o["current_room"]
        bag = o["backpack"]
        if o["combat"]:
            target = next(e["id"] for e in room["enemies"] if e["health"] > 0)
            if o["character"]["health"] < o["max_health"] / 2 and o["character"]["mana"] >= 4:
                return {"action": "cast", "spell": "heal"}
            if "magic" in self.name and o["character"]["mana"] >= 2:
                return {"action": "cast", "spell": "firebolt", "target": target}
            return {"action": "attack", "target": target}
        if room["hazard"] and not room["hazard"]["resolved"]:
            return {"action": "cross"}
        if o["position"] not in self.checked_passages:
            self.checked_passages.add(o["position"])
            return {"action": "cross"}
        # No hidden potion effects or future room contents enter these decisions.
        for item in bag:
            if (
                item["kind"] == "potion"
                and "effect" not in item
                and any(i["kind"] == "scroll" for i in bag)
            ):
                return {"action": "identify", "item": item["id"]}
            if (
                item.get("effect") == "heal"
                and o["character"]["health"] < o["max_health"] - item["magnitude"]
            ):
                return {"action": "drink", "item": item["id"]}
            if (
                item.get("effect") == "mana"
                and o["character"]["mana"] < o["max_mana"] - item["magnitude"]
            ):
                return {"action": "drink", "item": item["id"]}
        directions = (
            ("east", "south", "west", "north")
            if self.name.startswith("east")
            else ("south", "east", "north", "west")
        )
        exits = room["exits"]
        self.visits[o["position"]] += 1
        direction = min(exits, key=lambda d: (self.visits[exits[d]["room"]], directions.index(d)))
        if exits[direction]["locked"]:
            method = "key" if any(i["kind"] == "key" for i in bag) else "force"
            return {"action": "unlock", "direction": direction, "method": method}
        return {"action": "move", "direction": direction}
