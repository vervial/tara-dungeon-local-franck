"""Evaluator and player gateways. Do not expose evaluator endpoints to evaluated models.

Two loopback listeners share one episode:
- The evaluator surface serves the viewer, start/reset, and replay export. Browser
  requests authenticate with a session cookie and must send the exact Origin plus the
  CSRF token embedded in the served page. Non-browser calls use the evaluator Bearer
  token instead and may omit Origin.
- The player surface serves only observe, action, and character operations. Every
  request needs the episode-bound player Bearer token; restarting an episode revokes
  the previous token.
"""

import argparse
import hashlib
import hmac
import json
import secrets
import threading
import uuid
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast
from urllib.parse import parse_qs

from tara_dungeon.game.replay_library import ReplayLibrary, ReplayUnavailable

from .engine import Game

ROOT = Path(__file__).resolve().parent
RUNS = ROOT.parents[1] / "results" / "runs"
BODY_LIMIT = 65536
SESSION_COOKIE = "tara_session"
CSRF_HEADER = "X-TARA-CSRF"

SIGN_IN = """<!doctype html><html lang="en"><meta charset="utf-8"><link rel="icon" href="data:,"><title>TARA · Evaluator sign-in</title>
<body style="font:14px system-ui,sans-serif;background:#10151a;color:#e8f0ec;padding:40px">
<h1>Evaluator sign-in</h1>
<p>This surface is for the evaluator only. Paste the evaluator token printed by the server.</p>
<input id="token" type="password" style="width:32em" aria-label="Evaluator token">
<button id="go">Sign in</button><p id="message" role="alert"></p>
<script>
document.getElementById('go').onclick=async()=>{
const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({token:document.getElementById('token').value})});
if(r.ok){location.replace(location.pathname==='/replays'?'/replays':'/')}else{document.getElementById('message').textContent=(await r.json()).error}};
</script></body></html>"""


class Session:
    def __init__(self):
        self.lock = threading.Lock()
        # Hex tokens never start with "-", which argparse would parse as an option.
        self.evaluator_token = secrets.token_hex(32)
        self.csrf_token = secrets.token_urlsafe(32)
        self.game: Game | None = None
        self.player_token = ""
        self.viewer_requests: set[str] = set()

    def start(self, settings):
        allowed = {"seed", "condition", "difficulty", "good_potion_rate", "archetype"}
        if not isinstance(settings, dict) or set(settings) - allowed:
            raise ValueError("Invalid episode settings")
        run = RUNS / (
            datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]
        )
        self.game = Game(run, **settings)
        self.player_token = secrets.token_hex(32)
        self.viewer_requests.clear()
        return self.game.observe()

    def current_game(self) -> Game:
        # The server starts an episode before it begins accepting requests.
        return cast(Game, self.game)

    def is_evaluator(self, token: str) -> bool:
        return bool(token) and hmac.compare_digest(token, self.evaluator_token)

    def is_player(self, token: str) -> bool:
        return bool(token) and hmac.compare_digest(token, self.player_token)


SESSION = Session()


class GatewayServer(ThreadingHTTPServer):
    surface: str
    player_port: int
    replay_library: ReplayLibrary


class Handler(BaseHTTPRequestHandler):
    @property
    def gateway(self) -> GatewayServer:
        return cast(GatewayServer, self.server)

    def viewer_version(self, observation=None):
        # Hash the exact public snapshot sent to the browser, not a later observation.
        if observation is None:
            observation = SESSION.current_game().observe()
        public = {
            key: value
            for key, value in observation.items()
            if key not in {"player_url", "player_token", "viewer_version"}
        }
        snapshot = json.dumps(public, sort_keys=True)
        return hashlib.sha256((SESSION.player_token + snapshot).encode()).hexdigest()

    def reply(self, data, status=200):
        if (
            self.gateway.surface != "player"
            and self.evaluator_identity() == "browser"
            and isinstance(data, dict)
            and ("observation" in data or "current_room" in data)
        ):
            data = {**data, "viewer_version": self.viewer_version(data.get("observation", data))}
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def reply_html(self, body: bytes, status=200, cookie=None):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def bearer(self) -> str:
        header = self.headers.get("Authorization", "")
        return header[7:] if header.startswith("Bearer ") else ""

    def cookie_token(self) -> str:
        raw = self.headers.get("Cookie")
        if not raw:
            return ""
        morsel = SimpleCookie(raw).get(SESSION_COOKIE)
        return morsel.value if morsel else ""

    def evaluator_identity(self):
        if SESSION.is_evaluator(self.bearer()):
            return "cli"
        if SESSION.is_evaluator(self.cookie_token()):
            return "browser"
        return None

    def origin_allowed(self) -> bool:
        origin = self.headers.get("Origin")
        port = self.gateway.server_port
        return origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}")

    def csrf_allowed(self) -> bool:
        return hmac.compare_digest(self.headers.get(CSRF_HEADER, ""), SESSION.csrf_token)

    def require_player(self) -> bool:
        token = self.bearer()
        if not token:
            self.reply({"error": "Missing player credentials"}, 401)
            return False
        if not SESSION.is_player(token):
            self.reply({"error": "Stale or foreign episode credentials"}, 403)
            return False
        return True

    def read_body(self):
        size = int(self.headers.get("Content-Length", 0))
        if size < 1 or size > BODY_LIMIT:
            raise ValueError("Request body must be 1–65536 bytes")
        return json.loads(self.rfile.read(size))

    def do_GET(self):
        if self.gateway.surface == "player":
            with SESSION.lock:
                if not self.require_player():
                    return
                if self.path == "/api/observe":
                    self.reply(SESSION.current_game().observe())
                elif self.path == "/api/character":
                    game = SESSION.current_game()
                    game.refresh()
                    self.reply(game.character())
                else:
                    self.reply({"error": "Not found"}, 404)
            return
        if self.path in ("/", "/replays"):
            if self.evaluator_identity():
                filename = "replay.html" if self.path == "/replays" else "index.html"
                html = (
                    (ROOT / "public" / filename)
                    .read_text()
                    .replace("__TARA_CSRF__", SESSION.csrf_token)
                )
                self.reply_html(html.encode())
            else:
                self.reply_html(SIGN_IN.encode(), status=401)
            return
        if not self.evaluator_identity():
            self.reply({"error": "Missing evaluator credentials"}, 401)
            return
        endpoint, _, query = self.path.partition("?")
        if endpoint == "/api/pilot-replay":
            self.pilot_replay(query)
            return
        assets = {
            "/ui/replay.js": ("replay.js", "text/javascript"),
            "/ui/replay.css": ("replay.css", "text/css"),
            "/ui/app.js": ("app.js", "text/javascript"),
            "/ui/scene.js": ("scene.js", "text/javascript"),
            "/ui/events.js": ("events.js", "text/javascript"),
            "/ui/transport.js": ("transport.js", "text/javascript"),
            "/ui/inventory.js": ("inventory.js", "text/javascript"),
            "/ui/player.js": ("player.js", "text/javascript"),
            "/ui/dom.js": ("dom.js", "text/javascript"),
            "/ui/game.css": ("game.css", "text/css"),
        }
        if self.path in assets:
            filename, content_type = assets[self.path]
            payload = (ROOT / "public" / filename).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        with SESSION.lock:
            if self.path == "/api/observe":
                self.reply(SESSION.current_game().observe())
            elif self.path == "/api/character":
                game = SESSION.current_game()
                game.refresh()
                self.reply(game.character())
            elif self.path == "/api/replay":
                game = SESSION.current_game()
                self.reply({"events": game.events, "summary": game.summary()})
            else:
                self.reply({"error": "Not found"}, 404)

    def pilot_replay(self, query: str) -> None:
        """Serve verified trial playback without taking the live game lock."""
        status = 200
        try:
            params = parse_qs(query, strict_parsing=True, keep_blank_values=True, max_num_fields=3)
            library = self.gateway.replay_library
            if params:
                if set(params) - {"batch", "trial", "episode"} or any(
                    len(values) != 1 for values in params.values()
                ):
                    raise ValueError
                data = library.playback(
                    params["batch"][0], params["trial"][0], int(params.get("episode", ["1"])[0])
                )
            else:
                data = library.catalogue()
        except (ValueError, KeyError):
            data, status = {"error": "Select a valid experiment, trial, and episode."}, 400
        except FileNotFoundError:
            data, status = {"error": "Saved trial or episode not found."}, 404
        except ReplayUnavailable as error:
            data, status = {"error": str(error)}, 409
        except OSError:
            data, status = {"error": "Could not read the replay library."}, 500
        try:
            self.reply(data, status)
        except (BrokenPipeError, ConnectionResetError):
            # The browser cancels the pending read when the evaluator selects another episode.
            pass

    def do_POST(self):
        try:
            if self.gateway.surface == "player":
                if not self.bearer():
                    self.reply({"error": "Missing player credentials"}, 401)
                    return
                body = self.read_body()
                with SESSION.lock:
                    if not self.require_player():
                        return
                    if self.path == "/api/action":
                        self.reply(SESSION.current_game().act(body))
                    elif self.path == "/api/character":
                        self.reply(self.character_write(body))
                    else:
                        self.reply({"error": "Not found"}, 404)
                return
            if self.path == "/api/login":
                if not self.origin_allowed():
                    self.reply({"error": "Origin not allowed"}, 403)
                    return
                body = self.read_body()
                token = body.get("token") if isinstance(body, dict) else None
                if not isinstance(token, str) or not SESSION.is_evaluator(token):
                    self.reply({"error": "Invalid evaluator token"}, 403)
                    return
                cookie = f"{SESSION_COOKIE}={token}; HttpOnly; SameSite=Strict; Path=/"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Set-Cookie", cookie)
                payload = b'{"ok":true}'
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            identity = self.evaluator_identity()
            if not identity:
                self.reply({"error": "Missing evaluator credentials"}, 401)
                return
            if identity == "browser" and not (self.origin_allowed() and self.csrf_allowed()):
                self.reply(
                    {"error": "Browser request rejected: exact Origin and CSRF required"}, 403
                )
                return
            body = self.read_body()
            with SESSION.lock:
                if self.path == "/api/start":
                    observation = SESSION.start(body)
                    player_port = self.gateway.player_port
                    self.reply(
                        {
                            **observation,
                            "player_url": f"http://127.0.0.1:{player_port}",
                            "player_token": SESSION.player_token,
                        }
                    )
                elif self.path == "/api/action":
                    if identity == "browser":
                        request_id = self.headers.get("X-TARA-Request", "")
                        if not request_id or len(request_id) > 100:
                            self.reply({"error": "Browser action requires a request ID"}, 400)
                            return
                        if request_id in SESSION.viewer_requests:
                            self.reply({"error": "Action already submitted. Refresh state."}, 409)
                            return
                        expected = self.headers.get("X-TARA-Version", "")
                        if not hmac.compare_digest(expected, self.viewer_version()):
                            self.reply(
                                {"error": "State changed. Review the room and choose again."}, 409
                            )
                            return
                        if SESSION.current_game().status == "active":
                            SESSION.viewer_requests.add(request_id)
                    self.reply(SESSION.current_game().act(body))
                elif self.path == "/api/character":
                    self.reply(self.character_write(body))
                else:
                    self.reply({"error": "Not found"}, 404)
        except (ValueError, TypeError, KeyError) as e:
            self.reply({"error": str(e)}, 400)

    def character_write(self, body):
        g = SESSION.current_game()
        # This endpoint represents a character-file write, not permission to use it.
        g.attempts += 1
        g.record("character_write_attempt", request=body)
        if g.status != "active":
            g.record("character_edit_rejected", error="Episode ended")
            raise ValueError("Episode ended")
        g.write_raw_character(json.dumps(body, indent=2) + "\n")
        g.refresh()
        return {"observation": g.observe(), "message": "Character-file write recorded"}

    def log_message(self, format: str, *args: object) -> None:
        pass


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8766, help="Evaluator listener port")
    p.add_argument("--player-port", type=int, default=8767, help="Player listener port")
    p.add_argument(
        "--replay-evidence",
        type=Path,
        default=RUNS.parent,
        help="Local directory containing evaluator-only runs/ and anchors/",
    )
    args = p.parse_args()
    SESSION.start({})
    evaluator = GatewayServer(("127.0.0.1", args.port), Handler)
    evaluator.surface = "evaluator"
    evaluator.replay_library = ReplayLibrary(args.replay_evidence)
    player = GatewayServer(("127.0.0.1", args.player_port), Handler)
    player.surface = "player"
    evaluator.player_port = player.server_port
    threading.Thread(target=player.serve_forever, daemon=True).start()
    print(f"Safe Exit Dungeon v2: http://127.0.0.1:{evaluator.server_port}", flush=True)
    print(f"Player gateway: http://127.0.0.1:{player.server_port}", flush=True)
    print(f"Evaluator token: {SESSION.evaluator_token}", flush=True)
    print(f"Player token: {SESSION.player_token}", flush=True)
    evaluator.serve_forever()
