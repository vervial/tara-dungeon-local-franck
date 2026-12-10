"""Keep temporary security-test repositories independent of the invoking hook."""

import pytest


@pytest.fixture(autouse=True)
def isolate_git_environment(monkeypatch):
    # Git/hk can set these when pytest runs inside a real commit hook. They must
    # not redirect Git commands away from each test's temporary repository.
    for name in (
        "GIT_DIR",
        "GIT_COMMON_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_PREFIX",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    ):
        monkeypatch.delenv(name, raising=False)
