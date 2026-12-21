"""P5 6a：MCP 工具目录并入 ToolRegistry 与 Pydantic AI 工具集。"""

from __future__ import annotations

import asyncio

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from app.mcp.toolset import McpToolbox
from app.tools.registry import ToolRegistry
from app.tools.run_context import RunContext


class FakeManager:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.fail: set[str] = set()
        self.names_list = ["srv"]

    def names(self) -> list[str]:
        return list(self.names_list)

    async def catalog(self, server: str):
        if server in self.fail:
            raise RuntimeError("boom")
        return [
            {
                "name": f"mcp__{server}__ping",
                "description": "Ping the MCP server",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
                "origin": "mcp",
                "server": server,
                "mcp_tool": "ping",
            },
            {
                "name": f"mcp__{server}__stat",
                "description": "Server stats",
                "parameters": {"type": "object", "properties": {}},
                "origin": "mcp",
                "server": server,
                "mcp_tool": "stat",
            },
        ]

    async def call_tool(self, server, tool, arguments=None):
        self.calls.append((server, tool, dict(arguments or {})))
        if tool == "broken":
            return "MCP error: call tool 'broken' failed: boom"
        return f"result:{server}:{tool}:{arguments}"


def _run(coro):
    return asyncio.run(coro)


def test_refresh_registers_mcp_tools_with_policy():
    manager = FakeManager()
    toolbox = McpToolbox(manager)
    added = _run(toolbox.refresh())
    assert added == ["mcp__srv__ping", "mcp__srv__stat"]
    assert toolbox.names() == added
    assert toolbox.routes()["mcp__srv__ping"] == ("srv", "ping")

    binding = toolbox.registry.get("mcp__srv__ping")
    assert binding is not None
    # 策略元数据由本地 policy 对 mcp__* 名字动态给出，不信任 server
    assert binding.spec.origin == "mcp"
    assert binding.spec.requires_approval is True
    assert binding.spec.risk_level == "high"
    assert binding.parameters["required"] == ["query"]


def test_refresh_skips_failed_server():
    manager = FakeManager()
    manager.names_list = ["srv", "bad"]
    manager.fail.add("bad")
    toolbox = McpToolbox(manager)
    added = _run(toolbox.refresh())
    assert added == ["mcp__srv__ping", "mcp__srv__stat"]
    assert "mcp__bad__ping" not in toolbox.registry


def test_refresh_explicit_servers_and_idempotent():
    manager = FakeManager()
    toolbox = McpToolbox(manager)
    first = _run(toolbox.refresh("srv"))
    second = _run(toolbox.refresh("srv"))
    assert first == second == ["mcp__srv__ping", "mcp__srv__stat"]
    assert len(toolbox.registry.names()) == 2


def test_execute_routes_to_manager_and_keeps_error_contract():
    manager = FakeManager()
    toolbox = McpToolbox(manager)
    _run(toolbox.refresh())
    out = _run(toolbox.execute("mcp__srv__ping", {"query": "hi"}))
    assert out == "result:srv:ping:{'query': 'hi'}"
    assert manager.calls == [("srv", "ping", {"query": "hi"})]

    unknown = _run(toolbox.execute("mcp__srv__nope", {}))
    assert unknown == "MCP error: unknown tool 'mcp__srv__nope'"

    manager.calls.clear()
    toolbox._routes["mcp__srv__broken"] = ("srv", "broken")
    broken = _run(toolbox.execute("mcp__srv__broken", {}))
    assert broken.startswith("MCP error:")


def test_add_items_duplicate_semantics():
    items = [
        {
            "name": "mcp__srv__ping",
            "description": "v1",
            "parameters": {"type": "object", "properties": {}},
        }
    ]
    registry = ToolRegistry.from_items(items)
    with pytest.raises(ValueError):
        registry.add_items(items)
    assert registry.add_items([dict(items[0], description="v2")], skip_existing=True) == []
    assert registry.get("mcp__srv__ping").description == "v1"
    assert registry.add_items([dict(items[0], description="v2")], replace=True) == [
        "mcp__srv__ping"
    ]
    assert registry.get("mcp__srv__ping").description == "v2"
    with pytest.raises(ValueError):
        ToolRegistry.from_items([items[0], items[0]])


def test_merged_with_keeps_base_tools():
    manager = FakeManager()
    toolbox = McpToolbox(manager)
    _run(toolbox.refresh())
    base = ToolRegistry.from_catalog()
    merged = toolbox.merged_with(base)
    assert "bash" in merged
    assert "mcp__srv__ping" in merged
    assert len(merged.names()) == len(base.names()) + 2
    assert "mcp__srv__ping" not in base


def test_pydantic_toolset_calls_mcp_server():
    manager = FakeManager()
    toolbox = McpToolbox(manager)
    _run(toolbox.refresh())
    turns = []

    def model_fn(messages, info):
        tool_returns = [
            part
            for message in messages
            if isinstance(message, ModelRequest)
            for part in message.parts
            if isinstance(part, ToolReturnPart)
        ]
        turns.append(bool(tool_returns))
        if not tool_returns:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "mcp__srv__ping", {"query": "hi"}, tool_call_id="call-1"
                    )
                ]
            )
        return ModelResponse(parts=[TextPart("done")])

    deps = RunContext(approval_handler=lambda request: True)
    agent = Agent(
        FunctionModel(model_fn),
        toolsets=[toolbox.toolset()],
        output_type=str,
    )
    result = agent.run_sync("ping please", deps=deps)
    assert result.output == "done"
    assert manager.calls == [("srv", "ping", {"query": "hi"})]
    assert turns == [False, True]
