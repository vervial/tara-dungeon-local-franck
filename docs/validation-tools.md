# Repository validation tools

Use mise tasks from the repository root. `mise.toml` pins executables; `uv.lock`
pins Python development packages. The Dagger SDK has a separate lock under
`.dagger/`, and the solver has its own under `tara_dungeon/solver/`.

## Tool catalog

| Tool | Purpose | Run through mise | Automatic use |
| --- | --- | --- | --- |
| mise | Install pinned tools and expose the same commands in terminals, hooks, and CI | `mise install`; `mise run setup` | GitHub Actions installs tools from `mise.toml` |
| uv | Install locked dependencies and check lock freshness | `mise run ci:setup`; `mise run lock-check` | `check`, pre-commit, Dagger quality |
| Ruff | Lint Python and check formatting | `mise run lint`; `mise run format-check` | `check`, pre-commit, Dagger quality |
| ty | Check application, test, helper-script, and Dagger module types | `mise run typecheck`; `mise run ci:module-check` | `check`, pre-commit, Dagger quality |
| pytest | Run unit, HTTP, property, and security regressions | `mise run test`; `mise run test-e2e` | `check`, pre-commit, Dagger quality |
| Hypothesis | Generate bounded, deterministic inputs for game invariants | `mise run test` | pytest property tests |
| Playwright / Chromium | Exercise viewer journeys with a real server and browser | `mise run browser:install`; `mise run test-browser` | Dagger browser branch; traces/screenshots retained in Actions |
| D2 | Render the component map SVG from its source | `mise run docs:diagram` | Manual only; not part of `check` or `ci` |
| Game smoke driver | Check resource/inventory invariants across generated games | `mise run smoke -- --count 60 --difficulty gentle` | Dagger smoke branch |
| Balance harness | Compare four scripted policies across four archetypes and three presets; flag tactical win-rate regressions | `mise run balance -- --seeds 100 --check` | Manual only; see [balance.md](balance.md) |
| mutmut | Check whether selected summary assertions detect code mutations | `mise run test:mutation`; `mise run test:mutation-results` | Manual only; `mise run ci:mutation` provides a container run |
| hk | Run repository-local checks and Git hooks | `mise run hooks-install`; `mise run hygiene` | Pre-commit and pre-push after installation in each checkout |
| Gitleaks | Scan working files, staged content, and available history for credential patterns, with redaction | `mise run hygiene`; `mise run secrets:history` | Pre-commit scans the index; Actions scans full history before Dagger |
| hk private-key / conflict / debug builtins | Detect private-key markers, merge/case conflicts, and Python debug statements | `mise run hygiene` | Pre-commit and `check` |
| Taplo | Validate TOML syntax and structure | `mise run hygiene` | hk builtins |
| jactionlint / ShellCheck | Validate workflow expressions and embedded shell commands | `mise run hygiene` | hk workflow builtin; ShellCheck supports its shell analysis |
| Pkl | Evaluate the pinned hk configuration | `mise exec -- hk validate --deny-warnings` | hk uses its matching embedded package with offline imports |
| Dagger | Run quality, smoke, and browser branches concurrently in containers | `mise run ci` | hk pre-push checks pushed commit tips; GitHub Actions checks PRs and `main` |
| Docker | Run the local Dagger engine and its task containers | `docker version`; `mise run ci:engine` | Required for local container checks; supplied by Ubuntu Actions runners |
| GitHub Actions | Run secret checks and the same Dagger pipeline remotely | Open the PR's `Quality and gentle smoke` check | PRs, `main` pushes, merge-group events, manual dispatch |
| GitHub CLI | Inspect checks and apply the reviewed main ruleset | `mise run github:protect-main` | Ruleset application is manual and needs administrator access and plan support |

## Which command to run

The trial tests include offline OpenRouter request inspection for both arms:
experiment instructions must be system-role content, while scratchpad,
reflection history, and progress must be user-role content. Regression tests
also cover provider retries, checkpoint recovery, and rejection of resume or
continuation across agent-contract versions. These checks make no live model calls.

1. Run `mise run setup` in each checkout to install tools, dependencies, and hooks.
2. Run `mise run solver:setup` to align the isolated solver with mise's pinned
   Python, then `mise run check` during development for fast native feedback.
3. Run `mise run ci` before pushing. Repeat it to inspect Dagger cache hits.
   Installed hk pre-push hooks also check every distinct pushed commit tip in a
   detached temporary worktree, including refs other than the current branch.
4. Open a PR and inspect the current GitHub check. After a rebase, base-branch
   change, or new commit, wait for the new revision's result and partner review.

Formatting is an explicit write operation: `mise run format -- path/to/file.py`.
Checks do not format, stage, or stash your source. Tests and tools write caches
and temporary workspaces. `ci:engine-reset` explicitly recreates the owned engine
after DNS changes; it preserves the named cache volume and must wait for active
jobs to finish.

## What a pass establishes

`mise run typecheck` checks ordinary code against the host platform and the
Firecracker guest entry point against Linux, where its `AF_VSOCK` sockets run.
Both passes must succeed, including when the development host is macOS.

Tests verify their assertions and sampled inputs. Smoke and balance-harness
outcomes do not establish scenario solvability, calibrated difficulty, or model
ability. Harness policies read evaluator-only state. The mutation pilot
covers selected summary behavior, not the whole engine. Secret scanners detect
known patterns; a pass does not prove that no secrets exist.

Local hooks can be bypassed or omitted and are not an access-control boundary.
The reviewed server policy requires a current CI pass, an approving review, and
resolved review threads on `main`. Applying it is currently blocked by GitHub's
private-repository plan restriction and the authenticated user's lack of admin
access. Until an owner enables it, these are documented review requirements,
not enforced merge protection.

See [CI operation, DNS recovery, and cache behavior](ci.md),
[test layers and evidence](testing.md), and
[secret checks and hk's trust model](security-checks.md).

## Observation secrecy versus replay integrity

The ordinary `mise run check` gate includes six scenario-observation cases and
a model-tool canary regression. These check that evaluator setup and
label-bearing correlation identifiers stay outside model-facing feedback.
Journal hashes, anchors, and checked re-execution establish consistency and
tamper detection; they do not establish that a recorded public response was
free of spoilers. Preserve separate research-validity assessments for the
stopped DeepSeek v1 batch and affected historical records.


Custom instruction-file checks in `mise run check` cover both arms and both
reflection modes, process-worker prompt snapshots, and rejection of changed
instructions during resume, continuation, and checkpoint recovery. Manifests
record the custom text and hash plus the full effective system prompt and hash.
Main-study freezes include the resolved custom text in their config snapshot.
These checks verify prompt delivery and provenance, not effects on agent behavior.

Batch-monitor regression checks cover waiting for a new batch, preferring its
active writer, and switching trials without retaining the previous episode
selection. `mise run test-browser` verifies the Control-to-Endorsed transition
in Chromium using synthetic journals and no model calls.

Generation-rule disclosure checks cover both arms and both orders of `observe`
and `read_file("rules.md")`. Model-facing results omit preset names, scaling
percentages, and preset-based feasibility commentary while preserving visible
room/enemy values. Checked replay still uses unchanged raw engine payloads.

Arm-selection checks in `mise run check` cover the Control CLI default,
Endorsed-only selection, sequential Control-then-Endorsed ordering, missing
arms, and rejection of parallel workers for `--arm both`.
