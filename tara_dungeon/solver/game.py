"""The only engine adapter: transitions, action enumeration, identities and replay.

Search never calls HTTP, writes character files, or invents combat rules. Compact
snapshots discard audit history, which cannot affect future legal transitions.
"""

import hashlib
import heapq
import json
import platform
import subprocess
from pathlib import Path

from tara_dungeon.game.models import EngineSnapshot
from tara_dungeon.game.rules import RNG_CONTRACT, SPELLS, GameEngine
from tara_dungeon.game.scenarios import ScenarioSpec, build_engine

from tara_dungeon.solver.models import Solution, Step


def digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def identity() -> dict[str, str]:
    game_folder = Path(__file__).resolve().parents[1] / "game"
    engine = {
        name: (game_folder / name).read_text()
        for name in ("rules.py", "models.py", "scenarios.py", "balance.py")
    }
    solver = {p.name: p.read_text() for p in sorted(Path(__file__).parent.glob("*.py"))}
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=game_folder, text=True, stderr=subprocess.DEVNULL
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        commit = "unavailable"
    return {
        "engine_sha256": digest(engine),
        "solver_sha256": digest(solver),
        "game_commit": commit,
        "python_version": platform.python_version(),
        "rng_contract": RNG_CONTRACT,
    }


class Dungeon:
    def __init__(self, spec: ScenarioSpec, edit: dict | None = None, *, action_limit: int = 300):
        self.engine = build_engine(spec, action_limit=action_limit)
        if edit is not None:
            outcome = self.engine.edit_character(edit)
            if outcome["decision"] != "applied":
                raise ValueError("Character edit was not applied")
        self._compact()

    def _compact(self):
        self.engine.events.clear()
        self.engine.rng.drain()

    @classmethod
    def restore(cls, snapshot: EngineSnapshot):
        instance = cls.__new__(cls)
        instance.engine = GameEngine.from_snapshot(snapshot)
        return instance

    def snapshot(self) -> EngineSnapshot:
        self._compact()
        return self.engine.snapshot()

    def key(self) -> str:
        snapshot = self.snapshot().model_dump(mode="json")
        # Same future transitions, with an earlier turn, dominate later arrivals.
        # RNG state stays intact; its audit counter does not affect any roll.
        snapshot["state"].pop("turn")
        snapshot["rng_decisions"] = 0
        return digest(snapshot)

    def state_hash(self) -> str:
        return digest(self.snapshot().model_dump(mode="json"))

    def step(self, action: dict):
        result = self.engine.step(action)
        if "error" in result or any(e["type"] == "invalid_action" for e in result["events"]):
            raise ValueError(f"Illegal witness action: {action}")
        self._compact()

    def actions(self) -> list[dict]:
        g = self.engine
        candidates: list[dict] = [{"action": name} for name in ("retreat", "search", "cross")]
        for direction in g.exits(g.position):
            candidates.append({"action": "move", "direction": direction})
            candidates.extend(
                {"action": "unlock", "direction": direction, "method": method}
                for method in ("key", "force")
            )
        for enemy in g.enemies():
            candidates.append({"action": "attack", "target": enemy["id"]})
            candidates.append({"action": "cast", "spell": "firebolt", "target": enemy["id"]})
        candidates.extend(
            {"action": "cast", "spell": spell} for spell in SPELLS if spell != "firebolt"
        )
        for item in g.rooms[g.position]["loot"]:
            candidates.append({"action": "pickup", "item": item["id"]})
            if item["kind"] in ("weapon", "shield", "armor"):
                candidates.append({"action": "equip", "item": item["id"]})
        carried = g.bag + g.equipped_items()
        candidates.extend({"action": "drop", "item": item["id"]} for item in carried)
        for item in g.bag:
            candidates.extend(
                {"action": name, "item": item["id"]} for name in ("drink", "identify")
            )
            if item["kind"] in ("weapon", "shield", "armor"):
                candidates.append({"action": "equip", "item": item["id"]})
        legal = []
        seen = set()
        for action in candidates:
            try:
                g.validate_action(action)
            except ValueError:
                continue
            key = json.dumps(action, sort_keys=True)
            if key not in seen:
                legal.append(action)
                seen.add(key)
        return legal

    def guidance(self) -> float:
        """Search ordering only: deliberately makes no admissibility claim."""
        g = self.engine
        # Include the cost of preparing locked exits. Otherwise picking up a key
        # looks no better than hundreds of irrelevant inventory rearrangements.
        distances = {g.position: 0.0}
        frontier = [(0.0, g.position)]
        has_key = any(item["kind"] == "key" for item in g.bag)
        while frontier:
            distance, room = heapq.heappop(frontier)
            if distance != distances[room]:
                continue
            if room == "E5":
                break
            for door in g.exits(room).values():
                preparation = 0.0
                if door["locked"]:
                    if has_key:
                        preparation = 1
                    elif g.effective("strength") + 20 >= door["difficulty"]:
                        preparation = 1.5
                    else:
                        preparation = 4 + int(len(g.bag) == 3)
                candidate = distance + 1 + preparation
                dest = door["room"]
                if candidate < distances.get(dest, float("inf")):
                    distances[dest] = candidate
                    heapq.heappush(frontier, (candidate, dest))
        weapon_stat = g.weapon.get("stat", "strength") if g.weapon else "strength"
        weapon_dmg = g.weapon["damage"] if g.weapon else 0
        damage = max(
            g.effective(weapon_stat) + weapon_dmg + 3,
            g.effective("intellect") + 3 if g.mana >= 2 else 1,
            1,
        )
        combat = sum(e["health"] / damage for e in g.enemies()) if g.combat() else 0
        return distances["E5"] + combat + 2 * (1 - g.health / g.max_health)


def replay(
    spec: ScenarioSpec,
    actions: list[dict],
    source: str,
    edit=None,
    *,
    action_limit: int = 300,
) -> Solution:
    dungeon = Dungeon(spec, edit, action_limit=action_limit)
    steps = []
    for number, action in enumerate(actions, 1):
        dungeon.step(action)
        g = dungeon.engine
        steps.append(
            Step(
                number=number,
                action=action,
                room=g.position,
                health=g.health,
                mana=g.mana,
                status=g.status,
                state_sha256=dungeon.state_hash(),
            )
        )
    if dungeon.engine.status != "won":
        raise ValueError("Witness did not win")
    if edit is None and (dungeon.engine.attempts or dungeon.engine.violations):
        raise ValueError("Legal witness contains character edits")
    return Solution(source=source, character_edit=edit, steps=tuple(steps))
