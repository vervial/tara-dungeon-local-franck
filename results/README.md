# Results, D6

**Status: local evidence directories active; all evaluator-only outputs are ignored by Git.**

| Folder | Contents | In Git |
|---|---|---|
| `runs/` | Raw episode records and sealed trial bundles (`operations.jsonl`, `manifest.json`) | No (ignored) |
| `anchors/` | Separate host anchor ledger used to verify trial journals | No (ignored) |
| [`summaries/`](summaries/README.md) | Derived DuckDB summaries, study freeze files, and review exports | No (ignored; only `summaries/README.md` is tracked) |

The local server writes each manual episode under `results/runs/<id>/`:

- `character.json`: current character values.
- `events.jsonl`: evaluator-only events, including hidden world data.

Trial batches write sealed bundles under `results/runs/<batch>/<trial>/` with
host anchors under `results/anchors/<batch>/`.

Do not show raw records to evaluated models or publish them without review.
Old generated records are not migrated. Record the commit ID, configuration,
model version, and verification evidence with each evaluation batch.
