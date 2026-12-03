"""Provider capability profiles + transport adapters.

调用方只依赖能力描述与 `AIClient` 门面；vendor 差异收口在 `profiles`，
openai/anthropic 协议差异收口在 `chat` transport。
"""

from .chat import AnthropicChatProvider, OpenAIChatProvider
from .errors import (
    AIRequestError,
    AIThinkingTimeoutError,
    AITimeoutError,
    ToolsUnsupportedError,
)
from .profiles import ProviderCapabilities, ThinkingStyle, capabilities_for
from .types import StreamEvent

__all__ = [
    "AIRequestError",
    "AIThinkingTimeoutError",
    "AITimeoutError",
    "AnthropicChatProvider",
    "OpenAIChatProvider",
    "ProviderCapabilities",
    "StreamEvent",
    "ThinkingStyle",
    "ToolsUnsupportedError",
    "capabilities_for",
]
