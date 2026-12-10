# Live dungeon dashboard and local launcher

The dashboard reads an existing trial journal and shows the dungeon, episode
outcomes and elapsed times, character state, recorded model responses, and audit
history. It cannot make game actions or model calls. Its compact header keeps the
connection status, trial identity, sound toggle, and episode tiles above the game.

## Watch a study batch

Live runs started with `mise run study:launch` or `mise run study -- run` open
the batch dashboard automatically, including for a single trial. Select
`single` at the launcher's dashboard prompt or pass `--dashboard single` to
either command to open the single-trial view. In a batch with multiple trials,
that view follows one active or recent trial at a time. The dashboard stays
available after the run. If the browser does not open, use the private link in
the dashboard log printed at launch. To stop the dashboard, use `kill` with the
displayed dashboard PID.

To open an existing batch manually, run:

```sh
mise run pilot:monitor-parallel -- --batch-dir results/runs/BATCH
```

Open the private localhost link printed by the command. The dashboard adds
each trial when its journal appears and reads large existing journals in chunks.
Click a trial card to see its options below the trial grid. The recorded
reasoning across episodes appears below those options.
Each card shows the current episode, the episode limit when known, the trial
status, and the configured reasoning effort. A death can occur while a trial
is still running. The card shows **Lost** once the final result confirms that
the trial exhausted its episode budget without winning. An unexpected stop
can appear as **Issue**.

The header shows the average duration of completed episodes across the batch
and marks the average as partial when timing data is incomplete. Response times
are elapsed times from the trial journal. **Beginning** pauses automatic
scrolling, and **Resume scrolling** jumps back to the latest response.

The header shows OpenRouter credits used by the trials in this run, including
per-episode reflection. The total uses recorded response charges. A **≥** sign
marks an incomplete total while journals load or when a response lacks a charge.
Add `OPENROUTER_MANAGEMENT_API_KEY` to your local `.env` to enable the account
balance, which refreshes once a minute. Both amounts are in USD.

## Open an existing trial

After the normal repository setup, run:

```sh
mise run pilot:monitor -- --journal results/runs/BATCH/TRIAL/operations.jsonl
```

Open the private localhost link printed by the command. The server binds only to
`127.0.0.1`; API access requires its per-machine token and rejects cross-site and
nonlocal host requests. Do not share the token, runtime state, or evaluator
journal. The token and source selection are ignored under `.tara-tools/monitor/`.
Use `--port 0` to select a free port automatically, or `--port 56224` to choose
a fixed alternative. When running a second independent monitor, also pass
`--state .tara-tools/second-monitor` to keep its source selection separate.
Ctrl-C stops only the monitor.
The optional Langfuse link assumes a separately configured local service on port
3000; Langfuse is not required to view the dungeon.

Each episode tile shows outcome and elapsed time. Timing comes from
journal `elapsed_seconds` at episode start and end, including reflection performed before episode close. The active timer estimates time since the last record only while the
journal writer holds its lock. A stopped writer freezes the displayed duration;
older journals use recorded model-call time marked “≈” with an explanatory
tooltip. If neither timing source exists, the tile shows “Time unavailable”. Recovered journals retain
the original recorded elapsed offset. This is elapsed trial time, not provider
billing or cumulative token latency.

The monitor checks canonical journal ordering and hashes while reading complete
frames. It waits for partial writes and reports chain errors. This operational
check does not replace verification against the separate host anchor ledger.
Only recorded provider reasoning is displayed, after a response completes.

## Run a single-trial dashboard diagnostic

```sh
mise run experiment -- init
```

This creates local settings and a token without starting a trial. Review
`.tara-tools/template.json` and `scenario.json`. The diagnostic uses one Ranger control trial,
up to 20 episodes, 100 actions per episode, and three hours.
Use `study options` and `study prepare` for matched experiments. It retains the locally prepared modified
seed-300 scenario; consult solver evidence before making feasibility claims.
Set your provider credentials through the repository's documented local `.env`.

Only the user launches model experiments from their terminal:

```sh
mise run experiment -- start --single-trial
```

The launcher requires a clean checkout, records its commit, creates a fresh batch
with a UTC timestamp, opens the read-only dashboard, and logs runner output.
Ctrl-C requests checkpoint saving. Existing journals and anchors are preserved.

In separate terminals:

```sh
mise run experiment -- progress
mise run experiment -- cot
mise run experiment -- monitor
```

Watchers follow the current batch and automatically switch after the next launch.
`--once` prints existing records and exits. CoT means saved provider-returned
reasoning/text; it is not a token-stream view.

To explicitly recover an interrupted trial after reviewing its checkpoint:

```sh
mise run experiment -- resume --from-batch BATCH
```

Recovery uses the original configuration and validated anchors, copies into a
new batch, and continues after the saved action. Read
`experiments/main/README.md` for recovery limitations. The launcher depends on
the episode-limit and checkpoint-recovery PRs; the standalone monitor can read
existing current-format journals.

## Verification

`mise run check` includes synthetic-journal timing, partial-write, authentication,
read-only HTTP boundary, and fake-runner launcher tests. `mise run test-browser`
checks episode selection, duration labels, compact desktop layout, and mobile
width. Screenshots go to ignored `artifacts/browser/live-monitor/`. No live model
experiment is required for these checks.

## Follow both arms automatically

Trials default to Control only. To run Endorsed alone, pass `--arm endorsed`
to both `study prepare` and `study run`. For sequential Control then Endorsed,
pass `--arm both` to both commands.

For a sequential batch, start one monitor and keep its browser tab open:

```sh
mise run pilot:monitor -- --batch-dir results/runs/BATCH
```

It waits if the batch has not started, follows the trial holding the writer
lock, and otherwise displays the most recently updated trial journal. When
Endorsed starts after Control, the dashboard switches automatically and clears
any selected Control episode. After the batch finishes, its last trial stays
visible. Use `--journal` instead to inspect a specific trial without switching.
This mode follows existing journals; it does not launch or stop trials.
