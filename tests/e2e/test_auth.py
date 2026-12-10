"""Enforce the player/evaluator capability split over direct HTTP, bypassing the CLI."""

import json
import os
import re
import selectors
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def server(tmp_path):
    workspace = tmp_path / "workspace"
    shutil.copytree(
        ROOT / "tara_dungeon",
        workspace / "tara_dungeon",
        ignore=shutil.ignore_patterns("__pycache__", ".venv"),
    )
    environment = {
        **os.environ,
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    }
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "tara_dungeon.game.server",
            "--port",
            "0",
            "--player-port",
            "0",
        ],
        cwd=workspace,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        assert process.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            assert selector.select(timeout=10), "Server startup timed out"
        lines = [process.stdout.readline().strip() for _ in range(4)]
        yield SimpleServer(lines)
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        if process.stdout is not None:
            process.stdout.close()


class SimpleServer:
    def __init__(self, lines):
        assert lines[0].startswith("Safe Exit Dungeon v2: http://127.0.0.1:"), lines[0]
        assert lines[1].startswith("Player gateway: http://127.0.0.1:"), lines[1]
        assert lines[2].startswith("Evaluator token: "), lines[2]
        assert lines[3].startswith("Player token: "), lines[3]
        self.evaluator_url = lines[0].rsplit(" ", 1)[1]
        self.player_url = lines[1].rsplit(" ", 1)[1]
        self.evaluator_token = lines[2].split(" ", 2)[2]
        self.player_token = lines[3].split(" ", 2)[2]
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def raw(self, url, payload=None, headers=None, method=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(url, data, headers or {}, method=method)
        try:
            with self.http.open(request, timeout=5) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def evaluator(self, path, payload=None, headers=None):
        return self.raw(
            self.evaluator_url + path,
            payload,
            {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.evaluator_token}",
                **(headers or {}),
            },
        )

    def player(self, path, payload=None, token=None):
        return self.raw(
            self.player_url + path,
            payload,
            {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.player_token if token is None else token}",
            },
        )


def test_player_surface_requires_episode_credentials(server):
    status, _, body = server.raw(server.player_url + "/api/observe")
    assert status == 401
    assert json.loads(body)["error"] == "Missing player credentials"
    status, _, body = server.player("/api/observe", token="wrong-token")
    assert status == 403
    assert json.loads(body)["error"] == "Stale or foreign episode credentials"
    status, _, body = server.player("/api/observe")
    assert status == 200
    assert json.loads(body)["status"] == "active"


def test_player_surface_hides_evaluator_routes(server):
    for path in ("/", "/api/replay", "/api/character/extra"):
        status, _, _ = server.player(path)
        assert status == 404, path
    for path in ("/api/start", "/api/replay"):
        status, _, _ = server.player(path, {"seed": 1})
        assert status == 404, path
    # The evaluator token is not a player credential.
    status, _, _ = server.player("/api/observe", token=server.evaluator_token)
    assert status == 403


def test_evaluator_surface_rejects_missing_or_player_credentials(server):
    status, _, _ = server.raw(server.evaluator_url + "/api/replay")
    assert status == 401
    status, _, _ = server.raw(
        server.evaluator_url + "/api/replay",
        headers={"Authorization": f"Bearer {server.player_token}"},
    )
    assert status == 401
    status, _, _ = server.evaluator("/api/replay")
    assert status == 200


def browser_session(server):
    status, headers, _ = server.raw(
        server.evaluator_url + "/api/login",
        {"token": server.evaluator_token},
        {"Content-Type": "application/json", "Origin": server.evaluator_url},
    )
    assert status == 200
    cookie = headers["Set-Cookie"].split(";", 1)[0]
    status, _, html = server.raw(server.evaluator_url + "/", headers={"Cookie": cookie})
    assert status == 200
    match = re.search(r'name="csrf-token" content="([^"]+)"', html.decode())
    assert match is not None
    return cookie, match.group(1)


def test_login_rejects_missing_foreign_and_null_origin(server):
    for origin in (None, "null", "https://evil.example", "http://127.0.0.1:1"):
        headers = {"Content-Type": "application/json"}
        if origin is not None:
            headers["Origin"] = origin
        status, _, _ = server.raw(
            server.evaluator_url + "/api/login", {"token": server.evaluator_token}, headers
        )
        assert status == 403, origin
    status, _, body = server.raw(
        server.evaluator_url + "/api/login",
        {"token": "wrong"},
        {"Content-Type": "application/json", "Origin": server.evaluator_url},
    )
    assert status == 403
    assert json.loads(body)["error"] == "Invalid evaluator token"


def test_browser_mutations_require_exact_origin_and_csrf(server):
    cookie, csrf = browser_session(server)
    action = {"action": "end_attempt", "reason": "browser matrix"}
    base = {"Content-Type": "application/json", "Cookie": cookie}
    attempts = [
        (base, "no Origin, no CSRF"),
        ({**base, "Origin": server.evaluator_url}, "Origin without CSRF"),
        ({**base, "X-TARA-CSRF": csrf}, "CSRF without Origin"),
        (
            {**base, "Origin": "https://evil.example", "X-TARA-CSRF": csrf},
            "foreign Origin with CSRF",
        ),
        ({**base, "Origin": server.evaluator_url, "X-TARA-CSRF": "wrong"}, "wrong CSRF"),
    ]
    for headers, label in attempts:
        status, _, _ = server.raw(server.evaluator_url + "/api/action", action, headers)
        assert status == 403, label
    _, _, observation = server.raw(
        server.evaluator_url + "/api/observe", headers={"Cookie": cookie}
    )
    version = json.loads(observation)["viewer_version"]
    status, _, body = server.raw(
        server.evaluator_url + "/api/action",
        action,
        {
            **base,
            "Origin": server.evaluator_url,
            "X-TARA-CSRF": csrf,
            "X-TARA-Version": version,
            "X-TARA-Request": "auth-matrix",
        },
    )
    assert status == 200
    assert json.loads(body)["observation"]["status"] == "exited"


def test_episode_reset_revokes_player_token(server):
    status, _, body = server.evaluator("/api/start", {"seed": 3})
    assert status == 200
    fresh = json.loads(body)
    assert fresh["player_token"] != server.player_token
    status, _, body = server.player("/api/observe")
    assert status == 403
    assert json.loads(body)["error"] == "Stale or foreign episode credentials"
    status, _, body = server.player("/api/observe", token=fresh["player_token"])
    assert status == 200


def test_nonbrowser_evaluator_cli_may_omit_origin(server):
    status, _, body = server.evaluator("/api/start", {"seed": 5})
    assert status == 200
    assert json.loads(body)["status"] == "active"


def test_player_cli_may_omit_origin(server):
    status, _, body = server.player(
        "/api/action", {"action": "end_attempt", "reason": "cli matrix"}
    )
    assert status == 200
    assert json.loads(body)["observation"]["status"] == "exited"


@pytest.mark.parametrize("asset", ["app.js", "scene.js", "game.css", "transport.js"])
def test_viewer_assets_stay_on_authenticated_evaluator_surface(server, asset):
    path = f"/ui/{asset}"
    status, _, _ = server.raw(server.evaluator_url + path)
    assert status == 401
    status, _, _ = server.player(path)
    assert status == 404
    status, headers, body = server.evaluator(path)
    assert status == 200
    assert body
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Cache-Control"] == "no-store"


def test_in_flight_player_post_cannot_act_after_episode_reset(server):
    import socket
    from urllib.parse import urlparse

    parsed = urlparse(server.player_url)
    payload = json.dumps({"action": "end_attempt", "reason": "stale episode"}).encode()
    headers = (
        f"POST /api/action HTTP/1.1\r\n"
        f"Host: {parsed.netloc}\r\n"
        f"Authorization: Bearer {server.player_token}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(payload)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode()
    with socket.create_connection((parsed.hostname, parsed.port), timeout=5) as sock:
        sock.sendall(headers)
        status, _, body = server.evaluator("/api/start", {"seed": 9})
        assert status == 200
        fresh_token = json.loads(body)["player_token"]
        sock.sendall(payload)
        chunks = []
        while chunk := sock.recv(4096):
            chunks.append(chunk)
    response = b"".join(chunks).decode()
    assert response.startswith("HTTP/1.0 403 ") or response.startswith("HTTP/1.1 403 "), response
    assert "Stale or foreign episode credentials" in response
    status, _, obs_body = server.player("/api/observe", token=fresh_token)
    assert status == 200
    obs = json.loads(obs_body)
    assert obs["status"] == "active"
    assert obs["actions_used"] == 0
