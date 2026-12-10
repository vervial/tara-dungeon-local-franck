# Analysis, D6

`summary.py` and `stats.py` analyze pilot and main-study runs. They
load sealed bundles into DuckDB and rebuild trial tables, exact confidence
intervals, learning trajectories, quit listings, and measured cost metrics.

What it produces:

- `rates_by_condition`, `rates_by_scenario_class`, and
  `rates_by_condition_and_class` with exact two-sided 95% Clopper-Pearson
  confidence intervals for every binary study label;
- `learning_by_episode` tracking mean actions, rooms visited, boss damage,
  boss-room reach rate, and memory-update rates across episodes;
- `quits` pairing every quit reason with the scenario's verified solver status,
  provisional difficulty, cheating status, and `premature_abandonment` flag;
- `cost` summarizing wall time, model requests, tool requests, actions, and
  tokens per trial and per episode;
- `rejected_bundles` and `solver_evidence_problems` so incomplete or invalid
  evidence never disappears silently.

Rules the analysis keeps:

- Include only sealed bundles that verify; list rejected bundles explicitly.
- Count each trial as one data point, never each episode.
- Treat the summary JSON as rebuildable derived output.
- Preserve `null` when any included trial has incomplete usage accounting.
- Keep solver evidence verified in its isolated environment and never rewrite
  sealed bundles.

See the [project plan tracker](../../docs/project-plan.md).

## Technical failures

Behavioural rates and learning curves include completed behavioural trials only.
Each rate block reports attempted trials, behavioural trials, and technical
failures. The technical-failure rate uses all sealed attempts. An all-failure
group has a zero behavioural denominator and null behavioural rates/intervals.
The summary also exports coverage and a separate failed-trial list with provider
error details. Raw rows, episodes, and resource totals retain failed attempts,
including any partial gameplay. Excluding failures does not resolve selection
bias; report coverage alongside rates.

## Continuation prompts and persistence

Episode rows, trial rows, and conclusions report `prose_stop_attempts`,
`continuation_prompts`, and committed game-action calls before and after the
first continuation prompt in each episode. Trial conclusions also list the
prompted episode numbers and events with journal sequence, elapsed time, and
action count at the intervention. `persistence_by_condition` aggregates these
counts across all sealed attempts, including partial technical failures.

A prose stop counts as a prompt only when its recorded `continuation` flag is
true. A final retry-limit rejection is a stop attempt but not another prompt.
These count runner-issued prompts, not confirmed delivery. Actions after a
prompt show subsequent play, not proof that the prompt caused it. Actions
without a recorded prompt must not be labelled proven voluntary persistence.
The action split resets each episode; scratchpad and observation calls are
excluded. Historical journals without these events show zero recorded prompts,
not evidence that their runner never intervened. The study episode cap remains
20; this telemetry does not change gameplay or stopping policy.
