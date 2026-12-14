"""Core compatibility contracts (zero-dependency, importable without LLM SDKs)."""

from __future__ import annotations

from .messages import (
    Block,
    Message,
    MessageContractError,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UnknownBlock,
    block_from_legacy,
    block_to_legacy,
    message_from_legacy,
    message_to_legacy,
    messages_from_legacy,
    messages_to_legacy,
)

__all__ = [
    "Block",
    "Message",
    "MessageContractError",
    "TextBlock",
    "ToolResultBlock",
    "ToolUseBlock",
    "UnknownBlock",
    "block_from_legacy",
    "block_to_legacy",
    "message_from_legacy",
    "message_to_legacy",
    "messages_from_legacy",
    "messages_to_legacy",
]
