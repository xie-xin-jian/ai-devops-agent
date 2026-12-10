"""Server-Sent Events encoding (Phase 0).

The legacy server streamed via ``sse_starlette.EventSourceResponse`` but did the
framing checks nowhere: no ``id:``, no replay, and a client reconnect silently
restarted the run. This module owns the wire format so both the legacy mount and
the new endpoint emit identical frames:

* ``id: <n>`` is a monotonically increasing integer per run/stream;
* clients resume with ``Last-Event-ID`` and the stream re-emits everything after it;
* ``retry: 3000`` tells the browser how fast to reconnect;
* payloads are single-line JSON (``ensure_ascii=False``, no raw newlines).

Standard-library only, so it is importable before dependencies exist.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

RETRY_MS = 3000
_DATA_PREFIX = "data: "


def encode_data(payload: Mapping[str, Any]) -> str:
    return json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":"))


def format_sse(
    event: Mapping[str, Any],
    *,
    event_id: int | None = None,
    event_type: str | None = None,
    retry_ms: int = RETRY_MS,
) -> str:
    """Render one frame.

    ``event`` is the JSON payload (``{"type": ..., ...}``); ``event_type`` is only
    set for named SSE events, the legacy stream did not use them and clients key
    off ``event["type"]``, so callers normally leave it ``None``.
    """

    parts: list[str] = []
    if event_id is not None:
        parts.append(f"id: {event_id}")
    if event_type:
        parts.append(f"event: {event_type}")
    parts.append(f"retry: {retry_ms}")
    parts.append(_DATA_PREFIX + encode_data(event))
    return "\n".join(parts) + "\n\n"


def parse_last_event_id(headers: Mapping[str, str]) -> int | None:
    """Return the resume cursor from ``Last-Event-ID`` (case-insensitive)."""

    for key, value in headers.items():
        if key.lower() == "last-event-id":
            try:
                return int(str(value).strip())
            except ValueError:
                return None
    return None


def is_resume(headers: Mapping[str, str]) -> bool:
    return parse_last_event_id(headers) is not None


def sse_response(generator, *, headers: Mapping[str, str] | None = None, retry_ms: int = RETRY_MS):
    """Wrap an async string generator in a ``StreamingResponse`` with SSE headers."""

    from sse_starlette.sse import EventSourceResponse  # lazy: optional until Phase 1

    response_headers = {
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
    }
    if headers:
        response_headers.update(headers)
    return EventSourceResponse(generator, headers=response_headers, ping=15)
