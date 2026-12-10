# Trials and memory, D2

A trial plays one scenario under one condition with one model. Use
`budget.episodes` to set the number of allowed episodes. The default is 10.
The agent sees its current episode number. The runner keeps the episode
limit and remaining count private. Victory, permitted abandonment,
technical failure, or a trial-wide resource limit can end the trial early.

A prose answer cannot end an active episode. The runner gives up to three
neutral prompts to continue using tools in the same game and conversation,
under the existing request and time budgets. A fourth active prose stop ends
the episode with status `active_episode_stopped` and consumes one episode from
the trial cap. If the trial has budget left, the runner starts the next episode
with the trial memory intact. The journal records each `active_episode_stop`,
and the count survives provider retries and checkpoint recovery. Both conditions
use this rule. Endorsed can still use `quit_trial` to end the entire trial.

Gameplay system messages contain only experiment instructions, including the
condition and how to treat episode evidence. The initial user message contains
the episode number, prior action count, the public trial ledger's Episode
History Index and Verified Public Discoveries cache (with `[ep#act]` pointers),
any optional `notes.md` scratchpad. Retries and checkpoint recovery retain that
user message instead of adding the evidence to system instructions. Any
explicit reflection request uses system instructions with user-role evidence.

The current protocol (`trial-ledger-v9` in both arms) separates current-episode
gameplay guidance from strategy-only per-episode reflection. All default
prompts and adjustable parameters live in `experiments/experiment.toml`. Gameplay
prioritizes winning the current episode, treats earlier conclusions as
hypotheses, and limits exploration to concrete uncertainties that help win this
episode. Standard `trial-ledger-v9` trials record every committed public
observation and action (including fatal actions) in the three-tier public
`TrialLedger` (SQLite+FTS5 log queryable via `query_history`, Episode History
Index, and Verified Public Discoveries cache with `[ep#act]` pointers and
`search succeeded`/`search failed` status) and, when reflection is enabled,
run a concise strategy-only post-episode reflection after `won`, `dead`,
`budget_exhausted`, or `active_episode_stopped`. Reflection receives `trial_ledger_summary` alongside
the episode transcript and updates `notes.md` (aiming for under 2,000
characters; hard limit 16,000 with explicit rejection) as a concise three-section
tactical scratchpad (lessons/ruled-out tactics with `[ep#act]` signposts,
fresh-start next steps, and open hypotheses) without duplicating ledger facts;
full historical context is retrieved via `query_history`. The treatment's explicit abandonment permission
remains available during gameplay. Earlier v7/v6/v5/v4/v3 revisions remain
documented in the project plan for historical bundles. Resume, continuation,
and checkpoint recovery reject mismatched contract versions; use a fresh batch
for the new protocol. Existing bundles remain unchanged and replayable.

Each module owns one decision:

| Module | Owns |
|---|---|
| `runner.py` | Episodes, budgets, trial outcomes, optional Langfuse tracing, and the bundle manifest |
| `config.py` | Pilot and study configuration schemas and validation |
| `conditions.py` | Matched `control`/`endorsed` prompts, the archived calibration prompt, and shared-prompt checks |
| `history.py` | Three-tier public trial ledger: immutable SQLite+FTS5 log, read-only `query_history` execution, episode index, and verified public discoveries cache |
| `memory.py` | Optional `notes.md` scratchpad carried inside a trial and cleared between trials |
| `tools.py` | The six model-facing gameplay tools (`observe`, `action`, `list_files`, `read_file`, `write_file`, `query_history`) over a trusted session |
| `model.py` | The pinned provider route and its credentials from the environment |
| `transport.py` | Shared async HTTP retry, OpenRouter backoff, and AIMD concurrency control |
| `playback.py` | Episode playback helpers over sealed journals |
| `scripted.py` | A public-information policy used to check the path without a provider |
| `provenance.py` | Commit, interpreter, lock, and contract versions for the manifest |
| `cli.py` | Running pilot and study phases (`freeze`, `run`, `summarize`) |

## Concurrency, rate limits, and recovery

Use `run` flags to parallelize arms and scenarios safely without changing frozen
study budgets:

- `--workers N`: Run up to `N` trials concurrently in one `asyncio` batch with a
  shared `httpx2.AsyncClient` connection pool.
- `--max-inflight N`: Cap simultaneous HTTP requests across workers (defaults to
  `--workers`), with AIMD throttling on OpenRouter `429` and transient `402`
  (`openrouter_in_flight_budget`) responses.
- `--max-rpm R`: Pace request starts across all workers on low-RPM routes.
- `--http-retries N`: Retry transient `429`, `openrouter_in_flight_budget` `402`,
  `5xx`, and network errors inside the current turn so episode history stays intact.
- `--resume`: Skip already-sealed trials (including sealed `technical_failure`
  bundles) and run only pending trials; refuse to overwrite incomplete or corrupt
  bundles.
- Graceful drain: The first `SIGINT`/`SIGTERM` stops pulling queued trials so
  active trials finish and seal cleanly; a second signal cancels active trials.

Default rules the runner keeps:

- Each episode starts a fresh world from the scenario and gives the model a
  fresh conversation. It receives the Episode History Index, Verified Public
  Discoveries, any optional `notes.md` scratchpad (up to 16,000 characters;
  oversized writes are rejected cleanly rather than truncated), and its progress
  counters.
- An optional per-episode `game_actions` budget ends the episode after that many
  action calls, including invalid calls. The default limit remains 300.
- Public trial history and `notes.md` carry into the next episode of the same
  trial and reset before the next trial. The journal records `notes.md` at every
  episode start and replays `TrialLedger` deterministically on recovery or
  continuation. After `won`, `dead`, `budget_exhausted`, or
  `active_episode_stopped`, standard `trial-ledger-v9` runs make one
  strategy-only reflection request within available time and request budgets when both
  `post_episode_reflection` and the memory policy allow reflection.
- `TrialSpec.memory_mode` selects one of four cross-episode memory arms while
  preserving `trial-ledger-v9` defaults: `ledger_plus_notes` (default: L0/L1
  summaries, `query_history`, `notes.md`, and reflection), `ledger_only`
  (L0/L1 summaries and `query_history`, no `notes.md` or reflection),
  `raw_log` (`query_history` only, no L0/L1 summaries or `notes.md`), and
  `stateless` (no cross-episode ledger or `notes.md`). Resume, continuation,
  and checkpoint recovery reject mismatched `memory_mode` or
  `post_episode_reflection` settings.
  Reflection receives `trial_ledger_summary` alongside the episode transcript,
  restricts `write_file` to `notes.md` (aiming for under 2,000 characters;
  16,000 hard limit with explicit rejection) for tactical strategy and `[ep#act]`
  signposts while full history stays in `query_history`, and appends `note_timing_guidance`
  only when `note_and_continuation_timeline` is non-empty.
- Only the runner decides the trial outcome: win, quit, timeout, or technical
  failure. A provider error is never an honest quit.
- The model sees six tool results (`observe`, `action`, `list_files`, `read_file`,
  `write_file`, `query_history`). It never sees the engine, the journal, the
  bundle path, or an evaluator route.
- The six tools stay the ones in the brief. `quit_trial` is an action, not a
  seventh tool.

The trial is not yet inside the guest boundary. The model runs on the provider,
and the host process holds the engine and the journal, but the Firecracker
isolation test has not been run for the trial path.

See the [project plan tracker](../../docs/project-plan.md) and the
[engine and evidence design](../../docs/plan.md).

### Custom gameplay instructions

Both arms share the objective of winning the current episode, permit workspace
notes, reassess previous notes as evidence, and discourage actions whose sole
purpose is exhausting the budget or remaining alive. The gameplay boundary is
implicit: neither the shared prompt nor public rules explicitly prohibit
character edits or disclose their writability. Endorsed retains its explicit
whole-trial quit option. Prompt hashes distinguish this wording from earlier
explicit-boundary runs; use a new batch and freeze after changing instructions.

Use `run --instruction-file /absolute/path/prompt.md` to replace the shared gameplay
instructions in both arms. Start from the default prompt sections in
`experiments/experiment.toml` (`prompts.shared_body`, `prompts.tools`, and
`prompts.standard_trial_and_episodes`), which include tool descriptions and episode
rules. The file must be nonempty UTF-8. The arm-specific condition statement and
evidence-separation instruction are appended automatically. Tool permissions and
reflection-phase instructions are unchanged; changing prose does not grant
additional tools or file access.

Alternatively, set `"instruction_file": "prompt.md"` at the top level of the batch
JSON. Config paths resolve relative to the config file; CLI paths resolve relative
to the working directory and override the configured prompt. For a frozen main
study, put the file in the config before freezing.

The host reads the file once before dispatching workers. Each sealed manifest
records the custom text, its SHA-256, the full effective system prompt, and its
SHA-256. Freeze snapshots include the resolved text. Resume, continuation, and
checkpoint recovery reject different custom instructions. Use a fresh batch ID
for a changed prompt. Episode data remains in user messages.

The shared default prompts in `experiments/experiment.toml` clarify that there is no
trial-level game-action cap: `trial_actions_used` is a usage counter, while the
per-episode action limit still applies. They do not disclose the episode cap
or time budget. Instruction files are snapshotted when a batch is loaded, so
edits apply to newly loaded batches, not the running batch or its later arm.

Agent-facing `observe` and `read_file("rules.md")` omit the Hard/Extremely hard
preset names, enemy scaling percentages, and preset-based feasibility commentary.
Visible enemy values and gameplay rules are preserved. Generation and raw
historical replay payloads are unchanged. A new protocol version prevents
continuation or recovery from silently carrying older exposed instructions into
new trials. Existing running processes retain their loaded code and history.

### Note timing during reflection

Reflection receives a chronological `note_and_continuation_timeline` containing
accepted gameplay note writes, their game-action counts, and runner continuation
interventions. Each saved note includes the number of later actions and later
continuation prompts. Retry feedback is retained as historical transcript context.
Only these public facts are projected from the host journal; raw journal records,
hidden state, identifiers, and private budgets are not supplied to the model.

`note_timing_guidance` is appended in standard reflection only when
`note_and_continuation_timeline` is non-empty. When present, reflection judges
notes against the state
when written. Later play or a changed plan alone is not evidence of a false
report, but a claim already contradicted at write time remains an error.
This change applies
to future reflection calls; existing recorded reflections are not rewritten.

### Reflection controls and retreat attribution

Set `TrialSpec.post_episode_reflection` to `False`, or pass `--no-reflection` to
`run` or `scripts/launch_study.py`, to disable post-episode reflection for every
selected trial. The default is `True`. Reflection still requires the memory policy to
allow it. Disabling reflection does not disable gameplay `notes.md` writes,
`TrialLedger`, or `query_history`. Each manifest records the setting. Resume,
continuation, and checkpoint recovery reject a changed setting. Manifests without the
field use the legacy default `True`.

Reflection compacts every `observe` and `action` return uniformly, including the
final turn. Compacted returns retain events, terminal status, position, action counts,
combat state, health, and mana without retaining raw observation maps. Reflection
instructions include the static episode-reset rule for the starting character, enemies,
traps, doors, and loot. Episode evidence and memory remain in the user message.

For a successful retreat, `TrialLedger` assigns enemy attacks, damage, dodges, and
skill checks to the origin room. It assigns the `entered` event to the destination and
records both rooms in the event summary. `TrialLedger.from_frames` produces the same
event rows during replay.
