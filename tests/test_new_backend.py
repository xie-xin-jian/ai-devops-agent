"""P1 2b：新执行壳 NewToolBackend + legacy/new/both 切换测试。"""

from __future__ import annotations

import asyncio

import pytest

from app.tools.legacy_backend import DualToolBackend, LegacyToolBackend
from app.tools.new_backend import NewToolBackend, select_tool_backend


class _FakeSandbox:
    base_dir = "/tmp/fake-sandbox"

    def __init__(self) -> None:
        self.created: list[tuple] = []
        self.reads: list[tuple] = []

    def get(self, run_id):
        return None

    def create(self, run_id, *, source_workspace=None, owner_id="", source="chat"):
        self.created.append((run_id, source_workspace, owner_id, source))
        return type("S", (), {"to_dict": lambda self: {"id": "sb-1"}})()

    def read_file(self, run_id, path, *, limit=None, offset=0):
        self.reads.append((run_id, path, limit, offset))
        return "content-of-" + path

    def write_file(self, run_id, path, content):
        return f"wrote {path} ({len(content)})"

    def edit_file(self, run_id, path, old_text, new_text):
        return f"edited {path}"

    def glob(self, run_id, pattern):
        return f"glob:{pattern}"


class _Spec:
    def __init__(self, handler):
        self.handler = handler


class _FakeLegacyRegistry:
    def __init__(self, handlers):
        self._specs = {name: _Spec(fn) for name, fn in handlers.items()}

    def get(self, name):
        return self._specs.get(name)


class _Result:
    def __init__(self, output):
        self.output = output


class _FakeLegacyExecutor:
    def __init__(self, output="legacy"):
        self.calls: list[tuple] = []
        self.output = output

    def execute(self, tool_name, tool_input, *, run_id, registry=None, source=None):
        self.calls.append((tool_name, dict(tool_input), run_id, source))
        return _Result(self.output)


def test_module_function_handler_resolved_from_bindings():
    backend = NewToolBackend(use_thread=False)
    output = backend.call("memory_usage", {})
    assert isinstance(output, str) and output.strip()


def test_sandbox_path_uses_manager_and_creates_workspace_once():
    sandbox = _FakeSandbox()
    backend = NewToolBackend(
        sandbox_manager=sandbox,
        run_id="run-1",
        principal_id="u1",
        source="chat",
        sandbox_source="src",
        use_thread=False,
    )
    assert backend.call("read_file", {"path": "a.txt", "limit": 10}) == "content-of-a.txt"
    assert sandbox.created == [("run-1", "src", "u1", "chat")]
    assert sandbox.reads == [("run-1", "a.txt", 10, 0)]
    assert backend.call("glob", {"pattern": "*.py"}) == "glob:*.py"


def test_sandbox_failure_returns_legacy_error_text():
    from agent.sandbox.manager import SandboxUnavailable

    class _Broken(_FakeSandbox):
        def create(self, *args, **kwargs):
            raise SandboxUnavailable("no sandbox")

    backend = NewToolBackend(sandbox_manager=_Broken(), run_id="r", use_thread=False)
    with pytest.raises(SandboxUnavailable):
        backend.call("read_file", {"path": "a.txt"})

    class _ReadBroken(_FakeSandbox):
        def read_file(self, *args, **kwargs):
            raise SandboxUnavailable("gone")

    backend2 = NewToolBackend(
        sandbox_manager=_ReadBroken(), run_id="r", use_thread=False
    )
    assert backend2.call("read_file", {"path": "a.txt"}) == (
        "Error: Sandbox workspace unavailable: gone"
    )


def test_bash_uses_policy_timeout_and_target_root(monkeypatch):
    captured: list[tuple] = []

    def fake_bash(command, *, cwd=None, default_cwd="", timeout=0):
        captured.append((command, cwd, default_cwd, timeout))
        return "ok"

    monkeypatch.setattr("agent.tools.shell.run_host_bash", fake_bash)

    class _Target:
        root = "/target/root"

    class _Store:
        def get(self, target_id):
            assert target_id == "t1"
            return _Target()

    monkeypatch.setattr("agent.targets.store.TargetStore", _Store)
    backend = NewToolBackend(target_id="t1", use_thread=False)
    binding = backend.binding("bash")
    output = backend.call("bash", {"command": "echo hi", "cwd": "sub"})
    assert output == "ok"
    assert captured == [("echo hi", "sub", "/target/root", binding.timeout_seconds)]


def test_target_handler_injects_target_id():
    seen: list[tuple] = []

    def handler(target_id="", **kwargs):
        seen.append((target_id, kwargs))
        return "restarted"

    registry = _FakeLegacyRegistry({"target_restart": handler})
    backend = NewToolBackend(
        handler_registry=registry, target_id="t9", use_thread=False
    )
    assert backend.call("target_restart", {"app": "web"}) == "restarted"
    assert seen == [("t9", {"app": "web"})]


def test_handler_type_error_becomes_error_text_and_passthrough():
    def bad(**kwargs):
        raise TypeError("unexpected keyword argument 'x'")

    def good(goal="", **kwargs):
        return f"added:{goal}"

    backend = NewToolBackend(
        handlers={"add_memory": good, "list_tasks": bad}, use_thread=False
    )
    assert backend.call("add_memory", {"goal": "g"}) == "added:g"
    assert backend.call("list_tasks", {}) == "Error: unexpected keyword argument 'x'"


def test_unknown_tool_raises_value_error():
    backend = NewToolBackend(use_thread=False)
    with pytest.raises(ValueError, match="No executor registered"):
        backend.call("nope", {})


def test_async_call_runs_in_thread():
    async def scenario():
        backend = NewToolBackend(
            handlers={"list_tasks": lambda **kw: "tasks"},
            use_thread=True,
        )
        return await backend("list_tasks", {})

    assert asyncio.run(scenario()) == "tasks"


def test_select_tool_backend_legacy_new_and_invalid():
    legacy = _FakeLegacyExecutor()
    selected = select_tool_backend("legacy", legacy_executor=legacy, run_id="r1")
    assert isinstance(selected, LegacyToolBackend)
    assert selected.run_id == "r1"

    new = select_tool_backend(
        "new", handlers={"list_tasks": lambda **kw: "t"}, run_id="r2"
    )
    assert isinstance(new, NewToolBackend)
    assert new.run_id == "r2"

    with pytest.raises(ValueError, match="invalid TOOL_BACKEND"):
        select_tool_backend("bogus", legacy_executor=legacy)
    with pytest.raises(ValueError, match="requires a legacy executor"):
        select_tool_backend("legacy")


def test_select_both_dual_runs_readonly_and_skips_mutating():
    legacy = _FakeLegacyExecutor(output="same")
    diffs = []
    backend = select_tool_backend(
        "both",
        legacy_executor=legacy,
        handlers={
            "list_tasks": lambda **kw: "same",
            "add_memory": lambda **kw: "wrote",
        },
        run_id="r",
        on_diff=diffs.append,
        use_thread=False,
    )
    assert isinstance(backend, DualToolBackend)
    asyncio.run(backend("list_tasks", {}))
    assert [c[0] for c in legacy.calls] == ["list_tasks"]
    asyncio.run(backend("add_memory", {}))
    assert [c[0] for c in legacy.calls] == ["list_tasks"]
    assert diffs == []


def test_chat_router_uses_new_backend_when_configured():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from pydantic_ai.models.function import DeltaToolCall, FunctionModel

    from app.api.chat import create_chat_router
    from app.core.agent import build_agent
    from app.core.conversation import InMemoryConversationStore
    from app.tools.registry import ToolRegistry

    new_calls: list[tuple] = []

    def fake_new(session_id):
        async def execute(tool_name, arguments):
            new_calls.append((tool_name, dict(arguments), session_id))
            return "new-output"

        return execute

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
            tool_backend="new",
            new_backend_factory=fake_new,
        )
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/chat/stream", json={"message": "hi", "session_id": "s-new"}
        )
        assert response.status_code == 200
        assert '"type":"done"' in response.text
    assert new_calls == [("memory_usage", {}, "s-new")]


def test_chat_router_both_runs_secondary_for_readonly_tool():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from pydantic_ai.models.function import DeltaToolCall, FunctionModel

    from app.api.chat import create_chat_router
    from app.core.agent import build_agent
    from app.core.conversation import InMemoryConversationStore
    from app.tools.registry import ToolRegistry

    legacy = _FakeLegacyExecutor(output="x")
    new_calls: list[str] = []

    def fake_new(session_id):
        async def execute(tool_name, arguments):
            new_calls.append(tool_name)
            return "x"

        return execute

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
            tool_backend="both",
            executor_factory=lambda session_id: _legacy_fn(legacy, session_id),
            new_backend_factory=fake_new,
        )
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/chat/stream", json={"message": "hi", "session_id": "s-both"}
        )
        assert response.status_code == 200
        assert '"type":"done"' in response.text
    assert new_calls == ["memory_usage"]
    assert [c[0] for c in legacy.calls] == ["memory_usage"]


def _legacy_fn(executor, session_id):
    from app.tools.legacy_backend import legacy_executor_fn

    return legacy_executor_fn(executor, run_id=session_id, source="chat")
