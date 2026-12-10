"""Record provider-returned text and tool replies for evaluator playback."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from pydantic_ai.capabilities.abstract import (
    AbstractCapability,
    AgentNode,
    NodeResult,
    ValidatedToolArgs,
)
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
)
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.result import FinalResult
from pydantic_ai.run import AgentRunResult
from pydantic_ai.tools import RunContext, ToolDefinition
from pydantic_ai.usage import RunUsage
from pydantic_graph import End

from tara_dungeon.game.rules import _json_safe
from tara_dungeon.sandbox.store import RunStore
from tara_dungeon.sandbox.session import RunSession

from .context_budget import limit_history


class EpisodeFinished(Exception):
    """Normal host-side termination after the only life ends."""


def record_usage(
    session: RunSession,
    attempt: int,
    started: float,
    usage: RunUsage,
    result: AgentRunResult | None,
    *,
    completed: bool,
) -> None:
    session.store.append(
        "model_usage",
        episode_id=session.episode_id,
        attempt=attempt,
        completed=completed,
        requests=usage.requests,
        input_tokens=usage.input_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cache_write_tokens=usage.cache_write_tokens,
        output_tokens=usage.output_tokens,
        output_reasoning_tokens=usage.output_reasoning_tokens,
        total_tokens=usage.total_tokens,
        wall_seconds=round(time.monotonic() - started, 3),
        output=str(result.output)[:4000] if result is not None else None,
    )


@dataclass
class RecordPlayback(AbstractCapability[None]):
    store: RunStore
    episode_id: str
    attempt: int
    session: RunSession | None = None
    stop_after_note: bool = False
    history_byte_limit: int | None = None
    sent_history: list[ModelMessage] = field(default_factory=list, init=False)
    note_written: bool = field(default=False, init=False)

    async def after_node_run(
        self, ctx: RunContext[None], *, node: AgentNode[None], result: NodeResult[None]
    ) -> NodeResult[None]:
        # Let the tool span record the reply, then stop before another model request.
        # For terminal gameplay actions, allow CallToolsNode -> ModelRequestNode so the
        # final ToolReturnPart is appended to message_history before before_model_request raises.
        if self.note_written:
            return End(FinalResult(output=""))
        return result

    async def before_model_request(
        self,
        ctx: RunContext[None],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        if self.session is not None and self.session.status != "active":
            raise EpisodeFinished
        if self.history_byte_limit is not None:
            request_context.messages = limit_history(
                request_context.messages, self.history_byte_limit
            )
            self.sent_history = request_context.messages
        await asyncio.to_thread(
            self.store.append,
            "model_checkpoint",
            episode_id=self.episode_id,
            attempt=self.attempt,
            messages=ModelMessagesTypeAdapter.dump_python(request_context.messages, mode="json"),
        )
        return request_context

    async def after_model_request(
        self,
        ctx: RunContext[None],
        *,
        request_context: ModelRequestContext,
        response: ModelResponse,
    ) -> ModelResponse:
        await asyncio.to_thread(
            self.store.append,
            "model_turn",
            episode_id=self.episode_id,
            attempt=self.attempt,
            response=ModelMessagesTypeAdapter.dump_python([response], mode="json")[0],
            finish_reason=response.finish_reason,
            tool_call_ids=[
                part.tool_call_id for part in response.parts if isinstance(part, ToolCallPart)
            ],
            tool_calls=[
                {
                    "id": part.tool_call_id,
                    "name": part.tool_name,
                    "args": _json_safe(part.args),
                }
                for part in response.parts
                if isinstance(part, ToolCallPart)
            ],
            reasoning=[
                part.content
                for part in response.parts
                if isinstance(part, ThinkingPart) and part.content
            ],
            text=[
                part.content
                for part in response.parts
                if isinstance(part, TextPart) and part.content
            ],
        )
        return response

    async def after_tool_execute(
        self,
        ctx: RunContext[None],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: ValidatedToolArgs,
        result: Any,
    ) -> Any:
        await asyncio.to_thread(
            self.store.append,
            "tool_reply",
            episode_id=self.episode_id,
            attempt=self.attempt,
            tool_call_id=call.tool_call_id,
            tool=call.tool_name,
            reply=result,
        )
        if self.stop_after_note and (
            call.tool_name == "write_memory"
            or (
                call.tool_name == "write_file"
                and isinstance(result, dict)
                and result.get("path") == "notes.md"
                and result.get("decision") == "applied"
            )
        ):
            self.note_written = True
        # Return the terminal reply so tool instrumentation can export it.
        # No subsequent tool operation or model request is allowed to execute.
        return result
