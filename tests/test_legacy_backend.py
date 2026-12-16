"""P1 2b：legacy ToolExecutor 适配器 + TOOL_BACKEND 灰度开关 + 双跑对比。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import pytest

from app.tools.legacy_backend import (
    DualToolBackend,
    LegacyToolBackend,
    legacy_executor_fn,
    normalize_tool_output,
    tool_backend_from_env,
)


@dataclass
class _Result:
    output: str


class _FakeExecutor:
    def __init__(self, output: str = "ok") -> None:
        self.output = output
        self.calls: list[dict] = []

    def execute(self, tool_name, tool_input, *, run_id, registry=None, source=None):
        self.calls.append(
            {
                "name": tool_name,
                "input": dict(tool_input),
                "run_id": run_id,
                "registry": registry,
                "source": source,
            }
        )
        return _Result(self.output)

    async def __call__(self, tool_name, tool_input):
        return self.execute(
            tool_name, dict(tool_input), run_id="dual-run", source="chat"
        ).output


def test_backend_from_env_defaults_and_validates():
    assert tool_backend_from_env({}) == "legacy"
    assert tool_backend_from_env({"TOOL_BACKEND": " NEW "}) == "new"
    assert tool_backend_from_env({"TOOL_BACKEND": "both"}) == "both"
    with pytest.raises(ValueError, match="TOOL_BACKEND"):
        tool_backend_from_env({"TOOL_BACKEND": "bogus"})


def test_legacy_backend_binds_run_context_and_returns_output():
    executor = _FakeExecutor("hi\n")
    backend = LegacyToolBackend(
        executor, run_id="run-9", source="chat", registry="REG", use_thread=False
    )
    assert backend.call("bash", {"command": "echo hi"}) == "hi\n"
    assert executor.calls == [
        {
            "name": "bash",
            "input": {"command": "echo hi"},
            "run_id": "run-9",
            "registry": "REG",
            "source": "chat",
        }
    ]


def test_legacy_backend_permission_error_becomes_policy_text():
    class _Denied(_FakeExecutor):
        def execute(self, *args, **kwargs):
            raise PermissionError("write disabled")

    backend = LegacyToolBackend(_Denied(), run_id="r1", use_thread=False)
    assert backend.call("write_file", {"path": "a"}) == "Policy denied: write disabled"


def test_legacy_backend_value_error_propagates():
    class _Unknown(_FakeExecutor):
        def execute(self, *args, **kwargs):
            raise ValueError("No executor registered for tool 'nope'")

    backend = LegacyToolBackend(_Unknown(), run_id="r1", use_thread=False)
    with pytest.raises(ValueError, match="No executor registered"):
        backend.call("nope", {})


def test_legacy_backend_async_and_executor_fn():
    executor = _FakeExecutor("42")

    async def scenario():
        fn = legacy_executor_fn(executor, run_id="r2", source="api")
        out = await fn("get_task", {"task_id": "t1"})
        assert out == "42"
        assert executor.calls[0]["run_id"] == "r2"
        assert executor.calls[0]["source"] == "api"

    asyncio.run(scenario())


def test_normalize_tool_output_json_aware():
    assert normalize_tool_output('{"b": 1, "a": 2}') == normalize_tool_output(
        '{"a":2,"b":1}'
    )
    assert normalize_tool_output("plain") == "plain"
    assert normalize_tool_output('{"a": 1}') != normalize_tool_output("plain")


def test_dual_backend_returns_primary_and_reports_diff():
    primary = _FakeExecutor('{"a": 1}')
    secondary = _FakeExecutor('{"a": 1}')
    diffs: list = []
    dual = DualToolBackend(primary, secondary, on_diff=diffs.append)

    async def scenario():
        out = await dual("disk_usage", {"path": "/"})
        assert out == '{"a": 1}'
        assert diffs == []
        assert len(primary.calls) == 1 and len(secondary.calls) == 1

    asyncio.run(scenario())


def test_dual_backend_records_mismatch():
    primary = _FakeExecutor("new-output")
    secondary = _FakeExecutor("legacy-output")
    diffs: list = []
    dual = DualToolBackend(primary, secondary, on_diff=diffs.append)

    async def scenario():
        out = await dual("glob", {"pattern": "*.py"})
        assert out == "new-output"

    asyncio.run(scenario())
    assert len(diffs) == 1
    diff = diffs[0]
    assert diff.tool_name == "glob"
    assert diff.same is False
    assert diff.primary_output == "new-output"
    assert diff.secondary_output == "legacy-output"


def test_dual_backend_mutating_skips_secondary():
    primary = _FakeExecutor("written")
    secondary = _FakeExecutor("written")
    dual = DualToolBackend(primary, secondary, mutating=True)

    async def scenario():
        out = await dual("write_file", {"path": "a", "content": "x"})
        assert out == "written"

    asyncio.run(scenario())
    assert len(primary.calls) == 1
    assert secondary.calls == []


def test_dual_backend_secondary_failure_is_a_diff_and_primary_wins():
    class _Broken(_FakeExecutor):
        def execute(self, *args, **kwargs):
            raise RuntimeError("legacy down")

    diffs: list = []
    dual = DualToolBackend(
        _FakeExecutor("fine"), _Broken(), on_diff=diffs.append
    )

    async def scenario():
        out = await dual("cpu_usage", {})
        assert out == "fine"

    asyncio.run(scenario())
    assert len(diffs) == 1
    assert diffs[0].error == "secondary failed: legacy down"


def test_dual_backend_primary_failure_propagates_without_secondary():
    class _Broken(_FakeExecutor):
        def execute(self, *args, **kwargs):
            raise RuntimeError("new down")

    secondary = _FakeExecutor("ok")
    diffs: list = []
    dual = DualToolBackend(_Broken(), secondary, on_diff=diffs.append)

    async def scenario():
        with pytest.raises(RuntimeError, match="new down"):
            await dual("cpu_usage", {})

    asyncio.run(scenario())
    assert secondary.calls == []
    assert diffs[0].error == "primary failed: new down"


def test_chat_router_executor_factory_binds_legacy_executor_per_run():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from pydantic_ai.models.function import DeltaToolCall, FunctionModel

    from app.api.chat import create_chat_router
    from app.core.agent import build_agent
    from app.core.conversation import InMemoryConversationStore
    from app.tools.registry import ToolRegistry

    executions = []
    executor = _FakeExecutor("hi\n")
    executor.execute = None  # type: ignore[method-assign]

    def fake_execute(tool_name, tool_input, *, run_id, registry=None, source=None):
        executions.append((tool_name, dict(tool_input), run_id, source))
        return _Result("hi\n")

    executor.execute = fake_execute  # type: ignore[method-assign]

    async def sf(messages, info):
        parts = list(getattr(messages[-1], "parts", ()))
        if any(p.part_kind == "tool-return" for p in parts):
            yield "done"
            return
        yield {
            0: DeltaToolCall(
                name="memory_usage", json_args="{}", tool_call_id="c1"
            )
        }

    agent = build_agent(
        FunctionModel(stream_function=sf),
        registry=ToolRegistry.from_catalog(),
        max_retries=1,
        toolset_max_retries=1,
    )
    app = FastAPI()
    app.include_router(
        create_chat_router(
            agent,
            store=InMemoryConversationStore(),
            executor_factory=lambda session_id: legacy_executor_fn(
                executor, run_id=session_id, source="chat"
            ),
        )
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/chat/stream", json={"message": "run bash", "session_id": "s-backend"}
        )
        assert response.status_code == 200
        assert '"type":"done"' in response.text
        assert '"type":"pending_action"' not in response.text
    assert executions == [("memory_usage", {}, "s-backend", "chat")]
