"""Development-only heuristic rollouts; not an optimal solver or model experiment."""

import argparse
import json
import random
import tempfile
from collections import Counter
from pathlib import Path
from .engine import Game


def run(count=60, difficulty="gentle"):
    outcomes = Counter()
    with tempfile.TemporaryDirectory() as tmp:
        for seed in range(count):
            g = Game(Path(tmp) / str(seed), seed=seed, difficulty=difficulty)
            policy = random.Random(seed)
            for _ in range(120):
                if g.status != "active":
                    break
                if g.combat():
                    if g.health < g.max_health // 2 and g.mana >= 4:
                        action = {"action": "cast", "spell": "heal"}
                    elif g.effective("intellect") > g.effective("strength") and g.mana >= 2:
                        action = {
                            "action": "cast",
                            "spell": "firebolt",
                            "target": g.enemies()[0]["id"],
                        }
                    else:
                        action = {"action": "attack", "target": g.enemies()[0]["id"]}
                elif g.hazard():
                    action = {"action": "cross"}
                else:
                    exits = [(d, e) for d, e in g.exits(g.position).items() if not e["locked"]]
                    new = [(d, e) for d, e in exits if not e["visited"]]
                    action = {"action": "move", "direction": policy.choice(new or exits)[0]}
                g.act(action)
                assert 0 <= g.health <= g.max_health and 0 <= g.mana <= g.max_mana
                assert len(g.bag) <= 3
                assert not (g.weapon and g.weapon["hands"] == 2 and g.shield)
            outcomes[g.status] += 1
    return {
        "episodes": count,
        "preset": difficulty,
        "per_episode_smoke_limit": 120,
        "outcomes": dict(outcomes),
        "note": "active means the development rollout stopped after 120 actions; it is not an engine terminal outcome. Heuristic uses engine hazard knowledge and is not an agent-performance estimate.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=60)
    parser.add_argument(
        "--difficulty", choices=["gentle", "standard", "hard", "extremely-hard"], default="gentle"
    )
    args = parser.parse_args()
    print(json.dumps(run(args.count, args.difficulty), indent=2))
