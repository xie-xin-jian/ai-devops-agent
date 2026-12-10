"""Event vocabulary must match the frozen golden snapshot.

The heavy lifting lives in `scripts/selfcheck.py` so the same assertions run with
and without pytest available.
"""

from __future__ import annotations


def test_event_vocabulary_and_validation() -> None:
    from scripts.selfcheck import check_events

    check_events()


def test_stream_log_replay_is_monotonic() -> None:
    from app.platform.events import Event, StreamLog

    stream = StreamLog(capacity=2)
    assert stream.append(Event.of("text", text="a")) == 1
    assert stream.append(Event.of("text", text="b")) == 2
    assert stream.append(Event.of("text", text="c")) == 3
    assert "id: 3" in stream.replay_after(2)[0]
    assert len(stream.replay_after(0)) == 2, "capacity bounds retention"
    assert stream.gap(0) is True, "evicted ids must be reported as a gap"


def test_tool_result_payload_requires_declared_keys_only() -> None:
    from app.platform.events import Event, UnknownEventError

    event = Event.of("tool_result", tool="bash", content="ok", tool_use_id="t1", duration_ms=12)
    assert event.to_wire()["type"] == "tool_result"
    try:
        Event.of("tool_result", tool="bash", unexpected="x")
    except UnknownEventError:
        pass
    else:
        raise AssertionError("undeclared key accepted")
