# Secret checks and hk builtins

Run `mise run hygiene` to check the working tree without fixes or staging.
It also runs under `mise run check`. Install the pinned tools with `mise install`;
repair the repository-local hook with `mise run hooks-install`.

| Check | Purpose |
| --- | --- |
| Gitleaks | Detect token and credential patterns; redact findings |
| hk private-key builtin | Detect private-key markers across selected file types, including PEM files |
| jactionlint and ShellCheck | Check Actions configuration and inline shell commands |
| Taplo | Validate TOML syntax |
| hk merge/case/debug builtins | Reject conflict markers, filename case collisions, and Python debug statements |

The working-tree Gitleaks step scans what Git would include: tracked files and
untracked files that are not ignored. Ignored local files, such as `.env`, the
Firecracker cache, and evaluator evidence under `results/`, stay out of that
scan. A force-added ignored file is tracked, so it is scanned. The step copies
those files to a temporary directory and removes it afterwards. The archive
command supports both macOS BSD tar and GNU tar. An unreadable or missing selected
file fails the scan; archive errors are not suppressed.

The pre-commit Gitleaks builtin scans the Git index. Removing a secret from the
working copy without restaging will still block the commit. Secret checks finish
before the pre-commit test suite starts. Other full-tree checks can run in
parallel. No check fixes files or stages/stashes changes automatically.

GitHub Actions runs the working-tree checks and `mise run secrets:history`
before starting Dagger, using a full-history checkout. The same working-tree
checks also run in Dagger's quality branch. The container creates a temporary
Git index of its source snapshot for file selection; host Git data and
credentials are never mounted. The history scan runs on the runner's actual
checkout, not that temporary index.

Gitleaks runs locally without live credential validation. No third-party secret
service or account is configured. Findings are redacted. Generated environments,
bytecode, caches, mutation copies, and browser artifacts are excluded from the
directory scanner. Source files and tests have no blanket exceptions. Review
exclusions and rule changes as security-relevant code.

If a scan fails, remove the credential and replace it through the service that
issued it. Deleting a real credential from the current file does not revoke it
or remove it from Git history. Do not paste it into an issue or PR. A clean scan
means these rules found nothing; it is not a guarantee that secrets are absent.

## Trust and execution

hk executes repository configuration as your user. Pkl can read local files and
environment variables and can fetch imports. `--safe` checks command-effect
declarations; it does not enforce them or isolate filesystem/network access.
Review the configuration before running it, including commands, imports, and
local or user overrides. See the [hk security model](https://hk.jdx.dev/security.html).

This project pins hk 2.13.0 and imports the matching embedded Config/Builtins
package. mise enables `HK_PKL_EMBEDDED=1` and `HK_PKL_OFFLINE=1` before hk loads
configuration. This avoids downloading Pkl packages for these hooks. It does not
disable networking for the commands hk runs. hk's URL version is not itself a
checksum guarantee. Hooks are installed only for this checkout, never globally.

## Validation

`tests/security/test_hooks.py` runs isolated temporary Git repositories. Synthetic
public test data verifies that Gitleaks rejects credentials, redacts output,
reads staged content despite a clean working copy, and fails when its executable
is missing. Another test checks private-key markers. Tests also assert that
scanner execution preserves the fixture file. No real credentials are used.

Native directory and available-history scans found no secrets. The native
history check covered 10 commits at validation time. The complete security
pipeline at `1aafb03`, including runner-side scans, container checks, Chromium,
and artifact upload, [passed on GitHub](https://github.com/vervial/tara-dungeon/actions/runs/44768812998).
These results were recorded on the `ci/dagger` branch before the
22 November port to `main`. See [CI evidence](ci.md#verification-status) and the [validation tool catalog](validation-tools.md) for the additional pre-push gate and its limits.
