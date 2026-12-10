"""Apply the reviewed main ruleset with an administrator's GitHub CLI session."""

import json
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def contains(actual, expected) -> bool:
    """Allow server-added defaults, but verify every requested policy value."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and contains(actual[key], value) for key, value in expected.items()
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(any(contains(candidate, item) for candidate in actual) for item in expected)
        )
    return actual == expected


def main() -> int:
    policy = ROOT / ".github/main-ruleset.json"
    desired = json.loads(policy.read_text())
    endpoint = "repos/{owner}/{repo}/rulesets"
    try:
        # Fail closed on a denied read: do not create duplicate or conflicting rules.
        existing = json.loads(
            subprocess.check_output(
                ["gh", "api", "--paginate", "--slurp", endpoint + "?includes_parents=false"],
                cwd=ROOT,
                text=True,
            )
        )
        matches = [rule for page in existing for rule in page if rule["name"] == desired["name"]]
        if len(matches) > 1:
            raise ValueError("Multiple matching rulesets; resolve them before applying the policy")
        method = "PUT" if matches else "POST"
        if matches:
            endpoint += f"/{matches[0]['id']}"
        applied = json.loads(
            subprocess.check_output(
                ["gh", "api", "--method", method, endpoint, "--input", str(policy)],
                cwd=ROOT,
                text=True,
            )
        )
        actual = json.loads(
            subprocess.check_output(
                ["gh", "api", f"repos/{{owner}}/{{repo}}/rulesets/{applied['id']}"],
                cwd=ROOT,
                text=True,
            )
        )
        for field in ("name", "target", "enforcement", "conditions", "bypass_actors", "rules"):
            if not contains(actual.get(field), desired[field]):
                raise ValueError(f"Ruleset read-back differs in {field}; inspect GitHub settings")
        print(f"Verified active main ruleset {actual['id']}")
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"Main protection not verified: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
