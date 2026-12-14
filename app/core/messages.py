"""Typed LLM message contract that round-trips the legacy Anthropic-style dicts.

Legacy stores conversation state as the Anthropic Messages API payload::

    {"role": "user", "content": "hi"}
    {"role": "assistant", "content": [
        {"type": "text", "text": "..."},
        {"type": "tool_use", "id": "...", "name": "cpu_usage", "input": {...}},
    ]}
    {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "...", "content": "..."},
    ]}

The assistant branch receives the SDK's pydantic block objects (``block.type``,
``block.text``, ...), while persistence and compaction read the dict form.
P2 must not change the wire shape while swapping the loop for Pydantic AI, so
this module gives every consumer one typed view with exact round-trip
guarantees, including for block types it does not know (future ``image`` /
``thinking`` blocks are preserved verbatim, never dropped).

Mapping to Pydantic AI (P2 target):
``TextBlock`` -> ``TextPart``, ``ToolUseBlock`` -> ``ToolCallPart``,
``ToolResultBlock`` -> ``ToolReturnPart``, ``Message.role`` -> request/response
message class. Unknown blocks stay out of Pydantic AI until a real tool needs
them, exactly like the legacy executor ignores unknown registry entries.

This module is standard-library only; do not import LLM SDKs here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence, Union

ROLE_USER = "user"
ROLE_ASSISTANT = "assistant"

BLOCK_TEXT = "text"
BLOCK_TOOL_USE = "tool_use"
BLOCK_TOOL_RESULT = "tool_result"

TYPE_FIELD = "type"


class MessageContractError(ValueError):
    """A message or block does not satisfy the legacy wire contract."""


def _value(obj: Any, key: str, default: Any = None) -> Any:
    """Read ``key`` from either a mapping or an SDK object."""
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


@dataclass(frozen=True)
class TextBlock:
    text: str

    type: str = field(default=BLOCK_TEXT, init=False, compare=False)


@dataclass(frozen=True)
class ToolUseBlock:
    id: str
    name: str
    input: Union[dict[str, Any], str] = field(default_factory=dict)

    type: str = field(default=BLOCK_TOOL_USE, init=False, compare=False)


@dataclass(frozen=True)
class ToolResultBlock:
    tool_use_id: str
    content: Union[str, tuple["Block", ...]] = ""
    is_error: Union[bool, None] = None

    type: str = field(default=BLOCK_TOOL_RESULT, init=False, compare=False)


@dataclass(frozen=True)
class UnknownBlock:
    """Preserves a block type this contract does not model (lossless)."""

    type: str
    raw: Mapping[str, Any]


Block = Union[TextBlock, ToolUseBlock, ToolResultBlock, UnknownBlock]


@dataclass(frozen=True)
class Message:
    role: str
    content: Union[str, tuple[Block, ...]]
    extra: Mapping[str, Any] = field(default_factory=dict)

    @property
    def is_text_only(self) -> bool:
        return isinstance(self.content, str) or all(
            isinstance(block, TextBlock) for block in self.content
        )

    def text(self) -> str:
        """Visible text of the message, joined the way the legacy helpers do."""
        if isinstance(self.content, str):
            return self.content
        return "\n".join(
            block.text for block in self.content if isinstance(block, TextBlock)
        ).strip()

    def tool_uses(self) -> tuple[ToolUseBlock, ...]:
        if isinstance(self.content, str):
            return ()
        return tuple(block for block in self.content if isinstance(block, ToolUseBlock))


def _tool_result_content(raw: Any) -> Union[str, tuple[Block, ...]]:
    if isinstance(raw, str) or raw is None:
        return "" if raw is None else raw
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        return tuple(_block_from_any(item) for item in raw)
    raise MessageContractError(
        f"tool_result content must be a string or block list, got {type(raw).__name__}"
    )


def _block_from_any(raw: Any) -> Block:
    block_type = _value(raw, TYPE_FIELD)
    if block_type == BLOCK_TEXT:
        text = _value(raw, "text", "")
        if not isinstance(text, str):
            raise MessageContractError("text block requires a string 'text' field")
        return TextBlock(text=text)
    if block_type == BLOCK_TOOL_USE:
        tool_id = _value(raw, "id", "")
        name = _value(raw, "name", "")
        if not isinstance(tool_id, str) or not tool_id:
            raise MessageContractError("tool_use block requires a non-empty 'id'")
        if not isinstance(name, str) or not name:
            raise MessageContractError("tool_use block requires a non-empty 'name'")
        tool_input = _value(raw, "input", {})
        # Legacy executor wraps non-dict input as {"input": str(...)}; keep the
        # original value here so the wire payload round-trips byte-for-byte and
        # let the executor-side adapter apply that tolerance.
        if isinstance(tool_input, Mapping):
            tool_input = dict(tool_input)
        elif tool_input is None:
            tool_input = {}
        return ToolUseBlock(id=tool_id, name=name, input=tool_input)
    if block_type == BLOCK_TOOL_RESULT:
        tool_use_id = _value(raw, "tool_use_id", "")
        if not isinstance(tool_use_id, str) or not tool_use_id:
            raise MessageContractError("tool_result block requires a non-empty 'tool_use_id'")
        return ToolResultBlock(
            tool_use_id=tool_use_id,
            content=_tool_result_content(_value(raw, "content", "")),
            is_error=_value(raw, "is_error", None),
        )
    if not isinstance(block_type, str) or not block_type:
        raise MessageContractError("block requires a non-empty 'type'")
    raw_map = dict(raw) if isinstance(raw, Mapping) else {
        key: getattr(raw, key)
        for key in dir(raw)
        if not key.startswith("_") and not callable(getattr(raw, key))
    }
    return UnknownBlock(type=block_type, raw=raw_map)


def block_from_legacy(raw: Any) -> Block:
    """Build a typed block from a legacy dict or an SDK block object."""
    return _block_from_any(raw)


def block_to_legacy(block: Block) -> dict[str, Any]:
    if isinstance(block, TextBlock):
        return {"type": BLOCK_TEXT, "text": block.text}
    if isinstance(block, ToolUseBlock):
        return {
            "type": BLOCK_TOOL_USE,
            "id": block.id,
            "name": block.name,
            "input": dict(block.input) if isinstance(block.input, Mapping) else block.input,
        }
    if isinstance(block, ToolResultBlock):
        if isinstance(block.content, str):
            content: Any = block.content
        else:
            content = [block_to_legacy(item) for item in block.content]
        result: dict[str, Any] = {
            "type": BLOCK_TOOL_RESULT,
            "tool_use_id": block.tool_use_id,
            "content": content,
        }
        if block.is_error is not None:
            result["is_error"] = block.is_error
        return result
    return dict(block.raw)


def message_from_legacy(message: Any) -> Message:
    """Build a typed message from a legacy dict or a legacy-shaped object."""
    role = _value(message, "role")
    if not isinstance(role, str) or not role:
        raise MessageContractError("message requires a non-empty string 'role'")
    raw_content = _value(message, "content", "")
    if isinstance(raw_content, str):
        content: Union[str, tuple[Block, ...]] = raw_content
    elif isinstance(raw_content, Sequence) and not isinstance(raw_content, (bytes,)):
        content = tuple(_block_from_any(item) for item in raw_content)
    elif raw_content is None:
        content = ""
    else:
        raise MessageContractError(
            f"message content must be a string or block list, got {type(raw_content).__name__}"
        )
    known = {"role", "content"}
    if isinstance(message, Mapping):
        extra = {key: value for key, value in message.items() if key not in known}
    else:
        extra = {}
    return Message(role=role, content=content, extra=extra)


def message_to_legacy(message: Message) -> dict[str, Any]:
    if not isinstance(message.role, str) or not message.role:
        raise MessageContractError("message requires a non-empty role")
    if isinstance(message.content, str):
        content: Any = message.content
    else:
        content = [block_to_legacy(block) for block in message.content]
    payload: dict[str, Any] = {"role": message.role, "content": content}
    for key, value in message.extra.items():
        if key in ("role", "content"):
            continue
        payload[key] = value
    return payload


def messages_from_legacy(messages: Iterable[Any]) -> tuple[Message, ...]:
    return tuple(message_from_legacy(message) for message in messages)


def messages_to_legacy(messages: Iterable[Message]) -> list[dict[str, Any]]:
    return [message_to_legacy(message) for message in messages]


__all__ = [
    "BLOCK_TEXT",
    "BLOCK_TOOL_RESULT",
    "BLOCK_TOOL_USE",
    "Block",
    "Message",
    "MessageContractError",
    "ROLE_ASSISTANT",
    "ROLE_USER",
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
