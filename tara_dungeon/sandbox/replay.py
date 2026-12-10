"""Read evidence bundles: integrity, recorded playback, and checked re-execution.

Playback shows what was recorded and never runs the engine. Re-execution
regenerates each episode from its scenario, re-applies every committed request,
and compares every random decision and state hash, stopping at the first
divergence. Both require a verified chain; neither repairs a bundle.
"""

import argparse
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from tara_dungeon.game.models import EngineSnapshot
from tara_dungeon.game.rules import GameEngine
from tara_dungeon.game.scenarios import ScenarioSpec, build_engine

from .session import MUTATING, apply_operation, state_sha256, state_sha256_engine
from .store import AnchorLedger, Verification, canonical, verify


class Reexecution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["verified", "diverged", "unreplayable", "rejected"]
    episodes: int
    operations: int
    divergence: str | None = None


class ReplayReader:
    def __init__(self, directory: Path, anchors: AnchorLedger, run_id: str | None = None):
        self.directory = Path(directory)
        raw = (self.directory / "operations.jsonl").read_bytes()
        self.verification: Verification = verify(self.directory, anchors, run_id, raw=raw)
        lines = raw.split(b"\n")[:-1]
        self.frames = [json.loads(line) for line in lines[: self.verification.last_seq + 1]]

    @property
    def manifest(self) -> dict:
        return self.frames[0]["manifest"] if self.frames else {}

    def timeline(self, view: Literal["public", "evaluator"] = "public") -> list[dict]:
        """One entry per operation. The public view omits events, draws, and hashes."""
        intents = {f["seq"]: f for f in self.frames if f["kind"] == "intent"}
        rows = []
        for frame in self.frames:
            if frame["kind"] in ("commit", "abort"):
                intent = intents[frame["intent_seq"]]
                result = frame.get("result")
                if view == "public" and isinstance(result, dict):
                    result = result.get("observation", result)
                row = {
                    "seq": frame["seq"],
                    "op": intent["op"],
                    "episode_id": intent["context"]["episode_id"],
                    "tool_call_id": intent["context"]["tool_call_id"],
                    "request": intent["payload"],
                    "result": result,
                    "error": frame.get("error"),
                }
                if view == "evaluator":
                    for key in ("events", "random_decisions", "state_sha256", "status"):
                        row[key] = frame.get(key)
                rows.append(row)
            elif frame["kind"] in ("episode_start", "episode_end", "memory", "seal") and (
                view == "evaluator" or frame["kind"] != "episode_start"
            ):
                row = {"seq": frame["seq"], "op": frame["kind"]}
                keys = (
                    ("episode_id", "summary", "status", "text", "outcome")
                    if view == "evaluator"
                    else ("episode_id", "status", "outcome")
                )
                for key in keys:
                    if key in frame:
                        row[key] = frame[key]
                rows.append(row)
        if self.verification.status in ("incomplete", "corrupt"):
            rows.append({"op": "warning", "problems": self.verification.problems})
        return rows

    def reexecute(self) -> Reexecution:
        if self.verification.status == "corrupt":
            return Reexecution(
                status="rejected",
                episodes=0,
                operations=0,
                divergence="; ".join(self.verification.problems),
            )
        intents = {f["seq"]: f for f in self.frames if f["kind"] == "intent"}
        engine: GameEngine | None = None
        episodes = operations = 0

        def diverged(seq, what):
            return Reexecution(
                status="diverged",
                episodes=episodes,
                operations=operations,
                divergence=f"seq {seq}: {what}",
            )

        for frame in self.frames:
            if frame["kind"] == "episode_start":
                episodes += 1
                if frame.get("scenario") is None:
                    return Reexecution(
                        status="unreplayable",
                        episodes=episodes,
                        operations=operations,
                        divergence=f"seq {frame['seq']}: no scenario recorded",
                    )
                spec = ScenarioSpec.model_validate(frame["scenario"])
                if spec.sha256() != frame["scenario_sha256"]:
                    return diverged(frame["seq"], "scenario hash")
                recorded = EngineSnapshot.model_validate(frame["snapshot"])
                engine = build_engine(
                    spec,
                    trial_id=frame["trial_id"],
                    episode_id=frame["episode_id"],
                    action_limit=recorded.state.get("action_limit", 300),
                )
                if canonical(engine.rng.drain()) != canonical(frame["random_decisions"]):
                    return diverged(frame["seq"], "generation random decisions")
                if state_sha256_engine(engine) != frame["state_sha256"]:
                    return diverged(frame["seq"], "initial state hash")
                if state_sha256(recorded) != frame["state_sha256"]:
                    return diverged(frame["seq"], "recorded snapshot hash")
            elif frame["kind"] == "commit" and frame["op"] in MUTATING:
                intent = intents[frame["intent_seq"]]
                if engine is None:
                    return diverged(frame["seq"], "operation before episode start")
                payload = intent["payload"]
                if isinstance(payload, dict) and (
                    (
                        set(payload) == {"truncated", "bytes", "sha256"}
                        and payload["truncated"] is True
                    )
                    or (
                        set(payload) == {"unencodable", "bytes", "sha256"}
                        and payload["unencodable"] is True
                    )
                ):
                    return Reexecution(
                        status="unreplayable",
                        episodes=episodes,
                        operations=operations,
                        divergence=f"seq {intent['seq']}: request stored as digest only",
                    )
                result = apply_operation(engine, intent["op"], payload)
                operations += 1
                if canonical(engine.rng.drain()) != canonical(frame["random_decisions"]):
                    return diverged(frame["seq"], "random decisions")
                if state_sha256_engine(engine) != frame["state_sha256"]:
                    return diverged(frame["seq"], "state hash")
                if canonical(result) != canonical(frame["result"]):
                    return diverged(frame["seq"], "public result")
            elif frame["kind"] == "episode_end" and engine is not None:
                if state_sha256_engine(engine) != frame["state_sha256"]:
                    return diverged(frame["seq"], "final state hash")
        status = "verified" if self.verification.status != "incomplete" else "unreplayable"
        detail = None if status == "verified" else "; ".join(self.verification.problems)
        return Reexecution(
            status=status, episodes=episodes, operations=operations, divergence=detail
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify, play back, or re-execute a bundle")
    parser.add_argument("command", choices=["verify", "timeline", "reexecute"])
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--anchors", type=Path, required=True)
    parser.add_argument("--view", choices=["public", "evaluator"], default="public")
    args = parser.parse_args()
    reader = ReplayReader(args.bundle, AnchorLedger(args.anchors))
    if args.command == "verify":
        output = reader.verification.model_dump()
    elif args.command == "timeline":
        output = reader.timeline(args.view)
    else:
        output = reader.reexecute().model_dump()
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
