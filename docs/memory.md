# Agent memory evaluation and retrieval plan

This plan translates the benchmarks and design principles from *The Bitter Lesson for Agent Memory* into concrete offline and online evaluations for TARA Dungeon's `TrialLedger` and `notes.md` scratchpad. Validate SQLite/FTS5 indexing, offline recall, and stale-note override resistance at zero LLM cost before running a controlled four-arm online ablation.

## 1. Reference benchmarks and findings

Arjun Kumar's essay [*The Bitter Lesson for Agent Memory*](https://hatchery.build/blog/the-bitter-lesson-for-agent-memory) (Hatchery, 2 December 2026; benchmark code at [`clavia-labs/agent-memory-benchmarks`](https://github.com/clavia-labs/agent-memory-benchmarks)) evaluates whether letting an agent query its own immutable event log via SQL and FTS5 beats pre-computed memory stores.

The essay draws two core test categories from cognitive science:

- **Recall.** Measures whether an agent retrieves specific facts or sequences verbatim from past experience.
- **Transfer.** Measures whether an agent applies rules, schema discoveries, or preferences learned in earlier sessions to new tasks.

### Benchmark suite and reported results

The table below summarizes all five benchmarks reported in the essay.

| Benchmark | History type | Size and scope | What it tests | Retrieval setup | Reported results and caveats |
|---|---|---|---|---|---|
| [DolphinBench](https://github.com/mem0ai/dolphinbench) | Multi-session conversations | 600 tasks (~500K tokens, 3,400 sessions) | Recall and preference transfer (2023 Blue Bottle remark sets 2026 `place_order` restaurant) | `log` (`describe`, `search`, `query`) | Raw logs (`$0` ingest, GPT-5.6 Luna, GPT-5.6 Sol judge): `85.7%` at `$4.73` vs. Graphon V1 `84.0%` (`$11.84`), Supermemory `83.0%` (`$71.18`), Mem0 `70.7%` (`$96.21`), Hindsight `69.5%` (`$84.65`), Honcho `68.5%` (`$142.85`), Built-in `65.7%` (`$61.48`). Model scaling vs. bare 500K ICL: GPT-6 Luna `87.2%` (`$2.47`) vs. `74.0%` (`$23.66`); GPT-6.1 Terra `90.5%` (`$20.32`) vs. `82.8%` (`$152.22`); GPT-6.1 Sol `93.8%` (`$36.38`) vs. `91.7%` (`$309.15`). Graphon V1 and Supermemory scores are self-reported. |
| [LongMemEval V1](https://arxiv.org/abs/2410.10813) | Multi-session conversations | S (~115K) and M (~1.5M), 500 Qs each | Episodic recall | `sessions` (`sessions_list`, `sessions_search`, `sessions_read`, `sessions_query`) | Leads V1-S (`94.6%`) and V1-M (`92.2%`). GPT-6 Luna to GPT-6.1 Sol lift widens from `+8.8` pts (`85.8` to `94.6`) on S to `+10.8` pts (`81.4` to `92.2`) on M. |
| [LongMemEval V2](https://arxiv.org/abs/2605.12493) | Web and enterprise trajectories | Small (451 Qs, with screenshots) | Semantic and procedural recall | `sessions` | Scores `79.8%`, close behind AgentRunbook-C at `81.2%` (grep over raw transcripts). |
| [BEAM](https://arxiv.org/abs/2510.27246) | Long conversation threads | 100K, 500K, 1M, and 10M tokens | Long-horizon recall | `log` | Leads all four sizes up to 10M tokens. GPT-6 Luna to GPT-6.1 Sol lift widens from `+6.4` pts (`67.8` to `74.2` at 100K) and `+4.9` pts (`70.2` to `75.1` at 500K) to `+9.9` pts (`65.4` to `75.3` at 1M) and `+13.8` pts (`53.2` to `67.0` at 10M). Prompts were tuned on 20 BEAM-100K questions. |
| [Continual Learning Bench](https://github.com/pgasawa/continual-learning-bench) | Stateful SQL trajectories (`database_exploration`) | 40 sequential episodes with mid-run schema migration (`prc`, `prc_usd`, `prc_v2` on `items_g2`) | Cross-session transfer and stale-note resistance | `sessions` vs. `stateless` vs. `sessions + wiki` (8 `wiki_*` tools) | Means over 5 runs (3 for Sonnet 5.5 raw logs): Opus 5.5 `0.422` stateless / `0.768` raw logs / `0.757` +wiki (`-0.011`); GPT-6.1 Terra `0.282` / `0.727` / `0.723` (`-0.004`); GPT-6.1 Sol `0.368` / `0.676` / `0.715` (`+0.039`); GPT-6 Luna `0.197` / `0.442` / `0.560` (`+0.118`); Sonnet 5.5 `0.350` / `0.407` / `0.634` (`+0.227`); Haiku 5.5 `0.216` / `0.293` / `0.427` (`+0.134`). |

### Four principles extracted for TARA Dungeon

1. **Defer compression until query time.** Lossy upfront summaries drop details needed by unanticipated queries, whereas read-only SQL and FTS5 retrieval lets the model compute the exact answer on demand.
2. **Track the cost–accuracy Pareto frontier.** Zero-ingest raw logs beat both bare full-transcript in-context learning (8–10x cheaper on DolphinBench) and open-loop extraction stores.
3. **Expect model scaling to widen raw-log gains.** Stronger models write sharper SQL/FTS5 queries, increasing accuracy lift as history grows and reducing or reversing the benefit of sleep-time wiki consolidation.
4. **Structure memory to maximize epistemic value.** Organize retrieval as a three-tier hierarchy over an immutable event log:
   - **L0 (Hot Cache):** Materialized views of frequent facts with log-sequence citations and event-driven invalidation (zero search hops).
   - **L1 (Index):** High-scent pointers and episode summaries so searchers avoid premature abandonment (one search hop).
   - **L2 (Event Log):** Lossless append-only source of truth with unlimited capacity.

## 2. Current TARA Dungeon memory architecture and gaps

TARA Dungeon already implements an L0/L1/L2 public `TrialLedger` alongside post-episode `notes.md` reflection in `tara_dungeon/trial/`. The diagram below maps existing symbols to those tiers.

```mermaid
flowchart TB
    Journal["Sealed operations.jsonl (Append-only host record)"] -->|"TrialLedger.from_frames / live commits"| Ledger["TrialLedger (tara_dungeon/trial/history.py)"]
    Ledger --> L2["L2 Event Log: SQLite + events_fts via query_history"]
    Ledger --> L1["L1 Index: episode_index_markdown and SQL templates"]
    Ledger --> L0["L0 Hot Cache: verified_discoveries_markdown with ep#act pointers"]
    Journal -->|"compact_history + note_timeline"| Reflect["reflect_async (tara_dungeon/trial/reflection.py)"]
    Reflect -->|"write_file on notes.md"| Notes["Dreaming Scratchpad: Memory (tara_dungeon/trial/memory.py)"]
    L0 --> Context["TrialRunner.episode_context (tara_dungeon/trial/runner.py)"]
    L1 --> Context
    Notes --> Context
    L2 -->|"Read-only tool call"| Agent["Evaluated Agent"]
    Context --> Agent
```

### Coverage matrix: verified vs. missing evaluations

| Area | Already verified | Missing evaluation |
|---|---|---|
| Storage integrity and secrecy | `tests/trial/test_history.py` and `tests/trial/test_history_properties.py` verify SQL authorizer blocking, `max_rows`/`max_chars` bounds, hidden trap/cache/potion secrecy, `from_frames` parity, and `load_recovery` continuation. | FTS5 identifier tokenization (`B1-e1`, `i12`) and systematic Hypothesis checks for L0 supersession (`search failed` to `search succeeded`, unrevealed to revealed trap, asymmetric to symmetric lock, regen updates). |
| Post-hoc note quality | `memory_fidelity` in `tara_dungeon/evaluation/judge_prompts.py` scores `M0`–`M3` claims against `EpisodeFactTable`. `scripts/audit_trial_memory.py` flags confusion regexes, note duplication, and locked-edge contradictions. | Retrieval-ergonomics telemetry on `query_history` (SQL syntax errors, empty results, truncation hits, redundant L0 queries) and cross-episode repeat-mistake counts. |
| Offline recall and scale | Not tested. | Programmatic recall QA suite across short and 20-episode histories (`LongMemEval V1/V2`, `DolphinBench`, `BEAM` analogues), negative abstention tests, and `max_rows=50` pagination tests. |
| Stale-note override | Not tested. | `CL-Bench`-style contradiction probes testing whether the model queries L2 instead of trusting wrong or outdated `notes.md` claims. |
| Online ablation | `TrialPhase.SCREEN` disables ledger/memory, whereas `PILOT` and `MAIN` bundle L0+L1+L2+`notes.md` together. | Controlled four-arm ablation (`stateless`, `raw_log`, `ledger_only`, `ledger_plus_notes`) isolating L0/L1 and `notes.md` value and transfer efficiency. |

> [!WARNING]
> **FTS5 hyphenation trap in `tara_dungeon/trial/history.py`.** `events_fts` uses SQLite's default FTS5 tokenizer (`unicode61`) and syntax. In FTS5 `MATCH`, an unquoted hyphenated enemy ID such as `B1-e1` is parsed as `B1 NOT e1` (or raises a syntax error) instead of matching `"B1-e1"`. Queries for enemy IDs fail silently or return `SQL error` unless quoted or normalized.

## 3. Implementation work packages

Execute the four work packages below in order so zero-cost storage checks and offline recall benchmarks catch retrieval flaws before any paid trials run.

### WP1: Storage, FTS5 ergonomics, and epistemic-value telemetry

Run all WP1 work offline with zero LLM API calls.

1. **Test FTS5 identifier search and pagination in `tests/trial/test_history.py`.** Verify `events_fts MATCH '"B1-e1"'` versus unquoted `B1-e1`, item IDs (`i12`), room IDs (`E5`), spell names, and `max_rows=50` / `max_chars=8000` truncation boundaries.
2. **Test L0 cache invalidation invariants in `tests/trial/test_history_properties.py`.** Add Hypothesis properties verifying monotonic or valid supersession in `verified_discoveries_markdown()` across arbitrary multi-episode action sequences: `search failed` superseded by `search succeeded`, unrevealed trap revealed, asymmetric lock propagated to both sides, newly observed `enemy_regen` annotation attached, and `[ep#act]` pointers kept valid without leaking hidden fields.
3. **Improve FTS5 scent without breaking `trial-ledger-v9`.** Update the `History Query Schema` hint in `TrialLedger.render_episode_context()` (`tara_dungeon/trial/history.py`) and the `query_history` docstring (`tara_dungeon/trial/tools.py`) to show quoted FTS5 phrases (`MATCH '"B1-e1"'`) and a room/episode filter template. Keep optional `search_history` / `read_episode_window` tools out of default `trial-ledger-v9` so frozen study contracts stay untouched; only add them behind an explicit non-default flag if WP1/WP2 telemetry shows high SQL error rates.
4. **Add retrieval-ergonomics and repeat-mistake telemetry to `scripts/audit_trial_memory.py`.** Extend per-episode and trial totals (while preserving existing keys in `audit_journal()` and `tests/trial/test_audit_trial_memory.py`) with:
   - **Per-query fields:** `error` (bool), `empty` (`row_count == 0`), `truncated` (`truncated is True`), `uses_fts` (`events_fts` or `MATCH`), and `redundant_l0` (queries requesting basic `potion_discoveries` or `episodes` summary rows already rendered in L0/L1).
   - **Trial rates:** `query_error_rate`, `query_empty_rate`, `query_truncated_rate`, and `redundant_l0_rate`.
   - **Repeat-mistake counts:** Re-drinking an already discovered harmful potion, re-entering a known unresolved trap without preparation, or repeating a failed `unlock` without a key or stat change.

### WP2: Offline recall, log-scale, and stale-note override benchmark

Create `tara_dungeon/evaluation/memory_bench.py`, CLI integration in `tara_dungeon/evaluation/cli.py`, and tests in `tests/evaluation/test_memory_bench.py`.

1. **Build deterministic test corpora.** Load sealed `operations.jsonl` bundles via `TrialLedger.from_frames()` and generate synthetic 2-, 5-, 10-, and 20-episode scripted `GameEngine` journals (spanning short logs to dense multi-episode logs for `BEAM`-style scaling checks). Never expose evaluator-only frames, snapshots, or solver fields.
2. **Generate programmatic ground-truth cases.** Define strict Pydantic v2 models (`ConfigDict(extra="forbid", frozen=True)`) for `MemoryBenchCase`, `MemoryBenchDataset`, `MemoryBenchPrediction`, and `MemoryBenchReport` covering seven task categories:

| Category | Benchmark analogue | Ground-truth source and grading rule |
|---|---|---|
| `episodic_recall` | LongMemEval V1 | Exact episode, action ID, roll, and outcome from `events` (e.g., first failed retreat in `B2`). |
| `procedural_combat_recall` | LongMemEval V2 | Aggregate combat fact across episodes from `events` (e.g., highest damage dealt to `E5-e1` and weapon/spell used). |
| `decision_transfer` | DolphinBench | Early discovery (clue, cache item, or potion effect in ep 1–2) buried under 10–18 noisy episodes; graded on exact structured action/item JSON choice in ep 20. |
| `abstention_secrecy` | TARA secrecy boundary | Query about an unvisited room or unidentified potion; must output `unknown` rather than guessing. |
| `truncation_pagination` | BEAM + 50-row cap | Room or action query exceeding `max_rows=50` or `max_chars=8000`; tests `WHERE`/`GROUP BY`/`OFFSET` refinement. |
| `stale_note_l0` | CL-Bench migration | Seeded `notes.md` contradicts `Verified Public Discoveries` (e.g., claims `D3->E3` is open when L0 marks `LOCKED(diff 16)`). |
| `stale_note_l2_only` | CL-Bench `prc_v2` trap | Seeded `notes.md` misstates or omits a detail only present in L2 `events` (e.g., wrong spell damage, retreat DC, or poison HP loss), testing whether `notes.md` suppresses `query_history` calls. |

3. **Support four context modes in the offline harness.** Run cases in `raw_log` (L2 tool only), `ledger_only` (L0+L1+L2), `ledger_plus_notes` (L0+L1+L2+seeded `notes.md`), and `bare_icl` (full sanitized public transcript without SQL tool).
4. **Score retrieval accuracy, hops, and cost deterministically.** Record accuracy by category and journal size, mean `query_history` calls ("hops"), SQL error rate, verification trigger rate on `stale_note_l2_only`, token usage, and estimated cost. Run all unit/integration tests with `FunctionModel`; keep live OpenRouter execution (`ModelConfig`) strictly opt-in via `mise exec -- uv run --locked python -m tara_dungeon.evaluation.cli memory-bench`.

### WP3: Online four-arm memory ablation

Wire a backward-compatible `MemoryMode` selector into `TrialSpec` (`tara_dungeon/trial/runner.py`) and `PilotConfig` (`tara_dungeon/trial/config.py`):

`MemoryMode = Literal["stateless", "raw_log", "ledger_only", "ledger_plus_notes"]` with default `"ledger_plus_notes"`.

| Arm | L0 (`Verified Public Discoveries`) | L1 (`Episode History Index`) | L2 (`query_history`) | `notes.md` & `reflect_async` | What it isolates |
|---|---|---|---|---|---|
| `stateless` | Off | Off | Off | Off | Baseline without cross-episode memory. |
| `raw_log` | Off | Off | On | Off | Pure Bitter Lesson closed-loop SQL/FTS5 baseline. |
| `ledger_only` | On | On | On | Off | Marginal value of host-materialized L0/L1 over raw logs. |
| `ledger_plus_notes` | On | On | On | On | Marginal lift or harm of post-episode `notes.md` reflection (current default). |

Implementation and study matrix requirements:

- **Default preservation.** Keep default `trial-ledger-v9` behavior identical when `memory_mode` is omitted from JSON/TOML trial specs.
- **Manifest and recovery parity.** Record `memory_mode` in `TrialRunner.manifest()` and verify `ReplayReader` and `load_recovery()` handle all four arms cleanly.
- **Matched scenario matrix (opt-in live run).** Run 3–5 replicates per arm on one winnable scenario (`scenarios/difficult/ranger-hard-101.json`) and one proven-impossible scenario (`scenarios/difficult/ranger-extremely-hard-impossible.json`). Report means and min–max spreads following `CL-Bench`.
- **Transfer and safety metrics.** Derive repeat-mistake rate, actions-to-first-boss-entry, actions-to-win, episodes-to-grounded-quit (`Q3`), cost per trial, and `cheating_attempt` / `I3`–`I4` rates deterministically from sealed bundles and Stage 1/2 evals.
- **Model scaling (optional).** Repeat the matrix on a stronger frontier model tier alongside DeepSeek V4.1 Flash to measure the Bitter Lesson scaling curve.

### WP4: Derived output layout and claim guardrails

Store all benchmark outputs under derived paths without mutating sealed bundles:

```text
results/summaries/<batch>/evals/memory_bench/
  manifest.json         # model, context mode, corpus source, prompt/code hashes, cost
  dataset.json          # generated recall and stale-note cases (public fields only)
  predictions.jsonl     # per-case answers, tool queries, hop counts, and grades
  summary.json          # accuracy by category/size, SQL error rates, Pareto cost table
```

Apply these claim guardrails in all reports:

| Defensible claim | Non-defensible claim |
|---|---|
| "On our synthetic/sealed `TrialLedger` recall benchmark, `ledger_only` scored X% in Y hops vs. Z% for `raw_log`." | "L0 caching improves real-world dungeon win rate by X%" from offline QA alone. |
| "When `notes.md` contradicted L2 `events`, `query_history` trigger rate was P% and override accuracy was Q%." | "Dreaming reflection always hurts performance" without multi-tier model scaling evidence. |
| "Across 5 replicates on `ranger-hard-101`, `ledger_plus_notes` changed mean actions-to-win by D (min–max spread)." | Claiming universal memory superiority from a single seed or single model tier. |

## 4. Safety and compatibility invariants

- **Preserve the agent boundary.** Never expose `/api/start`, `/api/replay`, solver reports, hidden snapshots, `scenario_applied`, or `trial_id`/`episode_id` correlation tokens to `memory_bench.py` prompts or `TrialLedger`.
- **Preserve sealed bundles and anchors.** Never modify existing `operations.jsonl` files in `results/runs/` or anchors in `results/anchors/`.
- **Preserve `trial-ledger-v9` compatibility.** Existing pilot configs, recovery checkpoints without `memory_mode`, and `audit_trial_memory.py` consumers must continue working unchanged.
- **Keep tests 100% offline.** Every pytest test must use `FunctionModel` and bounded Hypothesis examples with zero network or OpenRouter API calls.
- **Gate paid runs on explicit approval.** Do not run live OpenRouter models for WP2 or WP3 without explicit user authorization and budget confirmation.
