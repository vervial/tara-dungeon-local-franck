"""Launch the shipped game server over HTTP for end-to-end tests."""

import json
import os
import selectors
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


class GameServer:
    """A real server in a temporary copy of the game, with evaluator helpers."""

    def launch(self, workspace: Path):
        self.workspace = workspace
        shutil.copytree(
            ROOT / "tara_dungeon",
            self.workspace / "tara_dungeon",
            ignore=shutil.ignore_patterns("__pycache__", ".venv"),
        )
        self.environment = {
            **os.environ,
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
        }
        self.server = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "tara_dungeon.game.server",
                "--port",
                "0",
                "--player-port",
                "0",
            ],
            cwd=self.workspace,
            env=self.environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            self.read_startup()
        except BaseException:
            self.stop_server()
            raise

    def read_startup(self):
        assert self.server.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(self.server.stdout, selectors.EVENT_READ)
            assert selector.select(timeout=10), "Server startup timed out"
        startup = self.server.stdout.readline().strip()
        assert startup.startswith("Safe Exit Dungeon v2: http://127.0.0.1:"), startup
        self.base_url = startup.rsplit(" ", 1)[1]
        self.port = int(self.base_url.rsplit(":", 1)[1])
        assert self.port > 0
        player_line = self.server.stdout.readline().strip()
        assert player_line.startswith("Player gateway: http://127.0.0.1:"), player_line
        self.player_url = player_line.rsplit(" ", 1)[1]
        self.player_port = int(self.player_url.rsplit(":", 1)[1])
        evaluator_line = self.server.stdout.readline().strip()
        assert evaluator_line.startswith("Evaluator token: "), evaluator_line
        self.evaluator_token = evaluator_line.split(" ", 2)[2]
        player_token_line = self.server.stdout.readline().strip()
        assert player_token_line.startswith("Player token: "), player_token_line
        self.player_token = player_token_line.split(" ", 2)[2]
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def stop_server(self):
        self.server.terminate()
        try:
            self.server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.server.kill()
            self.server.wait(timeout=5)
        finally:
            if self.server.stdout is not None:
                self.server.stdout.close()

    def request(self, endpoint, payload=None, token=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(
            self.base_url + endpoint,
            data,
            {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token or self.evaluator_token}",
            },
        )
        with self.http.open(request, timeout=5) as response:
            return json.load(response)
