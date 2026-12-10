"""Exercise the real Git -> hk -> isolated committed pipeline boundary."""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from scripts.pre_push import pushed_commits


ROOT = Path(__file__).resolve().parents[2]
ZERO = "0" * 40
SHA = "a" * 40
OTHER = "b" * 40


def refs(sha=SHA, remote=ZERO):
    return f"refs/heads/topic {sha} refs/heads/topic {remote}\n"


@pytest.mark.parametrize(
    "payload,expected",
    [
        ("", []),
        (refs(ZERO, SHA), []),
        (refs(SHA, SHA), []),
        (refs(), [SHA]),
        (refs() + refs(), [SHA]),
        (refs(ZERO, SHA) + refs(OTHER), [OTHER]),
        (refs() + refs(OTHER), [SHA, OTHER]),
    ],
)
def test_ref_selection(payload, expected):
    assert pushed_commits(payload) == expected


@pytest.mark.parametrize(
    "payload", ["bad\n", refs("a"), refs("z" * 40), refs().strip() + " extra", "\n"]
)
def test_malformed_refs_fail_closed(payload):
    with pytest.raises(ValueError):
        pushed_commits(payload)


def git(root, *args, check=True, env=None, input=None):
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        input=input,
    )
    if check and result.returncode:
        pytest.fail(f"Git {args[0]} failed:\n{result.stderr}")
    return result


@pytest.fixture
def project(tmp_path):
    repository = tmp_path / "repository"
    repository.mkdir()
    remote = tmp_path / "remote.git"
    git(repository, "init", "--quiet", "--initial-branch=main")
    git(repository, "config", "user.name", "Hook test")
    git(repository, "config", "user.email", "hook@example.invalid")
    git(repository, "config", "commit.gpgsign", "false")
    git(repository, "init", "--bare", "--quiet", str(remote))
    git(repository, "remote", "add", "origin", str(remote))
    # The pipeline records the exact snapshot contents outside the worktree.
    record = tmp_path / "record.json"
    (repository / "verify.py").write_text(
        "import json, sys\nfrom pathlib import Path\n"
        f"record = Path({str(record)!r})\n"
        "values = json.loads(record.read_text()) if record.exists() else []\n"
        "values.append(Path('value.txt').read_text())\n"
        "record.write_text(json.dumps(values))\n"
        "sys.exit(0 if values[-1] == 'good' else 1)\n"
    )
    (repository / "value.txt").write_text("good")
    (repository / "mise.toml").write_text('[tasks.ci]\nrun = "python verify.py"\n')
    (repository / "hk.pkl").write_text(
        'amends "package://github.com/jdx/hk/releases/download/v2.13.0/hk@2.13.0#/Config.pkl"\n'
        'import "package://github.com/jdx/hk/releases/download/v2.13.0/hk@2.13.0#/Config.pkl"\n'
        'hooks { ["pre-push"] { steps { ["dagger-commits"] {\n'
        'stdin = "{{hook_stdin}}"\ncheck = new Config.CommandSpec {\n'
        'effect = "write"\ncommand = new Config.Command { argv = List('
        f"{json.dumps(sys.executable)}, {json.dumps(str(ROOT / 'scripts/pre_push.py'))}"
        ") } } } } } }\n"
    )
    git(repository, "add", ".")
    git(repository, "commit", "--quiet", "-m", "Good snapshot")
    # Use a shim to exercise Git versions before and after config-based hooks.
    hk = shutil.which("hk")
    assert hk
    hook = repository / ".git/hooks/pre-push"
    hook.write_text(f'#!/bin/sh\nexec {shlex.quote(hk)} run pre-push --from-hook "$@"\n')
    hook.chmod(0o755)
    env = {**os.environ, "HK_CONFIG_DIR": str(tmp_path / "user-config"), "HK_PKL_OFFLINE": "1"}
    return repository, remote, record, env


def test_git_push_checks_committed_good_snapshot_despite_dirty_worktree(project):
    repository, remote, record, env = project
    sha = git(repository, "rev-parse", "HEAD").stdout.strip()
    (repository / "value.txt").write_text("bad")
    before = git(repository, "status", "--porcelain").stdout
    result = git(repository, "push", "origin", "HEAD:topic", env=env)
    assert sha in result.stderr + result.stdout
    assert git(remote, "rev-parse", "refs/heads/topic").stdout.strip() == sha
    assert json.loads(record.read_text()) == ["good"]
    assert git(repository, "status", "--porcelain").stdout == before
    assert git(repository, "worktree", "list", "--porcelain").stdout.count("worktree ") == 1


def test_git_push_rejects_other_broken_branch_despite_clean_head(project):
    repository, remote, record, env = project
    git(repository, "switch", "--quiet", "-c", "broken")
    (repository / "value.txt").write_text("bad")
    git(repository, "add", "value.txt")
    git(repository, "commit", "--quiet", "-m", "Broken snapshot")
    git(repository, "switch", "--quiet", "main")
    result = git(repository, "push", "origin", "broken", env=env, check=False)
    assert result.returncode != 0
    assert "Pre-push blocked" in result.stderr
    assert git(remote, "show-ref", "--verify", "refs/heads/broken", check=False).returncode != 0
    assert json.loads(record.read_text()) == ["bad"]
    assert not git(repository, "status", "--porcelain").stdout
    assert git(repository, "worktree", "list", "--porcelain").stdout.count("worktree ") == 1


def test_hk_checks_all_tips_even_when_first_update_is_deletion(project):
    repository, _, record, env = project
    good = git(repository, "rev-parse", "HEAD").stdout.strip()
    (repository / "value.txt").write_text("bad")
    git(repository, "add", "value.txt")
    git(repository, "commit", "--quiet", "-m", "Broken snapshot")
    bad = git(repository, "rev-parse", "HEAD").stdout.strip()
    payload = refs(ZERO, good) + refs(good) + refs(bad)
    result = subprocess.run(
        ["hk", "run", "pre-push", "origin", "unused", "--from-hook"],
        cwd=repository,
        env=env,
        input=payload,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert json.loads(record.read_text()) == ["good", "bad"]
    assert git(repository, "worktree", "list", "--porcelain").stdout.count("worktree ") == 1


def test_dirty_fix_cannot_mask_broken_committed_snapshot(project):
    repository, remote, record, env = project
    (repository / "value.txt").write_text("bad")
    git(repository, "add", "value.txt")
    git(repository, "commit", "--quiet", "-m", "Broken committed snapshot")
    (repository / "value.txt").write_text("good")
    before = git(repository, "status", "--porcelain").stdout
    result = git(repository, "push", "origin", "HEAD:topic", env=env, check=False)
    assert result.returncode != 0
    assert git(remote, "show-ref", "--verify", "refs/heads/topic", check=False).returncode != 0
    assert json.loads(record.read_text()) == ["bad"]
    assert git(repository, "status", "--porcelain").stdout == before


def test_annotated_tag_checks_its_commit(project):
    repository, remote, record, env = project
    git(repository, "tag", "--annotate", "release", "--message", "Test release")
    git(repository, "push", "origin", "refs/tags/release", env=env)
    assert json.loads(record.read_text()) == ["good"]
    assert (
        git(remote, "rev-parse", "release^{commit}").stdout
        == git(repository, "rev-parse", "HEAD").stdout
    )


def test_ref_deletion_skips_pipeline(project):
    repository, remote, record, env = project
    git(repository, "push", "origin", "HEAD:topic", env=env)
    record.unlink()
    git(repository, "push", "origin", "--delete", "topic", env=env)
    assert not record.exists()
    assert git(remote, "show-ref", "--verify", "refs/heads/topic", check=False).returncode != 0


def test_inherited_relative_index_does_not_redirect_worktree_checkout(project):
    repository, _, record, env = project
    env["GIT_INDEX_FILE"] = ".git/index"
    git(repository, "push", "origin", "HEAD:topic", env=env)
    assert json.loads(record.read_text()) == ["good"]
    assert git(repository, "worktree", "list", "--porcelain").stdout.count("worktree ") == 1


def test_disconnected_stdin_blocks_instead_of_skipping(project):
    repository, _, record, env = project
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/pre_push.py")],
        cwd=repository,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "Hook input is not connected" in result.stderr
    assert not record.exists()


@pytest.fixture
def repository_config_project(project):
    """The repository's own hk.pkl and mise.toml, with a redacted .env present."""
    repository, remote, record, env = project
    # Keep the real [env] and ci:push task; trim tools and stub the Dagger pipeline.
    mise = (ROOT / "mise.toml").read_text()
    python = tomllib.loads(mise)["tools"]["python"]
    mise = re.sub(r"\[tools\]\n.*?\n\n", f'[tools]\npython = "{python}"\n\n', mise, flags=re.S)
    mise, replaced = re.subn(
        r"\[tasks\.ci\]\ndescription = [^\n]*\nrun = [^\n]*\n",
        '[tasks.ci]\nrun = "python verify.py"\n',
        mise,
    )
    assert replaced == 1
    (repository / "mise.toml").write_text(mise)
    shutil.copyfile(ROOT / "hk.pkl", repository / "hk.pkl")
    (repository / "scripts").mkdir()
    shutil.copyfile(ROOT / "scripts/pre_push.py", repository / "scripts/pre_push.py")
    (repository / ".gitignore").write_text(".env\n")
    (repository / ".env").write_text("TARA_TEST_SECRET=redacted-by-mise\n")
    git(repository, "add", ".")
    git(repository, "commit", "--quiet", "-m", "Repository hook configuration")
    env = {**env, "MISE_TRUSTED_CONFIG_PATHS": str(repository / "mise.toml")}
    return repository, remote, record, env


def test_repository_hook_config_delivers_refs_through_mise(repository_config_project):
    repository, remote, record, env = repository_config_project
    (repository / "value.txt").write_text("bad")
    git(repository, "add", "value.txt")
    git(repository, "commit", "--quiet", "-m", "Broken snapshot")
    result = git(repository, "push", "origin", "HEAD:topic", env=env, check=False)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "no changed commit tips" not in result.stdout + result.stderr
    assert json.loads(record.read_text()) == ["bad"]
    assert git(remote, "show-ref", "--verify", "refs/heads/topic", check=False).returncode != 0
