"""P2 流式错误恢复：429/529 退避、fallback 切换、溢出压缩、输出升级、已出事件不重试。"""

from __future__ import annotations

import asyncio

from pydantic_ai import Agent
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)
from pydantic_ai.models.function import FunctionModel

from app.core.agent_stream import iter_agent_events
from app.core.recovery import RecoveryState
from app.core.usage import RunUsageLedger


async def _collect(generator):
    return [event async for event in generator]


def _agent(sf):
    return Agent(
        FunctionModel(stream_function=sf),
        output_type=str,
        retries=0,
    )


def _state(**overrides) -> RecoveryState:
    base = RecoveryState(
        primary_model="primary",
        fallback_model_id="fallback",
        current_model="primary",
        current_max_tokens=8000,
    )
    for key, value in overrides.items():
        setattr(base, key, value)
    return base


def test_rate_limit_retries_before_any_event():
    calls = []
    sleeps = []

    async def sf(messages, info):
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("429 rate limit reached")
        yield "hello"

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    state = _state()
    events = asyncio.run(
        _collect(
            iter_agent_events(
                _agent(sf),
                "hi",
                recovery_state=state,
                sleep=fake_sleep,
            )
        )
    )
    assert calls == [1, 1, 1]
    assert len(sleeps) == 2
    assert events[-1]["type"] == "done"
    assert events[-1]["text"] == "hello"
    assert state.consecutive_529 == 0


def test_overloaded_switches_to_fallback_model():
    primary_calls = []
    fallback_calls = []

    async def primary(messages, info):
        primary_calls.append(1)
        raise RuntimeError("529 overloaded")
        yield ""  # pragma: no cover

    async def fallback(messages, info):
        fallback_calls.append(1)
        yield "from fallback"

    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    state = _state(fallback_model_id="fallback")
    events = asyncio.run(
        _collect(
            iter_agent_events(
                _agent(primary),
                "hi",
                recovery_state=state,
                fallback_model=FunctionModel(stream_function=fallback),
                sleep=fake_sleep,
            )
        )
    )
    assert primary_calls == [1, 1]
    assert fallback_calls == [1]
    assert state.current_model == "fallback"
    assert state.consecutive_529 == 0
    assert events[-1]["type"] == "done"
    assert events[-1]["text"] == "from fallback"


def test_prompt_too_long_compacts_history_and_retries():
    seen = []

    async def sf(messages, info):
        seen.append(messages)
        if len(seen) == 1:
            raise RuntimeError("prompt is too long: 210000 tokens")
        yield "compacted ok"

    async def summarizer(messages):
        return "SUMMARY OF EARLIER TURNS"

    history = [
        ModelRequest(parts=[UserPromptPart("old question " * 40)]),
        ModelResponse(parts=[TextPart("old answer " * 40)]),
    ]
    state = _state()
    events = asyncio.run(
        _collect(
            iter_agent_events(
                _agent(sf),
                "new question",
                message_history=history,
                recovery_state=state,
                summarizer=summarizer,
                goal="finish the task",
                sleep=lambda s: asyncio.sleep(0),
            )
        )
    )
    assert events[-1]["type"] == "done"
    assert events[-1]["text"] == "compacted ok"
    assert state.recovery_count == 1
    assert len(seen) == 2
    from app.core.history import message_text

    joined = "\n".join(message_text(m) for m in seen[1])
    assert "SUMMARY OF EARLIER TURNS" in joined
    assert "old answer " * 2 not in joined


def test_output_limit_escalates_tokens_once():
    settings_seen = []
    calls = []

    async def sf(messages, info):
        settings_seen.append(dict(info.model_settings or {}))
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("max_tokens limit reached")
        yield "long answer"

    state = _state()
    events = asyncio.run(
        _collect(
            iter_agent_events(
                _agent(sf),
                "hi",
                recovery_state=state,
                sleep=lambda s: asyncio.sleep(0),
            )
        )
    )
    assert events[-1]["type"] == "done"
    assert events[-1]["text"] == "long answer"
    assert state.has_escalated is True
    assert settings_seen[0]["max_tokens"] == 8000
    assert settings_seen[1]["max_tokens"] == 16000
    assert state.recovery_count == 1


def test_error_after_emitted_events_is_not_retried():
    calls = []

    async def broken_sf(messages, info):
        calls.append(1)
        yield "partial"
        raise RuntimeError("429 rate limit")

    state = _state()
    events = asyncio.run(
        _collect(
            iter_agent_events(
                _agent(broken_sf),
                "hi",
                recovery_state=state,
                sleep=lambda s: asyncio.sleep(0),
            )
        )
    )
    assert len(calls) == 1
    assert events[0]["type"] == "text_delta"
    assert events[0]["delta"] == "partial"
    assert events[-1]["type"] == "error"
    assert "429" in events[-1]["message"]


def test_exhausted_rate_limit_retries_emit_error():
    calls = []

    async def sf(messages, info):
        calls.append(1)
        raise RuntimeError("429 rate limit")
        yield ""  # pragma: no cover

    async def fake_sleep(seconds):
        return None

    state = _state()
    events = asyncio.run(
        _collect(
            iter_agent_events(
                _agent(sf),
                "hi",
                recovery_state=state,
                max_retries=2,
                sleep=fake_sleep,
            )
        )
    )
    assert len(calls) == 2
    assert events[-1]["type"] == "error"
    assert "429" in events[-1]["message"]
    assert len(events) == 1


def test_without_recovery_state_behavior_unchanged():
    calls = []

    async def sf(messages, info):
        calls.append(1)
        raise RuntimeError("429 rate limit")
        yield ""  # pragma: no cover

    events = asyncio.run(_collect(iter_agent_events(_agent(sf), "hi")))
    assert len(calls) == 1
    assert events == [{"type": "error", "message": "429 rate limit"}]


def test_ledger_records_usage_on_recovered_stream():
    async def sf(messages, info):
        yield "ok"

    ledger = RunUsageLedger()
    events = asyncio.run(
        _collect(
            iter_agent_events(
                _agent(sf),
                "hi",
                usage=ledger,
                recovery_state=_state(),
            )
        )
    )
    assert events[-1]["type"] == "done"
    assert ledger.summary()["calls"] >= 1
