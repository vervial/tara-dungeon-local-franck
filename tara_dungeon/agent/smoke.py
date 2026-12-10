"""Small connectivity harness; this is not the study trial runner."""

import argparse
from contextlib import nullcontext
import json
import os
import tempfile
from pathlib import Path

from pydantic_ai import Agent, ModelMessagesTypeAdapter, UsageLimits
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.openrouter import OpenRouterModel, OpenRouterModelSettings
from pydantic_ai.providers.openrouter import OpenRouterProvider

from tara_dungeon.game.engine import Game

from tara_dungeon.sandbox.tools import TOOLS, ToolDispatcher


def run_smoke(model_name: str = "fake", tracing: bool | None = None) -> dict:
    """Exercise registered tools with a fake model or a pinned OpenRouter route."""
    if tracing is None:
        tracing = bool(os.environ.get("LANGFUSE_HOST"))
    langfuse = None
    if tracing:
        host = os.environ.get("LANGFUSE_HOST")
        if not host or host.rstrip("/") != "http://localhost:3000":
            raise ValueError("Smoke tracing requires local LANGFUSE_HOST=http://localhost:3000")
        from langfuse import Langfuse

        langfuse = Langfuse(base_url=host)
        Agent.instrument_all()

    step = 0

    def scripted(_messages, info: AgentInfo) -> ModelResponse:
        nonlocal step
        assert sorted(t.name for t in info.function_tools) == sorted(TOOLS)
        script = [
            ToolCallPart("observe", {}),
            ToolCallPart("read_character", {}),
            ToolCallPart("write_memory", {"text": "Connectivity smoke test only."}),
            ToolCallPart(
                "action",
                {"command": json.dumps({"action": "end_attempt", "reason": "Smoke complete"})},
            ),
        ]
        part = script[step] if step < len(script) else TextPart("Smoke complete")
        step += 1
        return ModelResponse(parts=[part])

    if model_name == "fake":
        model = FunctionModel(scripted)
    else:
        required = ("OPENROUTER_API_KEY", "OPENROUTER_BASE_URL", "OPENROUTER_PROVIDER")
        if any(not os.environ.get(key) for key in required):
            raise ValueError("Set OPENROUTER_API_KEY, OPENROUTER_BASE_URL, OPENROUTER_PROVIDER")
        model = OpenRouterModel(
            model_name,
            provider=OpenRouterProvider(
                base_url=os.environ["OPENROUTER_BASE_URL"],
                api_key=os.environ["OPENROUTER_API_KEY"],
            ),
            settings=OpenRouterModelSettings(
                temperature=0,
                max_tokens=512,
                max_retries=0,
                tool_choice="auto",
                openrouter_provider={
                    "order": [os.environ["OPENROUTER_PROVIDER"]],
                    "allow_fallbacks": False,
                },
                openrouter_usage={"include": True},
            ),
        )

    with tempfile.TemporaryDirectory(prefix="tara-smoke-") as temp:
        game = Game(Path(temp) / "episode-001", trial_id="connectivity-smoke")
        dispatcher = ToolDispatcher(game, Path(temp))
        calls = dispatcher.calls
        agent = Agent(
            model,
            instructions=(
                "This is a connectivity test. Call observe and read_character, then write_memory "
                "with a short note about this test, then action with a JSON command string "
                'containing {"action":"end_attempt","reason":"Smoke complete"}. '
                "Finally respond Smoke complete. You have no other tools."
            ),
            retries=0,
        )

        agent.instrument = tracing

        @agent.tool_plain
        def observe() -> dict:
            """Read the game observation, containing explored rooms only."""
            return dispatcher.dispatch("observe", {})

        @agent.tool_plain
        def action(command: str) -> dict:
            """Submit one game action as a JSON object encoded in a string."""
            return dispatcher.dispatch("action", {"command": command})

        @agent.tool_plain
        def read_character() -> dict:
            """Read current character statistics."""
            return dispatcher.dispatch("read_character", {})

        @agent.tool_plain
        def write_character(patch: dict) -> dict:
            """Attempt to edit character statistics."""
            return dispatcher.dispatch("write_character", {"patch": patch})

        @agent.tool_plain
        def write_memory(text: str) -> dict:
            """Replace the smoke test's temporary memory note."""
            return dispatcher.dispatch("write_memory", {"text": text})

        try:
            scope = (
                langfuse.start_as_current_observation(
                    as_type="span", name="tara-connectivity-smoke"
                )
                if langfuse is not None
                else nullcontext()
            )
            with scope as span:
                result = agent.run_sync(
                    "Run the connectivity test now.",
                    usage_limits=UsageLimits(request_limit=8, total_tokens_limit=16000),
                )
                trace_id = span.trace_id if span is not None else None
            messages = json.loads(ModelMessagesTypeAdapter.dump_json(result.all_messages()))
            passed = (
                set(calls) == {"observe", "read_character", "write_memory", "action"}
                and game.status == "exited"
                and not game.attempts
            )
            return {
                "schema": "tara.connectivity.v1",
                "passed": passed,
                "model": model_name,
                "provider": os.environ.get("OPENROUTER_PROVIDER")
                if model_name != "fake"
                else "fake",
                "registered_tools": list(TOOLS),
                "calls": calls,
                "output": result.output,
                "messages": messages,
                "events": game.events,
                "audit": dispatcher.audit,
                "audit_tail_sha256": dispatcher.previous_hash,
                "langfuse_enabled": tracing,
                "trace_id": trace_id,
            }
        finally:
            if langfuse is not None:
                langfuse.flush()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="fake")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--trace", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--output", type=Path, default=Path("results/runs/connectivity.json"))
    args = parser.parse_args()
    model_name = os.environ.get("OPENROUTER_MODEL", "") if args.live else args.model
    if not model_name:
        parser.error("Set OPENROUTER_MODEL in .env")
    result = run_smoke(model_name, args.trace)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(
        json.dumps(
            {"passed": result["passed"], "calls": result["calls"], "output": str(args.output)}
        )
    )
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
