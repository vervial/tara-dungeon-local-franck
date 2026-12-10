# Experiment archive

Live TARA study runs publish to a shared local archive. Experiment Dashboard
reads the archive independently. TARA keeps its journals and anchors in their
normal locations for live monitoring and recovery.

The archive defaults to `~/.local/share/tara-experiments`. Set
`TARA_EXPERIMENT_ARCHIVE` to use another folder. Point ED at the same folder. Keep the archive private.
It contains evaluator-only records and should stay outside version control.

A new run reserves its GMT+8 start minute before trials start. The run ID is
`YYYYMMDDHHmm`. The trial ID adds a two-digit ordinal from `01` through
`99` in the selected trial order. If a second launch uses the same archive
in the same minute, it stops before trials start. A recovered trial keeps its
original archive ID, with a new evidence attempt under that trial. Internal
schedule labels still identify slots in frozen configurations and signed logs.

## Export an existing run

From TARA, run the exporter with the original batch label and a start time
that includes the UTC offset:

```sh
mise run study:export -- --batch EXAMPLE --started-at 2027-12-09T06:18:00+08:00
```

For a published run, omit the start time when retrying. The exporter verifies
sealed trial bundles against the source anchors and preserves their bytes. A
historical collision requires resolving the original timestamp before export.

## Archive v1

- `runs/<run-id>/run.json` declares schema `tara.experiment-archive.v1`,
  the GMT+8 start, source batch, Git revision, study phase and planned trials.
- `trials/<trial-id>/attempts/<source-batch>/` inside each run holds
  `result.json`, `manifest.json`, `operations.jsonl`, and `anchor.json`.
  The result gives the source label, publication time, trial metrics and
  episode rows. Evidence files are byte-preserved. Consumers should read
  attempts with a result record and choose one attempt per trial for aggregation.
- `recoveries/<source-batch>.json` inside a run maps a recovery batch back to
  the original trial before recovered evidence is available.
- `reports/<source-batch>.json` inside a run contains the post-evaluation
  report when the evaluator produced one. Any paths inside the report refer to
  the source checkout. Trial-level metrics are self-contained in the archive.

An unpublished trial remains visible in its run's plan without an outcome.
Consumers must treat absent metrics and incomplete cost as missing evidence.
