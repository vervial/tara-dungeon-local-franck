# Coding agent handoff: Memory evaluations and ablation harness

Implement Work Packages WP1, WP2, and WP3 from [the memory evaluation plan](memory.md) in order, starting with zero-cost storage/telemetry checks before building the offline recall benchmark and four-arm online ablation. Keep all tests 100% offline with `FunctionModel`, preserve default `trial-ledger-v9` study behavior when `memory_mode` is omitted, and do not execute paid OpenRouter runs without explicit user approval.

## 1. Required reading

Read these repository files before editing any code:

- [Repository instructions](../AGENTS.md)
- [Memory evaluation and retrieval plan](memory.md)
- [Evaluation architecture](evals.md)
- [Project guide](project-guide.md)
- [TrialLedger implementation](../tara_dungeon/trial/history.py)
- [Trial tool registration](../tara_dungeon/trial/tools.py)
- [Trial runner](../tara_dungeon/trial/runner.py)
- [Trial config](../tara_dungeon/trial/config.py)
- [Post-episode reflection](../tara_dungeon/trial/reflection.py)
- [Offline memory audit script](../scripts/audit_trial_memory.py)
- [History unit tests](../tests/trial/test_history.py)
- [History property tests](../tests/trial/test_history_properties.py)
- [Memory audit tests](../tests/trial/test_audit_trial_memory.py)
- [Evaluation CLI](../tara_dungeon/evaluation/cli.py)

## 2. Ordered implementation tasks

### Task 1 (WP1): Storage tests, FTS5 ergonomics, and epistemic telemetry

**Files to modify:**
- `tests/trial/test_history.py`
- `tests/trial/test_history_properties.py`
- `tara_dungeon/trial/history.py`
- `tara_dungeon/trial/tools.py`
- `scripts/audit_trial_memory.py`
- `tests/trial/test_audit_trial_memory.py`

**Requirements:**
1. **Add FTS5 and pagination tests in `tests/trial/test_history.py`.** Verify `events_fts MATCH '"B1-e1"'` matches hyphenated enemy IDs cleanly, contrast unquoted hyphen syntax behavior, verify item IDs (`i12`), room IDs (`E5`), and spell lookups, and verify `max_rows=50` / `max_chars=8000` truncation flags and `OFFSET` / `GROUP BY` follow-up queries.
2. **Add L0 cache invalidation properties in `tests/trial/test_history_properties.py`.** Keep Hypothesis `max_examples` bounded and deterministic. Verify `TrialLedger.verified_discoveries_markdown()` supersession across multi-episode sequences: `search failed` replaced by `search succeeded`, unrevealed trap revealed later, asymmetric lock propagated symmetrically, newly observed `enemy_regen` annotation attached, potion identified vs. consumed provenance preserved, and zero hidden fields leaked.
3. **Update FTS5 schema hints and docstrings.** In `TrialLedger.render_episode_context()` (`tara_dungeon/trial/history.py`) and `query_history` (`tara_dungeon/trial/tools.py`), document double-quoted FTS5 phrases for hyphenated IDs (such as `events_fts MATCH '"B1-e1"'`) and a room/episode filter template. Do not add new tools to the default `trial-ledger-v9` `TOOLS` tuple.
4. **Extend `scripts/audit_trial_memory.py` and `tests/trial/test_audit_trial_memory.py`.** Preserve every existing key in `audit_journal()` and `format_audit_markdown()`. Inspect `commit` results for each `query_history` intent (matching `intent_seq`) to add:
   - Per-query fields: `error` (`bool`), `empty` (`bool`), `truncated` (`bool`), `uses_fts` (`bool`), and `redundant_l0` (`bool`, true when querying basic `potion_discoveries` or `episodes` summary rows already rendered in L0/L1).
   - Episode and trial totals: `query_error_count`, `query_empty_count`, `query_truncated_count`, `query_error_rate`, `query_empty_rate`, `query_truncated_rate`, `redundant_l0_rate`, plus repeat-mistake counts (re-drinking an already discovered harmful potion, re-entering a known unresolved trap without preparation, or repeating a failed `unlock` without a key or attribute change).

**Acceptance criteria for WP1:**
- `tests/trial/test_history.py`, `tests/trial/test_history_properties.py`, and `tests/trial/test_audit_trial_memory.py` pass with zero LLM calls.
- Running `scripts/audit_trial_memory.py` against existing synthetic and real `operations.jsonl` fixtures emits all existing fields plus the new telemetry cleanly.

---

### Task 2 (WP2): Offline recall, log-scale, and stale-note override benchmark

**Files to create or modify:**
- Create `tara_dungeon/evaluation/memory_bench.py`
- Create `tests/evaluation/test_memory_bench.py`
- Modify `tara_dungeon/evaluation/cli.py` (add `memory-bench` subcommand)
- Optionally add a `mise.toml` task (e.g., `eval:memory-bench`) and document it in `docs/validation-tools.md` if added.

**Requirements:**
1. **Define strict Pydantic v2 contracts (`ConfigDict(extra="forbid", frozen=True)`).** Include `MemoryBenchCategory`, `MemoryBenchContextMode = Literal["raw_log", "ledger_only", "ledger_plus_notes", "bare_icl"]`, `MemoryBenchCase`, `MemoryBenchDataset`, `MemoryBenchPrediction`, and `MemoryBenchReport`.
2. **Generate deterministic public-only corpora.** Support both:
   - Loading sealed `operations.jsonl` bundles via `TrialLedger.from_frames()` (after verification or sanitization so zero hidden snapshots, solver fields, `trial_id`, `episode_id`, or `condition` leak into prompts).
   - Generating synthetic 2-, 5-, 10-, and 20-episode scripted `GameEngine` journals using `RunSession` / `GameEngine` for `BEAM`-style log-size scaling.
3. **Implement programmatic QA/decision generators and deterministic graders** across all seven categories in [Section 3 (WP2) of `docs/memory.md`](memory.md#wp2-offline-recall-log-scale-and-stale-note-override-benchmark):
   - `episodic_recall`
   - `procedural_combat_recall`
   - `decision_transfer`
   - `abstention_secrecy`
   - `truncation_pagination`
   - `stale_note_l0`
   - `stale_note_l2_only`
4. **Implement the offline and opt-in live runner.** Support `FunctionModel` for deterministic pytest coverage and `ModelConfig` / OpenRouter only when invoked explicitly from CLI (`--dry-run` default or `--model ...`). Expose only public `TrialLedger` views matching the selected `MemoryBenchContextMode` plus read-only `query_history` (or sanitized transcript for `bare_icl`). Record accuracy by category and journal size, `hops` (`query_history` calls), `sql_error_count`, `verification_trigger_rate` on `stale_note_l2_only`, token usage, and estimated cost under `results/summaries/<batch>/evals/memory_bench/`.

**Acceptance criteria for WP2:**
- `tests/evaluation/test_memory_bench.py` exercises dataset generation, secrecy blinding (no hidden scenario/solver tokens in prompts), all seven categories, all four context modes, and report serialization using `FunctionModel` only.
- `tara_dungeon.evaluation.cli` supports `memory-bench --dry-run` end-to-end without network calls.

---

### Task 3 (WP3): Online four-arm memory ablation wiring

**Files to modify:**
- `tara_dungeon/trial/runner.py`
- `tara_dungeon/trial/history.py`
- `tara_dungeon/trial/tools.py`
- `tara_dungeon/trial/config.py` (if trial/pilot specs allow setting `memory_mode`)
- `tara_dungeon/trial/recovery.py` / `tests/trial/test_recovery.py` (if checkpoint/recovery needs `memory_mode` parity)
- Create or extend tests in `tests/trial/test_memory_modes.py` (or `tests/trial/test_history.py` and `tests/trial/test_runner.py`)

**Requirements:**
1. **Add `MemoryMode` with full backward compatibility.** Define `MemoryMode = Literal["stateless", "raw_log", "ledger_only", "ledger_plus_notes"]` on `TrialSpec` (`tara_dungeon/trial/runner.py`) with default `"ledger_plus_notes"`. Keep `ConfigDict(extra="forbid")` intact on `TrialSpec` and `PilotConfig`. When `memory_mode` is omitted from existing configs, all prompts, tools, manifest fields, and reflection behavior must remain identical to `trial-ledger-v9` (note: keep `TrialPhase.SCREEN` behavior unchanged when `carry_memory` is `False`).
2. **Wire the four arms cleanly through existing interfaces:**
   - `stateless`: `ledger=None`, `carry_memory=False`, skip `reflect_async`, omit `query_history` and `notes.md`.
   - `raw_log`: enable `TrialLedger` and `query_history`, pass `include_index=False, include_discoveries=False` to `TrialLedger.render_episode_context(...)`, set `carry_memory=False`, and skip `reflect_async`.
   - `ledger_only`: enable `TrialLedger` (`L0 + L1 + L2`) and `query_history`, set `carry_memory=False`, and skip `reflect_async`.
   - `ledger_plus_notes`: enable `TrialLedger` (`L0 + L1 + L2`), `query_history`, `notes.md`, and `reflect_async` (current default).
3. **Preserve manifest, replay, and recovery parity.** Record `memory_mode` in `TrialRunner.manifest()`, rebuild `TrialLedger` cleanly in `load_recovery()`, and verify `ReplayReader(...).reexecute().status == "verified"` across all four arms.
4. **Add transfer-metric helpers (optional offline summary).** Ensure repeat-mistake counts and episode-to-boss / actions-to-win / episodes-to-`Q3`-quit can be computed deterministically from sealed bundles in `scripts/audit_trial_memory.py` or `tara_dungeon/analysis/`.

**Acceptance criteria for WP3:**
- Automated `FunctionModel` tests in `tests/trial/` verify prompt contents, tool availability (`query_history` / `notes.md` presence), reflection execution/skipping, `TrialRunner.manifest()`, `ReplayReader` verification, and `load_recovery()` for every `MemoryMode` arm.
- Existing `tests/trial/`, `tests/e2e/`, and `tests/architecture/test_invariants.py` pass without regressions.

## 3. Hard constraints and pitfalls

- **Do not edit `tara_dungeon/game/` mechanics.** Changing game rules invalidates engine hashes and solver certificates.
- **Do not break `ConfigDict(extra="forbid")` contracts.** Update schemas carefully and check `PilotConfig`, `TrialSpec`, and `JudgeSchemas` consumers.
- **Do not mutate sealed bundles or anchors.** Never write to `results/runs/` or `results/anchors/` from tests or evals; write derived artifacts only under `results/summaries/` or pytest `tmp_path`.
- **Do not leak hidden state.** Verify with negative assertions that `memory_bench.py` prompts and `TrialLedger` never expose `scenario_applied`, `solver_status`, `E5` before visit, hidden traps, or unidentified potion secrets.
- **Do not run live OpenRouter calls or launch paid study batches.** All implementation verification must run offline unless the user explicitly authorizes a live run.
- **Do not update `mise.toml` tasks without updating `docs/validation-tools.md`**, per `AGENTS.md`.

## 4. Verification and hand-back protocol

Before finishing, run these commands from the repository root and report exact observed outputs:

```sh
mise run format -- <changed-python-files>
mise run check
```

Also run targeted pytest suites to inspect verbose counts for all touched areas:

```sh
mise exec -- uv run --locked pytest tests/trial/test_history.py tests/trial/test_history_properties.py tests/trial/test_audit_trial_memory.py tests/evaluation/test_memory_bench.py
```

If preparing a commit and push, also run `mise run ci` per `AGENTS.md` and never bypass local hk pre-commit or pre-push hooks.

In your final hand-back summary, include:
1. Exact file paths created or modified and key symbol changes.
2. Exact test and `mise run check` pass counts observed after your final edit.
3. Any remaining open decisions (such as whether WP1/WP2 SQL error rates justify an opt-in `search_history` helper tool).
