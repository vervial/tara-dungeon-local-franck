"""HTTP input guards must reject requests without changing the episode."""

import json
import urllib.error
import urllib.request

import pytest


@pytest.mark.parametrize(
    "body,credential,origin,status,message",
    [
        (b"not JSON", "bearer", None, 400, None),
        (b"", "bearer", None, 400, "Request body must be 1–65536 bytes"),
        (b"x" * 65537, "bearer", None, 400, "Request body must be 1–65536 bytes"),
        (b'{"action":"search"}', None, None, 401, "Missing evaluator credentials"),
        (
            b'{"action":"search"}',
            "cookie",
            "https://example.invalid",
            403,
            "Browser request rejected: exact Origin and CSRF required",
        ),
    ],
)
def test_http_rejection_preserves_episode(game_server, body, credential, origin, status, message):
    before = game_server.request("/api/replay")
    headers = {"Content-Type": "application/json"}
    if credential == "bearer":
        headers["Authorization"] = f"Bearer {game_server.evaluator_token}"
    elif credential == "cookie":
        headers["Cookie"] = f"tara_session={game_server.evaluator_token}"
    if origin:
        headers["Origin"] = origin
    request = urllib.request.Request(game_server.base_url + "/api/action", body, headers)
    with pytest.raises(urllib.error.HTTPError) as caught:
        game_server.http.open(request, timeout=5)
    with caught.value as response:
        assert response.code == status
        error = json.load(response)["error"]
        if message:
            assert error == message
        else:
            assert error
    assert game_server.request("/api/replay") == before
