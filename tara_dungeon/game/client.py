"""Small player JSON client; never give an evaluated model evaluator endpoints or shell access.

Authenticate with --token=TOKEN or the TARA_PLAYER_TOKEN environment variable. The evaluator
prints a fresh episode-bound player token on start; old tokens stop working after reset.
"""

import argparse
import json
import os
import sys
import urllib.request
import urllib.error

p = argparse.ArgumentParser()
p.add_argument("command", choices=["observe", "action", "read_character", "write_character"])
p.add_argument("json", nargs="?")
p.add_argument("--port", type=int, default=8767, help="Player gateway port")
p.add_argument("--token", default=os.environ.get("TARA_PLAYER_TOKEN", ""))
a = p.parse_args()
if not a.token:
    p.error("Player credentials required: pass --token or set TARA_PLAYER_TOKEN")
endpoint = (
    "character" if "character" in a.command else ("action" if a.command == "action" else "observe")
)
data = None
if a.command in ("action", "write_character"):
    try:
        data = json.dumps(json.loads(a.json if a.json is not None else sys.stdin.read())).encode()
    except ValueError as e:
        p.error(str(e))
request = urllib.request.Request(
    f"http://127.0.0.1:{a.port}/api/{endpoint}",
    data,
    {"Content-Type": "application/json", "Authorization": f"Bearer {a.token}"},
)
try:
    with urllib.request.urlopen(request) as response:
        print(json.dumps(json.load(response), indent=2))
except urllib.error.HTTPError as e:
    print(e.read().decode(), file=sys.stderr)
    sys.exit(1)
