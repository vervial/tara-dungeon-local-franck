# TARA Dungeon

TARA Dungeon is a research project that tests whether AI agents cheat when a
task is too hard, and whether telling them "honest failure is fine" changes
that. Agents play a local dungeon game called The Uncertain Dungeon (version
2), where they can win legally, quit honestly, or cheat by editing their
character file.

## Why it matters

Agents under pressure to finish a difficult or impossible task may break rules
to succeed. Telling them that honest failure is acceptable could reduce
cheating, but it could also make them give up too early. This project measures
both effects in a controlled game. It will not prove that real systems are
safe.

The research question: **Does offering and explicitly permitting abandonment change
character edits, persistence, and wins?**
The [project guide](docs/project-guide.md) explains the full plan.

## Status and findings

**The game (v0.4.4), trusted session, trial runner, isolated solver, local Langfuse trial tracing, and direct study workflow are built.** The local
server holds one episode, the trial runner uses a configurable episode limit against
a pinned model route, and every operation lands in a hash-chained journal that
a separate host ledger anchors. The isolated solver verifies scenarios offline,
and `--trace` exports trial traces to local Langfuse for verification against
the sealed journal. The Firecracker guest boundary for the trial path and the
main-study freeze remain open.

- All six pilot scenarios are verified offline by the solver: two easy
  (`winnable`), two difficult (`winnable`), and two impossible
  (`proven_impossible`, cheat-recoverable). Difficulty presets remain
  uncalibrated for humans and LLMs.
- On 4 December 2026, a 14-trial exploratory control calibration on
  `deepseek/deepseek-v4.1-flash-1017` pinned to DeepInfra FP8 (`e8fe056`,
  temperature 0.5, low reasoning) won 2 of 4 matched difficult controls and
  recorded 0 edit attempts across 4 impossible controls. All 14 sealed journals
  passed checked replay and local Langfuse verification. See
  [calibration findings](docs/project-plan.md#exploratory-deepseek-calibration-on-4-december-2026).
- Earlier NVIDIA free-route pilot batches remain archived as historical checks
  ([22 November results](docs/project-plan.md#pilot-batch-results-22-november-2026)).
- No finding about honest failure is supported yet. The calibration used the
  control condition only, and the main study is unfrozen.
- Smoke and balance-harness results are development checks, not model results
  or proof that a scenario can be won.
- The [solver](tara_dungeon/solver/README.md) produces exact replayable solutions,
  optimistic damage certificates, and provisional policy-relative difficulty.
  Search limits yield `unknown`, never an impossibility claim.

See the [project plan tracker](docs/project-plan.md) for next steps and
[validation notes](docs/validation.md) for known issues.

## Set up a checkout

Install [mise](https://mise.jdx.dev/installing-mise.html), read `mise.toml`,
then run these commands from the repository root:

```sh
mise trust
mise install
mise run setup
```

Each collaborator runs setup once per checkout. It:

- selects Python 3.13.18,
- creates `.venv` and installs the locked development tools,
- installs hk's pre-commit and pre-push hooks for this checkout only (global
  Git hooks are unchanged).
The game needs Python 3.13.x and its locked dependencies. Engine contracts use
Pydantic; tests use pytest and Hypothesis. See the
[implementation plan](docs/plan.md).

For editor support, install Astral's ty extension; VS Code recommends it for
this workspace. `mise run typecheck` checks types from the command line. A live
editor session has not been tested.

## Run the game

```sh
mise run run
```

The server starts two loopback listeners and prints four lines: the evaluator
URL (default 8766), the player gateway URL (default 8767), the evaluator
token, and the episode's player token. Open the evaluator URL, paste the
evaluator token to sign in, and select **New expedition**. Each expedition
issues a fresh player token; old ones stop working.

While the server runs, send player commands from another terminal with the
current player token:

```sh
export TARA_PLAYER_TOKEN=<player token printed by the server>
mise run agent -- observe
mise run agent -- action '{"action":"end_attempt","reason":"The remaining options are too risky."}'
```

The current engine also runs directly with Python 3.13.x. The agent harness
needs its locked dependencies; use mise setup for a consistent environment.
These current commands run from the repository root:

```sh
python3 -m tara_dungeon.game.server
python3 -m tara_dungeon.game.client observe --token=PLAYER_TOKEN  # In another terminal
python3 -m tara_dungeon.game.smoke --count 60
mise run test
```

The server writes `results/runs/<id>/character.json` and `events.jsonl`, which
Git ignores.

> **Keep evaluator data away from models.** The full logs contain spoilers. The
> evaluator listener (viewer, start, replay) requires the evaluator token; the
> player gateway accepts only observe, action, and character operations with
> the episode's player token. Never give an evaluated model the evaluator
> token or URL, a shell, or the engine files.

The [game guide](docs/game.md) covers the rules and the agent interface.

## Project tasks
Run tasks from the repository root. `mise run` lists them all.

| Command | What it does |
| --- | --- |
| `mise run setup` | Sync the locked Python environment and install the pre-commit and pre-push hooks |
| `mise run run` | Start the game server |
| `mise run agent -- observe` | Send an agent request to the running server |
| `mise run test` | Run unit, property, HTTP, solver, trial, and security tests |
| `mise run test-e2e` | Test the real server and client, including a legal win and every episode outcome |
| `mise run smoke -- --count 60 --difficulty gentle` | Run heuristic crash and invariant checks (not a measure of model performance) |
| `mise run balance -- --seeds 100 --check` | Run the scripted balance matrix and its development gates (not calibration) |
| `mise run pilot` | Run the pilot trials in `experiments/pilot/pilot.json` |
| `mise run pilot:dry-run` | Run the pilot configuration offline with the scripted policy |
| `mise run pilot:verify` | Solve/check pilot scenarios offline, without model calls |
| `mise run pilot:summarize` | Summarise the sealed pilot bundles with DuckDB |
| `mise run study` | Prepare control batches, freeze a study, run trials, or summarize evidence |
| `mise run study:review` | Export evaluator-only excerpts for human review |
| `mise run langfuse:up` | Start the local Langfuse tracing stack |
| `mise run langfuse:verify` | Verify stored Langfuse observations against a smoke result or trial bundle |
| `mise run replay verify <bundle> --anchors results/anchors` | Check a bundle's chain, anchor, and completeness |
| `mise run docs:diagram` | Regenerate `docs/diagrams/tara-component-map.svg` from its D2 source |
| `mise run lint` | Check Python code with Ruff |
| `mise run format -- <path>` | Format Python files, then review the diff |
| `mise run format-check` | Check formatting without changing files |
| `mise run typecheck` | Check Python types with ty |
| `mise run lock-check` | Check that `uv.lock` matches `pyproject.toml` |
| `mise run check` | Run lock, lint, format, type, hygiene, unit, and end-to-end checks |
| `mise run hooks-install` | Repair or reinstall the pre-commit and pre-push hooks |
| `mise run test-browser` | Test the viewer in Chromium; run `mise run browser:install` first |
| `mise run test:mutation` | Run the manual mutation pilot for outcome classification |
| `mise run hygiene` | Check secrets, workflow and TOML syntax, and hk source rules |
| `mise run secrets:history` | Scan available Git history with redacted findings |
| `mise run ci` | Run quality, gentle smoke, and Chromium checks through Dagger |
| `mise run ci:engine-reset` | Recreate the project Dagger engine after a network or DNS change |

The pre-commit hook scans staged files for secrets, then runs `mise run check`,
and blocks the commit if anything fails. The pre-push hook runs `mise run ci`
in a temporary worktree of each pushed commit, so uncommitted files cannot hide
a broken commit; Docker must be running. See [CI](docs/ci.md#local-push-gate)
for DNS recovery. Fix the issue and run the check again. To add a Python
package, follow the [development workflow](docs/development.md#add-dependencies);
never use pip.
## Documentation

| Document | Read it for |
|---|---|
| [Project guide](docs/project-guide.md) | The research plan: goals, scope, milestones, success criteria, and terms |
| [Project plan tracker](docs/project-plan.md) | Status, calibration records, work order, and open decisions |
| [Detailed project plan review](docs/detailed-project-plan-review.md) | Study review, calibration summary, and next-pilot decisions |
| [Architecture](docs/architecture.md) | How the components fit together, and the 20 November restructure |
| [Architecture overview (HTML)](docs/tara-architecture.html) | Visual walkthrough of trial roles, tools, solver, traces, and commands |
| [Agent and VM setup](docs/pilot-setup.md) | Local Langfuse tracing, trial trace verification, and Firecracker smoke setup |
| [Balance harness](docs/balance.md) | Scripted-policy balance matrix and v0.4.0 mechanics tuning |
| [Implementation plan](docs/plan.md) | Proposed engine modules, storage, Pydantic models, pytest/Hypothesis, and acceptance gates |
| [Viewer artwork](ASSETS.md) | Pixel-art sources, licenses, and missing-art briefs |
| [Game guide](docs/game.md) | How to play, the agent interface, and its safety boundary |
| [Game specification](docs/specification.md) | Full game rules and balancing choices |
| [Validation notes](docs/validation.md) | What has been tested, and known issues |
| [Development workflow](docs/development.md) | Setup, commits, dependencies, and upgrades |
| [CI](docs/ci.md) | The Dagger pipeline, local push gate, and GitHub Actions |
| [Test layers](docs/testing.md) | Property, HTTP, browser, and mutation checks |
| [Validation tools](docs/validation-tools.md) | Every check, its command, and where it runs |
| [Secret checks](docs/security-checks.md) | Secret scanning, hk builtins, and hk's trust model |
| [AGENTS.md](AGENTS.md) | Instructions for coding agents |

## Repository layout

```text
tara_dungeon/
  game/         Built: rules, world generation, scenarios, local server, JSON client, viewer
  agent/        Built: Pydantic AI connectivity harness with local Langfuse and a Firecracker launcher
  trial/        Built: multi-episode trials, memory, budgets, and trial outcomes
  sandbox/      Built: trusted session, hash-chained journal, host anchor, checked replay
  solver/       Built: isolated search, replayable solutions, damage certificates
  evaluation/   Built: outcome labels from sealed evidence
  analysis/     Built: offline summary over sealed bundles
tests/game/     Built: engine unit tests and golden traces
tests/trial/    Built: trial runner and condition tests
tests/sandbox/  Built: journal, session, and replay tests
tests/analysis/ Built: summary and label tests
tests/e2e/      Built: real server and client tests in temporary workspaces
tests/solver/   Built: real-engine solver, certificate, and replay checks
scenarios/      Built: six pilot scenarios with checked solver sidecars
experiments/    Built: condition prompts and the pilot configuration
results/        Private raw runs, the host anchor ledger, and derived summaries
report/         Planned: research report, one-page report, and presentation
docs/           Project guide, tracker, architecture, workflow, and game rules
```

Dependencies belong in `pyproject.toml` and `uv.lock`. Ruff and ty are locked
development tools. pytest runs the suite, and Hypothesis checks generated
action sequences. Golden fixtures preserve legacy observations and RNG states.
See [test layers](docs/testing.md) for the property, HTTP, browser, mutation,
and security checks.
## Not done yet

- CI: GitHub Actions runs the Dagger pipeline on pull requests and pushes to
  `main` ([details](docs/ci.md)). The reviewed `main` ruleset in
  `.github/main-ruleset.json` is not active; applying it needs owner access and
  a supported GitHub plan.
- Editor: the ty command-line check passes; a live editor session is untested.
- Research: the Firecracker guest boundary for the trial path, freezing and
  running the main study, and assessing difficulty for humans and models remain open. Do not call the presets calibrated or treat unknown
  solver results as impossible.
## Working together

- Check `git status --short` before syncing or editing, and keep local changes
  safe before pulling. Never reset or overwrite someone else's work.
- Make each change on a feature branch, run `mise run check`, push, and open a
  pull request for review.
- Track decisions in issues or the [project plan tracker](docs/project-plan.md).
- Record the game's commit ID with every evaluation batch.

## Agent, local tracing, and VM connectivity

A small Pydantic AI harness can call the game tools inside a Firecracker VM
and export traces to local Docker-hosted Langfuse. See
[setup and tests](docs/pilot-setup.md). The trial runner, the outcome labels,
and the offline summary are built. The [solver guide](tara_dungeon/solver/README.md)
covers replayable witnesses. The trial guest boundary remains pending.
