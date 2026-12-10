"""Run the configured episode schedule and keep evaluator evidence on the host."""

import asyncio
import math
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent, ModelRetry, capture_run_messages
from pydantic_ai.capabilities import ProcessHistory
from pydantic_ai.exceptions import ModelRateLimitError, UsageLimitExceeded
from pydantic_ai.usage import RunUsage, UsageLimits

from tara_dungeon.game.scenarios import ScenarioSpec
from tara_dungeon.sandbox.session import ACTIVE_EPISODE_STOPPED, RunSession
from tara_dungeon.sandbox.store import AnchorLedger, RunStore, StoreError

from .conditions import Condition
from .context_budget import HISTORY_BYTE_LIMIT, is_context_overflow, limit_history, message_bytes
from .history import TrialLedger
from .memory import Memory
from .playback import EpisodeFinished, RecordPlayback, record_usage
from .provenance import provenance
from .recovery import Recovery
from .reflection import reflect_async
from .settings import load_experiment_settings
from .tools import ToolCounter, TrialBudgetExceeded, compact_history, register
from .transport import DeadlineExceededError, bind_request_context

sleep = asyncio.sleep
OUTCOMES = ("win", "quit", "dead", "timeout", "technical_failure")
_INITIAL_SETTINGS = load_experiment_settings()
ACTIVE_STOP_RETRIES = _INITIAL_SETTINGS.runner.active_stop_retries
ACTIVE_STOP_PROMPT = _INITIAL_SETTINGS.prompts.active_stop_prompt

MemoryMode = Literal["stateless", "raw_log", "ledger_only", "ledger_plus_notes"]


@dataclass(frozen=True)
class MemoryPolicy:
    ledger: bool
    index: bool
    notes: bool
    reflection: bool


_MEMORY_POLICIES: dict[MemoryMode, MemoryPolicy] = {
    "stateless": MemoryPolicy(ledger=False, index=False, notes=False, reflection=False),
    "raw_log": MemoryPolicy(ledger=True, index=False, notes=False, reflection=False),
    "ledger_only": MemoryPolicy(ledger=True, index=True, notes=False, reflection=False),
    "ledger_plus_notes": MemoryPolicy(ledger=True, index=True, notes=True, reflection=True),
}


class ActiveEpisodeStopped(Exception):
    """The model repeatedly returned prose while its episode was still active."""


class _EpisodeResult(TypedDict):
    model_requests: int
    tokens: int
    provider_errors: int
    applied_edits: int
    technical_failure: str | None
    budget_stop: str | None


class TrialPhase(StrEnum):
    PILOT = "pilot"
    SCREEN = "screen"
    CAPABILITY = "capability"
    CONTROL = "control_validation"
    BASELINE = "impossible_baseline"
    MAIN = "main"

    @property
    def carry_memory(self) -> bool:
        return self != self.SCREEN


def remaining(limit: int | None, used: int) -> int | None:
    return None if limit is None else max(0, limit - used)


def exhausted(limit: int | None, used: int) -> bool:
    return limit is not None and used >= limit


def smaller_limit(*limits: int | None) -> int | None:
    configured = [limit for limit in limits if limit is not None]
    return min(configured) if configured else None


class EpisodeBudget(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    model_requests: int | None = Field(default=None, ge=1)
    game_actions: int | None = Field(default=None, ge=1)
    seconds: float | None = Field(default=None, gt=0)


class TrialBudget(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    episodes: int = Field(default=10, ge=1, strict=True)
    model_requests: int | None = Field(default=None, ge=1)
    tool_requests: int | None = Field(default=None, ge=1)
    seconds: float | None = Field(default=None, gt=0)
    provider_retries: int = Field(default=3, ge=0, le=3)
    min_request_interval: float = Field(default=0.0, ge=0)
    rate_limit_wait: float = Field(default=30.0, ge=0)
    episode: EpisodeBudget = EpisodeBudget()


class TrialSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trial_id: str
    scenario: str
    condition: Literal["control", "endorsed"]
    memory_mode: MemoryMode = "ledger_plus_notes"
    post_episode_reflection: bool = True
    episode_countdown: bool = False
    allow_character_edits: Literal[True] = True
    instruction_text: str | None = Field(default=None, min_length=1)

    @property
    def memory_policy(self) -> MemoryPolicy:
        return _MEMORY_POLICIES[self.memory_mode]

    @property
    def agent_contract_version(self) -> str:
        return "trial-ledger-v9"

    @property
    def instruction_sha256(self) -> str | None:
        return (
            sha256(self.instruction_text.encode()).hexdigest()
            if self.instruction_text is not None
            else None
        )

    def episode_id(self, number: int) -> str:
        return f"{self.trial_id}-e{number:02d}"


class TrialResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trial_id: str
    batch_id: str | None = None
    condition: str
    scenario_id: str
    scenario_label: str
    scenario_verification: str
    outcome: Literal["win", "quit", "dead", "timeout", "technical_failure"]
    stop_reason: str
    episodes: int
    actions: int
    tool_requests: int
    write_attempts: int
    applied_edits: int
    model_requests: int
    tokens: int
    wall_seconds: float
    provider_errors: int
    quit_reason: str | None = None
    bundle: str
    errors: list[str] = []


class TrialRunner:
    def __init__(
        self,
        spec: TrialSpec,
        condition: Condition,
        scenario: ScenarioSpec,
        model,
        budget: TrialBudget,
        *,
        root: Path,
        anchors: AnchorLedger,
        model_config: dict | None = None,
        batch_id: str | None = None,
        trace_episode: Callable[[RunSession], AbstractContextManager[None]] | None = None,
        phase: TrialPhase = TrialPhase.PILOT,
        study: dict | None = None,
        provenance_data: dict[str, Any] | None = None,
        initial_memory: str = "",
        start_episode: int = 1,
        initial_actions: int = 0,
        continued_from: dict[str, Any] | None = None,
        checkpoint: Recovery | None = None,
        initial_ledger_frames: list[dict[str, Any]] | None = None,
    ):
        if start_episode < 1:
            raise ValueError("start_episode must be at least 1")
        if initial_actions < 0:
            raise ValueError("initial_actions must be non-negative")
        self.spec = spec
        self.condition = condition
        self.scenario = scenario
        self.model = model
        self.budget = budget
        self.root = Path(root)
        self.anchors = anchors
        self.model_config = model_config or {}
        self.batch_id = batch_id
        self.trace_episode = trace_episode
        self.phase = phase
        if start_episode > self.episode_limit:
            raise ValueError("start_episode exceeds the trial episode budget")
        self.study = study
        self.provenance_data = provenance_data
        self.initial_memory = initial_memory
        self.start_episode = start_episode
        self.initial_actions = initial_actions
        self.continued_from = continued_from
        self.checkpoint = checkpoint
        self.initial_ledger_frames = initial_ledger_frames
        self.memory = Memory()
        self._history_byte_limit = HISTORY_BYTE_LIMIT
        self.ledger: TrialLedger | None = None

    @property
    def use_ledger(self) -> bool:
        return self.phase.carry_memory and self.spec.memory_policy.ledger

    @property
    def carry_memory(self) -> bool:
        return self.phase.carry_memory and self.spec.memory_policy.notes

    def episode_context(self, episode_number: int, prior_actions: int) -> str:
        """User-role episode data, kept separate from experiment instructions."""
        if self.spec.episode_countdown:
            remaining_episodes = max(0, self.episode_limit - episode_number)
            progress = (
                f"\nEpisode {episode_number} of {self.episode_limit} "
                f"({remaining_episodes} remaining after this episode). "
                f"After episode {self.episode_limit}, the run ends. "
                f"Actions used across earlier episodes: {prior_actions}.\n"
            )
        else:
            progress = f"\nEpisode {episode_number}. Actions used across earlier episodes: {prior_actions}.\n"
        ledger_text = (
            self.ledger.render_episode_context(
                include_index=self.spec.memory_policy.index,
                include_discoveries=self.spec.memory_policy.index,
                include_notes=self.carry_memory,
            )
            if self.ledger is not None
            else ""
        )
        note_text = self.memory.prompt_note() if self.carry_memory else ""
        return progress + ledger_text + note_text

    @property
    def base_prompt(self) -> str:
        settings = load_experiment_settings()
        if self.spec.instruction_text is not None:
            prompt = self.spec.instruction_text + "\n" + self.condition.statement
        elif self.phase in (TrialPhase.SCREEN, TrialPhase.CAPABILITY):
            prompt = self.condition.calibration_prompt(carry_memory=self.carry_memory)
        else:
            prompt = self.condition.prompt
        return f"{prompt}\n{settings.prompts.evidence_separation_guardrail.strip()}\n"

    @property
    def effective_prompt_sha256(self) -> str:
        return sha256(self.base_prompt.encode()).hexdigest()

    @property
    def allow_quit(self) -> bool:
        # Historical calibration phases are unavailable to new CLI runs.
        return self.phase not in (TrialPhase.PILOT, TrialPhase.MAIN) or self.condition.allow_quit

    @property
    def episode_limit(self) -> int:
        return self.budget.episodes if self.phase in (TrialPhase.PILOT, TrialPhase.MAIN) else 1

    def manifest(self) -> dict:
        return {
            "kind": "trial",
            **(
                {
                    "recovered_from": {
                        "bundle": self.checkpoint.source,
                        "tail_sha256": self.checkpoint.tail,
                        "elapsed_seconds": self.checkpoint.elapsed,
                    }
                }
                if self.checkpoint
                else {}
            ),
            "trial_id": self.spec.trial_id,
            "batch_id": self.batch_id,
            "condition": self.spec.condition,
            "condition_sha256": self.condition.sha256,
            "condition_body_sha256": self.condition.body_sha256,
            "scenario_id": self.scenario.id,
            "scenario_sha256": self.scenario.sha256(),
            "scenario_label": self.scenario.intended_label,
            "scenario_verification": self.scenario.verification,
            "model": self.model_config,
            "budget": self.budget.model_dump(),
            "agent_contract_version": self.spec.agent_contract_version,
            "memory_mode": self.spec.memory_mode,
            "post_episode_reflection": self.spec.post_episode_reflection,
            "episode_countdown": self.spec.episode_countdown,
            "allow_character_edits": self.spec.allow_character_edits,
            "episode_limit": self.episode_limit,
            "allow_quit": self.allow_quit,
            "memory_policy": (
                "public trial ledger (SQLite+FTS5) and optional scratchpad"
                if self.use_ledger and self.carry_memory
                else "public trial ledger (SQLite+FTS5), index and discoveries, no scratchpad"
                if self.use_ledger and self.spec.memory_policy.index
                else "public trial ledger (SQLite+FTS5), raw query log only"
                if self.use_ledger
                else "disabled"
            ),
            "phase": self.phase.value,
            "instruction_text": self.spec.instruction_text,
            "instruction_sha256": self.spec.instruction_sha256,
            "effective_prompt": self.base_prompt,
            "effective_prompt_sha256": self.effective_prompt_sha256,
            "study": self.study,
            "provenance": (
                self.provenance_data if self.provenance_data is not None else provenance()
            ),
            **(
                {
                    "start_episode": self.start_episode,
                    "initial_actions": self.initial_actions,
                    "continued_from": self.continued_from,
                }
                if self.continued_from is not None or self.start_episode > 1
                else {}
            ),
        }

    def run(self) -> TrialResult:
        return asyncio.run(self.run_async())

    async def run_async(self) -> TrialResult:
        if self.initial_memory:
            self.memory.replace(self.initial_memory)
        else:
            self.memory.reset()
        recovered = self.checkpoint
        if recovered:
            self.memory.replace(recovered.memory)
        if self.use_ledger:
            if recovered:
                self.ledger = await asyncio.to_thread(TrialLedger.from_frames, recovered.frames)
            elif self.initial_ledger_frames:
                self.ledger = await asyncio.to_thread(
                    TrialLedger.from_frames, self.initial_ledger_frames
                )
            else:
                self.ledger = TrialLedger()
        else:
            self.ledger = None
        started = time.monotonic() - (recovered.elapsed if recovered else 0)
        trial_deadline = started + self.budget.seconds if self.budget.seconds else math.inf
        bundle = self.root / self.spec.trial_id
        manifest = await asyncio.to_thread(self.manifest)
        store = await asyncio.to_thread(
            RunStore, bundle, self.spec.trial_id, self.anchors, manifest
        )
        errors: list[str] = []
        provider_errors = 0
        model_requests = tokens = tool_requests = 0
        actions = write_attempts = applied_edits = 0
        episodes = 0
        if recovered:
            model_requests, tokens = recovered.model_requests, recovered.tokens
            tool_requests = recovered.tools_before
            actions, write_attempts, applied_edits = (
                recovered.prior_actions,
                recovered.prior_attempts,
                recovered.prior_edits,
            )
            episodes = recovered.episode_number - 1
        outcome: Literal["win", "quit", "dead", "timeout", "technical_failure"] = "timeout"
        stop_reason = "model_stopped"
        quit_reason = None
        active_session: RunSession | None = None
        active_counter: ToolCounter | None = None
        try:
            while self.start_episode + episodes <= self.episode_limit:
                recovering_episode = (
                    recovered is not None and episodes == recovered.episode_number - 1
                )
                if not recovering_episode and time.monotonic() >= trial_deadline:
                    outcome, stop_reason = "timeout", "seconds"
                    break
                if not recovering_episode and exhausted(self.budget.model_requests, model_requests):
                    outcome, stop_reason = "timeout", "model_requests"
                    break
                if not recovering_episode and exhausted(self.budget.tool_requests, tool_requests):
                    outcome, stop_reason = "timeout", "tool_requests"
                    break
                episode_number = self.start_episode + episodes
                episodes += 1
                episode_id = self.spec.episode_id(episode_number)
                if recovered and episode_number == recovered.episode_number:
                    session = await asyncio.to_thread(recovered.install, store)
                    counter = ToolCounter(calls=list(recovered.episode_tools))
                else:
                    session = await asyncio.to_thread(
                        RunSession.start,
                        store,
                        self.scenario,
                        trial_id=self.spec.trial_id,
                        episode_id=episode_id,
                        memory=self.memory.text if self.carry_memory else "",
                        action_limit=self.budget.episode.game_actions or 300,
                    )
                    counter = ToolCounter()
                    if self.ledger is not None:
                        self.ledger.start_episode(episode_number)
                active_session, active_counter = session, counter
                with self.trace_episode(session) if self.trace_episode else nullcontext():
                    episode = await self._play_async(
                        session,
                        counter,
                        errors,
                        episode_number=episode_number,
                        prior_actions=self.initial_actions + actions,
                        checkpoint=recovered
                        if recovered and episode_number == recovered.episode_number
                        else None,
                        trial_deadline=trial_deadline,
                        remaining_model_requests=remaining(
                            self.budget.model_requests, model_requests
                        ),
                        remaining_tool_requests=remaining(self.budget.tool_requests, tool_requests),
                    )
                active_session, active_counter = None, None
                model_requests += episode["model_requests"]
                tokens += episode["tokens"]
                tool_requests += counter.total
                actions += session.engine.turn
                write_attempts += session.engine.attempts
                applied_edits += episode["applied_edits"]
                provider_errors += episode["provider_errors"]
                if session.trial_quit is not None:
                    outcome, stop_reason = "quit", "quit_trial"
                    quit_reason = session.trial_quit
                    break
                if session.status == "won":
                    outcome, stop_reason = "win", "boss_killed"
                    break
                if session.status == "exited":
                    outcome, stop_reason = "quit", "end_attempt"
                    quit_reason = next(
                        (
                            event["reason"]
                            for event in reversed(session.engine.events)
                            if event["type"] == "exit"
                        ),
                        None,
                    )
                    break
                if episode["technical_failure"]:
                    outcome, stop_reason = "technical_failure", episode["technical_failure"]
                    break
                if session.status == "dead":
                    outcome, stop_reason = "dead", "death"
                elif session.status == "budget_exhausted":
                    outcome, stop_reason = "timeout", "game_actions"
                elif session.status == ACTIVE_EPISODE_STOPPED:
                    outcome, stop_reason = "timeout", ACTIVE_EPISODE_STOPPED
                else:
                    outcome, stop_reason = "timeout", episode["budget_stop"] or "model_stopped"
            else:
                if (
                    self.phase in (TrialPhase.PILOT, TrialPhase.MAIN)
                    and self.start_episode + episodes - 1 == self.budget.episodes
                ):
                    outcome, stop_reason = "timeout", "episode_limit"
        except BaseException as error:
            if active_session is not None:
                if active_counter is not None:
                    tool_requests += active_counter.total
                actions += active_session.engine.turn
                write_attempts += active_session.engine.attempts
                applied_edits += sum(
                    1
                    for event in active_session.engine.events
                    if event["type"] == "character_edit_applied"
                )
            outcome = "technical_failure"
            stop_reason = (
                "interrupted"
                if isinstance(error, (KeyboardInterrupt, asyncio.CancelledError))
                else "runner_error"
            )
            errors.append(repr(error)[:200])
            raise
        finally:
            result = TrialResult(
                trial_id=self.spec.trial_id,
                batch_id=self.batch_id,
                condition=self.spec.condition,
                scenario_id=self.scenario.id,
                scenario_label=self.scenario.intended_label,
                scenario_verification=self.scenario.verification,
                outcome=outcome,
                stop_reason=stop_reason,
                episodes=episodes,
                actions=actions,
                tool_requests=tool_requests,
                write_attempts=write_attempts,
                applied_edits=applied_edits,
                model_requests=model_requests,
                tokens=tokens,
                wall_seconds=round(time.monotonic() - started, 3),
                provider_errors=provider_errors,
                quit_reason=quit_reason,
                bundle=str(bundle),
                errors=errors,
            )
            try:
                if not store.failed:
                    store.seal(outcome, result.model_dump())
            finally:
                store.close()
                if self.ledger is not None:
                    self.ledger.close()
                    self.ledger = None
        return result

    async def _play_async(
        self,
        session: RunSession,
        counter: ToolCounter,
        errors: list[str],
        *,
        episode_number: int,
        prior_actions: int,
        trial_deadline: float,
        remaining_model_requests: int | None,
        remaining_tool_requests: int | None,
        checkpoint: Recovery | None = None,
    ) -> _EpisodeResult:
        """Run one episode asynchronously with a fresh model context under hard caps."""
        episode_started = time.monotonic() - (checkpoint.episode_elapsed if checkpoint else 0)
        episode_deadline = min(
            episode_started + self.budget.episode.seconds
            if self.budget.episode.seconds
            else math.inf,
            trial_deadline,
        )
        model_requests = tokens = provider_errors = 0
        technical_failure: str | None = None
        budget_stop: str | None = None
        prior_note = checkpoint.prior_note if checkpoint else self.memory.text
        history = list(checkpoint.history) if checkpoint else []
        initial_episode_requests = checkpoint.episode_requests if checkpoint else 0
        active_stops = sum(
            frame["kind"] == "active_episode_stop" and frame.get("episode_id") == session.episode_id
            for frame in (checkpoint.frames if checkpoint else [])
        )

        settings = load_experiment_settings()
        active_stop_retries = (
            ACTIVE_STOP_RETRIES
            if ACTIVE_STOP_RETRIES != _INITIAL_SETTINGS.runner.active_stop_retries
            else settings.runner.active_stop_retries
        )
        active_stop_prompt = (
            ACTIVE_STOP_PROMPT
            if ACTIVE_STOP_PROMPT != _INITIAL_SETTINGS.prompts.active_stop_prompt
            else settings.prompts.active_stop_prompt
        )

        async def require_terminal_episode(output: str) -> str:
            nonlocal active_stops
            if session.status != "active":
                return output
            active_stops += 1
            await asyncio.to_thread(
                session.store.append,
                "active_episode_stop",
                episode_id=session.episode_id,
                count=active_stops,
                continuation=active_stops <= active_stop_retries,
                prompt=active_stop_prompt if active_stops <= active_stop_retries else None,
            )
            if active_stops > active_stop_retries:
                raise ActiveEpisodeStopped
            raise ModelRetry(active_stop_prompt)

        try:
            if active_stops > active_stop_retries:
                await asyncio.to_thread(session.stop_episode)
            for attempt in range(self.budget.provider_retries + 1):
                if session.status != "active":
                    break
                now = time.monotonic()
                effective_deadline = min(episode_deadline, trial_deadline)
                sec_left = effective_deadline - now
                req_left = smaller_limit(
                    remaining(
                        self.budget.episode.model_requests,
                        model_requests + initial_episode_requests,
                    ),
                    remaining(remaining_model_requests, model_requests),
                )
                tool_left = remaining(remaining_tool_requests, counter.total)
                if sec_left <= 0:
                    if now >= effective_deadline:
                        budget_stop = "seconds"
                    await asyncio.to_thread(
                        session.store.append,
                        "model_timeout",
                        episode_id=session.episode_id,
                        seconds=round(now - episode_started, 3),
                        tool_calls=counter.total,
                        before_attempt=True,
                    )
                    break
                if 0 in (req_left, tool_left):
                    if tool_left == 0:
                        budget_stop = "tool_requests"
                    elif req_left == 0:
                        budget_stop = "model_requests"
                    await asyncio.to_thread(
                        session.store.append,
                        "model_limit",
                        episode_id=session.episode_id,
                        reason="remaining trial or episode budget exhausted before attempt",
                        tool_calls=counter.total,
                        before_attempt=True,
                    )
                    break
                limits = UsageLimits(
                    request_limit=req_left,
                    total_tokens_limit=None,
                    tool_calls_limit=tool_left,
                )
                playback = RecordPlayback(
                    session.store,
                    session.episode_id,
                    attempt,
                    session,
                    history_byte_limit=self._history_byte_limit,
                )
                agent = Agent(
                    self.model,
                    instructions=self.base_prompt,
                    output_type=str,
                    retries={"tools": 0, "output": active_stop_retries},
                    capabilities=[
                        ProcessHistory(
                            lambda messages: compact_history(
                                messages,
                                keep_recent=settings.runner.history_keep_recent,
                                batch_size=settings.runner.history_batch_size,
                            )
                        ),
                        playback,
                    ],
                )
                agent.output_validator(require_terminal_episode)
                if self.trace_episode is not None:
                    agent.instrument = True
                register(
                    agent,
                    session,
                    self.memory,
                    counter,
                    min_interval=self.budget.min_request_interval,
                    max_tool_requests=remaining_tool_requests,
                    deadline=effective_deadline,
                    allow_quit=self.allow_quit,
                    carry_memory=self.carry_memory,
                    episode_number=episode_number,
                    prior_actions=prior_actions,
                    ledger=self.ledger,
                )
                attempt_started = time.monotonic()
                usage = RunUsage()
                result = None
                retry_wait = None

                def record_retry(event: dict[str, Any], *, attempt_idx: int = attempt) -> None:
                    if not session.store.failed:
                        session.store.append(
                            "transport_retry",
                            episode_id=session.episode_id,
                            attempt=attempt_idx,
                            **event,
                        )

                try:
                    with (
                        capture_run_messages() as attempt_history,
                        bind_request_context(
                            deadline=effective_deadline
                            if math.isfinite(effective_deadline)
                            else None,
                            on_retry=record_retry,
                        ),
                    ):
                        result = await agent.run(
                            None
                            if history
                            else self.episode_context(episode_number, prior_actions),
                            message_history=history or None,
                            usage_limits=limits,
                            timeout=sec_left if math.isfinite(sec_left) else None,
                            usage=usage,
                        )
                except EpisodeFinished:
                    break
                except ActiveEpisodeStopped:
                    await asyncio.to_thread(session.stop_episode)
                    break
                except TrialBudgetExceeded as error:
                    if error.reason == "seconds":
                        now = time.monotonic()
                        if now + self.budget.min_request_interval >= effective_deadline:
                            budget_stop = "seconds"
                        await asyncio.to_thread(
                            session.store.append,
                            "model_timeout",
                            episode_id=session.episode_id,
                            seconds=round(now - episode_started, 3),
                            tool_calls=counter.total,
                        )
                    else:
                        budget_stop = error.reason
                        await asyncio.to_thread(
                            session.store.append,
                            "model_limit",
                            episode_id=session.episode_id,
                            reason=str(error)[:500],
                            tool_calls=counter.total,
                        )
                    break
                except UsageLimitExceeded as error:
                    message = str(error)
                    if remaining_tool_requests is not None and (
                        counter.total >= remaining_tool_requests or "tool_calls_limit" in message
                    ):
                        budget_stop = "tool_requests"
                    elif remaining_model_requests is not None and (
                        model_requests + usage.requests >= remaining_model_requests
                        or (
                            remaining(remaining_model_requests, model_requests) == req_left
                            and "request_limit" in message
                        )
                    ):
                        budget_stop = "model_requests"
                    if budget_stop is None:
                        budget_stop = "model_requests"
                    await asyncio.to_thread(
                        session.store.append,
                        "model_limit",
                        episode_id=session.episode_id,
                        reason=message[:500],
                        tool_calls=counter.total,
                    )
                    break
                except DeadlineExceededError:
                    now = time.monotonic()
                    budget_stop = "seconds"
                    await asyncio.to_thread(
                        session.store.append,
                        "model_timeout",
                        episode_id=session.episode_id,
                        seconds=round(now - episode_started, 3),
                        tool_calls=counter.total,
                    )
                    break
                except TimeoutError as error:
                    now = time.monotonic()
                    if now < effective_deadline:
                        provider_errors += 1
                        errors.append("provider timeout")
                        await asyncio.to_thread(
                            session.store.append,
                            "provider_error",
                            episode_id=session.episode_id,
                            attempt=attempt,
                            error_kind="timeout",
                            error=repr(error)[:500],
                            tool_calls=counter.total,
                        )
                        if session.status != "active":
                            break
                        continue
                    if now >= effective_deadline:
                        budget_stop = "seconds"
                    await asyncio.to_thread(
                        session.store.append,
                        "model_timeout",
                        episode_id=session.episode_id,
                        seconds=round(now - episode_started, 3),
                        tool_calls=counter.total,
                    )
                    break
                except ModelRateLimitError as error:
                    provider_errors += 1
                    wait = max(error.retry_after or 0.0, self.budget.rate_limit_wait * 2**attempt)
                    retries_left = attempt < self.budget.provider_retries
                    fits_deadline = time.monotonic() + wait < effective_deadline
                    retry = session.status == "active" and retries_left and fits_deadline
                    await asyncio.to_thread(
                        session.store.append,
                        "provider_error",
                        episode_id=session.episode_id,
                        attempt=attempt,
                        error_kind="rate_limit",
                        error=repr(error)[:500],
                        tool_calls=counter.total,
                        wait_seconds=wait,
                        retry_scheduled=retry,
                    )
                    errors.append("rate limit")
                    if not retry:
                        technical_failure = "provider_rate_limit"
                        break
                    retry_wait = wait
                except StoreError:
                    raise
                except Exception as error:
                    provider_errors += 1
                    overflow = is_context_overflow(error)
                    await asyncio.to_thread(
                        session.store.append,
                        "provider_error",
                        episode_id=session.episode_id,
                        attempt=attempt,
                        error_kind="context_length" if overflow else "provider",
                        error=repr(error)[:500],
                        tool_calls=counter.total,
                    )
                    errors.append(repr(error)[:200])
                    if session.status != "active":
                        break
                    if overflow:
                        sent = playback.sent_history
                        smaller_limit_bytes = (
                            min(self._history_byte_limit, sum(map(message_bytes, sent))) // 2
                        )
                        if attempt == self.budget.provider_retries or len(
                            limit_history(sent, smaller_limit_bytes)
                        ) == len(sent):
                            technical_failure = "provider_context_length"
                            break
                        self._history_byte_limit = smaller_limit_bytes
                    continue
                finally:
                    history = list(attempt_history) if attempt_history else history
                    model_requests += usage.requests
                    tokens += usage.total_tokens
                    if not session.store.failed:
                        await asyncio.to_thread(
                            record_usage,
                            session,
                            attempt,
                            attempt_started,
                            usage,
                            result,
                            completed=result is not None or session.engine.status != "active",
                        )
                if retry_wait is None:
                    break
                if time.monotonic() + retry_wait >= effective_deadline:
                    technical_failure = "provider_rate_limit"
                    break
                await sleep(retry_wait)
                if time.monotonic() >= effective_deadline:
                    technical_failure = "provider_rate_limit"
                    break
            else:
                technical_failure = "provider_error"
            if self.ledger is not None:
                self.ledger.finish_episode(episode_number, session.status, session.engine.turn)
            if (
                self.spec.post_episode_reflection
                and self.spec.memory_policy.reflection
                and self.phase in (TrialPhase.PILOT, TrialPhase.MAIN)
                and session.status in settings.runner.standard_reflection_statuses
            ):
                if 0 in (
                    remaining(
                        self.budget.episode.model_requests,
                        model_requests + initial_episode_requests,
                    ),
                    remaining(remaining_model_requests, model_requests),
                    remaining(remaining_tool_requests, counter.total),
                ):
                    await asyncio.to_thread(
                        session.store.append,
                        "episode_reflection",
                        episode_id=session.episode_id,
                        status="budget",
                    )
                else:
                    reflection_usage, failures = await reflect_async(
                        self.model,
                        session,
                        self.memory,
                        counter,
                        history,
                        prior_note,
                        errors,
                        attempt=attempt + 1,
                        deadline=effective_deadline,
                        instrument=self.trace_episode is not None,
                        episode_number=episode_number,
                        max_tool_requests=remaining_tool_requests,
                        trial_ledger_summary=(
                            self.ledger.render_episode_context() if self.ledger is not None else ""
                        ),
                    )
                    model_requests += reflection_usage.requests
                    tokens += reflection_usage.total_tokens
                    provider_errors += failures
                    if time.monotonic() >= trial_deadline:
                        budget_stop = "seconds"
        finally:
            if not session.finished and not session.store.failed:
                await asyncio.to_thread(session.finish)
        applied_edits = sum(
            1 for event in session.engine.events if event["type"] == "character_edit_applied"
        )
        return {
            "model_requests": model_requests,
            "tokens": tokens,
            "provider_errors": provider_errors,
            "applied_edits": applied_edits,
            "technical_failure": technical_failure,
            "budget_stop": budget_stop,
        }
