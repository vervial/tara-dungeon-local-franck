# Test layers and local commands

Use `mise run check` for routine feedback. It runs the whole pytest suite except
the Chromium journeys: engine, golden, property, HTTP, solver, trial, replay,
summary, and security tests. Types and lint use ty and Ruff. See
[validation notes](validation.md) for current counts.

The complete suite needs the locked dependencies. Run it through mise.
Run `mise run solver:setup` before the suite to synchronize the isolated solver
with mise's pinned Python interpreter. Repeat this after changing the Python
pin: report verification rejects even patch-version differences between runtimes.

## Properties and contracts

`tests/game/test_properties.py` generates seeds, archetypes, difficulties, and
action sequences. It checks resource bounds, inventory capacity, observation
secrecy, and terminal-state stability. It uses fixed Hypothesis generation for
reproducibility and has no execution-time deadline. Add a focused regression
case when a generated example exposes a defect.

`tests/game/test_summary.py` supplies the expected classification table for all
five states, with clean play, detected modifications, and attempted writes.
`tests/e2e/test_requests.py` checks malformed JSON, empty and oversized bodies,
missing evaluator credentials, and browser requests from a foreign origin over
real HTTP. Rejections must leave episode records
unchanged. Expected values come from the documented rules, not smoke win counts.

## Trial limits and technical failures

Trial regressions verify that the configured episode cap is enforced and kept
private. They also verify usage totals and require a model and provider for
live calls. Token usage is recorded. A provider timeout without a configured
deadline produces a technical failure.

Analysis regressions cover mixed success/failure and all-failure groups across
all rate breakdowns. Technical failures must not count as negative behavioural
observations. Error details, partial gameplay, cheating attempts before an
interruption, and resource use remain visible. Learning curves exclude failed
trials; zero completed trials produce null rates and confidence intervals.

## Scenario secrecy

`tests/game/test_memory_engine.py` checks initial, restored, and post-action
observations for all six pilot scenarios. Scenario setup remains in evaluator
state and audit events but cannot appear in public observations.
`tests/trial/test_runner.py` sends observe/action/observe through the real
Pydantic AI tool registry with a fake model. Its canary checks that scenario
IDs, overrides, and label-bearing host correlation IDs do not reach the model,
while canonical event correlation and replay remain intact.

Replay integrity proves that recorded operations are consistent with their
source and anchor. It does not prove that those operations withheld hidden
information. A contaminated historical bundle can verify perfectly; retain its
validity assessment and use its frozen source for historical re-execution.

## Viewer journeys

```sh
mise run browser:install
mise run test-browser
```

Two Chromium journeys cover starting an expedition, entering combat, ending an
attempt honestly, and starting again. Each journey first signs in with the
evaluator token through the real sign-in page. They use the real server in a temporary
workspace, with isolated browser contexts and automatic process cleanup. Missing
browser binaries or dependencies fail the suite; tests are not silently skipped.

Each run saves `final.png` and `trace.zip` under `artifacts/browser/<test>/`.
Open traces with `mise exec -- uv run playwright show-trace <path-to-trace.zip>`.
These are evaluator viewer tests, not tools exposed to evaluated models.

Dagger installs Chromium and its Linux dependencies inside its browser branch.
`mise run ci` checks quality, smoke, and browser behavior concurrently. Actions
exports browser evidence after the pipeline, including pytest failures, and keeps
it for seven days. The browser result's recorded exit code still fails CI.
Use `mise run ci:browser-artifacts` to export cached evidence locally.

## Mutation pilot

```sh
mise run test:mutation
mise run test:mutation-results
```

mutmut generates alternative implementations in ignored `mutants/`, then checks
only mutations in `Game.summary` against the classification table. Two workers
limit local resource use. Initial mutation generation can be slower than the test
run. Other generated mutations remain untested. Never use `mutmut apply` as part
of CI. There is no automatic retry or arbitrary mutation-score gate.

The local pilot killed all 30 selected summary mutations, with no survivors or
timeouts. This measures this function's assertions only; it does not certify the
engine, the tests, or scenario feasibility. Mutation testing stays manual and
outside the routine PR path. `mise run ci:mutation` runs the same pilot in Dagger.

## Verification

These results were recorded on the `ci/dagger` branch on 21 November, on Python
3.14.10, before the stack was ported to `main`: native `mise run check` passed
67 cases plus lock, lint, formatting, module, and type checks;
`mise run test-browser` passed both journeys and wrote evidence; the mutation
pilot killed 30/30 selected mutations; and the complete stack passed at
`1aafb03` in [Actions](https://github.com/vervial/tara-dungeon/actions/runs/44768812998).

The 22 November port adapted the HTTP and browser tests to evaluator sign-in.
See [validation notes](validation.md) and [CI evidence](ci.md#verification-status)
for current results.

## Rebuilt viewer coverage

The viewer journeys also cover mobile overflow, reduced motion, keyboard action
activation, combat and inventory updates, network recovery, repeated clicks,
stale/reused browser request rejection, and a full legal seeded victory followed
by restart. The victory test obtains a witness offline and activates matching
real UI controls, checking each resulting room, action count, and health. No
solver code or witness is sent to the browser. Browser tests fail on uncaught
JavaScript errors. Evidence remains evaluator-only in `artifacts/browser/`.

The visual-only asset pass adds a short-phone journey at 360 × 640 and a tall
portrait check at 430 × 932. It checks primary controls within reach, 44px targets,
no horizontal overflow, loaded decorative sprites, unknown-room secrecy, visible
outcome feedback, and expandable history. Artwork sources are in [ASSETS.md](../ASSETS.md).
