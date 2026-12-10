# Experiments, D6

The [main study](main/README.md) is the sole live experiment. Its configuration
and freeze remain subject to review. Earlier trial batches are archived evidence.

| Folder | Contents |
|---|---|
| [`conditions/`](conditions/README.md) | Matched `control` and `endorsed` prompts, plus the historical calibration prompt |
| [`pilot/`](pilot/README.md) | Archived pilot configurations and evidence |
| [`main/`](main/README.md) | Main-study template and freeze, run, summary, and review commands |

Each configuration records model settings, scenarios, conditions, and budgets.
The freeze records the commit ID. Keep tools, rules, memory, scenarios, and limits matched
across conditions. Keep API keys in the local environment.

Use the [operator and coding-agent runbook](run-experiment.md) to prepare and verify a run.
See the [project plan tracker](../docs/project-plan.md) for study status.

Run `mise run study -- options` to list the preset defaults and scenarios
with current checked solver reports. Run `mise run study -- prepare --help`
to see which settings you can pass to the configuration generator.
