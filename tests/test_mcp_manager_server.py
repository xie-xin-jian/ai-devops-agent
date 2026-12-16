"""P5 6a：MCP 连接管理（超时/重连）与服务端 JSON-RPC 测试。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app.mcp.manager import McpConnectionError, McpManager
from app.mcp.rpc import ReconnectPolicy
from app.mcp.server import McpServer, McpTool, mcp_router


# ---------------------------------------------------------------- manager


class FakeClient:
    def __init__(self, *, fail_calls: int = 0, hang_once: bool = False, tools=None):
        self.fail_calls = fail_calls
        self.hang_once = hang_once
        self.calls: list[tuple[str, dict]] = []
        self._tools = tools if tools is not None else [SimpleNamespace(name="echo")]
        self._hang_used = False

    async def list_tools(self, refresh: bool = False):
        return list(self._tools)

    async def catalog(self):
        return [{"name": "mcp__s__echo", "description": "echo", "input_schema": {}}]

    async def call_tool(self, name: str, arguments: dict):
        self.calls.append((name, dict(arguments)))
        if self.hang_once and not self._hang_used:
            self._hang_used = True
            await asyncio.sleep(5)
        if self.fail_calls > 0:
            self.fail_calls -= 1
            raise RuntimeError("connection reset")
        return f"result:{name}"


def _connector(*, fail_times: int = 0, client_factory=FakeClient):
    state = {"attempts": 0}

    @asynccontextmanager
    async def connector():
        state["attempts"] += 1
        if state["attempts"] <= fail_times:
            raise OSError("refused")
        yield client_factory()

    return connector, state


async def _no_sleep(delay: float) -> None:
    return None


def test_connect_lists_and_calls_tools():
    async def run():
        connector, state = _connector()
        manager = McpManager(sleep=_no_sleep)
        client = await manager.connect("srv", connector)
        assert isinstance(client, FakeClient)
        assert state["attempts"] == 1
        assert manager.names() == ["srv"]
        tools = await manager.list_tools("srv")
        assert [t.name for t in tools] == ["echo"]
        assert await manager.call_tool("srv", "echo", {"x": 1}) == "result:echo"
        assert client.calls == [("echo", {"x": 1})]
        assert manager.connected()[0]["name"] == "srv"
        assert await manager.disconnect("srv") == "Disconnected MCP server 'srv'"
        assert await manager.disconnect("srv") == "MCP server 'srv' not connected"

    asyncio.run(run())


def test_connect_retries_until_success():
    async def run():
        connector, state = _connector(fail_times=2)
        manager = McpManager(policy=ReconnectPolicy(max_attempts=3, initial_delay=0), sleep=_no_sleep)
        await manager.connect("srv", connector)
        assert state["attempts"] == 3

    asyncio.run(run())


def test_connect_retries_exhausted_raises():
    async def run():
        connector, state = _connector(fail_times=10)
        manager = McpManager(policy=ReconnectPolicy(max_attempts=2, initial_delay=0), sleep=_no_sleep)
        with pytest.raises(McpConnectionError, match="connect server 'srv' failed: refused"):
            await manager.connect("srv", connector)
        assert state["attempts"] == 3  # 初次 + 2 次重试

    asyncio.run(run())


def test_call_timeout_triggers_reconnect_and_second_attempt():
    created: list[FakeClient] = []

    def factory():
        client = FakeClient(hang_once=len(created) == 0)
        created.append(client)
        return client

    async def run():
        connector, _ = _connector(client_factory=factory)
        manager = McpManager(sleep=_no_sleep, call_timeout=0.05)
        await manager.connect("srv", connector)
        out = await manager.call_tool("srv", "echo", {})
        assert out == "result:echo"
        conn = manager.get("srv")
        assert conn is not None and conn.reconnects == 1
        assert len(created) == 2

    asyncio.run(run())


def test_call_error_reconnects_and_reports_failure_text():
    created: list[FakeClient] = []

    def factory():
        client = FakeClient(fail_calls=1)
        created.append(client)
        return client

    async def run():
        connector, _ = _connector(client_factory=factory)
        manager = McpManager(sleep=_no_sleep)
        await manager.connect("srv", connector)
        # 新连接上的 FakeClient 仍会失败一次 → 重连后第二次调用报错文本
        out = await manager.call_tool("srv", "echo", {})
        assert out.startswith("MCP error: call tool 'echo' on server 'srv' failed:")
        assert manager.get("srv") is not None
        assert manager.get("srv").reconnects == 1
        assert len(created) == 2

    asyncio.run(run())


def test_call_tool_unknown_server_and_reconnect_failure():
    async def run():
        manager = McpManager(sleep=_no_sleep)
        connector, _ = _connector()
        await manager.connect("srv", connector)
        orig = manager.get("srv")
        orig.client.hang_once = True

        @asynccontextmanager
        async def broken_connector():
            raise OSError("still down")
            yield  # pragma: no cover

        orig.connector = broken_connector
        out = await manager.call_tool("srv", "echo", {}, timeout=0.05)
        assert out.startswith("MCP error: call tool 'echo' on server 'srv' timed out")
        assert manager.get("srv") is None
        assert await manager.call_tool("missing", "echo") == "MCP error: server 'missing' not connected"

    asyncio.run(run())


# ---------------------------------------------------------------- server


def test_server_protocol_methods():
    async def run():
        server = McpServer(
            tools=[
                McpTool(
                    name="echo",
                    description="echo back",
                    input_schema={"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
                    handler=lambda text="": f"echo:{text}",
                ),
                McpTool(name="boom", handler=lambda **kw: (_ for _ in ()).throw(RuntimeError("kaput"))),
                McpTool(name="bad_args", handler=lambda text: text),
            ]
        )

        init = await server.handle(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2026-07-28"}}
        )
        assert init["result"]["protocolVersion"] == "2026-07-28"
        assert init["result"]["capabilities"]["tools"] == {"listChanged": False}
        assert init["result"]["serverInfo"] == {"name": "ai-devops-agent", "version": "0.1.0"}

        assert await server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
        ping = await server.handle({"jsonrpc": "2.0", "id": "p", "method": "ping"})
        assert ping["result"] == {} and ping["id"] == "p"

        listed = await server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = {t["name"]: t for t in listed["result"]["tools"]}
        assert tools["echo"]["description"] == "echo back"
        assert tools["echo"]["inputSchema"]["required"] == ["text"]
        assert tools["echo"]["annotations"] == {"readOnlyHint": True}

        called = await server.handle(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "echo", "arguments": {"text": "hi"}}}
        )
        assert called["result"] == {"content": [{"type": "text", "text": "echo:hi"}], "isError": False}

        boom = await server.handle(
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "boom", "arguments": {}}}
        )
        assert boom["result"]["isError"] is True
        assert "kaput" in boom["result"]["content"][0]["text"]

        bad = await server.handle(
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "bad_args", "arguments": {}}}
        )
        assert bad["result"]["isError"] is True
        assert "Invalid arguments" in bad["result"]["content"][0]["text"]

        unknown_tool = await server.handle(
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "nope", "arguments": {}}}
        )
        assert unknown_tool["error"]["code"] == -32602
        assert "Unknown tool: nope" in unknown_tool["error"]["message"]

        unknown_method = await server.handle({"jsonrpc": "2.0", "id": 7, "method": "resources/list"})
        assert unknown_method["error"]["code"] == -32601

        parse_error = await server.handle("{not json")
        assert parse_error["error"]["code"] == -32700 and parse_error["id"] is None
        invalid = await server.handle({"jsonrpc": "2.0", "id": 8})
        assert invalid["error"]["code"] == -32601 or invalid["error"]["code"] == -32600

    asyncio.run(run())


def test_server_registers_async_tool():
    async def run():
        async def slow(text: str) -> str:
            await asyncio.sleep(0)
            return text.upper()

        server = McpServer(tools=[McpTool(name="upper", handler=slow)])
        out = await server.handle(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "upper", "arguments": {"text": "abc"}}}
        )
        assert out["result"]["content"][0]["text"] == "ABC"

    asyncio.run(run())


def test_fastapi_mcp_route():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    server = McpServer(tools=[McpTool(name="upper", handler=lambda text="": text.upper())])
    app = FastAPI()
    app.include_router(mcp_router(server))
    client = TestClient(app)
    resp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 9, "method": "tools/list"})
    assert resp.status_code == 200
    assert resp.json()["result"]["tools"][0]["name"] == "upper"
    # initialize 不传 protocolVersion → 用服务端默认版本
    resp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": {}})
    assert resp.json()["result"]["protocolVersion"]
    # 通知 → 202
    resp = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert resp.status_code == 202
