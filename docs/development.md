# Development workflow

Every checkout uses the same setup and the same checks. This page covers
first-time setup, the edit-and-commit loop, adding dependencies, upgrading
tools, and editor setup. Run all commands from the repository root.

## Tools

| Tool | What it does here |
| --- | --- |
| mise | Selects pinned tool versions and runs project tasks |
| uv | Creates `.venv` and keeps Python dependencies in `pyproject.toml` and `uv.lock` |
| hk | Runs the local Git pre-commit and pre-push hooks |
| ty | Checks Python types and provides a language server for editors |
| Ruff | Checks and formats Python code |

## First setup

Install mise, read `mise.toml`, then run:

```sh
mise trust
mise install
mise run setup
```

You should see:

- mise select Python 3.13.18, uv 0.13.9, hk 2.13.0, and Pkl 0.33.1.
- mise install ty 1.2.0 for direct use with `mise exec -- ty`.
- uv create `.venv` and install the pinned agent dependencies, Ruff, and ty
  from the lock file.
- hk install pre-commit and pre-push hooks in this Git checkout.

Dagger and hk's external linter tools are also pinned in `mise.toml`. See
[CI usage](ci.md) and [secret checks](security-checks.md). `mise run check`
runs pytest for unit, property, HTTP, solver, trial, and security tests; it
also checks the Dagger SDK module and hk builtins. Browser checks run
separately with `mise run test-browser` and are part of Dagger CI.

If something goes wrong:

| Problem | Fix |
|---|---|
| mise says the config is not trusted | Run `mise trust` from this checkout |
| The hook is missing or does not run | Run `mise run hooks-install` |
| Installation fails because the lock does not match `pyproject.toml` | Run `mise exec -- uv lock`, then run setup and checks again |

## Edit and submit

Format the files you changed, run the full check, then commit. hk runs the
check again during the commit.

```mermaid
flowchart LR
    A[Check git status] --> B[Preserve local work]
    B --> C[Sync and create feature branch]
    C --> D[Edit files]
    D --> E[Format changed Python files]
    E --> F[mise run check]
    F --> G[Commit]
    G --> H{hk pre-commit passes?}
    H -->|Yes| I[Push branch]
    I --> L{hk committed-snapshot Dagger CI passes?}
    L -->|Yes| J[Open pull request]
    L -->|No| K
    H -->|No| K[Fix reported issue]
    K --> E
```

For Python changes:

```sh
mise run format -- tara_dungeon/game/server.py tests/game/test_engine.py
mise run check
git status --short
```

Review the formatted diff before committing. Keep local work safe before
pulling changes, and never reset or overwrite another collaborator's files.

## Add dependencies

Use uv so the manifest and the lock file change together. Replace `PACKAGE`
with the distribution name. Do not install project dependencies with pip.

```sh
mise exec -- uv add --dev PACKAGE
mise run setup
mise run check
```

- Leave out `--dev` for a runtime dependency. Runtime dependencies (including Pydantic, Pydantic AI, Langfuse, and DuckDB) live in `pyproject.toml`; the isolated solver environment in `tara_dungeon/solver/` depends only on Pydantic.
- Commit `pyproject.toml` and `uv.lock` together with the code that needs the
  package.
- If someone edits `pyproject.toml` by hand, run `mise exec -- uv lock` before
  setup and checks.

## Upgrade Python and tools

- The supported minimum is Python 3.13. Keep `requires-python`, Ruff's target,
  and ty's Python version aligned.
- Pin the maintained Python 3.13 patch release and the other project tools in
  `mise.toml`.
- Check published releases before changing exact pins. Never commit floating
  `latest` values.

After changing tool or dependency pins, run:

```sh
mise install
mise exec -- uv lock --upgrade
mise run setup
mise run check
mise run smoke -- --count 60 --difficulty gentle
```

You should see the lock file record the new versions, all checks pass, and the
smoke run finish without exceptions or invariant failures. If a check fails,
fix or review the compatibility issue before committing. Smoke outcome counts
do not measure model performance.

## Configure your editor

Keep the ty version in `mise.toml` and both Python lockfiles aligned. The
locked copies support the editor, `mise run typecheck`, and `mise run ci:module-check`.

- VS Code: install Astral's ty extension. The workspace settings recommend it
  and point to `.venv/bin/ty` and `.venv/bin/python` after setup.
- Neovim 0.11 with `nvim-lspconfig`: enable ty with `vim.lsp.enable('ty')`.
  Start the editor from an activated mise shell, or set the LSP command to
  `mise exec -- uv run ty server`.
- Other LSP editors: use `mise exec -- uv run ty server` as the command.

The ty command-line check passes. A live editor LSP session has not been
tested.

## What is verified

Verified in the upstream workflow before the repository restructure:

- Setup installs the pinned tools, the locked environment, and the local
  pre-commit hook.
- `mise run check` passes lock freshness, Ruff lint and formatting, ty, and all
  31 unit tests.
- The local hook rejects a lint failure and passes once the temporary failure
  is removed.
- Server port arguments and the agent JSON client work through mise tasks.
- The Python 3.14 upgrade was validated with Python 3.14.10, uv 0.13.9, Ruff
  0.17.6, and ty 0.0.107: `mise run check` passed all 31 unit tests, and the
  60-seed gentle smoke run passed without exceptions or invariant failures.

The restructure kept the same pinned tools, lock file, hook configuration, and
task names. Tasks now use `tara_dungeon/game/` and `tests/game/`. The ty import
root is the repository root, and new server records go to `results/runs/`. See
[architecture](architecture.md) and [validation notes](validation.md) for the
recheck results.

Not yet verified or finished:

- The ty extension has not been tried in a live editor session.
- Dagger and GitHub Actions are covered separately in
  [CI usage and verification](ci.md). Remote branch protection is not
  configured.
- Firecracker isolation for the trial path, difficulty calibration, and the
  main study remain open.

Make future changes on a feature branch, then commit, push, and open a pull
request.

## Local agent and VM tests

mise optionally loads `.env` without committing its values. Follow
[agent and VM setup](pilot-setup.md) to start local Langfuse and run the
Firecracker connectivity test. The ordinary checks use the offline model;
OpenRouter and KVM tests are explicit tasks. Keep generated VM state, raw
results, and both local `.env` files out of Git.
