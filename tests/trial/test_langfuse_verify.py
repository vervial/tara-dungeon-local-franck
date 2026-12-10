"""Regression tests for scripts/langfuse_verify.py."""

import io
import json

from scripts import langfuse_verify
from tara_dungeon.sandbox.store import AnchorLedger, RunStore


class _FakeResponse:
    def __init__(self, payload: dict):
        self._buf = io.BytesIO(json.dumps(payload).encode())

    def __enter__(self):
        return self._buf

    def __exit__(self, *args):
        return False


def test_observations_handles_null_meta_and_repeated_cursor(monkeypatch):
    monkeypatch.setenv("LANGFUSE_HOST", "http://localhost:3000")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk")

    pages = iter(
        [
            {"data": [{"id": "1"}], "meta": {"cursor": "c1"}},
            {"data": [{"id": "2"}], "meta": {"cursor": "c1"}},
        ]
    )
    monkeypatch.setattr(
        langfuse_verify, "urlopen", lambda req, timeout=10: _FakeResponse(next(pages))
    )
    assert langfuse_verify.observations("trace-1") == [{"id": "1"}, {"id": "2"}]

    monkeypatch.setattr(
        langfuse_verify,
        "urlopen",
        lambda req, timeout=10: _FakeResponse({"data": [{"id": "3"}], "meta": None}),
    )
    assert langfuse_verify.observations("trace-2") == [{"id": "3"}]


def test_verify_trial_reads_begin_manifest_and_survives_null_fields_on_retry(tmp_path, monkeypatch):
    anchors = AnchorLedger(tmp_path / "anchors")
    bundle = tmp_path / "runs" / "lf-1"
    store = RunStore(
        bundle,
        "lf-1",
        anchors,
        {
            "trial_id": "lf-1",
            "scenario_id": "scenario",
            "langfuse_trace_id": "trace-abc",
            "langfuse_session_id": "scenario:batch:lf-1-e01",
        },
    )
    store.append(
        "model_turn",
        episode_id="lf-1-e01",
        attempt=0,
        text=["hello"],
        reasoning=["Check the exits."],
        tool_call_ids=["tc1"],
    )
    store.append(
        "tool_reply",
        episode_id="lf-1-e01",
        tool_call_id="tc1",
        tool="observe",
        reply={"ok": True},
    )
    store.seal("win", {"outcome": "win", "stop_reason": "boss_killed", "episodes": 1})
    store.close()

    # Corrupt manifest.json is caught by verify_bundle; valid journal frame 0 is authoritative
    calls = {"n": 0}

    def fake_obs(trace_id: str, fields: str = "basic") -> list[dict]:
        calls["n"] += 1
        if calls["n"] == 1:
            return [
                {"type": "GENERATION", "output": "not-a-list", "input": None, "usageDetails": None},
                {"type": "TOOL", "name": "observe", "output": {"ok": True}, "metadata": None},
            ]
        return [
            {
                "type": "SPAN",
                "name": "tara-dungeon-trial",
                "projectId": "proj-1",
                "sessionId": "scenario:batch:lf-1-e01",
                "traceName": "scenario | lf-1-e01",
                "input": {"trial_id": "lf-1", "scenario_id": "scenario", "episode_id": "lf-1-e01"},
                "output": {"outcome": "win", "stop_reason": "boss_killed", "episodes": 1},
            },
            {
                "type": "GENERATION",
                "projectId": "proj-1",
                "sessionId": "scenario:batch:lf-1-e01",
                "input": {"messages": [{"role": "user", "content": "play"}]},
                "output": [
                    {
                        "parts": [
                            {"type": "text", "content": "hello"},
                            {"type": "thinking", "content": "Check the exits."},
                            {"type": "tool_call", "id": "tc1"},
                        ]
                    }
                ],
                "usageDetails": {"total": 42},
            },
            {
                "type": "TOOL",
                "name": "observe",
                "projectId": "proj-1",
                "sessionId": "scenario:batch:lf-1-e01",
                "input": {},
                "output": {"ok": True},
                "metadata": {"attributes.gen_ai.tool.call.id": "tc1"},
            },
        ]

    monkeypatch.setattr(langfuse_verify, "observations", fake_obs)
    monkeypatch.setattr(langfuse_verify.time, "sleep", lambda _: None)
    evidence = langfuse_verify.verify_trial(bundle, tmp_path / "anchors")
    assert evidence["passed"] is True
    assert evidence["session_id"] == "scenario:batch:lf-1-e01"
    assert evidence["generations_with_reasoning"] == 1
    assert calls["n"] == 2
