"""MCP 线格式契约。

两个传输形态：

- **stdio**：UTF-8 JSON 一行一条消息，``\n`` 结束（legacy ``agent/mcp/stdio.py``
  用 ``readline`` 读、``json.dumps`` + ``\n`` 写）；这里提供增量解码器，半行/
  多行粘包都能正确处理。
- **streamable HTTP / SSE**：``event: message\ndata: {...}\n\n``（legacy
  ``agent/mcp/sse.py`` 按此解析）。事件名不是 ``message`` 的帧忽略数据但保留
  事件名，便于上层记日志。

帧里出现非法 JSON 或非对象时不抛异常给整个流，而是交给调用方按 ``ProtocolError``
处理——一条坏消息不应该杀死整条连接。
"""

from __future__ import annotations

import json
from typing import Any, Iterable


class ProtocolError(ValueError):
    """帧格式错误（不可恢复的协议层错误）。"""


def encode_line(message: dict[str, Any]) -> bytes:
    """一条 JSON-RPC 消息编码为 stdio 行（紧凑 JSON + 换行）。"""
    return (json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


class JsonLineDecoder:
    """把任意多行字节流增量切成消息字典。"""

    def __init__(self) -> None:
        self._buffer = b""

    def feed(self, chunk: bytes) -> list[dict[str, Any]]:
        self._buffer += chunk
        messages: list[dict[str, Any]] = []
        while True:
            index = self._buffer.find(b"\n")
            if index < 0:
                break
            raw, self._buffer = self._buffer[:index], self._buffer[index + 1 :]
            line = raw.strip()
            if not line:
                continue
            messages.append(decode_line(line))
        return messages

    def flush(self) -> list[dict[str, Any]]:
        """流结束时处理最后一条没有换行结尾的消息。"""
        raw, self._buffer = self._buffer, b""
        line = raw.strip()
        return [decode_line(line)] if line else []


def decode_line(line: bytes | str) -> dict[str, Any]:
    text = line.decode("utf-8") if isinstance(line, bytes) else line
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"invalid JSON frame: {exc}") from exc
    if not isinstance(payload, dict):
        raise ProtocolError("JSON-RPC frame must be an object")
    return payload


def format_sse_message(payload: dict[str, Any]) -> str:
    """SSE 帧：``event: message`` + 单行 ``data:`` + 空行结尾。"""
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: message\ndata: {data}\n\n"


def parse_sse_events(text: str) -> list[tuple[str, str]]:
    """把 SSE 文本切成 ``(event, data)``；多行 data 以换行拼接，注释忽略。"""
    events: list[tuple[str, str]] = []
    event = "message"
    data_lines: list[str] = []
    for line in text.splitlines():
        if not line:
            if data_lines:
                events.append((event, "\n".join(data_lines)))
            event, data_lines = "message", []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if field == "event":
            event = value
        elif field == "data":
            data_lines.append(value)
    if data_lines:
        events.append((event, "\n".join(data_lines)))
    return events


def parse_sse_messages(text: str) -> list[dict[str, Any]]:
    """只要 ``message`` 事件，并解码成 JSON-RPC 字典。"""
    return [
        decode_line(payload)
        for event, payload in parse_sse_events(text)
        if event == "message"
    ]
