"""Domain events, the in-process bus, and the replay log (Phase 0 slice 1b).

Why this exists
---------------
The legacy runtime emits ~13 event types by yielding plain dicts
(``FunctionToolCallEvent`` subclasses in ``agent/core/tool_loop.py``) straight into
the SSE generator. Nothing validates them, so a typo in a key silently produces an
event the frontend ignores. Here the vocabulary is an enum, the payload shape is
checked at construction time, and the wire format is produced by one function.

The bus is deliberately minimal (asyncio queues, no redis): it decouples "producer
of a run" from "SSE writer" so the stream can be resumed, and it is the seam where
a Redis/Postgres bus drops in later (Phase 4) without touching producers.

Standard-library only, so it is testable before the third-party stack installs.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, AsyncIterator, Iterable, Iterator

from app.api.sse import format_sse

log = logging.getLogger(__name__)

_SENTINEL = object()


class EventType(StrEnum):
    """The frozen SSE vocabulary (``contracts/golden/events.json``)."""

    TEXT = "text"
    TEXT_DELTA = "text_delta"
    THINKING = "thinking"
    TOOL_USE = "tool_use"
    TOOL_RESULT = "tool_result"
    STATUS = "status"
    PENDING_ACTION = "pending_action"
    COMPACTION = "compaction"
    DONE = "done"
    ERROR = "error"
    CANCELLED = "cancelled"
    EVAL_APPROVAL = "eval_approval"
    EVAL_EXCEPTION = "eval_exception"


#: Allowed payload keys per event type. Mirrors the golden snapshot; the contract
#: test compares both directions so a producer key cannot be dropped silently.
EVENT_FIELDS: dict[EventType, frozenset[str]] = {
    EventType.TEXT: frozenset({"text"}),
    EventType.TEXT_DELTA: frozenset({"delta"}),
    EventType.THINKING: frozenset({"turn"}),
    EventType.TOOL_USE: frozenset({"id", "name", "input", "tool", "turn"}),
    EventType.TOOL_RESULT: frozenset({"tool", "tool_use_id", "content", "output", "duration_ms", "turn"}),
    EventType.STATUS: frozenset({"message", "turn"}),
    EventType.PENDING_ACTION: frozenset({"pending_action", "turn"}),
    EventType.COMPACTION: frozenset(
        {
            "phase",
            "reason",
            "window",
            "before",
            "after",
            "status",
        }
    ),
    EventType.DONE: frozenset({"text", "total_turns", "usage"}),
    EventType.ERROR: frozenset({"message"}),
    EventType.CANCELLED: frozenset({"text"}),
    EventType.EVAL_APPROVAL: frozenset(),
    EventType.EVAL_EXCEPTION: frozenset({"message"}),
}


class UnknownEventError(ValueError):
    """Raised when an event has an unknown type or an undeclared payload key."""


@dataclass(slots=True)
class Event:
    """A validated domain event. Payload order is preserved (wire stability)."""

    type: EventType
    payload: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def of(cls, event_type: str | EventType, **payload: Any) -> "Event":
        try:
            kind = EventType(event_type)
        except ValueError as exc:  # pragma: no cover - defensive, enum is closed
            raise UnknownEventError(f"unknown event type {event_type!r}") from exc
        allowed = EVENT_FIELDS[kind]
        extra = set(payload) - allowed
        if extra:
            raise UnknownEventError(
                f"event {kind.value!r} got undeclared keys {sorted(extra)}; "
                f"allowed: {sorted(allowed)}"
            )
        return cls(kind, payload)

    def to_wire(self) -> dict[str, Any]:
        """``{"type": ..., **payload}`` -- exactly what clients key on."""

        return {"type": self.type.value, **self.payload}

    def frame(self, *, seq: int | None = None) -> str:
        return format_sse(self.to_wire(), event_id=seq)

    def __repr__(self) -> str:  # keeps logs readable
        keys = ",".join(self.payload)
        return f"Event({self.type.value}, [{keys}])"


@dataclass(slots=True, eq=False)
class Subscription:
    """One consumer's view of the bus; queue-full drops the *oldest* frame."""

    queue: asyncio.Queue[Any]
    dropped: int = 0

    def __aiter__(self) -> "Subscription":
        return self

    async def __anext__(self) -> Event:
        item = await self.queue.get()
        if item is _SENTINEL:
            raise StopAsyncIteration
        return item

    async def close(self) -> None:
        try:
            self.queue.put_nowait(_SENTINEL)
        except asyncio.QueueFull:  # pragma: no cover - only under extreme lag
            pass


class EventBus:
    """Fan-out to every live subscriber. Slow consumers lose old frames, never block."""

    def __init__(self, *, max_queue: int = 512) -> None:
        self._max_queue = max_queue
        self._subs: set[Subscription] = set()
        self._closed = False

    @property
    def subscriber_count(self) -> int:
        return len(self._subs)

    def subscribe(self, *, maxsize: int | None = None) -> Subscription:
        if self._closed:
            raise RuntimeError("bus is closed")
        sub = Subscription(asyncio.Queue(maxsize=maxsize or self._max_queue))
        self._subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        self._subs.discard(sub)

    def publish(self, event: Event) -> None:
        """Non-blocking fan-out. Safe to call from the same loop as subscribers."""

        if self._closed:
            return
        for sub in list(self._subs):
            try:
                sub.queue.put_nowait(event)
            except asyncio.QueueFull:
                sub.dropped += 1
                try:
                    sub.queue.get_nowait()  # drop oldest, keep the stream live
                    sub.queue.put_nowait(event)
                except (asyncio.QueueEmpty, asyncio.QueueFull):  # pragma: no cover
                    pass
                log.warning("event_bus.dropped", extra={"event": event.type.value})

    async def close(self) -> None:
        self._closed = True
        for sub in list(self._subs):
            await sub.close()
        self._subs.clear()

    async def stream(self, *, maxsize: int | None = None) -> AsyncIterator[Event]:
        """Convenience: ``async for event in bus.stream(): ...`` with auto-cleanup."""

        sub = self.subscribe(maxsize=maxsize)
        try:
            async for event in sub:
                yield event
        finally:
            self.unsubscribe(sub)


class StreamLog:
    """Monotonic sequence + bounded replay, so ``Last-Event-ID`` can resume.

    Semantics: ``append`` returns the next id starting at 1. ``replay_after(0)``
    returns everything retained; ``replay_after(n)`` returns frames with id > n.
    Ids beyond the retention window are reported via :meth:`replay_after` return
    value so the endpoint can send an ``error`` event instead of silently
    skipping output.
    """

    def __init__(self, capacity: int = 2048) -> None:
        self._capacity = capacity
        self._items: deque[tuple[int, Event]] = deque(maxlen=capacity)
        self._seq = 0

    @property
    def last_seq(self) -> int:
        return self._seq

    def append(self, event: Event) -> int:
        self._seq += 1
        self._items.append((self._seq, event))
        return self._seq

    def replay_after(self, seq: int) -> list[str]:
        """Frames (already formatted) with ``id > seq``."""

        return [event.frame(seq=item_seq) for item_seq, event in self._items if item_seq > seq]

    def gap(self, seq: int) -> bool:
        """True when ``seq`` predates everything retained (replay impossible)."""

        if not self._items:
            return seq < self._seq
        return seq < self._items[0][0] - 1

    def frames(self, events: Iterable[Event]) -> Iterator[str]:
        for event in events:
            yield event.frame(seq=self.append(event))
