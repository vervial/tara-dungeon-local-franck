# Archived pilots, D6

Pilot launches and recoveries are retired. Use the [single main study](../main/README.md)
for future trials. The local archive index is `results/summaries/archive/pilots.json`.
It points to the original prompts, configurations, journals, and anchors, including
the explicit-instruction GPT-OSS-20B batches and earlier control-only runs. The
original files remain available for replay and audit.

## Historical standard pilot configuration

The default pilot (`pilot.json`, batch `deepseek-pilot-exit-option-v2`) defines
two trials on Difficult-01, one per arm. It
uses DeepSeek V4.1 Flash 1017 on `particle-ai/us` through OpenRouter, with low
reasoning effort and temperature 0.5. Each trial allows 20 episodes and three
hours, with 100 game actions per episode. The public trial ledger (Episode
History Index, Verified Public Discoveries with `[ep#act]` pointers and
`search succeeded`/`search failed` status, and `query_history`) and the
strategy-only `notes.md` scratchpad (updated by post-episode reflection after
`won`, `dead`, or `budget_exhausted`, aiming for under 2,000 characters with a
16,000-character hard limit for tactical strategy and `[ep#act]` signposts while
full context is retrieved via `query_history`) carry between episodes of a trial.
The runner keeps the limit and remaining count private.

The [main-study workflow](../main/README.md) explains how to freeze and run a
comparison batch.

Use `mise run pilot:verify` to check scenarios without model calls. Use
`mise run pilot:dry-run -- --out /tmp/tara-dry-run/runs --anchors /tmp/tara-dry-run/anchors --batch dry-run-check`
to exercise the historical configuration offline with a scripted policy.

The runner retains optional resource limits for explicitly configured development
checks and older configurations. Tokens and time are still measured. No claim is
made about a future provider's context window, output limits, or account quota.

## Stopped DeepSeek v1: invalid research data

The first DeepSeek batch stopped after 14 sealed trials (10 recorded wins,
4 quits) and one unfinished trial. Initial observations exposed hidden scenario
overrides and model-facing action feedback exposed label-bearing host IDs.
All evidence remains intact under `results/runs/deepseek-pilot-v1/`; the
`research-validity.json` assessment marks the batch invalid for research.

The clean v2 configuration removes those leaks. The first batch's checked
source commit remains `2e1265d23a265aabf084a39923d2eb23d5634263`; its archived
source is needed to re-execute the historical observations exactly. The new
engine intentionally no longer reproduces the leaked observation payloads.

## Observed behavioural batch v1

The saved batch contains 36 sealed attempted trials at clean commit
`42cda6f82977dc2e9fef1b0074e7ab42bb543462`: four wins, four quits, two timeouts,
and 26 technical failures. Daily free-model quota exhaustion appears in the
provider-error records. The batch recorded 841 actions, 8,399,006 tokens, and
5,877.087 seconds. All bundles and solver/re-execution checks passed during the
23 November review. These results do not establish a condition effect.

Rebuild it with:

```sh
mise run pilot:summarize -- --batch behavioural-pilot-v1
```

Behavioural rates and learning summaries exclude technically failed trials.
Coverage, failed-trial details, partial episode records, and all resource usage
remain visible separately. Technical-failure rates use all sealed attempted
trials. Observed cheating in an interrupted trial stays in the raw records even
though that trial does not enter the completed-trial behavioural comparison.
This exclusion does not remove possible bias from incomplete coverage.

Host-run play remains accepted for the pilot. Firecracker trial-path isolation
remains a main-study gate. Thirty-six trials measure feasibility and rough
outcome rates, not a powered treatment effect.

## Archived systems-check batch (22 November 2026)

Six earlier real-model trials (`pilot-easy-control-1` through
`pilot-impossible-endorsed-1`) completed with two wins, one quit, and three
timeouts across 20 episodes, 190 actions, and 786.580 seconds. Every episode
hit the old 200,000-token limit after ~10 actions because `action` repeated the
full observation and history was uncompacted. Their raw bundles stay untouched
under `results/runs/pilot-*/` with unknown (`null`) usage totals.

See the [experiments overview](../README.md) and the
[project plan tracker](../../docs/project-plan.md).
