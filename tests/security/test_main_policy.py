"""Verify that applying main protection fails closed and checks the read-back."""

import json
import subprocess

import pytest

from scripts import protect_main


@pytest.mark.parametrize("existing,method", [([], "POST"), ([{"id": 42}], "PUT")])
def test_main_policy_creates_or_updates_then_reads_back(monkeypatch, existing, method):
    policy = json.loads((protect_main.ROOT / ".github/main-ruleset.json").read_text())
    existing = [{**item, "name": policy["name"]} for item in existing]
    calls = []
    # GitHub may reorder rules or return additional default parameters.
    actual = {**policy, "id": 42, "rules": list(reversed(policy["rules"]))}
    actual["rules"][1]["parameters"]["allowed_merge_methods"] = ["merge", "squash", "rebase"]
    replies = iter([json.dumps([existing]), '{"id":42}', json.dumps(actual)])

    def api(command, **kwargs):
        calls.append(command)
        return next(replies)

    monkeypatch.setattr(subprocess, "check_output", api)
    assert protect_main.main() == 0
    assert calls[1][3] == method
    assert calls[1][4].endswith("/42") == bool(existing)
    assert calls[2][-1] == "repos/{owner}/{repo}/rulesets/42"


def test_denied_ruleset_read_does_not_attempt_mutation(monkeypatch):
    calls = []

    def denied(command, **kwargs):
        calls.append(command)
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(subprocess, "check_output", denied)
    assert protect_main.main() == 1
    assert len(calls) == 1
    assert "--method" not in calls[0]


def test_read_back_rejects_weakened_required_check():
    expected = {"rules": [{"type": "required_status_checks", "parameters": {"strict": True}}]}
    weakened = {"rules": [{"type": "required_status_checks", "parameters": {"strict": False}}]}
    assert not protect_main.contains(weakened, expected)


def test_read_back_rejects_bypass_actors():
    assert not protect_main.contains([{"actor_type": "User", "actor_id": 123}], [])
