"""P2 流事件契约：类型化事件 + SSE 帧编码 + `Last-Event-ID` 重放。

legacy 的流是 dict 拼装 + `sse_starlette`；换 Pydantic AI 的流式输出后，前端消费的
帧格式必须一字不差。本模块把"帧编码"钉死（复用 `app/api/sse.format_sse` 的口径），
并补上断线重放：id 单调递增，`Last-Event-ID: N` 之后的事件按序补发。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

DEFAULT_RETRY_MS = 3000


@dataclass(frozen=True)
class StreamEvent:
    type: str
    data: dict = field(default_factory=dict)
    id: int | None = None

    def to_dict(self) -> dict:
        return {"type": self.type, "data": dict(self.data), "id": self.id}


def encode_data(data: Any) -> str:
    """与 `app/api/sse.encode_data` 完全同口径（前端按此解 JSON）。"""

    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def format_frame(
    event: StreamEvent,
    *,
    event_type: str | None = None,
    retry_ms: int = DEFAULT_RETRY_MS,
) -> str:
    """单帧编码；字段顺序 `id` → `event` → `retry` → `data`，结尾两个换行。

    与 legacy `format_sse` 同口径：`event:` 行只在显式指定时出现（老前端从
    `event["type"]` 取类型）；data 里没有 `type` 时用事件自身类型补上。
    """

    lines = []
    if event.id is not None:
        lines.append(f"id: {event.id}")
    if event_type:
        lines.append(f"event: {event_type}")
    lines.append(f"retry: {int(retry_ms)}")
    payload = dict(event.data)
    payload.setdefault("type", event.type)
    lines.append("data: " + encode_data(payload))
    return "\n".join(lines) + "\n\n"


def parse_last_event_id(headers: Mapping[str, str] | Iterable[tuple[str, str]]) -> int | None:
    items = headers.items() if isinstance(headers, Mapping) else headers
    for raw_name, raw_value in items:
        if raw_name.lower() != "last-event-id":
            continue
        try:
            value = int(str(raw_value).strip())
        except (TypeError, ValueError):
            return None
        return value if value >= 0 else None
    return None


@dataclass
class ReplayBuffer:
    """有界重放窗口；按 id 升序返回 `since` 之后的事件。"""

    maxlen: int = 256
    _events: list[StreamEvent] = field(default_factory=list, repr=False)

    def append(self, event: StreamEvent) -> None:
        if event.id is None:
            raise ValueError("replay buffer requires events with ids")
        self._events.append(event)
        if len(self._events) > self.maxlen:
            del self._events[: len(self._events) - self.maxlen]

    def since(self, last_event_id: int | None) -> list[StreamEvent]:
        if last_event_id is None:
            return list(self._events)
        return [item for item in self._events if item.id is not None and item.id > last_event_id]

    def __len__(self) -> int:
        return len(self._events)


class StreamFramer:
    """给事件分配单调 id、写入重放窗口、输出 SSE 帧。"""

    def __init__(self, *, start_id: int = 0, maxlen: int = 256) -> None:
        self._next_id = start_id
        self.buffer = ReplayBuffer(maxlen=maxlen)

    def emit(self, event_type: str, data: dict | None = None) -> StreamEvent:
        event = StreamEvent(type=event_type, data=dict(data or {}), id=self._next_id)
        self._next_id += 1
        self.buffer.append(event)
        return event

    def frame(self, event_type: str, data: dict | None = None) -> str:
        return format_frame(self.emit(event_type, data))

    def replay(self, last_event_id: int | None) -> list[str]:
        return [format_frame(event) for event in self.buffer.since(last_event_id)]


__all__ = [
    "DEFAULT_RETRY_MS",
    "ReplayBuffer",
    "StreamEvent",
    "StreamFramer",
    "encode_data",
    "format_frame",
    "parse_last_event_id",
]
