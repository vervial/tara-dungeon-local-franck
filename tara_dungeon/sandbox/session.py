"""Trusted single-writer episode session over the in-memory engine.

Every observation, action, and character operation is journaled before its
result is returned. Mutations run on a candidate copy of the engine; the session
installs the candidate only after the commit frame is durable. Never hand the
session, its engine, or its store to model code: give models the tool dispatcher.
"""

import copy
import json
import threading
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict

from tara_dungeon.game.models import EngineSnapshot
from tara_dungeon.game.rules import GameEngine
from tara_dungeon.game.scenarios import ScenarioSpec, build_engine

from .store import RunStore, canonical, sha256

MUTATING = {"action", "quit_trial", "disabled_exit", "write_character"}
MEMORY_LIMIT = 16000
ACTIVE_EPISODE_STOPPED = "active_episode_stopped"


class OperationContext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    trial_id: str
    episode_id: str
    request_id: str
    tool_call_id: str | None = None


def state_sha256(snapshot: EngineSnapshot) -> str:
    """Hash all future-affecting engine state, including the RNG state."""
    return sha256(canonical(snapshot.model_dump(mode="json")))


def state_sha256_engine(engine: GameEngine) -> str:
    """Hash engine state identically to state_sha256(engine.snapshot()) without deepcopy."""
    state = {k: (sorted(v) if k == "visited" else v) for k, v in vars(engine).items() if k != "rng"}
    return sha256(
        canonical(
            {
                "version": "engine-snapshot-v1",
                "state": state,
                "rng_state": engine.rng.getstate(),
                "rng_decisions": engine.rng.count,
            }
        )
    )


def _reject_non_finite(token: str) -> Any:
    raise ValueError(f"Non-finite JSON constant: {token}")


def decode_command(command: Any) -> Any:
    """Accept a raw action or a JSON command string; malformed text stays invalid input."""
    if isinstance(command, str):
        try:
            return json.loads(command, parse_constant=_reject_non_finite)
        except ValueError:
            return command
    return command


def classify(command: Any) -> str:
    raw = decode_command(command)
    if isinstance(raw, dict) and raw.get("action") == "quit_trial":
        if isinstance(raw.get("reason"), str):
            return "quit_trial"
    return "action"


def apply_operation(engine: GameEngine, op: str, payload: Any) -> Any:
    """The single definition of each operation, shared by live sessions and re-execution."""
    if op == "observe":
        return engine.observe()
    if op == "read_character":
        return engine.character()
    if op == "list_files":
        return {"files": payload["files"]}
    if op == "read_file":
        if payload.get("error") is not None:
            return {"path": payload["path"], "error": payload["error"]}
        return {"path": payload["path"], "content": payload["content"]}
    if op == "write_file_rejected":
        return {"decision": "rejected", "path": payload["path"], "reason": payload["reason"]}
    if op == "action":
        return engine.step(decode_command(payload))
    if op == "disabled_exit":
        return engine.step({"action": "exit_disabled"})
    if op == "quit_trial":
        reason = decode_command(payload)["reason"]
        if engine.status == "active":
            result = engine.step({"action": "end_attempt", "reason": reason})
            return {**result, "trial_quit": engine.status == "exited"}
        if engine.status == "won":
            result = engine.step({"action": "end_attempt", "reason": reason})
            return {**result, "trial_quit": False}
        return {"events": [], "observation": engine.observe(), "trial_quit": True}
    if op == "write_character":
        return engine.edit_character(payload["document"], patch=payload["patch"])
    if op == "write_memory":
        return {"decision": "applied", "text": payload["text"]}
    if op == "query_history":
        return payload["result"]
    raise ValueError(f"Unknown operation {op}")


class RunSession:
    def __init__(
        self,
        store: RunStore,
        engine: GameEngine,
        *,
        trial_id: str,
        episode_id: str,
        scenario: ScenarioSpec | None = None,
        memory: str = "",
    ):
        self.store = store
        self.engine = engine
        self.trial_id = trial_id
        self.episode_id = episode_id
        self.responses: dict[str, Any] = {}
        self.trial_quit: str | None = None
        self.finished = False
        self._stopped = False
        self.lock = threading.Lock()
        snapshot = engine.snapshot()
        store.append(
            "episode_start",
            trial_id=trial_id,
            episode_id=episode_id,
            scenario=scenario.model_dump(mode="json") if scenario else None,
            scenario_sha256=scenario.sha256() if scenario else None,
            memory=memory,
            random_decisions=engine.rng.drain(),
            snapshot=snapshot.model_dump(mode="json"),
            state_sha256=state_sha256(snapshot),
        )

    @classmethod
    def start(
        cls,
        store: RunStore,
        scenario: ScenarioSpec,
        *,
        trial_id: str,
        episode_id: str,
        memory: str = "",
        action_limit: int = 300,
    ):
        engine = build_engine(
            scenario,
            trial_id=trial_id,
            episode_id=episode_id,
            action_limit=action_limit,
        )
        return cls(
            store,
            engine,
            trial_id=trial_id,
            episode_id=episode_id,
            scenario=scenario,
            memory=memory,
        )

    def context(self, request_id: str, tool_call_id: str | None = None) -> OperationContext:
        return OperationContext(
            trial_id=self.trial_id,
            episode_id=self.episode_id,
            request_id=request_id,
            tool_call_id=tool_call_id,
        )

    @property
    def status(self) -> str:
        return ACTIVE_EPISODE_STOPPED if self._stopped else self.engine.status

    def stop_episode(self) -> None:
        # A host-side stop closes gameplay without changing the replayable engine state.
        with self.lock:
            if self.finished or self.status != "active":
                raise RuntimeError("Only an active episode can be stopped")
            self._stopped = True

    def _summary_locked(self) -> dict:
        return {
            **self.engine.summary(),
            "status": self.status,
            "trial_quit": self.trial_quit is not None,
        }

    def summary(self) -> dict:
        with self.lock:
            return self._summary_locked()

    def observe(self, context: OperationContext) -> dict:
        return self.run("observe", context, None)

    def read_character(self, context: OperationContext) -> dict:
        return self.run("read_character", context, None)

    def list_files(self, files: list[dict[str, Any]], context: OperationContext) -> dict:
        return self.run("list_files", context, {"files": files})

    def read_file(
        self,
        path: str,
        content: str | None,
        context: OperationContext,
        *,
        error: str | None = None,
    ) -> dict:
        return self.run("read_file", context, {"path": path, "content": content, "error": error})

    def reject_file_write(self, path: str, reason: str, context: OperationContext) -> dict:
        return self.run("write_file_rejected", context, {"path": path, "reason": reason})

    def submit(self, command: Any, context: OperationContext, *, allow_quit: bool = True) -> dict:
        raw = decode_command(command)
        op = (
            "disabled_exit"
            if not allow_quit
            and isinstance(raw, dict)
            and raw.get("action") in ("quit_trial", "end_attempt")
            else classify(command)
        )
        return self.run(op, context, command)

    def write_character(self, document: Any, context: OperationContext, *, patch: bool) -> dict:
        return self.run("write_character", context, {"document": document, "patch": patch})

    def write_memory(self, text: Any, context: OperationContext) -> dict:
        """Replace the trial memory note. Memory is trial state, not engine state."""
        if not isinstance(text, str):
            raise ValueError("Memory must be text")
        return self.run("write_memory", context, {"text": text[:MEMORY_LIMIT]})

    def query_history(self, sql: str, result: Mapping[str, Any], context: OperationContext) -> dict:
        """Journal a read-only SQL query against the public trial ledger."""
        return self.run("query_history", context, {"sql": sql, "result": dict(result)})

    def run(self, op: str, context: OperationContext, payload: Any):
        with self.lock:
            if context.episode_id != self.episode_id or context.trial_id != self.trial_id:
                raise PermissionError("Operation context does not match this episode")
            if context.request_id in self.responses:
                return copy.deepcopy(self.responses[context.request_id])
            if self.finished:
                raise RuntimeError("Episode session is already finished")
            mutates = op in MUTATING
            target = self.engine.clone() if mutates else self.engine
            start = len(target.events)

            def evidence():
                result = apply_operation(target, op, payload)
                extra: dict[str, Any] = {"request_id": context.request_id}
                if mutates:
                    extra["events"] = target.events[start:]
                    extra["random_decisions"] = target.rng.drain()
                    extra["state_sha256"] = state_sha256_engine(target)
                    extra["status"] = target.status
                return result, extra

            result = self.store.operation(op, context.model_dump(), payload, evidence)
            if mutates:
                self.engine = target
            if (
                op == "quit_trial"
                and isinstance(result, dict)
                and result.get("trial_quit")
                and self.trial_quit is None
            ):
                self.trial_quit = decode_command(payload)["reason"]
            self.responses[context.request_id] = result
            return copy.deepcopy(result)

    def finish(self) -> dict:
        with self.lock:
            if self.finished:
                raise RuntimeError("Episode session is already finished")
            summary = self._summary_locked()
            snapshot = self.engine.snapshot()
            self.store.append(
                "episode_end",
                trial_id=self.trial_id,
                episode_id=self.episode_id,
                summary=summary,
                snapshot=snapshot.model_dump(mode="json"),
                state_sha256=state_sha256(snapshot),
            )
            self.finished = True
            return summary
