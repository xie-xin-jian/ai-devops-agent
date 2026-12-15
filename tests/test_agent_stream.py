"""P2 流式接缝：pydantic-ai 事件流 → legacy SSE 事件/帧（text_delta/tool_use/tool_result/done/error/cancelled）。

全部用 ``FunctionModel(stream_function=...)`` 注入，不访问网络。
"""

import asyncio
import json
import time

import pytest
from pydantic_ai import Agent, DeferredToolRequests
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from app.core.agent_stream import CANCELLED_TEXT, iter_agent_events, iter_sse_frames
from app.core.stream import StreamFramer
from app.core.usage import RunUsageLedger
from app.tools.registry import ToolRegistry
from app.tools.run_context import CancelToken, RunContext


def _stream_model(fn):
    return FunctionModel(stream_function=fn)


def _read_file_stream():
    async def sf(messages, info):
        last = messages[-1]
        parts = list(getattr(last, "parts", ()))
        if any(p.part_kind == "tool-return" for p in parts):
            yield "he"
            yield "llo"
            return
        yield {0: DeltaToolCall(name="read_file", json_args='{"path": "README.md"}', tool_call_id="call_1")}

    return _stream_model(sf)


def _agent(model, executor=None):
    return Agent(
        model,
        deps_type=RunContext,
        toolsets=[ToolRegistry.from_catalog().pydantic_toolset(executor=executor, max_retries=2)],
        output_type=[str, DeferredToolRequests],
        retries=2,
    )


async def _collect(generator):
    return [event async for event in generator]


def test_tool_and_text_stream_events_match_legacy_shape():
    calls = []
    agent = _agent(_read_file_stream(), executor=lambda name, args: calls.append((name, args)) or "file-body")
    ledger = RunUsageLedger()
    events = asyncio.run(_collect(iter_agent_events(agent, "read it", deps=RunContext(), usage=ledger)))
    types = [event["type"] for event in events]
    assert types == ["tool_use", "tool_result", "text_delta", "text_delta", "done"]
    assert calls == [("read_file", {"path": "README.md"})]

    tool_use = events[0]
    assert tool_use["tool"] == "read_file"
    assert tool_use["input"] == {"path": "README.md"}
    assert tool_use["turn"] == 1

    tool_result = events[1]
    assert tool_result["tool"] == "read_file"
    assert tool_result["output"] == "file-body"
    assert tool_result["turn"] == 1
    assert isinstance(tool_result["duration_ms"], int) and tool_result["duration_ms"] >= 0

    assert [event["delta"] for event in events[2:4]] == ["he", "llo"]

    done = events[-1]
    assert done["text"] == "hello"
    assert done["total_turns"] == 2
    assert set(done["usage"]) == {
        "calls", "input", "output", "cache_read", "cache_write", "est_cost_cny", "compactions",
    }
    assert done["usage"]["calls"] == 2
    assert done["usage"]["compactions"] == 0
    assert ledger.summary()["calls"] == 2


def test_long_tool_output_is_truncated_like_legacy():
    long_output = "x" * 2500
    agent = _agent(_read_file_stream(), executor=lambda name, args: long_output)
    events = asyncio.run(_collect(iter_agent_events(agent, "read it", deps=RunContext())))
    tool_result = next(event for event in events if event["type"] == "tool_result")
    assert len(tool_result["output"]) == 2000 + len("\n... (truncated)")
    assert tool_result["output"].endswith("\n... (truncated)")


def test_cancelled_before_start_emits_legacy_cancelled_event():
    token = CancelToken()
    token.cancel()
    agent = _agent(_read_file_stream(), executor=lambda name, args: "x")
    events = asyncio.run(_collect(iter_agent_events(agent, "read it", deps=RunContext(cancel=token))))
    assert events == [{"type": "cancelled", "text": CANCELLED_TEXT}]


def test_stream_exception_becomes_error_event():
    async def broken_sf(messages, info):
        raise ValueError("upstream exploded")
        yield ""  # pragma: no cover - 不可达

    agent = _agent(_stream_model(broken_sf), executor=lambda name, args: "x")
    events = asyncio.run(_collect(iter_agent_events(agent, "hi", deps=RunContext())))
    assert events and events[-1]["type"] == "error"
    assert "upstream exploded" in events[-1]["message"]


def test_deferred_approval_stream_emits_pending_action_without_done():
    async def sf(messages, info):
        last = messages[-1]
        parts = list(getattr(last, "parts", ()))
        if any(p.part_kind == "tool-return" for p in parts):
            yield "done"
            return
        yield {0: DeltaToolCall(name="bash", json_args='{"command": "echo hi"}', tool_call_id="call_bash")}

    agent = _agent(_stream_model(sf), executor=lambda name, args: "ran")
    events = asyncio.run(_collect(iter_agent_events(agent, "run bash", deps=RunContext())))
    assert [event["type"] for event in events][-1] == "pending_action"
    assert all(event["type"] != "done" for event in events)
    pending = events[-1]["pending_action"]
    assert pending["tool_name"] == "bash"
    assert pending["arguments"] == {"command": "echo hi"}
    assert pending["status"] == "pending"


def test_sse_frames_have_ids_and_last_event_id_replays():
    agent = _agent(_read_file_stream(), executor=lambda name, args: "file-body")

    async def first_run():
        framer = StreamFramer(start_id=0)
        frames = await _collect(iter_sse_frames(agent, "read it", deps=RunContext(), framer=framer))
        return framer, frames

    framer, frames = asyncio.run(first_run())
    assert frames
    payloads = []
    for index, frame in enumerate(frames):
        assert frame.startswith(f"id: {index}\n")
        assert frame.endswith("\n\n")
        data_line = next(line for line in frame.splitlines() if line.startswith("data: "))
        payloads.append(json.loads(data_line[len("data: "):]))
    assert [payload["type"] for payload in payloads] == ["tool_use", "tool_result", "text_delta", "text_delta", "done"]
    last_id = len(frames) - 1

    async def second_run():
        return await _collect(
            iter_sse_frames(agent, "read it", deps=RunContext(), framer=framer, last_event_id=last_id)
        )

    second = asyncio.run(second_run())
    assert len(second) == len(frames)
    assert second[0].startswith(f"id: {last_id + 1}\n")

    # 中间断线：窗口里此时有 2 轮事件（共 10 帧，id 0..9），从 id=7 之后重放，应补发 2 帧再继续新事件
    async def replay_run():
        return await _collect(
            iter_sse_frames(agent, "read it", deps=RunContext(), framer=framer, last_event_id=2 * len(frames) - 3)
        )

    replayed = asyncio.run(replay_run())
    assert len(replayed) == len(frames) + 2
    replayed_payloads = [json.loads(
        next(line for line in frame.splitlines() if line.startswith("data: "))[len("data: "):]
    ) for frame in replayed[:2]]
    assert replayed_payloads[0]["type"] == "text_delta"
    assert replayed_payloads[1]["type"] == "done"
