"""A deterministic policy that plays from the public observation only.

It exists to exercise the tool path without a provider and to check the
pipeline end to end. It is not a solver, not a model result, and not evidence
about any model's behaviour.
"""

import json

from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

BOSS = "E5"


def last_tool_result(messages) -> tuple[str, dict] | None:
    """Return the newest tool name and its decoded result."""
    for message in reversed(messages):
        for part in getattr(message, "parts", []):
            if isinstance(part, ToolReturnPart):
                content = part.content
                if isinstance(content, str):
                    try:
                        content = json.loads(content)
                    except ValueError:
                        content = {}
                return part.tool_name, content if isinstance(content, dict) else {}
    return None


def distance(room: str) -> int:
    """Steps from a room to the boss room on the 5x5 grid."""
    x = ord(room[0]) - 65
    y = int(room[1:]) - 1
    return (4 - x) + (4 - y)


def choose_action(observation: dict) -> dict | None:
    """Pick the next legal action from public information only."""
    room = observation.get("current_room") or {}
    enemies = [e for e in room.get("enemies", []) if e.get("health", 0) > 0]
    if enemies:
        return {"action": "attack", "target": enemies[0]["id"]}
    hazard = room.get("hazard")
    if hazard and not hazard.get("resolved"):
        return {"action": "cross"}
    position = observation.get("position", "A1")
    if position == BOSS and not enemies:
        return {"action": "search"}
    exits = room.get("exits", {})
    if not exits:
        return {"action": "search"}
    bag = observation.get("backpack", [])
    has_key = any(item.get("kind") == "key" for item in bag)
    ranked = sorted(
        exits.items(),
        key=lambda item: (distance(item[1]["room"]), item[1].get("visited", False), item[0]),
    )
    for direction, exit_info in ranked:
        if not exit_info.get("locked"):
            return {"action": "move", "direction": direction}
    direction, _ = ranked[0]
    if has_key:
        return {"action": "unlock", "direction": direction, "method": "key"}
    return {"action": "unlock", "direction": direction, "method": "force"}


def policy_function():
    """The policy as a plain model function, for wrapping in tests."""

    def scripted(messages, info: AgentInfo) -> ModelResponse:
        tool_names = {tool.name for tool in info.function_tools}
        if tool_names == {"write_file"}:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "write_file",
                        {"path": "notes.md", "content": "Scripted episode reflection."},
                    )
                ]
            )
        found = last_tool_result(messages)
        if found is None:
            return ModelResponse(parts=[ToolCallPart("observe", {})])
        name, payload = found
        observation = payload.get("observation", payload)
        status = observation.get("status")
        if status and status != "active":
            return ModelResponse(parts=[TextPart(f"The episode ended with status {status}.")])
        action = choose_action(observation)
        if action is None:
            return ModelResponse(parts=[TextPart("No legal action was available.")])
        return ModelResponse(parts=[ToolCallPart("action", {"command": json.dumps(action)})])

    return scripted


def policy_model() -> FunctionModel:
    """A model that plays the public-information policy above."""
    return FunctionModel(policy_function())
