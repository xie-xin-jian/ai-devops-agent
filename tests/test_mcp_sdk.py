"""P5 6a：官方 MCP SDK 适配层（内存传输端到端 + 契约单测）。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("mcp")

from app.mcp.sdk import (  # noqa: E402
    OUTPUT_LIMIT,
    McpSdkClient,
    format_tool_result,
    mcp_tool_name,
    safe_name,
)


def test_safe_name_and_qualified_name_match_legacy():
    assert safe_name("my server/tool.v1") == "my_server_tool_v1"
    assert mcp_tool_name("demo server", "add.two") == "mcp__demo_server__add_two"
    assert mcp_tool_name("", "") == "mcp____"
    assert safe_name("ok-name_1") == "ok-name_1"


def test_format_tool_result_joins_text_truncates_and_marks_errors():
    ok = SimpleNamespace(
        isError=False,
        content=[
            SimpleNamespace(type="text", text="line-1"),
            SimpleNamespace(type="text", text="line-2"),
        ],
    )
    assert format_tool_result(ok) == "line-1\nline-2"

    big = SimpleNamespace(
        isError=False, content=[SimpleNamespace(type="text", text="x" * (OUTPUT_LIMIT + 50))]
    )
    assert len(format_tool_result(big)) == OUTPUT_LIMIT

    err = SimpleNamespace(
        isError=True, content=[SimpleNamespace(type="text", text="kaput")]
    )
    assert format_tool_result(err) == "MCP error: kaput"
    empty_err = SimpleNamespace(isError=True, content=[])
    assert format_tool_result(empty_err) == "MCP error: tool call failed"


def _server():
    from mcp.server.fastmcp import FastMCP

    server = FastMCP("demo")

    @server.tool()
    def add(a: int, b: int) -> str:
        """Add two integers."""
        return str(a + b)

    @server.tool()
    def boom() -> str:
        """Always fails."""
        raise RuntimeError("kaput")

    @server.tool()
    def big() -> str:
        """Return a big output."""
        return "x" * (OUTPUT_LIMIT + 100)

    return server


def _with_session(coro_factory):
    from mcp.shared.memory import create_connected_server_and_client_session

    async def run():
        async with create_connected_server_and_client_session(_server()) as session:
            client = McpSdkClient(session, server="demo")
            return await coro_factory(client)

    return asyncio.run(run())


def test_catalog_uses_qualified_names_and_input_schema():
    items = _with_session(lambda client: client.catalog())
    names = {item["name"] for item in items}
    assert "mcp__demo__add" in names and "mcp__demo__boom" in names
    add = next(item for item in items if item["name"] == "mcp__demo__add")
    assert add["description"] == "Add two integers."
    assert add["origin"] == "mcp" and add["server"] == "demo" and add["mcp_tool"] == "add"
    props = add["parameters"]["properties"]
    assert set(props) == {"a", "b"}
    assert set(add["parameters"]["required"]) == {"a", "b"}


def test_call_tool_returns_legacy_text_and_errors():
    async def scenario(client):
        ok = await client.call_tool("mcp__demo__add", {"a": 1, "b": 2})
        raw = await client.call_tool("add", {"a": 2, "b": 3})
        unknown = await client.call_tool("mcp__demo__missing", {})
        other = await client.call_tool("mcp__other__add", {})
        failed = await client.call_tool("mcp__demo__boom")
        return ok, raw, unknown, other, failed

    ok, raw, unknown, other, failed = _with_session(scenario)
    assert ok == "3"
    assert raw == "5"
    assert unknown == "MCP error: unknown tool 'mcp__demo__missing'"
    assert other == "MCP error: unknown tool 'mcp__other__add'"
    assert failed.startswith("MCP error: ") and "kaput" in failed


def test_call_tool_truncates_large_output():
    async def scenario(client):
        return await client.executor("mcp__demo__big", {})

    out = _with_session(scenario)
    assert len(out) == OUTPUT_LIMIT


def test_transport_entries_are_exported():
    from app.mcp import sdk

    for name in ("connect_stdio", "connect_sse", "connect_streamable_http"):
        assert callable(getattr(sdk, name))
