"""Validate every pushed commit in an isolated checkout, using hk's hook_stdin."""

import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path


OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


def pushed_commits(payload: str) -> list[str]:
    commits = []
    for line in payload.splitlines():
        fields = line.split()
        if len(fields) != 4 or not OID.fullmatch(fields[1]) or not OID.fullmatch(fields[3]):
            raise ValueError(
                "Invalid pre-push input; expected four fields with full Git object IDs"
            )
        local, remote = fields[1], fields[3]
        if set(local) == {"0"} or local == remote:
            continue
        if local not in commits:
            commits.append(local)
    return commits


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(root), *args], text=True, env=snapshot_environment(root)
    ).strip()


def snapshot_environment(snapshot: Path) -> dict[str, str]:
    environment = dict(os.environ)
    # Git hook environment must not redirect commands in the temporary checkout.
    for name in (
        "GIT_DIR",
        "GIT_COMMON_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_PREFIX",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    ):
        environment.pop(name, None)
    environment["MISE_TRUSTED_CONFIG_PATHS"] = str(snapshot / "mise.toml")
    return environment


def run_pipeline(snapshot: Path) -> None:
    command = ["mise", "run", "ci"]
    with subprocess.Popen(
        command, cwd=snapshot, env=snapshot_environment(snapshot), start_new_session=True
    ) as process:
        try:
            code = process.wait()
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            raise
        if code:
            raise subprocess.CalledProcessError(code, command)


def validate(root: Path, payload: str) -> None:
    commits = pushed_commits(payload)
    if not commits:
        print("Pre-push: no changed commit tips to validate", flush=True)
        return
    seen = set()
    for oid in commits:
        commit = git(root, "rev-parse", "--verify", f"{oid}^{{commit}}")
        if commit in seen:
            continue
        seen.add(commit)
        print(f"Pre-push: validating committed snapshot {commit}", flush=True)
        with tempfile.TemporaryDirectory(prefix="tara-push-") as directory:
            snapshot = Path(directory) / "checkout"
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(root),
                    "worktree",
                    "add",
                    "--quiet",
                    "--detach",
                    str(snapshot),
                    commit,
                ],
                check=True,
                env=snapshot_environment(root),
            )
            try:
                run_pipeline(snapshot)
            finally:
                # This path was created above for this run, never the user's checkout.
                subprocess.run(
                    ["git", "-C", str(root), "worktree", "remove", "--force", str(snapshot)],
                    check=True,
                    env=snapshot_environment(root),
                )


def stdin_connected() -> bool:
    """Git passes ref updates through a pipe; /dev/null or a terminal means the input was lost."""
    return not stat.S_ISCHR(os.fstat(sys.stdin.fileno()).st_mode)


def main() -> int:
    try:
        if not stdin_connected():
            # mise run gives tasks /dev/null when a redacted .env is loaded; an empty
            # payload would otherwise look like a push with nothing to validate.
            raise ValueError("Hook input is not connected; Git's ref updates did not arrive")
        root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel"))
        validate(root, sys.stdin.read())
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"Pre-push blocked: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Pre-push blocked: validation interrupted", file=sys.stderr)
        return 130
    return 0


def interrupt(*_):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupt)
    sys.exit(main())
