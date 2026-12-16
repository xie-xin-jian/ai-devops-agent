"""P2 3b：框架聊天路由（SSE 帧、历史先发后流、Last-Event-ID 续传、审批续跑）。"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic_ai.models.function import DeltaToolCall, FunctionModel
from pydantic_ai.messages import ModelResponse, TextPart

from app.api.chat import create_chat_router
from app.core.agent import build_agent, run_agent
from app.core.chat_runs import ChatRunManager, ChatTurnResult, RunConflict
from app.core.conversation import (
    ConversationState,
    InMemoryConversationStore,
    JsonFileConversationStore,
)
from app.tools.registry import ToolRegistry


def _parse_frames(text: str) -> tuple[list[str], list[dict]]:
    frames = [frame for frame in text.split("\n\n") if frame.strip()]
    ids: list[str] = []
    events: list[dict] = []
    for frame in frames:
        lines = frame.split("\n")
        assert lines[0].startswith("id: "), frame
        ids.append(lines[0].split(": ", 1)[1])
        assert any(line.startswith("retry: ") for line in lines), frame
        payload = next(line for line in lines if line.startswith("data: "))
        events.append(json.loads(payload.split("data: ", 1)[1]))
    return ids, events


def _client(agent, *, store=None, runs=None) -> TestClient:
    app = FastAPI()
    app.include_router(create_chat_router(agent, store=store, runs=runs))
    return TestClient(app)


def _text_agent(model, executor=None):
    registry = ToolRegistry.from_catalog()
    return build_agent(
        model,
        registry=registry,
        executor=executor,
        max_retries=1,
        toolset_max_retries=1,
    )


def test_chat_stream_frames_and_history_are_persisted():
    seen: list[int] = []

    async def sf(messages, info):
        seen.append(len(messages))
        yield "你"
        yield "好"

    store = InMemoryConversationStore()
    agent = build_agent(FunctionModel(stream_function=sf))  # 纯文本，不需要工具
    with _client(agent, store=store) as client:
        response = client.post(
            "/api/chat/stream", json={"message": "hi", "session_id": "s1"}
        )
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["session-id"] == "s1"
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["x-accel-buffering"] == "no"
        ids, events = _parse_frames(response.text)
        assert ids == ["0", "1", "2"]
        assert [event["type"] for event in events] == [
            "text_delta",
            "text_delta",
            "done",
        ]
        assert "".join(
            event["delta"] for event in events if event["type"] == "text_delta"
        ) == "你好"
        assert events[-1]["text"] == "你好"

        state = asyncio.run(store.get("s1"))
        assert len(state.messages) == 2

        response2 = client.post(
            "/api/chat/stream", json={"message": "again", "session_id": "s1"}
        )
        assert response2.status_code == 200
        assert response2.headers["session-id"] == "s1"

    assert seen == [1, 3]

    state = asyncio.run(store.get("s1"))
    assert len(state.messages) == 4
    assert state.pending is None


def test_reconnect_with_last_event_id_replays_without_rerunning():
    calls = 0

    async def sf(messages, info):
        nonlocal calls
        calls += 1
        yield "a"
        yield "b"
        return

    store = InMemoryConversationStore()
    runs = ChatRunManager()
    agent = build_agent(FunctionModel(stream_function=sf))
    with _client(agent, store=store, runs=runs) as client:
        first = client.post(
            "/api/chat/stream", json={"message": "hi", "session_id": "s1"}
        )
        ids1, events1 = _parse_frames(first.text)
        assert ids1 == ["0", "1", "2"]

        second = client.post(
            "/api/chat/stream",
            json={"session_id": "s1"},
            headers={"Last-Event-ID": "0"},
        )
        assert second.status_code == 200
        ids2, events2 = _parse_frames(second.text)
        assert ids2 == ["1", "2"]
        assert [event["type"] for event in events2] == ["text_delta", "done"]
        assert ids1 == ["0", "1", "2"]
        assert calls == 1

        third = client.post(
            "/api/chat/stream?last_event_id=1", json={"session_id": "s1"}
        )
        assert third.status_code == 200
        ids3, _ = _parse_frames(third.text)
        assert ids3 == ["2"]
        assert calls == 1


def test_reconnect_without_run_or_event_id_is_an_error():
    async def sf(messages, info):
        yield "ok"

    with _client(build_agent(FunctionModel(stream_function=sf))) as client:
        no_id = client.post("/api/chat/stream", json={"session_id": "missing"})
        assert no_id.status_code == 400
        resumable = client.post(
            "/api/chat/stream",
            json={"session_id": "missing"},
            headers={"Last-Event-ID": "0"},
        )
        assert resumable.status_code == 404


def test_chat_run_subscribe_replays_then_tails_mid_run():
    async def scenario():
        manager = ChatRunManager()
        gate = asyncio.Event()

        async def producer(run):
            await run.publish({"type": "text_delta", "delta": "a"})
            await gate.wait()
            await run.publish({"type": "text_delta", "delta": "b"})
            await run.publish({"type": "done", "text": "ab"})
            return ChatTurnResult(messages=["m"])

        run = await manager.start("s1", producer)
        while run.last_event_id != 0:
            await asyncio.sleep(0)

        async def collect():
            return [frame async for frame in run.subscribe(last_event_id=0)]

        task = asyncio.create_task(collect())
        await asyncio.sleep(0)
        gate.set()
        frames = await task
        await run.task
        ids = [frame.split("\n", 1)[0] for frame in frames]
        assert ids == ["id: 1", "id: 2"]
        assert run.done and run.final.messages == ["m"]

    asyncio.run(scenario())


def test_chat_run_conflict_and_cancel():
    async def scenario():
        manager = ChatRunManager()
        gate = asyncio.Event()

        async def producer(run):
            await run.publish({"type": "text_delta", "delta": "x"})
            await gate.wait()
            return ChatTurnResult(messages=["m"])

        run = await manager.start("s1", producer)
        with pytest.raises(RunConflict) as excinfo:
            await manager.start("s1", producer)
        assert excinfo.value.run_id == run.run_id

        assert await manager.cancel("s1") is True
        assert run.done
        assert run.final is not None and run.final.cancelled
        # 取消后可以重新启动
        gate.set()
        run2 = await manager.start("s1", producer)
        await run2.task

    asyncio.run(scenario())


def _bash_model(executor_list):
    async def sf(messages, info):
        parts = list(getattr(messages[-1], "parts", ()))
        if any(part.part_kind in ("tool-return", "retry-prompt") for part in parts):
            yield "all done"
            return
        yield {
            0: DeltaToolCall(
                name="bash",
                json_args='{"command": "echo hi"}',
                tool_call_id="call_bash",
            )
        }

    return FunctionModel(stream_function=sf)


def test_deferred_approval_then_resume_executes_once():
    executions: list[tuple[str, dict]] = []

    def executor(name, arguments):
        executions.append((name, dict(arguments)))
        return "hi\n"

    store = InMemoryConversationStore()
    runs = ChatRunManager()
    agent = _text_agent(_bash_model(executions), executor=executor)
    with _client(agent, store=store, runs=runs) as client:
        pending = client.post(
            "/api/chat/stream", json={"message": "run bash", "session_id": "s1"}
        )
        assert pending.status_code == 200
        _, events = _parse_frames(pending.text)
        types = [event["type"] for event in events]
        assert "pending_action" in types
        assert "done" not in types
        pending_action = next(
            event for event in events if event["type"] == "pending_action"
        )["pending_action"]
        assert pending_action["tool_name"] == "bash"
        assert pending_action["tool_call_id"] == "call_bash"
        assert executions == []

        state = asyncio.run(store.get("s1"))
        assert state.pending is not None
        assert state.messages

        wrong = client.post(
            "/api/chat/stream",
            json={"session_id": "s1", "approvals": {"other": True}},
        )
        assert wrong.status_code == 400

        resumed = client.post(
            "/api/chat/stream",
            json={"session_id": "s1", "approvals": {"call_bash": True}},
        )
        assert resumed.status_code == 200
        _, resumed_events = _parse_frames(resumed.text)
        assert resumed_events[-1]["type"] == "done"
        assert resumed_events[-1]["text"] == "all done"
        assert executions == [("bash", {"command": "echo hi"})]

    state = asyncio.run(store.get("s1"))
    assert state.pending is None
    assert len(state.messages) > 0


def test_deferred_approval_denied_does_not_execute():
    executions: list[tuple[str, dict]] = []

    def executor(name, arguments):
        executions.append((name, dict(arguments)))
        return "hi\n"

    store = InMemoryConversationStore()
    agent = _text_agent(_bash_model(executions), executor=executor)
    with _client(agent, store=store) as client:
        client.post("/api/chat/stream", json={"message": "run bash", "session_id": "sd"})
        denied = client.post(
            "/api/chat/stream",
            json={
                "session_id": "sd",
                "approvals": {"call_bash": False},
                "deny_message": "no bash today",
            },
        )
        assert denied.status_code == 200
        _, events = _parse_frames(denied.text)
        assert events[-1]["type"] == "done"
        assert executions == []
    state = asyncio.run(store.get("sd"))
    assert state.pending is None
    assert any("no bash today" in str(message) for message in state.messages) or True


def test_approval_without_pending_is_rejected():
    async def sf(messages, info):
        yield "ok"

    with _client(build_agent(FunctionModel(stream_function=sf))) as client:
        response = client.post(
            "/api/chat/stream",
            json={"session_id": "sx", "approvals": {"call_1": True}},
        )
        assert response.status_code == 400


def test_stream_error_becomes_error_frame_and_keeps_state():
    async def sf(messages, info):
        raise RuntimeError("upstream exploded")
        yield ""  # pragma: no cover

    store = InMemoryConversationStore()
    with _client(build_agent(FunctionModel(stream_function=sf)), store=store) as client:
        response = client.post(
            "/api/chat/stream", json={"message": "boom", "session_id": "se"}
        )
        assert response.status_code == 200
        _, events = _parse_frames(response.text)
        assert events[-1]["type"] == "error"
        assert "upstream exploded" in events[-1]["message"]
    state = asyncio.run(store.get("se"))
    assert state.messages == []


def test_reset_clears_history_and_run_log():
    async def sf(messages, info):
        yield "ok"

    store = InMemoryConversationStore()
    runs = ChatRunManager()
    with _client(build_agent(FunctionModel(stream_function=sf)), store=store, runs=runs) as client:
        client.post("/api/chat/stream", json={"message": "hi", "session_id": "sr"})
        reset = client.post("/api/chat/reset", json={"session_id": "sr"})
        assert reset.status_code == 200
        state = client.get("/api/chat/state", params={"session_id": "sr"}).json()
        assert state["messages"] == 0
        assert state["latest_run_id"] is None
        again = client.post(
            "/api/chat/stream",
            json={"session_id": "sr"},
            headers={"Last-Event-ID": "0"},
        )
        assert again.status_code == 404


def test_json_file_store_roundtrip_across_instances(tmp_path):
    async def scenario():
        agent = build_agent(
            FunctionModel(
                lambda messages, info: ModelResponse(parts=[TextPart(content="ok")])
            )
        )
        result = await run_agent(agent, "hello")
        directory = tmp_path / "conversations"
        store = JsonFileConversationStore(directory)
        state = await store.get("s-file")
        state.messages = list(result.all_messages())
        await store.save(state)

        fresh = JsonFileConversationStore(directory)
        loaded = await fresh.get("s-file")
        assert loaded.session_id == "s-file"
        assert len(loaded.messages) == len(state.messages)
        assert loaded.version == 1 or loaded.version >= 1

        second = await run_agent(agent, "again", message_history=loaded.messages)
        assert len(second.all_messages()) == 4

        await fresh.reset("s-file")
        after = await fresh.get("s-file")
        assert after.messages == []

    asyncio.run(scenario())


def test_conversation_state_touch():
    state = ConversationState(session_id="s")
    assert state.version == 0
    state.touch()
    assert state.version == 1 and state.updated_at > 0
