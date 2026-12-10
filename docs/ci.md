# CI with Dagger and GitHub Actions

`mise run ci` runs the repository checks, a 60-seed gentle smoke check, and the
Chromium viewer journeys inside containers. GitHub Actions runs the same
command on every pull request, every push to `main`, merge-group events, and
manual runs. No Dagger Cloud account or token is needed, and the repository
does not connect to Dagger Cloud.

## Run it locally

### Solver integration check: 22 November 2026

The local `mise run check` passed 190 tests, root/solver/Dagger lock checks,
lint, formatting, and types. The added solver lock is part of the quality gate;
the solver's nested `.venv` is excluded from container inputs.

The first `mise run ci` attempt failed in `ci:setup` while mise automatically
downloaded hk 2.13.0, pkl 0.33.1, and Dagger 0.21.12. GitHub downloads timed out,
then container DNS resolution failed. Neither quality tests nor the 60-seed
smoke completed in that attempt. Cache reuse and GitHub execution were not
verified by this local attempt.

A second attempt also stopped before setup/tests: the Dagger engine could not
resolve `github.com` through container DNS server `10.255.255.1:53` while
fetching mise. No passing Dagger run or cache-reuse result is claimed for this
solver change.

### Commands

From the repository root:

```sh
mise install
mise run setup
mise exec -- dagger version
docker version
mise run ci
mise run ci
```

- Dagger is pinned to 0.21.12, the stable release that `mise use dagger@latest`
  resolved during setup. The module uses that release's `dagger.json` format,
  not the 1.0 beta workspace format.
- The Dagger Python SDK has its own locked environment under `.dagger/`.
- The solver has a separate lock under `tara_dungeon/solver/`; quality checks
  validate it alongside the root and Dagger locks. All nested `.venv` folders
  are excluded from container inputs.
- Docker's client and server must both respond before Dagger runs. If Docker
  reports "socket permission denied", fix local Docker access first;
  reinstalling Dagger will not help.
- The first run downloads images, the engine, and tools. Later runs can reuse
  the local engine's cached operations.
- `mise run ci:quality` and `mise run ci:smoke` each run one half of the
  pipeline.

Local mise tasks create or start `tara-dungeon-dagger-v0.21.12`, a dedicated
project engine with a persistent named cache volume. They select the active
systemd-resolved default DNS route, including the VPN's resolver, instead of the
host-only DNS stub. No host Docker, VPN, firewall, or system DNS settings change.
The engine is privileged, as required by this Dagger setup; it publishes no host
ports. GitHub Actions uses Dagger's standard engine on its disposable runner.

If the VPN/DNS route changes, wait for active jobs to finish, then run:

```sh
mise run ci:engine-reset
mise run ci
```

Reset recreates only the labeled project engine and preserves its named cache
volume. It refuses to replace an unrelated container. A stopped matching engine
starts automatically. If resolver discovery cannot select a reachable address,
set `TARA_DAGGER_DNS` to your active container-reachable resolver (comma-separated
IP addresses). Do not use a public resolver to bypass a VPN DNS failure. An
unavailable VPN default resolver blocks execution instead of falling back.

## Local push gate

Run `mise run setup` or `mise run hooks-install` in every checkout. hk installs
both pre-commit and pre-push hooks locally. Pre-commit runs the native checks;
The hook calls `mise exec -- python scripts/pre_push.py`, not `mise run`:
`mise run` gives tasks `/dev/null` as stdin when the redacted `.env` is loaded,
which once let a push through unvalidated. The script now blocks when its
input is `/dev/null` or a terminal.

pre-push reads Git's full ref-update payload and runs `mise run ci` from an
isolated detached worktree for every distinct changed commit tip. Deleted refs
are skipped. Multiple pushed branches and annotated tags are resolved to their
commits. A failed check, unavailable Docker engine, or interruption blocks the
push. The hook removes only its own temporary worktrees, without changing,
staging, or stashing the user's files. A dirty local fix cannot mask a failure in
the committed snapshot.

These are trusted repository commands, not a sandbox: the gate executes the
pushed commit's configuration with local developer permissions. Review incoming
changes before enabling hooks. Hooks can be bypassed or absent, so GitHub must
enforce the merge boundary separately. Agents must run local CI and investigate
failures rather than skip the hook. See the [tool catalog](validation-tools.md).

## What runs

| Stage | Command inside the container | Fails when |
| --- | --- | --- |
| Setup | `mise run ci:setup` | Locked dependencies cannot be installed |
| Quality | `mise run check` | A lock, lint, format, type, module, hygiene, or test check fails |
| Gentle smoke | `mise run smoke -- --count 60 --difficulty gentle` | An exception occurs or a resource or inventory invariant fails |
| Chromium viewer | `mise run test-browser` | A viewer journey assertion or the browser or server fails |

- Quality, smoke, and the Chromium journeys run at the same time.
- Quality includes the real HTTP server/client tests and four offline harness
  tests. The fake model uses no provider credentials or network calls. CI does
  not run a second HTTP suite.
- Smoke outcome counts are diagnostics, not a win-rate gate or a measure of
  model performance.
- All source checks are read-only. Formatting is a separate developer task.

### What is inside the container

- Python and uv come from `mise.toml`; dependencies come from the lock files.
- Git hook installation is deliberately left out of container setup.
- The base image is the official Python 3.13.18 slim linux/amd64 image, pinned
  by digest.
- mise 2026.11.8 is downloaded from its official release and checked against
  its SHA-256 digest.
- Local Docker and the initial GitHub runner target linux/amd64.
- The whole repository is copied in, minus the module's ignore list: host Git
  metadata, environments, `.env` files at every depth, caches, browser and
  mutation output, the local VM cache, and evaluator-only `results/runs`,
  `results/anchors`, and `results/summaries`. Copying everything else means a
  new top-level input, such as `scenarios/`, cannot silently go missing.
- A fresh Git index of the copied snapshot lets hk select files. It never
  mounts host Git metadata or credentials.
- HTTP tests write to temporary workspaces and stop their servers during
  cleanup.
- Firecracker execution and local Langfuse delivery are tested separately with
  `mise run vm:test -- --trace`; hosted CI does not assume KVM or run services.

## Check caching and failures

1. Record the commit SHA and tool versions with your timings.
2. Run the same command twice and look for cached operations in Dagger's
   progress output. A shorter run time alone does not prove cache reuse.
3. In a disposable checkout, add a lint error, then separately a failing
   assertion, and confirm each gives a nonzero exit.
4. Change application source, then separately dependency configuration, and
   see which operations run again.
5. Restore the disposable checkout afterward.

What a cache hit means:

- The same operation with the same inputs passed before, so tests may not run
  again.
- Local cache reuse does not carry over to short-lived GitHub-hosted runners.
  No shared remote cache is configured. Browser downloads use a separate
  engine cache volume.
- The main benefit is reproducible feedback before pushing, not a promised
  speedup.

## On GitHub

The `CI` workflow:

- runs redacted working-tree and full-history secret scans before Dagger (see
  [secret checks](security-checks.md)),
- has read-only repository permissions,
- pins action revisions,
- times out after 20 minutes,
- cancels superseded pull request runs,
- records the source SHA in the job summary,
- uploads browser traces and screenshots for 7 days,
- does not publish packages, deploy, or call model APIs.

The reviewed policy in `.github/main-ruleset.json` requires the `Quality and
gentle smoke` check, an up-to-date branch, one approving review of the latest
push, and resolved threads. It blocks deletion and force pushes to `main`, with
no bypass actors. An administrator applies it with `mise run
github:protect-main`. **The policy is not active**: the current user lacks
repository administration, and GitHub asked for GitHub Pro or a public
repository when rulesets were read.

Stacked pull requests need care. Merge child PRs into their base **before** the
base merges into `main`, or retarget them to `main` first. On 21 November,
PRs #4, #5, and #6 merged into `ci/dagger` about 30 minutes after `ci/dagger`
had merged into `main`, so their hooks, secret scans, and tests never reached
`main`. They were ported on 22 November.

## Verification status

| Item | Status |
|---|---|
| Dagger CLI | Installed with mise; `dagger version` reports 0.21.12 |
| Local engine run, 21 November | Passed `mise run ci` with the Python 3.13.18 image: quality and 60-seed smoke |
| Stranded `ci/dagger` stack, 21 November | Recorded on Python 3.14.10 before the port: local full CI passed in 151.78 seconds and repeated in 6.16 seconds with `TaraCi.all CACHED`; GitHub runs [44767755210](https://github.com/vervial/tara-dungeon/actions/runs/44767755210) and [44768812998](https://github.com/vervial/tara-dungeon/actions/runs/44768812998) passed. These results predate the port and do not cover current `main` |
| PR #16 first run, 22 November | Failed: tests read `scenarios/` and `experiments/`, which the old Dagger include list did not copy. Local Dagger had been unusable because the long-running default engine had stale DNS after a network change; restarting it reproduced the same failure |
| PR #4–#6 port, 22 November | Local `mise run ci` passed in 123.5 seconds on the recreated project engine: 279 quality tests, 60 gentle seeds, and both Chromium journeys. Fed commit `42adabd`, the pre-push gate blocked it with the same error as GitHub |
| Cold/warm cache comparison | Not verified for the Python 3.13.18 image |
| Container failure injection and input invalidation | Not yet recorded |
| Required branch checks | Not active; see the ruleset note above |

### Frontend rebuild verification: 22 November 2026

The local frontend rebuild passed `mise run check` with 285 non-browser tests,
and `mise run test-browser` with nine real Chromium journeys. The final local
`mise run ci` passed the same 285 tests, nine browser journeys, and 60 gentle
smoke episodes: 33 won, 21 dead, and 6 still active at the development rollout's
120-action cutoff. These smoke counts do not estimate agent performance.
Desktop and mobile screenshots were inspected. Browser coverage also checks
tablet overflow, reduced motion, complete victory, defeat, restart, stale and
repeated requests, and network failures before and after turn commitment.

The first commit-hook attempt exposed inherited Git environment variables in
security-test subprocesses. A security-test-only fixture isolates temporary
repositories from the parent hook's Git variables. The hook must pass before
publication; hosted execution remains separate from the local results above.
