"""Prove the configured checks reject synthetic secrets without changing files."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
# Public scanner test data, assembled so the source is not itself a credential fixture.
SYNTHETIC_KEY = "AKIA" + "LALEMEL33243OLIA"


@pytest.fixture
def repository(tmp_path):
    for name in ("hk.pkl", ".gitleaks.toml"):
        shutil.copyfile(ROOT / name, tmp_path / name)
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    return tmp_path


def scan(repository, step="gitleaks", staged=False, path=None):
    environment = {
        **os.environ,
        "HK_FILE": str(repository / "hk.pkl"),
        "HK_CONFIG_DIR": str(repository / "user-config"),
        "HK_PKL_OFFLINE": "1",
        "HK_PKL_EMBEDDED": "1",
        "HK_MISE": "0",
    }
    if path is not None:
        environment["PATH"] = str(path)
    hk = shutil.which("hk")
    assert hk, "Run this suite through mise so the pinned hk is available"
    command = [hk, "run", "pre-commit"] if staged else [hk, "check", "--all"]
    command += ["--check", "--safe", "--no-stage", "--step", step]
    if staged:
        command.append("--staged")
    result = subprocess.run(
        command, cwd=repository, env=environment, capture_output=True, text=True
    )
    assert SYNTHETIC_KEY not in result.stdout + result.stderr, "Scanner must redact findings"
    return result


def test_secret_scan_rejects_synthetic_token_and_preserves_file(repository):
    fixture = repository / "fixture.txt"
    fixture.write_text("message = safe\n")
    assert scan(repository).returncode == 0
    content = f"awsToken = {SYNTHETIC_KEY}\n"
    fixture.write_text(content)
    assert scan(repository).returncode != 0
    assert fixture.read_text() == content


def test_staged_secret_is_detected_when_worktree_is_clean(repository):
    fixture = repository / "fixture.txt"
    fixture.write_text(f"awsToken = {SYNTHETIC_KEY}\n")
    subprocess.run(["git", "add", "fixture.txt"], cwd=repository, check=True)
    fixture.write_text("message = safe\n")
    assert scan(repository, staged=True).returncode != 0
    assert fixture.read_text() == "message = safe\n"


def test_snapshot_preserves_unusual_filenames(repository):
    fixture = repository / "space and\nnewline.txt"
    fixture.write_text("message = safe\n")
    assert scan(repository).returncode == 0
    content = f"awsToken = {SYNTHETIC_KEY}\n"
    fixture.write_text(content)
    assert scan(repository).returncode != 0
    assert fixture.read_text() == content


def test_missing_tracked_file_fails_closed(repository):
    fixture = repository / "missing.txt"
    fixture.write_text("message = safe\n")
    subprocess.run(["git", "add", "missing.txt"], cwd=repository, check=True)
    fixture.unlink()
    assert scan(repository).returncode != 0


def test_private_key_marker_is_rejected(repository):
    fixture = repository / "fixture.txt"
    fixture.write_text("-----BEGIN " + "RSA PRIVATE KEY-----\nnot a real private key\n")
    assert scan(repository, step="private-key").returncode != 0


def test_missing_scanner_fails_closed(repository):
    (repository / "fixture.txt").write_text("message = safe\n")
    binaries = repository / "bin"
    binaries.mkdir()
    git = shutil.which("git")
    assert git
    (binaries / "git").symlink_to(git)
    assert scan(repository, path=binaries).returncode != 0


def test_ignored_local_secret_is_skipped_until_force_added(repository):
    (repository / ".gitignore").write_text(".env\n")
    secret = repository / ".env"
    secret.write_text(f"awsToken = {SYNTHETIC_KEY}\n")
    assert scan(repository).returncode == 0
    subprocess.run(["git", "add", "--force", ".env"], cwd=repository, check=True)
    assert scan(repository).returncode != 0
    assert scan(repository, staged=True).returncode != 0
