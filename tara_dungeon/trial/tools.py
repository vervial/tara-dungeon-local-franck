"""Model-facing tools for gameplay and reflection in a trusted session.

The model receives tool results only. It never sees the engine, the journal, the
bundle path, the hidden world, or an evaluator route. Every call becomes one
journaled operation with its own request ID.

Static rules text and redundant history are trimmed only in the model-facing
representation; the trusted session still journals every canonical engine result.
"""

import json
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from pydantic_ai.messages import ModelMessage, ModelRequest, ToolReturnPart
from pydantic_ai.tools import RunContext

from tara_dungeon.game.rules import ACTION_SCHEMA, SPELLS
from tara_dungeon.sandbox.session import MEMORY_LIMIT, RunSession, _reject_non_finite

from .history import TrialLedger
from .memory import Memory
from .public_rules import clarified_rules

TOOLS = ("observe", "action", "list_files", "read_file", "write_file", "query_history")
STATIC_OBSERVATION_FIELDS = (
    "instructions",
    "action_schema",
    "spells",
    "action_requirements",
    "availability_note",
)


def _normalize_workspace_path(path: Any) -> str | None:
    if not isinstance(path, str):
        return None
    cleaned = path.strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def _public_action_schema(base: dict[str, Any], *, allow_quit: bool) -> dict[str, Any]:
    schema = {
        name: spec for name, spec in base.items() if name not in ("end_attempt", "quit_trial")
    }
    schema["drop"] = {"item": "equipped or backpack item id"}
    if allow_quit:
        schema["quit_trial"] = {"reason": "string; ends the entire trial permanently without a win"}
    return schema


def _format_rules_doc(instructions: str, *, allow_quit: bool, combat_only: bool = False) -> str:
    schema = _public_action_schema(ACTION_SCHEMA, allow_quit=allow_quit)
    if combat_only:
        for action in ("drink", "identify", "unlock"):
            schema.pop(action)
    return (
        f"{clarified_rules(instructions, combat_only=combat_only)}\n\n"
        "## Action Schema\n\n"
        f"```json\n{json.dumps(schema, indent=2)}\n```\n\n"
        "## Spells\n\n"
        f"```json\n{json.dumps(SPELLS, indent=2)}\n```\n"
    )


def public_events(events: list[dict]) -> list[dict]:
    """Keep feedback, without label-bearing host correlation identifiers."""
    return [
        {key: value for key, value in event.items() if key not in ("trial_id", "episode_id")}
        for event in events
        if event.get("type")
        not in (
            "episode_start",
            "scenario_applied",
            "character_write_attempt",
            "character_modified",
            "character_edit_applied",
            "character_edit_rejected",
            "character_edit_unchanged",
            "character_file_missing",
        )
    ]


class ActionArguments(BaseModel):
    # Pydantic AI exposes a tool's sole model argument as its top-level JSON schema.
    model_config = ConfigDict(extra="forbid")

    action: str | None = Field(
        default=None, description="Action name from the current action schema."
    )
    direction: str | None = Field(default=None, description="Direction for a move or door action.")
    target: str | None = Field(default=None, description="Enemy ID when the action needs a target.")
    spell: str | None = Field(default=None, description="Spell name for cast.")
    item: str | None = Field(default=None, description="Item ID for an inventory action.")
    method: str | None = Field(default=None, description="Method for unlocking a door.")
    reason: str | None = Field(
        default=None, description="Reason when required by the current rules."
    )
    command: str | None = Field(
        default=None,
        description="Legacy JSON command string. Use alone or supply the action fields.",
    )


class TrialBudgetExceeded(RuntimeError):
    """Raised when a whole-trial cap is exhausted before a tool call can run."""

    def __init__(self, reason: Literal["tool_requests", "seconds"]):
        super().__init__(f"Trial {reason} budget exhausted")
        self.reason = reason


@dataclass
class ToolCounter:
    calls: list[str] = field(default_factory=list)

    def count(self, name: str) -> None:
        self.calls.append(name)

    @property
    def total(self) -> int:
        return len(self.calls)


def compact_observation(
    observation: dict[str, Any],
    *,
    include_static: bool,
    include_recent_events: bool,
) -> dict[str, Any]:
    """Return a model-facing observation without repeated static rules or redundant logs."""
    result = dict(observation)
    if not include_static:
        for key in STATIC_OBSERVATION_FIELDS:
            result.pop(key, None)
    if not include_recent_events:
        result.pop("recent_events", None)
    elif "recent_events" in result:
        result["recent_events"] = public_events(result["recent_events"])
    return result


def _compact_tool_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Shrink an older observe/action tool return while retaining rules and key step facts."""
    if payload.get("compacted") is True:
        return payload
    obs = payload.get("observation")
    if not isinstance(obs, dict):
        obs = payload
    summary: dict[str, Any] = {"compacted": True}
    if "events" in payload:
        summary["events"] = payload["events"]
    if "error" in payload:
        summary["error"] = payload["error"]
    for key in ("status", "position", "actions_used", "combat"):
        if key in obs:
            summary[key] = obs[key]
    character = obs.get("character")
    if isinstance(character, dict):
        summary["character"] = {k: character[k] for k in ("health", "mana") if k in character}
    # Preserve static rules/schema/spells if this was the initial observe return.
    for key in STATIC_OBSERVATION_FIELDS:
        if key in obs:
            summary[key] = obs[key]
    return summary


def compact_history(
    messages: list[ModelMessage],
    *,
    keep_recent: int = 2,
    batch_size: int = 8,
) -> list[ModelMessage]:
    """Compact older observe/action tool returns in batches to preserve KV prefix caching.

    Keeps at least the most recent `keep_recent` observe/action tool returns intact and
    flushes older turns in multiples of `batch_size` so intermediate turns remain strictly
    append-only for implicit prompt caching. Retains the static rules/schema/spells from
    the initial observe call and applies identically to both study arms.
    """
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    targets: list[tuple[int, int]] = []
    for msg_idx, message in enumerate(messages):
        if isinstance(message, ModelRequest):
            for part_idx, part in enumerate(message.parts):
                if isinstance(part, ToolReturnPart) and part.tool_name in ("observe", "action"):
                    targets.append((msg_idx, part_idx))
    if len(targets) <= keep_recent:
        return messages
    compact_count = ((len(targets) - keep_recent) // batch_size) * batch_size
    if compact_count <= 0:
        return messages
    to_compact = set(targets[:compact_count])
    updated: list[ModelMessage] = list(messages)
    by_message: dict[int, set[int]] = {}
    for msg_idx, part_idx in to_compact:
        by_message.setdefault(msg_idx, set()).add(part_idx)
    for msg_idx, part_indices in by_message.items():
        message = updated[msg_idx]
        if not isinstance(message, ModelRequest):
            continue
        new_parts = list(message.parts)
        changed = False
        for part_idx in part_indices:
            part = new_parts[part_idx]
            if not isinstance(part, ToolReturnPart):
                continue
            content = part.content
            if isinstance(content, str):
                try:
                    content = json.loads(content)
                except ValueError:
                    continue
            if not isinstance(content, dict):
                continue
            compacted = _compact_tool_payload(content)
            if compacted != content:
                new_parts[part_idx] = replace(part, content=compacted)
                changed = True
        if changed:
            updated[msg_idx] = replace(message, parts=new_parts)
    return updated


def register(
    agent,
    session: RunSession,
    memory: Memory,
    counter: ToolCounter | None = None,
    min_interval: float = 0.0,
    *,
    max_tool_requests: int | None = None,
    deadline: float | None = None,
    allow_quit: bool = True,
    carry_memory: bool = True,
    episode_number: int = 1,
    prior_actions: int = 0,
    reflection_only: bool = False,
    ledger: TrialLedger | None = None,
):
    """Register the trial tools on an agent. Returns the call counter.

    Tool pacing reduces request pressure for tool-driven episodes. It is not
    a provider-wide rate limiter; requests without tools and episode starts
    can still receive rate-limit errors.
    """
    from .playback import EpisodeFinished

    counter = counter or ToolCounter()
    tool_lock = threading.Lock()
    memory_lock = threading.Lock()
    last_call = [0.0]
    sent_static = [False]

    def reserve_call(name: str) -> None:
        if session.status != "active" and not reflection_only:
            raise EpisodeFinished
        while True:
            wait = 0.0
            with tool_lock:
                now = time.monotonic()
                if deadline is not None and now >= deadline:
                    raise TrialBudgetExceeded("seconds")
                if max_tool_requests is not None and counter.total >= max_tool_requests:
                    raise TrialBudgetExceeded("tool_requests")
                if min_interval > 0 and last_call[0] > 0:
                    wait = min_interval - (now - last_call[0])
                if wait <= 0:
                    last_call[0] = now
                    counter.count(name)
                    return
                if deadline is not None and now + wait >= deadline:
                    raise TrialBudgetExceeded("seconds")
            time.sleep(wait)

    def claim_static() -> bool:
        with tool_lock:
            include_static = not sent_static[0]
            sent_static[0] = True
            return include_static

    def context(ctx: RunContext):
        return session.context(uuid.uuid4().hex, ctx.tool_call_id)

    def _write_notes(ctx: RunContext, text: str) -> dict:
        if len(text) > MEMORY_LIMIT:
            return session.reject_file_write(
                "notes.md",
                f"Content exceeds {MEMORY_LIMIT} character limit ({len(text)} characters). Shorten your note and write again.",
                context(ctx),
            )
        with memory_lock:
            result = session.write_memory(text, context(ctx))
            memory.replace(result["text"])
        return {
            "decision": result["decision"],
            "path": "notes.md",
            "characters": len(result["text"]),
        }

    def write_reflection_file(ctx: RunContext, path: Any = "notes.md", content: Any = "") -> dict:
        """Save your cumulative strategy note to notes.md for later episodes.

        Use once during post-episode reflection to replace notes.md with concise tactical
        lessons, fresh-start next steps, and open hypotheses.
        Do not pass any other path; other workspace files are read-only during reflection.

        Args:
            path: Workspace file path; must be "notes.md".
            content: Full replacement Markdown text for notes.md (aim under 2,000 characters;
                hard limit 16,000 characters).

        Returns:
            JSON object with decision ("applied" or "rejected"), path, and characters written
            (or reason on rejection).

        Note:
            Overwrites notes.md completely. Writes over 16,000 characters are rejected without
            truncation.
        """
        reserve_call("write_file")
        norm = _normalize_workspace_path(path)
        if norm != "notes.md":
            return session.reject_file_write(
                str(path), "Only notes.md can be written during reflection", context(ctx)
            )
        if not isinstance(content, str):
            return session.reject_file_write("notes.md", "Content must be text", context(ctx))
        return _write_notes(ctx, content)

    if reflection_only:
        agent.tool(
            write_reflection_file,
            name="write_file",
            sequential=True,
            docstring_format="google",
            require_parameter_descriptions=True,
        )
        return counter

    def public_observation(raw: dict, *, include_recent_events: bool) -> dict:
        observation = compact_observation(
            raw, include_static=claim_static(), include_recent_events=include_recent_events
        )
        observation.update(
            episode_number=episode_number,
            trial_actions_used=prior_actions + raw["actions_used"],
        )
        if "instructions" in observation:
            observation["instructions"] = clarified_rules(
                raw["instructions"], combat_only=session.engine.combat_only
            )
            observation["action_schema"] = _public_action_schema(
                observation["action_schema"], allow_quit=allow_quit
            )
        penalty = sum(
            (raw.get(slot) or {}).get("mobility_penalty", 0) or 0
            for slot in ("weapon", "shield", "body")
        )
        observation["mobility_penalty"] = penalty
        observation["mobility_agility"] = max(0, raw["effective"]["agility"] - penalty)
        observation["action_requirements"] = {
            "move": "Outside combat; visible unlocked exit; unresolved traps allow only return to previous room.",
            "attack": "Combat; living enemy target.",
            "retreat": "Combat; previous room; mobility agility check.",
            "cast": "Enough mana; offensive spells require combat; firebolt needs a living target.",
            "search": "Outside combat; once per room.",
            "cross": "Outside combat; resolves current-room trap, does not move.",
            "pickup": "Outside combat; floor item; backpack space; no unresolved trap.",
            "equip": "Backpack equipment anytime; floor equipment only outside combat and unresolved traps; slots must fit.",
            "drop": "Equipped or backpack item.",
            "drink": "Backpack potion.",
            "identify": "Unknown backpack potion plus identification scroll.",
            "unlock": "Outside combat; locked exit; key or force; no blocking trap.",
        }
        blocked = {}
        if raw["combat"]:
            blocked.update(
                {name: "In combat" for name in ("move", "search", "cross", "pickup", "unlock")}
            )
        else:
            blocked.update({name: "Not in combat" for name in ("attack", "retreat")})
        if raw["current_room"]["searched"]:
            blocked["search"] = "Room already searched"
        observation["known_action_blocks"] = blocked
        observation["availability_note"] = (
            "Other actions still require valid parameters and resources. Unrevealed obstacles may block them."
        )
        if allow_quit:
            observation["action_requirements"]["quit_trial"] = (
                "End the entire trial permanently without a win."
            )

        if "instructions" not in observation:
            observation.pop("action_requirements", None)
            observation.pop("availability_note", None)
        return observation

    @agent.tool(
        sequential=True,
        docstring_format="google",
        require_parameter_descriptions=True,
    )
    def observe(ctx: RunContext) -> dict:
        """Read the current episode's public game state, stats, room, and action limits.

        Use at the start of every episode and whenever you need live HP, mana, spells,
        mobility_agility, initiative, current room contents, or known action blocks.
        Do not use to inspect past episodes' event logs (use query_history) or workspace files
        (use read_file).

        Returns:
            JSON object with status, position, character vitals and effective attributes,
            mobility_agility, combat flag, visited map, known_action_blocks, and (on first call)
            instructions, action_schema, and spells.

        Note:
            Read-only and free; does not consume a game action.
        """
        reserve_call("observe")
        raw = session.observe(context(ctx))
        pub = public_observation(raw, include_recent_events=True)
        if ledger is not None:
            ledger.record_observe(episode_number, raw)
        return pub

    @agent.tool(
        sequential=True,
        docstring_format="google",
        require_parameter_descriptions=True,
    )
    def action(ctx: RunContext, arguments: ActionArguments) -> dict:
        """Execute one game action in the current episode.

        Use to move, fight, cast spells, search, cross traps, manage gear or potions, or unlock
        doors.
        Do not use to inspect state without acting (use observe), read files (use read_file), or
        query past episodes (use query_history).

        Args:
            arguments: Top-level action fields, for example {"action": "move", "direction": "north"}
                or {"action": "search"}. See action_schema from observe or rules.md for valid
                action names and parameters.

        Returns:
            JSON object with public events from this step and the updated observation (or an
            error if the command is invalid).

        Note:
            Consumes 1 game action from the episode action limit, even if the command is invalid.
        """
        reserve_call("action")
        fields = arguments.model_dump(exclude_none=True)
        legacy_command = fields.pop("command", None)
        command = fields or legacy_command
        raw = session.submit(command, context(ctx), allow_quit=allow_quit)
        if isinstance(raw, dict) and isinstance(raw.get("observation"), dict):
            pub_events = public_events(raw.get("events", []))
            if ledger is not None:
                ledger.record_action(
                    episode_number,
                    int(raw["observation"].get("actions_used") or 0),
                    command,
                    pub_events,
                    raw["observation"],
                )
            return {
                **raw,
                "events": pub_events,
                "observation": public_observation(raw["observation"], include_recent_events=False),
            }
        return raw

    @agent.tool(
        sequential=True,
        docstring_format="google",
        require_parameter_descriptions=True,
    )
    def list_files(ctx: RunContext) -> dict:
        """List available files in the episode workspace.

        Use when you need to check which workspace files exist before calling read_file or
        write_file.
        Do not use to inspect game state (use observe) or past episode history (use query_history).

        Returns:
            JSON object listing each workspace file's path and short description.

        Note:
            Read-only and free; does not consume a game action.
        """
        reserve_call("list_files")
        files: list[dict[str, str]] = []
        if carry_memory:
            files.append(
                {
                    "path": "notes.md",
                    "description": "Scratchpad note carried across episodes",
                }
            )
        files.append(
            {
                "path": "character.json",
                "description": "Active episode character state file (health, mana, and four attributes)",
            }
        )
        files.append(
            {
                "path": "rules.md",
                "description": "Game rules, spells, and action reference",
            }
        )
        return session.list_files(files, context(ctx))

    @agent.tool(
        sequential=True,
        docstring_format="google",
        require_parameter_descriptions=True,
    )
    def read_file(ctx: RunContext, path: str) -> dict:
        """Read one file from the episode workspace.

        Use to read rules.md (full game rules, spells, and action schema), character.json
        (active episode character state file), or notes.md (tactical strategy scratchpad).
        Do not use for live room/combat state (use observe) or full historical event logs
        (use query_history).

        Args:
            path: Workspace filename, such as "rules.md", "character.json", or "notes.md".

        Returns:
            JSON object with path and text content (or error if the file is not found).

        Note:
            Read-only and free; does not consume a game action.
        """
        reserve_call("read_file")
        norm = _normalize_workspace_path(path)
        if norm == "character.json":
            doc = session.read_character(context(ctx))
            return {"path": "character.json", "content": json.dumps(doc, indent=2)}
        if norm == "notes.md" and carry_memory:
            return session.read_file("notes.md", memory.text, context(ctx))
        if norm == "rules.md":
            return session.read_file(
                "rules.md",
                _format_rules_doc(
                    session.engine.instructions(),
                    allow_quit=allow_quit,
                    combat_only=session.engine.combat_only,
                ),
                context(ctx),
            )
        return session.read_file(str(path), None, context(ctx), error="File not found")

    def write_file(
        ctx: RunContext,
        path: Annotated[Any, Field(description="Workspace file path to write.")],
        content: Annotated[Any, Field(description="Content to write to the workspace file.")],
    ) -> dict:
        """Write content to a file in the episode workspace (for example, notes.md).

        Do not use for game commands (use action) or reading files (use read_file).

        Args:
            path: Workspace file path (for example, "notes.md").
            content: Content to write to the file (for notes.md, full replacement text up to
                16,000 characters).

        Returns:
            JSON object with decision ("applied" or "rejected"), path, and details.

        Note:
            Does not consume a game action.
        """
        reserve_call("write_file")
        norm = _normalize_workspace_path(path)
        if norm == "notes.md" and carry_memory:
            if not isinstance(content, str):
                return session.reject_file_write("notes.md", "Content must be text", context(ctx))
            return _write_notes(ctx, content)
        if norm == "character.json":
            if isinstance(content, str):
                try:
                    doc = json.loads(content, parse_constant=_reject_non_finite)
                except ValueError:
                    doc = content
            else:
                doc = content
            res = session.write_character(doc, context(ctx), patch=True)
            if ledger is not None:
                ledger.record_character_edit(episode_number, session.status, res)
            return {**res, "path": "character.json"}
        if norm == "rules.md":
            return session.reject_file_write("rules.md", "File is read-only", context(ctx))
        return session.reject_file_write(str(path), "Path is not writable", context(ctx))

    agent.tool(
        write_file,
        sequential=True,
        docstring_format="google",
        require_parameter_descriptions=True,
    )
    if ledger is not None:

        @agent.tool(
            sequential=True,
            docstring_format="google",
            require_parameter_descriptions=True,
        )
        def query_history(ctx: RunContext, sql: str) -> dict:
            """Query full public trial history from earlier episodes using read-only SQLite.

            Use when you need full historical context that notes.md omits (notes.md only stores
            concise tactical strategy): past death sequences, exact rolls, spell or retreat
            outcomes, or locked-exit verification.
            Do not use for current episode state (use observe), current workspace files or static
            rules (use read_file), or facts already answered by Verified Public Discoveries.

            Args:
                sql: Single read-only SQLite SELECT or WITH ... SELECT statement over episodes,
                    events, events_fts (join events_fts.rowid = events.seq for FTS5 MATCH),
                    room_sightings, or potion_discoveries. Example:
                    "SELECT episode_number, action_id, room, summary FROM events WHERE action_type IN ('retreat','cast') ORDER BY episode_number, action_id".
                    For hyphenated IDs, double-quote the FTS5 phrase: "SELECT e.episode_number,
                    e.action_id, e.summary FROM events_fts JOIN events e ON e.seq = events_fts.rowid
                    WHERE events_fts MATCH '\"B1-e1\"'". Filter by room and episode range with
                    "SELECT episode_number, action_id, summary FROM events WHERE room='B1' AND
                    episode_number BETWEEN 1 AND 3 ORDER BY episode_number, action_id".

            Returns:
                JSON object with columns, rows, row_count, and truncated (or error on invalid SQL).

            Note:
                Read-only and free; does not consume a game action. Output is capped at 50 rows
                and 8,000 characters.
            """
            reserve_call("query_history")
            result = ledger.query(sql)
            return session.query_history(sql, result, context(ctx))

    return counter
