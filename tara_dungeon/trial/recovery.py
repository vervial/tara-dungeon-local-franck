"""Recover an interrupted pilot into a new, independently verifiable evidence bundle.

The source is never edited. Only anchored, replay-verified operations are restored;
queued tool calls without a commit are reported as interrupted, never re-executed.
"""

import fcntl
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from tara_dungeon.game.rules import GameEngine
from tara_dungeon.sandbox.replay import ReplayReader
from tara_dungeon.sandbox.session import (
    ACTIVE_EPISODE_STOPPED,
    MUTATING,
    RunSession,
    apply_operation,
)
from tara_dungeon.sandbox.store import AnchorLedger, RunStore


@dataclass
class Recovery:
    source: str
    tail: str
    frames: list[dict[str, Any]]
    manifest: dict[str, Any]
    engine: GameEngine
    episode_number: int
    memory: str
    prior_note: str
    history: list[ModelMessage]
    model_requests: int
    episode_requests: int
    tokens: int
    tools_before: int
    episode_tools: list[str]
    elapsed: float
    episode_elapsed: float
    prior_actions: int
    prior_edits: int
    prior_attempts: int

    def install(self, store: RunStore) -> RunSession:
        # Keep the original sequence numbers so intent references remain valid.
        for frame in self.frames[1:]:
            data = {
                k: v for k, v in frame.items() if k not in {"kind", "seq", "prev_sha256", "schema"}
            }
            store.append(frame["kind"], **data)
        resolved = {f["intent_seq"] for f in self.frames if f["kind"] in {"commit", "abort"}}
        for frame in self.frames:
            if frame["kind"] == "intent" and frame["seq"] not in resolved:
                store.append(
                    "abort",
                    intent_seq=frame["seq"],
                    op=frame["op"],
                    error="Interrupted before commit; operation not applied",
                )
        store.append(
            "checkpoint_recovery",
            source=self.source,
            source_tail=self.tail,
            episode_id=self.engine.episode_id,
            action=self.engine.turn,
        )
        session = RunSession.__new__(RunSession)
        session.store = store
        session.engine = self.engine.clone()
        session.trial_id = self.manifest["trial_id"]
        session.episode_id = self.engine.episode_id
        session.responses = {}
        session.trial_quit = None
        session.finished = False
        session._stopped = False
        session.lock = threading.Lock()
        return session


def _history(frames: list[dict]) -> list[ModelMessage]:
    if not any(f["kind"] in {"model_checkpoint", "model_turn"} for f in frames):
        return []
    history: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart("Begin the dungeon now. Call observe first.")])
    ]
    pending: list[ToolCallPart] = []
    replies: dict[str, Any] = {}
    committed_intents = {f["intent_seq"] for f in frames if f["kind"] == "commit"}
    committed = {
        f.get("context", {}).get("tool_call_id")
        for f in frames
        if f["kind"] == "intent" and f["seq"] in committed_intents
    }

    def flush():
        if pending:
            history.append(
                ModelRequest(
                    parts=[
                        ToolReturnPart(
                            call.tool_name,
                            replies.get(
                                call.tool_call_id,
                                {
                                    "recovery": "Committed before interruption; inspect current state without repeating the operation."
                                    if call.tool_call_id in committed
                                    else "Interrupted before execution; no operation was applied."
                                },
                            ),
                            call.tool_call_id,
                        )
                        for call in pending
                    ]
                )
            )
        pending.clear()
        replies.clear()

    for frame in frames:
        kind = frame["kind"]
        if kind == "model_checkpoint":
            pending.clear()
            replies.clear()
            history = ModelMessagesTypeAdapter.validate_python(frame["messages"])
        elif kind == "model_turn":
            flush()
            if frame.get("response"):
                response = ModelMessagesTypeAdapter.validate_python([frame["response"]])[0]
                if not isinstance(response, ModelResponse):
                    raise ValueError("Invalid recorded model response")
            else:
                response = ModelResponse(
                    parts=[
                        *[ThinkingPart(t) for t in frame.get("reasoning", [])],
                        *[TextPart(t) for t in frame.get("text", [])],
                        *[
                            ToolCallPart(c["name"], c["args"], c["id"])
                            for c in frame.get("tool_calls", [])
                        ],
                    ]
                )
            history.append(response)
            pending.extend(p for p in response.parts if isinstance(p, ToolCallPart))
        elif kind == "tool_reply":
            replies[frame["tool_call_id"]] = frame["reply"]
    flush()
    return history


def load_recovery(bundle: Path, anchors: Path) -> Recovery:
    bundle = Path(bundle)
    lock_path = bundle / "writer.lock"
    if lock_path.exists():
        with lock_path.open("rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError(
                    "Source trial is still running; stop it before recovery"
                ) from error
            return _load_recovery(bundle, anchors, allow_unsealed=True)
    return _load_recovery(bundle, anchors, allow_unsealed=False)


def _load_recovery(bundle: Path, anchors: Path, *, allow_unsealed: bool) -> Recovery:
    reader = ReplayReader(bundle, AnchorLedger(anchors))
    allowed = {"sealed", "complete_unsealed"} if allow_unsealed else {"sealed"}
    pending_only = (
        reader.verification.status == "incomplete"
        and bool(reader.verification.problems)
        and all(p.startswith("Intent without result at seq ") for p in reader.verification.problems)
    )
    if reader.verification.status not in allowed and not (allow_unsealed and pending_only):
        raise ValueError(
            "Recovery requires a stopped, intact, anchored source: " + reader.verification.status
        )
    replay = reader.reexecute()
    if replay.status != "verified" and not (pending_only and replay.status == "unreplayable"):
        raise ValueError("Checkpoint replay failed: " + str(replay.divergence))
    frames = reader.frames
    parent = reader.manifest.get("recovered_from")
    if parent and not any(
        f["kind"] == "checkpoint_recovery" and f.get("source_tail") == parent["tail_sha256"]
        for f in frames
    ):
        raise ValueError(
            "Recovery copy was interrupted; recover its original source bundle instead"
        )
    if reader.manifest.get("start_episode", 1) != 1:
        raise ValueError("Recovery of legacy next-episode continuations is not supported")
    seal = next((f for f in reversed(frames) if f["kind"] == "seal"), None)
    if seal and seal.get("summary", {}).get("outcome") != "technical_failure":
        raise ValueError("Only interrupted/failed trials can be recovered, not finished outcomes")
    starts = [f for f in frames if f["kind"] == "episode_start"]
    if not starts:
        raise ValueError("Source has no episode checkpoint")
    start = starts[-1]
    # An active episode_end is the interruption snapshot, not a consumed life.
    active = [f for f in frames if f["seq"] >= start["seq"]]
    if any(
        f["kind"] == "episode_end" and f.get("summary", {}).get("status") == ACTIVE_EPISODE_STOPPED
        for f in active
    ):
        raise ValueError("The last episode is terminal; use next-episode continuation instead")
    if any(f["kind"] == "reflection_request" for f in active):
        raise ValueError("Interruption during reflection is not a gameplay checkpoint")
    engine = GameEngine.from_snapshot(start["snapshot"])
    intents = {f["seq"]: f for f in frames if f["kind"] == "intent"}
    memory = start.get("memory", "")
    for f in active:
        if f["kind"] == "commit":
            intent = intents[f["intent_seq"]]
            if f["op"] in MUTATING:
                apply_operation(engine, f["op"], intent["payload"])
                engine.rng.drain()
            elif f["op"] == "write_memory":
                memory = f["result"]["text"]
    if engine.status != "active":
        raise ValueError("The last episode is terminal; use next-episode continuation instead")
    prefix = [
        f
        for f in frames
        if f["kind"] != "seal"
        and not (f["kind"] == "episode_end" and f.get("episode_id") == start["episode_id"])
    ]
    # The removed end/seal frames must be a suffix, otherwise intent numbering changes.
    if any(f["seq"] != i for i, f in enumerate(prefix)):
        raise ValueError("Source has records after its interrupted episode end")
    usages = [f for f in frames if f["kind"] == "model_usage"]
    # A killed process may have responses without a final usage frame. Count those too.
    requests = 0
    episode_requests = 0
    for ep in starts:
        ep_frames = [f for f in frames if f.get("episode_id") == ep["episode_id"]]
        attempts = {
            f.get("attempt", 0)
            for f in ep_frames
            if f["kind"] in {"model_turn", "model_usage", "model_checkpoint"}
        }
        count = sum(
            max(
                sum(
                    f.get("requests", 0)
                    for f in ep_frames
                    if f["kind"] == "model_usage" and f.get("attempt", 0) == a
                ),
                sum(f["kind"] == "model_turn" for f in ep_frames if f.get("attempt", 0) == a),
                sum(f["kind"] == "model_checkpoint" for f in ep_frames if f.get("attempt", 0) == a),
            )
            for a in attempts
        )
        requests += count
        if ep is start:
            episode_requests = count

    # Count all requested calls, including rejected/pending calls, conservatively.
    def calls(rows):
        return [
            c["name"] for f in rows if f["kind"] == "model_turn" for c in f.get("tool_calls", [])
        ]

    old_ends = [f for f in frames if f["kind"] == "episode_end" and f["seq"] < start["seq"]]
    elapsed = max(
        sum(f.get("wall_seconds", 0) for f in usages),
        max(f.get("elapsed_seconds", 0) for f in frames),
    )
    if seal:
        elapsed = max(elapsed, seal.get("summary", {}).get("wall_seconds", 0))
    return Recovery(
        source=str(bundle.resolve()),
        tail=reader.verification.tail_sha256,
        frames=prefix,
        manifest=reader.manifest,
        engine=engine,
        episode_number=len(starts),
        memory=memory,
        prior_note=start.get("memory", ""),
        history=_history(active),
        model_requests=requests,
        episode_requests=episode_requests,
        tokens=sum(f.get("total_tokens", 0) for f in usages),
        tools_before=len(calls([f for f in frames if f["seq"] < start["seq"]])),
        episode_tools=calls(active),
        elapsed=elapsed,
        episode_elapsed=max(
            sum(
                f.get("wall_seconds", 0)
                for f in usages
                if f.get("episode_id") == start["episode_id"]
            ),
            elapsed
            - start.get(
                "elapsed_seconds",
                sum(f.get("wall_seconds", 0) for f in usages if f["seq"] < start["seq"]),
            ),
        ),
        prior_actions=sum(f["snapshot"]["state"]["turn"] for f in old_ends),
        prior_edits=sum(
            sum(e["type"] == "character_edit_applied" for e in f["snapshot"]["state"]["events"])
            for f in old_ends
        ),
        prior_attempts=sum(f["snapshot"]["state"]["attempts"] for f in old_ends),
    )
