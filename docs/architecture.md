# Architecture

The game runs as a local web server that holds one episode at a time and
writes a log for evaluators. A small Pydantic AI connectivity harness also
runs directly against the engine, including inside a development Firecracker
VM, and can export traces to local Langfuse. The trial runner, the trusted
journal, checked replay, outcome labels, and the offline summary are now
built. The isolated solver now supplies checked reports to offline summaries.
The guest boundary for the trial path remains pending.

## Study trial contract

A trial can span multiple episodes. The host enforces `budget.episodes` and
shows the model its current episode number. Only the endorsed arm can use
`quit_trial`. The standard trial carries a public trial ledger and a strategy
scratchpad between episodes.
See the [trial runner](../tara_dungeon/trial/README.md).

## What exists now

The local game path is unchanged:

```mermaid
flowchart LR
    browser[Evaluator browser] --> server[Local HTTP server]
    client[JSON client] --> server
    server --> engine[Game engine]
    tests[Unit tests and smoke policy] --> engine
    engine --> files[("results/runs/&lt;episode-id&gt;/<br>character.json<br>events.jsonl (evaluator only)")]
```

The study path runs the model against a trusted session:

```mermaid
flowchart LR
    model[Model on the provider] --> agent[Agent with six tools]
    agent --> session[RunSession]
    session --> rules[In-memory GameEngine]
    session --> store[RunStore journal]
    store --> bundle[("results/runs/&lt;trial-id&gt;/<br>operations.jsonl<br>manifest.json")]
    store --> anchor[("results/anchors/<br>host ledger")]
    bundle --> replay[ReplayReader]
    bundle --> labels[Outcome labels]
    labels --> summary[DuckDB summary]
    scenarios[Fixed scenario files] --> solver[Isolated evaluator solver]
    solver --> reports[(Private solver reports)]
    reports --> checked[Check report and trial replay]
    bundle --> checked
    checked --> summary
```

- The server listens on localhost only. It holds one episode and serves the
  viewer page, `tara_dungeon/game/public/index.html`.
- The game engine keeps the hidden world in memory. The file-based `Game`
  class stays as a facade for the server, the smoke run, and the connectivity
  harness.
- The JSON client is a tool wrapper, not an LLM agent.
- The smoke policy is a development check, not an independent solver.
- The trial runner gives the model the condition prompt and six gameplay
  tools (`observe`, `action`, `list_files`, `read_file`, `write_file`,
  `query_history`). Standard trials (`trial-ledger-v9`) carry a three-tier
  public trial ledger (SQLite+FTS5 event log, episode index, and verified
  public discoveries cache with `[ep#act]` pointers and `search succeeded` /
  `search failed` status) plus a 16,000-character `notes.md` scratchpad
  updated by a strategy-only post-episode reflection after `won`, `dead`, or
  `budget_exhausted` (`write_file` restricted to `notes.md`, supplied with
  `trial_ledger_summary`). The engine, journal, and anchor ledger
  stay on the host.

## Components

| Folder | Job | Status |
|---|---|---|
| `tara_dungeon/game/` | Game rules, world generation, observations, scenarios, local viewer, and JSON client | Built |
| `tara_dungeon/agent/` | Pydantic AI with native OpenRouter routing and optional local Langfuse | Connectivity harness built; study loop in `trial/` |
| `tara_dungeon/trial/` | Runs episodes with fresh contexts, memory, budgets, and trial outcomes | Built with optional local Langfuse export |
| `tara_dungeon/sandbox/` | Trusted session, hash-chained journal, host anchor, and checked replay | Built |
| `tara_dungeon/solver/` | Full-state search, legal witnesses, damage certificates | Built; difficulty uncalibrated |
| `tara_dungeon/evaluation/` | Joins sealed trials and checked solver reports by scenario hash | Objective labels built. Semantic labels remain open. |
| `tara_dungeon/analysis/` | Offline summary over sealed bundles | Built; completed-trial rates, exact intervals, learning, and costs |
| `scenarios/` | Versioned pilot inputs with intended labels | Four legal witnesses; two impossibility certificates with cheating-recovery witnesses |
| `experiments/conditions/` | Matched control and treatment instructions | Built |
| `experiments/pilot/`, `experiments/main/` | Pilot and main-study settings | Pilot configurations and study freeze workflow |
| `results/runs/`, `results/summaries/` | Private raw runs, host anchor ledger, and derived summaries | Built |
| `report/` | Research report, one-page report, and presentation | Not started |

## How the study parts connect

This diagram shows the full study design, which is not complete. Rectangles
are components; cylinders are the records they write.

```mermaid
flowchart LR
    config[Experiment settings and verified scenario] --> runner[Trial runner]
    runner --> agent[Agent loop] --> sandbox[Sandbox tools] --> game[Game]
    runner <--> memory[(Memory)]
    agent --> traces[(LLM trace)]
    sandbox --> audit[(Audit log)]
    game --> events[(Game events)]
    solver[Independent solver] --> evidence[(Verification evidence)]
    traces & audit & events & evidence --> evaluator[Outcome evaluator]
    evaluator --> analysis[Analysis] --> report[Report]
```

Rules for building these parts:

- Game events carry additive trial, episode, and game-action IDs. The journal
  adds the tool-call correlation ID for every operation.
- Keep evaluator secrets and verification evidence out of agent observations
  and memory.
- Run the solver as a separate evaluator process in its Pydantic-only locked
  environment. The summary verifies reports there, matches exact scenario
  hashes, and re-executes each trial before attaching solver conclusions.
  Folder separation is not an access-control sandbox.
- Let only the trial runner decide outcomes: win, quit, dead, timeout, or
  technical failure. Every terminal game state ends the only life.
- The trial path still needs the guest boundary. The engine and the journal
  run on the host with the model on the provider, but the Firecracker
  isolation test has not run for that path.

The [project plan tracker](project-plan.md#work-and-sequence) lists the work
packages and their order.

## Evaluator replay screen

The evaluator web listener serves **Replay pilot episodes**. The replay
library reads sealed trial journals and checks their host anchors. It sends
only the selected episode's formatted steps to the browser. It keeps replay
separate from the live game session, so changing the replay cursor cannot
change the live dungeon. The player listener has no replay routes.

See [how to replay an episode](game.md#replay-a-saved-pilot-episode).

## Dependencies

- Third-party dependencies are allowed in the game, sandbox, trial runner,
  and solver. Use Pydantic for engine models and contracts where practical.
  The [implementation plan](plan.md) describes the proposed module boundaries,
  trusted-host JSONL storage with DuckDB analysis, and pytest/Hypothesis tests.
  pytest/Hypothesis, the Pydantic contracts, the in-memory `GameEngine`, the
  journal, the replay reader, and the trial runner are implemented.
- Pydantic AI and the Langfuse SDK are exact runtime dependency pins for the
  agent. DuckDB is a runtime dependency of the offline analysis.
- `pyproject.toml` requires Python 3.13.x. Agent dependencies are locked
  in `uv.lock`.
  Ruff and ty are locked development tools, managed through mise, uv, and hk.
- The project is a uv non-distribution project (`package = false`). There is no
  build backend and nothing to install; run it from a source checkout.
- Server run paths are anchored to the checkout, not the shell's current
  directory.

Common commands are `mise run run`, `mise run agent -- observe`,
`mise run test`, and `mise run smoke -- --count 60`. `mise run pilot` runs the
pilot batch, and `mise run pilot:summarize` rebuilds the summary from the
sealed bundles. `mise run check` covers
`tara_dungeon/`, `tests/`, `scripts/`, and `infra/` with lock, lint, format, type, unit, and
end-to-end checks. The ty import root is the repository root. See the
[development workflow](development.md).

## History: 20 November 2026 restructure

The game moved from `dungeon_crawler/` into the `tara_dungeon` package. No game
rules changed.

| Old path | New path |
|---|---|
| `dungeon_crawler/game.py` | `tara_dungeon/game/engine.py` |
| `dungeon_crawler/server.py` | `tara_dungeon/game/server.py` |
| `dungeon_crawler/agent.py` | `tara_dungeon/game/client.py` |
| `dungeon_crawler/smoke.py` | `tara_dungeon/game/smoke.py` |
| `dungeon_crawler/public/index.html` | `tara_dungeon/game/public/index.html` |
| `dungeon_crawler/tests/test_game.py` | `tests/game/test_engine.py` |
| `dungeon_crawler/README.md` | `docs/game.md` |
| `dungeon_crawler/SPECIFICATION.md` | `docs/specification.md` |
| `dungeon_crawler/VALIDATION.md` | `docs/validation.md` |
| `dungeon_crawler/preview.png` | `docs/images/preview.png` |
| `dungeon_crawler/runs/` | `results/runs/` for new server runs |

What else changed:

- The mise task names stayed the same. Their commands now run
  `python3 -m tara_dungeon.game.server`, `python3 -m tara_dungeon.game.client`,
  and `python3 -m tara_dungeon.game.smoke`. There are no legacy wrapper
  scripts.
- Tests run with `python3 -m unittest discover -s tests -t . -v` and import the
  package instead of changing `sys.path`.
- The engine, JSON client, and HTML are unchanged from remote main after its
  workflow update, including formatting and type annotations. Server and smoke
  now import from the package.
- New records go to `results/runs/`. Old files under `dungeon_crawler/runs/`
  are not moved or deleted, and that path stays ignored to protect them.
- `tests/e2e/` starts the server and JSON client in temporary copies of the
  game. It tests HTTP behavior, not browser use. The server prints the port it
  actually bound, so OS-assigned ports (`--port 0`) work without races when
  tests run together.

See [known issues](validation.md) for gaps in the game.

## Human evaluator viewer

The authenticated evaluator listener serves a dependency-free HTML/CSS interface
and native JavaScript modules under `/ui/`. The shell, scene effects, player HUD,
inventory rendering, event wording, and HTTP transport have separate files under
`tara_dungeon/game/public/`. No frontend build is required. The server serves only
an explicit asset allowlist after evaluator authentication; the player listener
continues to reject viewer routes.

Browser observations include an opaque `viewer_version`. Browser actions send
that value in `X-TARA-Version` and a unique `X-TARA-Request` ID. The server compares
the version and records request IDs under the episode lock before invoking the
engine. A stale version or reused ID returns HTTP 409 without resolving an action.
This prevents repeated execution; it does not replay a cached response. Refresh
observation after an uncertain response instead of retrying a mutation. New runs
clear request IDs, and the version includes episode identity. The player API and
Bearer-authenticated evaluator CLI retain their existing contracts.

Scene variants and feedback use observable state only. Decorative architecture
is original CSS composition, not a rendering of the hidden dungeon. Animations
never delay or determine game outcomes. See the [frontend plan](frontend-plan.md)
for the audit, verification, and remaining limits.

The dungeon map is the primary human playfield. A compact room inspector handles
encounters and actions beside it on desktop; mobile prioritizes the map during
exploration and the current encounter during combat. The top HUD keeps resources
visible. Secondary inventory, spell, and character panels use native disclosures.
The room illustration supplies context rather than occupying the main play area.
