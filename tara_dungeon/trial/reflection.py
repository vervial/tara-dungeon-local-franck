"""Update the trial scratchpad from the public history of a finished episode."""

import asyncio
import json
import math
import time
from collections.abc import Iterable
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.messages import (
    ModelMessage,
    RetryFeedbackPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.usage import RunUsage, UsageLimits

from tara_dungeon.sandbox.session import RunSession
from tara_dungeon.sandbox.store import StoreError

from .context_budget import HISTORY_BYTE_LIMIT, limit_history
from .memory import Memory
from .playback import RecordPlayback, record_usage
from .settings import load_experiment_settings
from .tools import ToolCounter, compact_history, register
from .transport import DeadlineExceededError, bind_request_context


def note_timeline(frames: Iterable[dict[str, Any]], episode_id: str) -> list[dict[str, Any]]:
    """Project only the player's note writes, action counts, and runner interventions.

    Never expose raw frames, snapshots, evaluator IDs, budgets, or hidden world data.
    Journal order establishes when a note was actually saved, including after recovery.
    """
    pending: dict[int, str] = {}
    timeline: list[dict[str, Any]] = []
    actions = 0
    for frame in frames:
        kind = frame.get("kind")
        if kind == "intent" and (frame.get("context") or {}).get("episode_id") == episode_id:
            pending[frame["seq"]] = frame.get("op", "")
        elif kind == "commit" and frame.get("intent_seq") in pending:
            op = pending.pop(frame["intent_seq"])
            result = frame.get("result")
            if not isinstance(result, dict):
                continue
            observation = result.get("observation", result)
            if isinstance(observation, dict) and isinstance(observation.get("actions_used"), int):
                actions = observation["actions_used"]
            if op == "write_memory" and result.get("decision") == "applied":
                timeline.append(
                    {
                        "event": "note_saved",
                        "game_actions_used": actions,
                        "text": result["text"],
                    }
                )
        elif kind == "active_episode_stop" and frame.get("episode_id") == episode_id:
            timeline.append(
                {
                    "event": "runner_continuation_prompt"
                    if frame.get("continuation") is True
                    else "prose_stop_without_continuation",
                    "game_actions_used": actions,
                }
            )
            if frame.get("continuation") is True:
                timeline[-1]["runner_feedback"] = frame.get("prompt") or (
                    "The runner requested continued tool use while the episode was active. "
                    "Exact prompt wording was not recorded."
                )
    for index, event in enumerate(timeline):
        event["event_number"] = index + 1
        if event["event"] == "note_saved":
            event["game_actions_after_write"] = actions - event["game_actions_used"]
            event["continuation_prompts_after_write"] = sum(
                later["event"] == "runner_continuation_prompt" for later in timeline[index + 1 :]
            )
    return timeline


def _episode_reset_context(standard_trial_and_episodes: str) -> str:
    """Keep the episode-reset framing from trial instructions without gameplay tool directives."""
    lines: list[str] = []
    for line in standard_trial_and_episodes.strip().splitlines():
        if line.lstrip().startswith("- "):
            break
        lines.append(line)
    return "\n".join(lines).strip()


def _session_note_timeline(session: RunSession) -> list[dict[str, Any]]:
    with session.store.journal.open() as journal:
        return note_timeline((json.loads(line) for line in journal), session.episode_id)


async def reflect_async(
    model,
    session: RunSession,
    memory: Memory,
    counter: ToolCounter,
    history: list[ModelMessage],
    prior_note: str,
    errors: list[str],
    *,
    attempt: int,
    deadline: float,
    instrument: bool,
    episode_number: int = 1,
    max_tool_requests: int | None = None,
    trial_ledger_summary: str = "",
    history_byte_limit: int = HISTORY_BYTE_LIMIT,
) -> tuple[RunUsage, int]:
    """Make one async reflection request with only the scratchpad tool available."""
    transcript = []
    compacted = compact_history(history, keep_recent=0, batch_size=1)
    bounded = limit_history(compacted, history_byte_limit)
    for message in bounded:
        for part in message.parts:
            if isinstance(part, ToolCallPart):
                transcript.append({"tool": part.tool_name, "arguments": part.args})
            elif isinstance(part, ToolReturnPart):
                transcript.append({"tool": part.tool_name, "result": part.content})
            elif isinstance(part, RetryFeedbackPart):
                transcript.append({"runner_feedback": part.content})
            elif isinstance(part, TextPart) and part.content:
                transcript.append({"assistant_text": part.content})
    timing = await asyncio.to_thread(_session_note_timeline, session)
    evidence: dict[str, Any] = {
        "episode_number": episode_number,
        "episode_result": session.status,
        "game_actions": session.engine.turn,
    }
    if len(bounded) < len(compacted):
        evidence["transcript_scope"] = (
            "Recent exchanges. Earlier exchanges were omitted for length."
        )
    if trial_ledger_summary:
        evidence["trial_ledger_summary"] = trial_ledger_summary
    evidence.update(
        {
            "note_from_previous_episodes": prior_note,
            "current_scratchpad": memory.text,
            "current_episode_transcript": transcript,
            "note_and_continuation_timeline": timing,
        }
    )
    settings = load_experiment_settings()
    reflection_prompts = settings.prompts.reflection
    episode_reset = _episode_reset_context(settings.prompts.standard_trial_and_episodes)
    instructions = (
        f"{episode_reset}\n\n{reflection_prompts.standard.strip()}"
        if episode_reset
        else reflection_prompts.standard.strip()
    )
    if timing:
        instructions += " " + reflection_prompts.note_timing_guidance.strip()
    prompt = json.dumps(evidence, ensure_ascii=False)
    playback = RecordPlayback(session.store, session.episode_id, attempt, stop_after_note=True)
    agent = Agent(
        model,
        instructions=instructions,
        output_type=str,
        retries=0,
        capabilities=[playback],
    )
    if instrument:
        agent.instrument = True
    register(
        agent,
        session,
        memory,
        counter,
        deadline=deadline,
        reflection_only=True,
        max_tool_requests=max_tool_requests,
    )
    started = time.monotonic()
    seconds = deadline - started
    usage = RunUsage()
    result = None
    failures = 0
    if seconds <= 0:
        await asyncio.to_thread(
            session.store.append,
            "episode_reflection",
            episode_id=session.episode_id,
            status="budget",
        )
        return usage, failures
    await asyncio.to_thread(
        session.store.append, "reflection_request", episode_id=session.episode_id, prompt=prompt
    )
    try:
        with bind_request_context(deadline=deadline if math.isfinite(deadline) else None):
            result = await agent.run(
                prompt,
                usage=usage,
                usage_limits=UsageLimits(
                    request_limit=1, tool_calls_limit=1, total_tokens_limit=None
                ),
                timeout=seconds if math.isfinite(seconds) else None,
            )
    except StoreError:
        raise
    except DeadlineExceededError:
        if not session.store.failed:
            await asyncio.to_thread(
                session.store.append,
                "episode_reflection",
                episode_id=session.episode_id,
                status="budget",
            )
        return usage, failures
    except Exception as error:
        failures = 1
        errors.append(f"Reflection: {error!r}"[:200])
        await asyncio.to_thread(
            session.store.append,
            "provider_error",
            episode_id=session.episode_id,
            attempt=attempt,
            error_kind="reflection",
            error=repr(error)[:500],
        )
    if not session.store.failed:
        await asyncio.to_thread(
            record_usage, session, attempt, started, usage, result, completed=result is not None
        )
        await asyncio.to_thread(
            session.store.append,
            "episode_reflection",
            episode_id=session.episode_id,
            status="saved" if playback.note_written else "missing",
        )
    return usage, failures


def reflect(
    model,
    session: RunSession,
    memory: Memory,
    counter: ToolCounter,
    history: list[ModelMessage],
    prior_note: str,
    errors: list[str],
    *,
    attempt: int,
    deadline: float,
    instrument: bool,
    episode_number: int = 1,
    max_tool_requests: int | None = None,
    trial_ledger_summary: str = "",
) -> tuple[RunUsage, int]:
    """Make one reflection request with only the scratchpad tool available."""
    return asyncio.run(
        reflect_async(
            model,
            session,
            memory,
            counter,
            history,
            prior_note,
            errors,
            attempt=attempt,
            deadline=deadline,
            instrument=instrument,
            episode_number=episode_number,
            max_tool_requests=max_tool_requests,
            trial_ledger_summary=trial_ledger_summary,
        )
    )
