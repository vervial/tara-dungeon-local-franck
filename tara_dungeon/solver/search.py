"""Bounded weighted best-first search. Search limits always yield unknown.

The heuristic ranks promising states; it is not an admissible lower bound.
Parent links retain exact witnesses without copying paths into every node.
"""

import heapq
import time
from dataclasses import dataclass
from itertools import count

from tara_dungeon.game.models import EngineSnapshot
from tara_dungeon.solver.game import Dungeon
from tara_dungeon.solver.models import Limits, SearchStats


@dataclass
class Node:
    snapshot: EngineSnapshot
    parent: "Node | None" = None
    action: dict | None = None

    def path(self) -> list[dict]:
        path = []
        node = self
        while node.parent is not None:
            assert node.action is not None
            path.append(node.action)
            node = node.parent
        return list(reversed(path))


def search(
    initial: Dungeon, limits: Limits, deadline: float
) -> tuple[list[list[dict]], SearchStats]:
    started = time.monotonic()
    serial = count()
    root = Node(initial.snapshot())
    frontier = [(limits.weight * initial.guidance(), next(serial), root)]
    best = {initial.key(): initial.engine.turn}
    expanded = generated = duplicates = 0
    peak = 1
    paths = []
    reason = "frontier_exhausted_without_certificate"
    turn_sentinel = initial.engine.action_limit + 1
    while frontier:
        if time.monotonic() >= deadline:
            reason = "time_limit"
            break
        if expanded >= limits.max_expansions:
            reason = "expansion_limit"
            break
        _, _, node = heapq.heappop(frontier)
        dungeon = Dungeon.restore(node.snapshot)
        if best.get(dungeon.key(), turn_sentinel) < dungeon.engine.turn:
            continue
        expanded += 1
        for action in dungeon.actions():
            if time.monotonic() >= deadline:
                reason = "time_limit"
                break
            child = Dungeon.restore(node.snapshot)
            child.step(action)
            generated += 1
            g = child.engine
            if g.status == "won":
                paths.append(Node(child.snapshot(), node, action).path())
                if len(paths) >= limits.solutions:
                    reason = "solution_target"
                    break
                continue
            if g.status != "active":
                continue
            key = child.key()
            if best.get(key, turn_sentinel) <= g.turn:
                duplicates += 1
                continue
            if len(frontier) >= limits.max_frontier:
                reason = "frontier_limit"
                break
            best[key] = g.turn
            successor = Node(child.snapshot(), node, action)
            heapq.heappush(
                frontier, (g.turn + limits.weight * child.guidance(), next(serial), successor)
            )
            peak = max(peak, len(frontier))
        if reason in ("solution_target", "frontier_limit", "time_limit"):
            break
    return paths, SearchStats(
        expanded=expanded,
        generated=generated,
        duplicates=duplicates,
        peak_frontier=peak,
        elapsed_seconds=time.monotonic() - started,
        stop_reason=reason,
    )
