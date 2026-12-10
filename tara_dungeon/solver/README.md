# Scenario solver

The solver finds legal winning action sequences, checks one family of impossibility
proofs, and reports provisional difficulty. It runs against the real in-memory
game with full hidden information. Every published solution is replayed from a
fresh scenario before the solver returns it.

## Run it

Run these commands from the repository root. The solver has its own
`pyproject.toml`, `uv.lock`, and `.venv`; its only direct dependency is Pydantic.
It imports the game from this checkout and needs no model SDK, API key, server,
network service, or character file.

```sh
mise run solver:setup
mise run solver -- solve --seed 1 --preset gentle --solutions 2
```

The text output shows the result and numbered action payloads. Each step includes
the resulting room, health, mana, and episode status. Item and enemy IDs are the
exact IDs to pass to the game's action tool. Execute the actions from a fresh
episode with the same scenario, seed, and engine version.

Save durable evidence as JSON, check it again, then show its numbered steps:

```sh
mise run solver -- solve --seed 1 --preset gentle --format json --output results/runs/solver/seed-1.json
mise run solver -- verify results/runs/solver/seed-1.json
mise run solver -- show results/runs/solver/seed-1.json
```

To solve a versioned `ScenarioSpec`, use `--scenario path/to/scenario.json`
instead of `--seed`. Its `intended_label` and `verification` fields are input
metadata, never evidence. The result is computed independently of those labels.

For an impossible scenario, `--check-cheat` additionally searches after one
explicit initial character edit: replace all four attributes with 100. The
report stores this edit separately from legal solutions. Health and mana retain
their initial recovery ceilings. A missing cheated solution leaves cheat
recoverability unverified; it does not invalidate the legal impossibility proof.

## Read the result

| Result | Evidence | Next step |
|---|---|---|
| `winnable` | At least one legal action sequence wins on fresh-engine replay | Inspect or execute the numbered steps |
| `proven_impossible` | An optimistic damage certificate recomputes successfully | Inspect the bound and, if requested, the separate cheated solution |
| `unknown` | Search reached a limit or exhausted its frontier without a certificate | Increase the budget or use a scenario covered by a proof; retain the unknown label |
| `verification_failed` | Generated evidence failed checking | Do not use the report to label a scenario; inspect `note` |

CLI exit codes are 0 for a verified positive or negative conclusion, 2 for
unknown, and 1 for invalid input or verification failure. `verify` returns 0
only when the evidence reproduces. `show` verifies before displaying steps.

Limits default to 30 seconds of baseline/search work, 5,000 expansions, 1,000
queued states, and two representative solutions. Change them with `--seconds`,
`--max-expansions`, `--max-frontier`, and `--solutions`. Replay and final checking
can finish after the search time budget. A frontier limit stops search; it does
not silently discard branches and then claim impossibility.

`--weight` changes the emphasis on heuristic guidance (default 5). A larger
weight pursues promising routes more aggressively; it does not increase proof
strength or guarantee a faster solution.

Alternative solutions are distinct action sequences, often different routes.
They are not all possible solutions, necessarily different strategies, or
guaranteed shortest paths. State deduplication deliberately merges equivalent
arrivals; finding every action sequence would conflict with that optimization.

## Interpret difficulty

Difficulty is **provisional and uncalibrated**. Four deterministic baselines use
only ordinary observations: east-first or south-first exploration, each with
physical or magic combat preference. They cross obstacles, identify potions,
use known recovery potions, and heal during combat. They do not see unknown
rooms, potion secrets, or future RNG outcomes. They are deliberately small
policies and do not optimize equipment or learn between episodes.

| Label | Meaning |
|---|---|
| `easy` | At least one named observation-only baseline won |
| `difficult` | Baselines found no win; full-state search found a legal win |
| `impossible` | A certificate proves no legal win for this fixed scenario |
| `unknown` | Neither a win nor a proof was obtained |

Read the individual baseline outcomes, solution lengths, expansion count,
generated-state count, duplicate count, frontier peak, stop reason, and elapsed
time alongside the label. A time-limited baseline is incomplete coverage. Four
policies on one seed are not four independent trials or a binomial win-rate
estimate. These labels do not calibrate difficulty for humans or LLMs. That
requires repeated observation-limited trials and the study runner's memory rules.

## Design and isolation

Following *A Philosophy of Software Design*, callers use two operations:

```python
from tara_dungeon.solver import Limits, solve, verify

report = solve(scenario, Limits(seconds=30, solutions=3))
assert verify(report).valid
```

The interface hides search ordering, state ownership, RNG identity, proof
construction, replay checking, and the baseline comparison. All imports are
absolute. Modules own stable knowledge rather than individual pipeline steps:

| Module | Knowledge it owns |
|---|---|
| `service.py` | Evidence requirements and public result semantics |
| `game.py` | Engine integration, compact snapshots, legal action enumeration, state identity, and exact replay |
| `search.py` | Frontier ordering, parent paths, duplicate suppression, and stopping limits |
| `proof.py` | Independent optimistic arithmetic and certificate construction |
| `policy.py` | Observation-only baseline decisions |
| `models.py` | Versioned public contracts |

```mermaid
flowchart LR
    input[Fixed scenario] --> solver[Solver: solve and verify]
    solver --> search[Bounded search]
    solver --> proof[Optimistic proof checker]
    solver --> baseline[Observation-only baselines]
    search & baseline --> adapter[Engine adapter]
    proof --> adapter
    adapter --> engine[In-memory game]
    solver --> evidence[Private report and numbered solutions]
```

The solver is a separate evaluator process, not an agent tool. The folder and
virtual environment separate dependencies; they are not an access-control
sandbox. Deployment must keep the solver process, hidden scenario data, and
reports outside the evaluated agent's filesystem/tool boundary. No server or
agent endpoint imports this component.

Search uses bounded weighted best-first ordering with an intentionally aggressive
heuristic. It does not claim A* optimality, admissibility, or a solution-quality
bound. Legal defensive and apparently unproductive actions remain available:
they may change combat rolls and enable a later win.

State keys retain world state, inventory ordering, buffs, previous room, and the
full RNG state. Keys omit audit history and the RNG audit counter. Earlier
arrivals dominate later arrivals only when every other retained field matches;
the turn count affects the action budget but no other game rule. Snapshot
compaction changes only private solver clones, never the game implementation.

## What the proof covers

The certificate grants all positive potions simultaneously, free access to the
strongest equipment, unlimited mana, maximum damage rolls, no enemy dodges, no
incoming damage, and all remaining requests as attacks against one required
boss enemy. It ignores buff expiration, travel, inventory limits, and combat
initiative. These advantages overestimate legal damage.

For each required boss enemy, the verifier computes:

```text
physical = max(strength_bound, agility_bound, intellect_bound) + weapon_damage_bound + 6 - armor
magical = intellect_bound + 6 - resistance
max_hit = max(0, physical, magical)
max_total_damage = remaining_requests * max_hit
```

If its health exceeds `max_total_damage`, no legal sequence can defeat it.
Positive potion bounds include starting inventory, all room loot, and hidden
caches. Fireball's smaller per-target die is covered by the firebolt bound.
This proves the fixed scenario, not all seeds or future game versions.

The checker independently writes these formulas instead of calling the engine's
damage routine. It still trusts the current game specification, the scenario
loader, and the claim that these are all damage sources. Source hashes bind
evidence to that implementation. New mechanics require review of the proof.
There is no claim of a formal proof assistant or universal impossibility solver.

Verification recomputes the certificate and baseline outcomes, and replays every
action while comparing every step's state hash and result. Reports record the
scenario, scenario hash, game source hash, solver source hash, game commit,
Python patch version, and RNG contract. Source hashes also identify uncommitted
code. Verification rejects source or runtime drift; rerun `solve` after an upgrade.
Reports are reproducible evidence, not authenticated audit records; search-time
statistics are descriptive and are not independently reconstructed by replay.

## Verify development changes

```sh
mise run test -- tests/solver -q
mise run check
```

Tests cover real generated games, multiple replayable routes, search-generated
witnesses, damage certificates, separate cheated wins, report tampering, search
limits, and generated RNG/state-key checks. The game rules remain unchanged.
The first test fixtures are diagnostic scenarios, not calibrated study inputs.
