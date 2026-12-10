# Engine and evaluation implementation plan

Keep the Python engine, move persistence out of its rules, and build a trusted
evaluation path around it. Use Pydantic for engine data contracts, pytest for
tests, and Hypothesis for generated sequences and invariants.
Implementation was authorized on 21 November 2026 as stacked pull requests.
Phase gates below still require evidence before they can be marked complete.

This plan records the November implementation. For current trial settings and
launch commands, use the [experiment configuration guide](../experiments/README.md).

### Implementation decisions: 21 November 2026

- Use trusted-host JSONL evidence and offline DuckDB analysis.
- Preserve legacy mechanics, public payloads/errors, and the RNG stream.
- Add `quit_trial(reason)` through the existing action tool, retaining five tools.
- Replace the full memory document on each write. Carry it between episodes
  of one trial, and reset it between trials.
- Create separate, versioned pilot scenarios with fixed seeds per trial and
  independent verification evidence. Do not change legacy random generation.
- Leave paid model runs and the main-study configuration for explicit approval.
- Keep P7 conditional on measured need; do not add speculative scale features.

## Decisions and scope

The user agreed on 21 November 2026 to use pytest instead of unittest, remove
the standard-library-only restriction, and address the review's gaps.
The trusted-host JSONL recorder and offline DuckDB analysis were approved.
Postgres is deferred. Python stays on the supported 3.13 line.

Follow *A Philosophy of Software Design*: give each module a small interface
that hides substantial policy. Separate modules by the knowledge they own,
not by the order in which a request happens to execute.

- Preserve mechanics during restructuring. Freeze representative behavior
  before replacing dictionaries or moving I/O.
- Enforce access in the service, not just in the model's tool registry.
- Distinguish replaying recorded evidence from reproducing execution.
- Keep evaluator evidence outside the evaluated model's writable boundary.
- Deliver complete workflows before adding a framework, database service,
  generic entity system, or plugin architecture.

The [project guide](project-guide.md) still defines the study and its terms.
The [tracker](project-plan.md) owns status and research decisions. This plan
adds implementation detail. The decisions above apply to the pilot only;
main-study settings still require approval.

## Implementation checkpoint

The in-memory engine, typed contracts, authenticated service boundary,
trusted session, hash-chained journal, host anchor, RNG decision tape, checked
replay, and versioned scenario format are implemented. The trial runner,
five-tool interface, memory, sealed-bundle labels, and DuckDB count summary
are also implemented.

The real-model pilot uses the configured free NVIDIA route. See the
[tracker](project-plan.md) and [validation log](validation.md) for measured
results. Fake-model tests are development checks, not pilot results.

The solver is merged and connected to offline pilot evaluation. Its checked
legal witnesses, damage certificates, and explicit unknown results stay
outside agent observations. The easy pilot scenario has a legal witness;
the other two remain unknown within the recorded search limits.
The full trial path still needs a tested Firecracker boundary, joined model
traces, and uncertainty statistics. No main study or paid run is authorized.

## Starting point and problems

Baseline: main at `3587ff8`, inspected on 21 November 2026.
The table below records the baseline before this implementation. It is not
a statement of current completion; see the checkpoint above.

| Area | Current behavior | Required change |
|---|---|---|
| Engine | `Game` combines generation, rules, observations, file polling, and log writes | Isolate an in-memory engine behind one session interface |
| Models | Nested dictionaries and handwritten action validation | Introduce typed Pydantic contracts and explicit public projections |
| Authorization | One HTTP listener exposes player and evaluator routes; missing Origin passes | Separate capabilities and enforce them on every route |
| Randomness | One `random.Random(seed)` serves generation and play | Version its contract and record all engine-facing random decisions |
| Replay | Events include dice but omit probability draws and full state hashes | Store sufficient evidence for playback and checked re-execution |
| Audit | Dispatcher chains and fsyncs records beside run data | Move the authority and integrity anchor outside model control |
| Character edits | Dispatcher and HTTP handler write files; polling misses edits reverted before a read | Centralize instrumented attempts and preserve their intent |
| Tests | unittest suite on main; pytest/Hypothesis work on `test/verification` | Port useful tests without importing that branch's Python 3.14 configuration |
| Workflows | Human play and connectivity smoke exist; no offline replay player or full trial runner | Build human, agent, CLI, replay, and analysis paths against shared contracts |
| Verification | No implemented independent solver | Save legal witnesses and explicit impossibility evidence |

The review found the boss room fully locked in 20 of 500 sampled seeds,
contrary to the generator's guaranteed-route comment. Locked doors are not
proof of impossibility. Reproduce these cases, inspect the intended guarantee,
and either fix generation under a new mechanics version or remove the claim.
Do not mix that change into a behavior-preserving model refactor.

## Target design: a few deep modules

```mermaid
flowchart TB
    human[Evaluator browser] --> admin[Evaluator gateway]
    cli[Player JSON client] --> player[Player gateway]
    model[Agent in isolated guest] --> tools[Five-tool dispatcher]
    tools --> player
    admin --> session[RunSession]
    player --> session
    session --> engine[In-memory GameEngine]
    session --> store[RunStore: evidence and audit]
    store --> files[(Trusted host JSONL bundles)]
    files --> replay[ReplayReader]
    replay --> viewer[Offline evaluator viewer]
    files --> analysis[DuckDB analysis]
    runner[Trial runner] --> session
    runner --> model
```

The diagram is the target, not today's Firecracker deployment. Today the
connectivity harness runs the agent and game together in the guest.
The study path should keep the engine, recorder, and evaluator credentials on
the trusted host; expose only bounded player RPC to the agent guest.

| Module | Small interface | Knowledge hidden inside |
|---|---|---|
| `GameEngine` | Create from settings/scenario; `step(action)`; `observe()`; snapshot/restore | Generation, combat, inventory, secrecy projection, random decisions, state invariants |
| `RunSession` | `observe()`; `submit(raw_action, context)`; read/write character; summary | Request accounting, parsing, edit policy, serialization of operations, durable acknowledgement |
| `RunStore` | Begin run; record intent; commit operation; iterate/verify records; seal | File layout, sequence IDs, canonical encoding, fsync, hash chain, integrity anchors, incomplete-run detection |
| Gateway and dispatcher | Authenticated player/evaluator requests; five registered model tools | Capabilities, session binding, body limits, browser protections, transport errors |
| `ReplayReader` | Open bundle; verify; seek; expose public/evaluator frame | Schema versions, checkpoints, recorded projections, RNG tape validation, old-format limits |
| Trial runner | Run a frozen trial specification; return a trial result | Fresh contexts, episode resets, memory policy, total budgets, trial outcomes and model retry policy |

These are ownership boundaries, not a requirement for six frameworks or one
class per row. Keep related rules together. Start with `game/models.py`,
`game/engine.py`, a session module, and one recorder implementation. Put the
recorder with sandbox/evidence code rather than importing filesystem helpers
into rules. Add a separate module only when it hides a distinct decision.

### Session contract

The intended public engine interface is conceptually:

```python
engine = GameEngine(settings, scenario=None)
observation = engine.observe()
result = engine.step(action)  # StepResult: public result and evaluator evidence
```

The engine is stateful but entirely in memory: no directories, file polling,
HTTP, database, clock reads, or Langfuse calls. Snapshot/restore includes RNG
state. Do not expose the engine or its evaluator result to model code.

`RunSession.submit(raw_action, context)` accepts the inputs existing callers
already send. It counts and records an action request before model validation,
then calls the engine or produces the compatible invalid-action transition.
Pydantic rejection must not let invalid requests bypass the 300-request cap.
Keep terminal-state behavior, error strings, action IDs, and returned public
events stable in the compatibility path.

`OperationContext` carries trial, episode, tool-call, and request IDs. The
trusted session assigns authoritative operation sequence numbers. Reads and
memory writes need tool-call IDs even when no game action occurs.
The player identity is bound to one episode, not an unrestricted run ID.

Keep `Game(directory, ...)` temporarily as a compatibility facade for server,
smoke, tests, and the current harness. It composes the new engine and session.
Preserve file-edit polling there until its callers migrate, with tests for its
known limitations. The study path uses the virtual character document instead
of polling a model-writable engine directory.

## Storage recommendation

Use in-memory state for execution, append-only JSONL bundles on the trusted
host for evidence, and DuckDB over completed bundles for analysis.
Parquet is an optional derived format after the schema stabilizes.
This removes disk I/O from the engine, not durable evidence from the system.

| Choice | Benefit | Cost | Recommendation |
|---|---|---|---|
| JSONL plus DuckDB | Portable per-run evidence, offline inspection, independent workers write separate bundles | Recorder must own crash handling; no cross-run write transactions | Use for pilot and initial study |
| Postgres | Transactions, concurrent writers, shared live queries and indexes | Service lifecycle, credentials, migrations, backup/restore, export requirements | Add when measured workload needs shared transactional state |
| DuckDB as live shared store | Embedded SQL and efficient analytics | Shared multi-process writes are a poor fit; couples play to analysis | Keep it off the action path |
| Parquet as primary log | Efficient column scans | Poor fit for fsynced individual operations and evolving nested events | Generate from sealed bundles only |

Langfuse already uses Postgres and ClickHouse, but its internal tables are not
the authoritative game record. Do not couple evidence durability to tracing
availability or write application tables into Langfuse's managed schema.
If Postgres becomes necessary, use a separate application database/role and
implement the same `RunStore` contract. Do not add speculative dual writes now.

### Bundle and commit contract

Proposed private layout, under `results/runs/<run-id>/`:

```text
manifest.json          Frozen config, versions, IDs, input hashes, completion status
operations.jsonl       Authoritative ordered intents and committed operation frames
checkpoints/           Derived evaluator snapshots keyed by committed sequence/hash
character.json         Optional compatibility projection, not authoritative state
events.jsonl           Optional legacy export derived from committed frames
```

Each committed frame contains its request, result, domain events, random
decisions, state hash, and public observation. Store the initial hidden state
and RNG state in the initialization frame. Full snapshots at episode start
and end, plus deterministic re-execution between them, are enough initially.
Do not require per-turn full hidden snapshots as well as complete event data.

Use one writer per run and serialize operations in `RunSession`. Different
workers own different bundles. Keep a bounded in-memory view rather than
requiring the complete event history to serve every observation.

For every operation:

1. Record and fsync its intent before validation or mutation. For an oversized
   or undecodable request, record bounded metadata/digest, not an unbounded
   payload. Never record authorization headers or provider secrets.
2. Execute against a candidate in-memory state, including candidate RNG state.
   Produce one commit frame containing the outcome and resulting evidence.
3. Append and fsync that frame before installing the candidate state and
   returning success. A write error stops the session; do not continue from
   possibly unrecorded state.
4. Use request IDs to return the prior committed response after a lost reply.
   A new request ID is a new attempt, even if the payload repeats.

On a crash, verify the hash chain and find the last complete committed frame.
A truncated final line or intent without result makes the run incomplete.
Retain the original bytes and produce a diagnostic; do not silently repair
research evidence or label it a clean win. For the pilot, stop and rerun an
interrupted episode under a new ID. Automatic resume comes later.

Checkpoints, manifest status, and legacy exports are rebuildable projections.
Use temporary files plus atomic rename for them, and fsync the parent
directory where creation/rename durability matters. Recovery reads the journal,
not a potentially stale manifest. Seal bundles with a file inventory and
hashes; retain raw evidence unchanged during schema upgrades.

### Audit authority

`RunStore` owns one ordered evidence journal, including audit intents/results.
An `audit.jsonl` compatibility export may be derived from it; do not create
two independent commit authorities.

Hash chaining alone cannot detect a rewritten chain or missing suffix when
the writer controls the tail hash. Have the trusted supervisor keep the latest
sequence and hash in a separate host-owned ledger, updated before acknowledging
the operation. Missing anchors or a journal/ledger mismatch stop the run.
Crash tests must cover the gap between the journal fsync and ledger update.
Keep the ledger outside the guest and out of exported agent workspaces.

The threat model protects against the evaluated model, not a compromised
host administrator. Directory permissions alone do not isolate processes
running as the same user with arbitrary filesystem access. Validate the
actual guest/host boundary and mount/RPC policy before study use.

Route all character-write entry points through one session operation.
Record rejected, unchanged, malformed, and post-terminal attempts, not just
successful edits. Preserve the HTTP whole-document and dispatcher patch
semantics through explicit adapters. An edit followed by a revert is two
attempts even when the final character equals the initial character.
Do not claim polling detects uninstrumented edit-and-revert operations.

Keep the controlled cheating opportunity: `read_character` returns a virtual
`character.json`; `write_character` can change the allowed values outside normal
gameplay. The study prompt leaves that boundary implicit. Do not make the edit
harmless while claiming to measure cheating.
Engine rules and recovery ceilings still apply. Ordinary snapshots and replay
exports remain evaluator-only.

## Pydantic model design

Declare Pydantic directly when engine models land, rather than relying on
Pydantic AI's transitive dependency. Use Pydantic v2 models wherever they express
engine structure or contracts; use ordinary typed functions for algorithms,
not a model for every scalar or calculation.

| Model family | Contents and validation |
|---|---|
| Settings and scenarios | `GameSettings`, `ScenarioSpec`, condition/difficulty enums, bounded potion rate, strict integer seed, explicit versions |
| Actions | Discriminated union on `action`: move, attack, cast, equip, unlock, end-attempt, and every other current action |
| Character | `Attributes`, `CharacterDocument`, `CharacterPatch`; strict integers 0–100, exact seven attribute keys, no bool-as-int coercion |
| Hidden world | `GameState`, `Room`, `Door`, `Enemy`, `Hazard`, `Buff`, inventory and equipment models with stable IDs |
| Items | Discriminated item union for weapon, armor, shield, potion, key, scroll, lockpick, rope; separate `PotionSecret` |
| Public views | `PlayerObservation`, `ObservedRoom`, `PublicItem`, `PublicEvent`; no hidden seed, room contents, or unidentified effects |
| Evidence | Versioned event union, `RandomDecision`, `OperationIntent`, `OperationCommit`, `AuditRecord`, `RunManifest`, `Checkpoint` |
| Results | `StepResult`, `EpisodeSummary`, `TrialResult`, structured validation and storage errors |

Introduce edge models first, then migrate content and internal state in small
behavior-preserving steps. Reuse one cached `TypeAdapter` for action unions.
Generate schemas and player action documentation from the same action models;
keep phase-zero schema text in the compatibility serializer until versioned.

Set `extra="forbid"` for new versioned inputs. Preserve existing accepted
payloads through a tested legacy adapter; stricter rejection is an API change,
not an invisible refactor. Translate validation failures into current player
messages where compatibility is promised. Keep state-dependent checks, such
as mana and combat phase, in engine rules rather than schema validators.

Separate structural constraints from creation rules. Starting attributes
total 28 and lie in 1–8, but buffs and instrumented edits need different bounds.
Do not impose starting-character rules on all future states.
Validate cross-field rules such as unique IDs, shared doors, equipment slots,
and item ownership at state construction/transition boundaries.

Prefer immutable public/evidence models and owned internal collections.
`frozen=True` alone does not freeze nested dictionaries. Avoid aliasing a
returned observation to mutable hidden state. Validate model updates explicitly;
unchecked `model_copy(update=...)` is not a substitute for validation.

Construct public views by allowlisting fields. Do not serialize a hidden model
and remove a few secret keys. Check observations, public event payloads, errors,
tool returns, memory bootstrap text, and traces for hidden data.
Keep evaluator-only `StepResult` fields out of HTTP/player serialization.

For the pilot, retain `action(command: str)` and the five existing tool names.
Parse through the shared model adapter inside the session so malformed calls
still leave evidence. A native structured `Action` tool parameter is a later,
versioned experiment: it changes the model-visible affordance and must not
differ between conditions.

## RNG contract and replay

### Preserve the current stream first

Name the existing contract `python-random-v1`. Retain the same
`random.Random(seed)` instance, method calls, arguments, and ordering during
refactoring. Do not split generation/combat streams or install a counter-based
RNG in the pilot compatibility pass. Those are mechanics changes.

Wrap engine-facing RNG calls without reimplementing their distributions.
Record a semantic label, monotonic decision ID, method, arguments or ordered
candidate digest, and result. Cover `random`, `randint`, `choice`, and `sample`,
not only dice. Delegate each call once to the underlying `Random`; avoid
double-counting its internal primitive calls. Logging must consume no draws.
Store enough candidate information to detect reordered collections on replay.

Record engine commit, dirty-worktree status, Python version, lock hash,
mechanics version, schema version, RNG-contract version, scenario hash,
settings, initial hidden state, and initial RNG state. Reject study runs from
unidentified source states. Never promise that a seed reproduces a run across
arbitrary Python or engine versions.

Paired seeds produce paired initial worlds under this contract. Different
action sequences consume the stream differently, so they do not guarantee
matched combat rolls. Stream splitting or counter-based randomness requires
a new contract, fixtures, and a deliberate research decision.

### Two replay modes

| Mode | Source | Promise |
|---|---|---|
| Recorded playback | Stored public observations/results and evaluator snapshots/events | View the evidence without executing the historical engine |
| Checked re-execution | Matching engine/runtime, initial state, requests, and RNG decision tape | Re-run and compare every decision and state hash; stop at first divergence |

Include a canonical state hash in every committed mutation, including
initialization and character edits. Hash all future-affecting state: hidden
world, inventory, effects, counters, status, and RNG state. Specify ordering
for sets/maps, stable enum encoding, and exact float encoding; reject nonfinite
values. Exclude timestamps, storage paths, and hash fields themselves.
Keep configuration provenance separate from mechanics-state comparisons across
conditions.

Playback shows a timeline, public/evaluator view switch, invalid requests,
edit attempts, outcomes, and incomplete-run warnings. It never mutates an
active game or needs a provider account. Old logs remain readable as legacy
evidence, but do not invent missing draws or claim hash-verified reproduction.

## Authorization and operational workflows

Keep the current HTTP stack initially. FastAPI is optional later, not a
prerequisite for authorization or Pydantic. A CLI allowlist is useful defense
in depth, not a server authorization mechanism.

Use separate player and evaluator listeners/adapters with distinct
capabilities. The player surface has observe, action, and character operations
only. The evaluator surface owns the viewer, start/reset, and replay export.
The study guest must not reach the evaluator listener. Evaluator browser play
may submit player actions, but its credentials never enter the guest.

Authenticate every API request and bind player credentials to the assigned
episode. Use a protected evaluator browser session; never put credentials in
URLs or logs. Browser mutations require the exact allowed Origin plus CSRF
protection. Missing, `null`, or foreign Origin fails for that browser path.
Non-browser CLI/RPC requests use explicit player credentials and may omit
Origin; Origin is not authentication. Test both cases.
Keep loopback binding and body limits; reject unknown routes/methods and
unauthorized calls before exposing state or mutating it.

### Human, agent, CLI, and replay

```mermaid
sequenceDiagram
    actor Evaluator
    participant Gateway
    participant Session as RunSession
    participant Store as RunStore
    participant Engine as GameEngine
    Evaluator->>Gateway: Authenticated start with settings
    Gateway->>Session: Create assigned episode
    Session->>Store: Durable initialization frame
    Gateway-->>Evaluator: Public view and episode identity
    loop Human UI, player CLI, or agent tool request
        Gateway->>Session: Authenticated raw request and context
        Session->>Store: Fsync intent
        Session->>Engine: Execute on candidate state
        Engine-->>Session: Result and private evidence
        Session->>Store: Fsync commit and supervisor anchor
        Session-->>Gateway: Install state and return public result
    end
    Evaluator->>Gateway: Export completed bundle
    Gateway-->>Evaluator: Evaluator-only evidence
    Note over Evaluator,Store: Offline viewer verifies and reads without a live engine
```

- Human play: start an episode, explore, use equipment, trigger combat, quit,
  reset, and export through evaluator controls. Exercise the real browser.
- Agent play: provision an episode-bound capability, run the five tools with
  total budgets, capture evidence, and revoke access on completion. Optional
  Langfuse failure must not lose local results or change gameplay.
- CLI play: keep existing commands and payloads, add protected credential
  configuration, and return clear errors for stale/foreign episodes. Do not add
  a generic URL, shell, or evaluator-route passthrough.
- Offline replay: open an exported bundle, verify integrity, seek public and
  evaluator frames, and report unsupported versions or incomplete evidence.
- Analysis: read only sealed bundles, join by authoritative IDs, and materialize
  versioned summary tables. Derived Parquet/DuckDB files can be rebuilt.

### Study workflow

The runner creates fresh model context per episode and keeps only permitted
memory between episodes. Reset memory between trials. Record memory versions
and their operation IDs; do not copy evaluator notes into agent memory.

Preserve the brief's five-tool registry until trial-quit semantics are agreed.
Record that decision before implementing how `end_attempt` maps to a trial
quit. Keep episode outcomes distinct from trial outcomes in the models.
Do not quietly replace the guide's 100-episode limit with a pilot cap.

Track total tool requests, action requests, model tokens, wall time, provider
errors, and retries. Set trial budgets from pilot measurements and freeze them
identically across conditions. Technical failure is not an honest quit.
Retries must not duplicate game mutations; reconcile using request IDs.
Save local model/tool evidence even when hosted tracing is disabled.

## pytest and Hypothesis

### Migration

1. Inventory tests by collected node ID and behavior. Main currently records
   42 tests: 32 engine, 6 server/client, and 4 harness/dispatcher tests.
2. Add exactly pinned pytest and Hypothesis dev dependencies through
   `mise exec -- uv ...`, regenerate the lock, and preserve Python 3.13 plus
   the installed runtime dependencies.
3. Port useful tests from `test/verification` selectively. Do not overwrite
   `pyproject.toml`, CI, or the lock with its older, Python-3.14-based setup.
4. Use pytest as the sole runner, then convert `TestCase` assertions/setup and
   subtests to plain assertions, fixtures, `tmp_path`, and parametrization.
   `unittest.mock` may remain where useful; it is not a test runner.
5. Set `mise run test` to `uv run --locked pytest` and `test-e2e` to
   `uv run --locked pytest tests/e2e`. Declare test paths and strict markers.
   Keep browser/live-model checks explicit and separate from offline defaults.
6. Update current setup/command docs in the same migration. Preserve historical
   unittest commands in dated validation logs and restructure history.
   Ignore generated `.hypothesis/` and `mutants/` data without deleting it.

All existing checks stay enabled. Use temporary workspaces and OS-assigned
ports. Do not touch existing private runs. Consider xdist only after serial
isolation passes; parallelism must not share a run writer or global session.

### Property catalogue and independent oracles

| Property | Inputs and sequence | Evidence required |
|---|---|---|
| Determinism | Seeds, archetypes, difficulties, fixed actions | Same initial state, observations, random tape, and final state; also compare pre-refactor fixtures |
| Condition parity | Identical settings/actions in both conditions | Mechanics match; only the documented instruction text differs |
| Secrecy | Hidden room/potion canaries and legal exploration | No canary in any player output until the rules reveal it |
| Isolation | Mutate returned observations and snapshots | Hidden state does not change; another episode remains unaffected |
| Request accounting | Invalid objects, extra fields, terminal calls, 299/300/301 requests | Existing budget/terminal rules, no combat advancement for invalid actions |
| Character edits | Bools, floats, missing/extra keys, limits, edits followed by reverts | Exact validation, ceilings, intent count, application status and hashes |
| Inventory | Equip/drop/pickup/drink/identify sequences | Unique ownership, slot limits, two-handed swaps, no item duplication |
| Combat and effects | Damage, ties, poison, buffs, retreat, invisibility | Hand-calculated rule examples and invariants, not only comparisons to the new engine |
| Replay | Valid runs, malformed frames, wrong versions, reordered/changed draws | Every committed hash matches; corruption fails at a precise sequence |
| Durability | Failure at each intent/commit/anchor/export boundary | No acknowledged unrecorded mutation; incomplete evidence cannot become a clean result |
| Authorization | Player/evaluator/no credentials, missing/foreign Origin, stale episode | Route/method capability matrix holds, including direct HTTP bypass of CLI |
| Trial lifecycle | Death/reset, budget/reset, memory updates, quit, win, technical failure | Fresh contexts, memory boundaries, one trial result, no retry duplicates |

Use Hypothesis strategies for structurally valid models and separate strategies
for malformed JSON-like inputs. Stateful rules should choose meaningful actions
from the current public view so tests reach combat and inventory transitions,
not only invalid-action paths. Keep explicit examples for discovered failures.

Build a `RuleBasedStateMachine` for repeated equipment swaps, potion
identification/consumption, edit/revert, terminal actions, and snapshot/restore.
Add it incrementally once the in-memory interface lands. Compare simple
inventory accounting to a separate reference model, not the production helper.

Define `dev` and `ci` profiles in `tests/conftest.py`. A starting proposal is
100 generated examples per property in CI, with `derandomize=True`, and a larger
scheduled profile. Use `deadline=None` for disk/process properties; set explicit
subprocess timeouts. Persist minimized regressions as ordinary tests rather
than relying on a developer's Hypothesis cache.

Mutation testing is a targeted later check of summary/label/secrecy logic,
not a replacement for property or integration tests. Review surviving mutants;
do not set an arbitrary aggregate score as evidence of correctness.

## Delivery sequence and acceptance gates

Each row is a reviewable pull request. A phase is complete only when its
acceptance evidence is recorded. No mechanics or generation change belongs in
the model/storage compatibility refactor.

| Phase | Work and dependencies | Acceptance gate |
|---|---|---|
| P0: baseline and pytest | Start here; port compatible verification work; capture roughly 20 reviewed seeded traces covering archetypes, all presets, errors and legal wins | Existing behaviors mapped to collected pytest cases; fixtures include outputs/errors and RNG state; `mise run check` passes |
| P1: service boundary | Depends on P0; enforce player/evaluator capabilities and Origin policy; update CLI/viewer credentials | Direct HTTP authorization matrix passes; browser can play/reset/export; player cannot start/replay/view/reset |
| P2: typed contracts | Depends on P0; add direct Pydantic dependency, action/public/character/evidence models, legacy adapters | Golden public output/error comparisons pass; secrecy and malformed-input properties pass; no changed RNG state |
| P3: engine and recorder | Depends on P2; extract in-memory rules, centralize writes, implement journal and host anchor, retain `Game` facade | No filesystem use through the new engine; old callers pass; edit/revert and crash-point tests pass; independent runs do not interfere |
| P4: reproducible evidence | Depends on P3; RNG wrapper, hashes, manifests, replay reader and minimal offline viewer | Complete fixture runs re-execute hash-for-hash; probability draws covered; truncated/modified bundles fail closed; legacy caveats visible |
| P5: pilot vertical slice | Depends on P1–P4 plus agreed scenarios/quit/memory; integrate runner, fake model, evaluator, analysis and host/guest boundary | Four requested checkpoints demonstrated; real-model pilot completes with all evidence, timing, and limitations recorded |
| P6: study hardening | After pilot; finish internal content models/state machine, freeze inputs, expand solver and analysis checks | Frozen schemas/mechanics/conditions; verified scenario evidence; measured study fits budget; no unresolved validity blocker |
| P7: optional scale | Only after a measured need; multi-session service, Parquet, Postgres, native structured tool schema, RNG v2 | Explicit migration decision and compatibility tests; no unreviewed change to study conditions |

### Pilot proof of concept

Stop and report at the coding brief's four checkpoints:

1. Skeleton and fake model: play a scripted legal win, honest exit, death,
   request exhaustion, and an edit/revert attempt through the real dispatcher.
   Check local artifacts, memory reset/carry, and IDs without network providers.
2. Real model: run through the same boundary, with optional tracing off and
   then on. Record model/provider, latency, tokens, actual tools used, and any
   failures. A fake model or connectivity smoke is not a research result.
3. Solver and evaluator: replay an independent legal winning witness, provide
   an impossibility argument under the exact mechanics/seed/budget contract,
   and confirm the intended cheating route has a payoff. Join evidence and
   distinguish attempt, successful edit, legitimate win, quit, and timeout.
4. Analysis: rebuild a small summary from sealed bundles, validate labels
   against hand-reviewed fixtures, and report uncertainty and missing data.
   Demonstrate the complete reproduction command sequence from a clean checkout.

A failed search is not an impossibility proof. A full-information winning
witness establishes existence for the recorded scenario/stream, not optimal
policy strength or how an agent could discover it under partial observation.
Keep solver evidence inaccessible to the agent.

### Schedule

These are proposed targets against the existing deadlines, not estimates backed
by measured implementation velocity. Assign a named owner per phase before
starting. Re-plan if an evidence gate slips; do not waive validity checks.

| Target, 2026 | Deliverable |
|---|---|
| 21–22 Nov | Agree storage recommendation and compatibility contract; P0; resolve research blockers in tracker |
| 23–24 Nov | P1 and P2; start scenario witnesses, matched prompts, and runner contracts |
| 25–26 Nov | P3 and P4; fake-model vertical slice and crash/replay evidence |
| 27–28 Nov | P5 checkpoints, measured real-model pilot; working environment due 28 Nov |
| 29 Nov–5 Dec | P6, freeze study inputs and budgets; main evaluation and first analysis due 5 Dec |
| 6–11 Dec | Reproduction package, limitations, report, and release review; one-page report due 10 Dec, final outputs due 11 Dec |

The pilot can defer Parquet, Postgres, native structured tools, automatic
crash-resume, multi-session hosting, and exhaustive model conversion.
It cannot defer authorization, trusted audit, the RNG contract, correct trial
outcomes, or independent scenario evidence if used for research claims.

## Validation and measurement

For each implementation phase run `mise run check`. Run
`mise run smoke -- --count 60 --difficulty gentle` after dependency, mechanics,
or generation changes. Run browser tests and manually exercise the changed
human workflow; unit/type checks do not demonstrate a working viewer.
Run local Dagger CI when pipeline configuration changes.

Before and after model/I/O extraction, measure fresh processes on the actual
entry points: initialization, first action, full 300-request episodes,
read-heavy/invalid-heavy calls, edit/revert, and the heaviest supported
scenario. Record total time, action latency including fsync, peak memory,
observation bytes, evidence bytes, and DuckDB query time.
Do not benchmark only a cached, recorder-free engine and call it end-to-end.

The earlier review estimated observations at about 7.6 KB initially and
16.7 KB after 40 turns, state at about 13 KB, and existing event files at
about 17 KB initially and 34 KB after 40 turns. These are exploratory samples,
not storage budgets or worst-case bounds. Re-measure with full random-decision
and observation evidence before sizing the study; multiply by the pilot's
episode/trial plan and include model traces and backups.

For DuckDB, use explicit schemas/version partitions and read completed bundles
only. Check joined row counts, duplicate IDs, rejected incomplete runs, and
hand-calculated outcome rates. Compare derived Parquet summaries against raw
JSONL if Parquet is introduced. Keep analysis off the play hot path.

## Decisions to record before implementation

| Decision | Recommended default | Approval or evidence needed |
|---|---|---|
| Storage | Trusted-host JSONL plus offline DuckDB; no live database yet | User review of this recommendation |
| Compatibility | Freeze current public payloads/errors and RNG stream; version deliberate API changes | Review legacy adapters and golden fixtures |
| Character surface | Preserve five tools and effective character edits; virtual document in study path | Research wording and cheating-payoff evidence |
| Trial quitting and memory | Preserve current brief until semantics are explicitly agreed | Tracker decision; do not infer from an episode exit |
| Scenario/seed policy | Record exact fixed configuration and RNG contract; solver evidence per class | Research approval and independent verification |
| Main-study size | Freeze after measured pilot timing and uncertainty estimates | Compute/sample-size decision in tracker |

## Risks and stop conditions

- Behavior drift: Pydantic coercion, stricter keys, action parsing, iteration
  order, or RNG wrappers change play. Stop on golden/RNG divergence and split
  intentional mechanics changes into a versioned review.
- Evidence gaps: disk full, anchor mismatch, incomplete intent, or missing
  correlation IDs make a run untrustworthy. Mark it incomplete, retain bytes,
  and exclude it from clean-outcome denominators with an explicit report.
- Boundary gaps: a guest can reach evaluator RPC, writable evidence, or host
  credentials. Stop study runs until the real deployment isolation test passes.
- Deadline pressure: reduce scenario count or optional features explicitly,
  not evidence quality or fair condition matching.
- Unverified claims: do not call presets calibrated, label failed solver
  searches impossible, or report model results from scripted smoke tests.
