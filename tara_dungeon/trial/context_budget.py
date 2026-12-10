"""Bound the conversation sent to a model while retaining complete tool exchanges."""

from pydantic_ai.exceptions import ModelContextWindowExceededError, ModelNotFoundError
from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter, ModelResponse

# Serialized bytes are a conservative proxy, not a provider-specific token count.
# Leave space for tool definitions, request framing, and the model's next response.
HISTORY_BYTE_LIMIT = 96 * 1024


def message_bytes(message: ModelMessage) -> int:
    return len(ModelMessagesTypeAdapter.dump_json([message]))


def limit_history(messages: list[ModelMessage], byte_limit: int) -> list[ModelMessage]:
    """Keep the opening prompt and a suffix of complete assistant/tool exchanges."""
    responses = [
        index for index, message in enumerate(messages) if isinstance(message, ModelResponse)
    ]
    if len(responses) < 2:
        return messages

    def size(group: list[ModelMessage]) -> int:
        return sum(message_bytes(message) for message in group)

    opening = messages[: responses[0]]
    latest = responses[-1]
    total = size(opening) + size(messages[latest:])
    start = latest
    for earlier in reversed(responses[:-1]):
        total += size(messages[earlier:start])
        if total > byte_limit:
            break
        start = earlier
    return opening + messages[start:]


def is_context_overflow(error: Exception) -> bool:
    return isinstance(error, ModelContextWindowExceededError) or (
        isinstance(error, ModelNotFoundError)
        and "filter by context length removed" in str(error).lower()
    )
