"""P5 6a：官方 MCP Python SDK 的客户端适配层。

legacy 的 ``agent/mcp/stdio.py`` / ``sse.py`` 是手写的 JSON-RPC 收发与逐行帧，
本模块改成直接使用 ``mcp`` 官方 SDK（``ClientSession`` + 三种传输）：

* ``stdio``：``stdio_client(StdioServerParameters(...))``；
* ``sse``：``sse_client(url, headers=...)``；
* ``streamable-http``：``streamable_http_client(url, http_client=create_mcp_http_client(headers=...))``。

对上层（工具 catalog / 执行器）暴露的契约与 legacy 逐字对齐：

* 工具名：``mcp__{safe(server)}__{safe(tool)}``，``safe`` 规则同 legacy
  ``agent/mcp/registry.py`` 的 ``re.sub(r"[^a-zA-Z0-9_-]", "_", name)``；
* 调用输出：content 中 text 项用 ``"\\n"`` 拼接后截断到 5000 字符；
* 错误文本：``"MCP error: ..."``（未知工具 ``"MCP error: unknown tool '{name}'"``）；
* 未连接与传输失败都由调用方看到 ``"MCP error: ..."``，而不是抛出到 Agent 循环。

SDK 是延迟导入的：只 import 本模块不需要安装 ``mcp``，零依赖 selfcheck 不受影响。
"""

from __future__ import annotations

import asyncio
import re
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any, AsyncIterator, Mapping

__all__ = [
    "DEFAULT_CALL_TIMEOUT",
    "MCP_TOOL_PREFIX",
    "OUTPUT_LIMIT",
    "McpSdkClient",
    "connect_sse",
    "connect_stdio",
    "connect_streamable_http",
    "format_tool_result",
    "mcp_tool_name",
    "safe_name",
]

MCP_TOOL_PREFIX = "mcp__"
OUTPUT_LIMIT = 5000
DEFAULT_CALL_TIMEOUT = 60.0
DEFAULT_INIT_TIMEOUT = 30.0


def safe_name(name: str) -> str:
    """把 server/tool 名映射成工具名允许的字符集（与 legacy ``normalize_mcp_name`` 一致）。"""

    return re.sub(r"[^a-zA-Z0-9_-]", "_", str(name or ""))


def mcp_tool_name(server: str, tool: str) -> str:
    return f"{MCP_TOOL_PREFIX}{safe_name(server)}__{safe_name(tool)}"


def format_tool_result(result: Any) -> str:
    """``CallToolResult`` → 模型可见文本：text 项按 ``"\\n"`` 拼接、截断 5000。"""

    texts: list[str] = []
    for block in getattr(result, "content", None) or ():
        block_type = getattr(block, "type", None)
        if block_type == "text" or hasattr(block, "text"):
            text = getattr(block, "text", "")
            if text is not None:
                texts.append(str(text))
    text = "\n".join(texts)[:OUTPUT_LIMIT]
    if getattr(result, "isError", False):
        return f"MCP error: {text or 'tool call failed'}"
    return text


class McpSdkClient:
    """一个已 ``initialize`` 的 ``ClientSession`` 的薄封装（server 级）。"""

    def __init__(
        self,
        session: Any,
        *,
        server: str = "",
        timeout_seconds: float = DEFAULT_CALL_TIMEOUT,
    ) -> None:
        self.session = session
        self.server = str(server or "mcp")
        self.timeout_seconds = float(timeout_seconds)
        self._tools: dict[str, Any] | None = None

    # ---- 工具发现 -------------------------------------------------------
    async def list_tools(self, *, refresh: bool = False) -> list[Any]:
        """分页拉取全部工具并缓存（``refresh=True`` 重新拉取）。"""

        if self._tools is None or refresh:
            tools: list[Any] = []
            cursor: str | None = None
            while True:
                result = (
                    await self.session.list_tools(cursor)
                    if cursor
                    else await self.session.list_tools()
                )
                tools.extend(getattr(result, "tools", None) or ())
                cursor = getattr(result, "nextCursor", None)
                if not cursor:
                    break
            self._tools = {str(tool.name): tool for tool in tools}
        return list(self._tools.values())

    def qualify(self, tool_name: str) -> str:
        return mcp_tool_name(self.server, tool_name)

    async def catalog(self) -> list[dict[str, Any]]:
        """生成可并入工具 catalog 的条目（名字/描述/JSON Schema 来自 ``inputSchema``）。"""

        items: list[dict[str, Any]] = []
        for tool in await self.list_tools():
            schema = getattr(tool, "inputSchema", None) or {
                "type": "object",
                "properties": {},
            }
            items.append(
                {
                    "name": self.qualify(tool.name),
                    "description": str(getattr(tool, "description", "") or ""),
                    "parameters": dict(schema),
                    "origin": "mcp",
                    "server": self.server,
                    "mcp_tool": str(tool.name),
                }
            )
        return items

    # ---- 调用 -----------------------------------------------------------
    async def call_tool(self, name: str, arguments: Mapping[str, Any] | None = None) -> str:
        """按 legacy 契约返回文本；任何失败都收敛成 ``"MCP error: ..."``。"""

        try:
            tool_name = await self._resolve_name(name)
            if tool_name is None:
                return f"MCP error: unknown tool '{name}'"
            timeout = timedelta(seconds=self.timeout_seconds)
            result = await asyncio.wait_for(
                self.session.call_tool(
                    tool_name,
                    dict(arguments or {}),
                    read_timeout_seconds=timeout,
                ),
                timeout=self.timeout_seconds + 1.0,
            )
        except Exception as exc:  # 传输/协议/超时错误
            return f"MCP error: {exc}"
        return format_tool_result(result)

    async def _resolve_name(self, name: str) -> str | None:
        tools = await self.list_tools()
        by_raw = {str(tool.name): str(tool.name) for tool in tools}
        by_qualified = {self.qualify(tool.name): str(tool.name) for tool in tools}
        if name in by_qualified:
            return by_qualified[name]
        if name in by_raw:
            return by_raw[name]
        return None

    async def executor(self, name: str, arguments: Mapping[str, Any] | None = None) -> str:
        """兼容 ``ToolRegistry.pydantic_toolset(executor=...)`` 的异步执行器。"""

        return await self.call_tool(name, arguments)


# --------------------------------------------------------------------------- 连接


async def _session_context(session: Any, server: str, timeout_seconds: float):
    client = McpSdkClient(session, server=server, timeout_seconds=timeout_seconds)
    return client


@asynccontextmanager
async def connect_stdio(
    command: str,
    args: list[str] | tuple[str, ...] = (),
    *,
    env: Mapping[str, str] | None = None,
    cwd: str | None = None,
    server: str = "",
    init_timeout: float = DEFAULT_INIT_TIMEOUT,
    timeout_seconds: float = DEFAULT_CALL_TIMEOUT,
    errlog: Any = None,
) -> AsyncIterator[McpSdkClient]:
    """启动 stdio MCP server 并返回已初始化的客户端。"""

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=command,
        args=list(args),
        env=dict(env) if env is not None else None,
        cwd=cwd,
    )
    kwargs: dict[str, Any] = {}
    if errlog is not None:
        kwargs["errlog"] = errlog
    async with stdio_client(params, **kwargs) as (read, write):
        async with ClientSession(
            read,
            write,
            read_timeout_seconds=timedelta(seconds=timeout_seconds),
        ) as session:
            await asyncio.wait_for(session.initialize(), timeout=init_timeout)
            yield await _session_context(
                session, server or str(command), timeout_seconds
            )


@asynccontextmanager
async def connect_sse(
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    server: str = "",
    init_timeout: float = DEFAULT_INIT_TIMEOUT,
    timeout_seconds: float = DEFAULT_CALL_TIMEOUT,
) -> AsyncIterator[McpSdkClient]:
    """连接 SSE 传输的 MCP server。"""

    from mcp import ClientSession
    from mcp.client.sse import sse_client

    async with sse_client(url, headers=dict(headers) if headers else None) as (read, write):
        async with ClientSession(
            read,
            write,
            read_timeout_seconds=timedelta(seconds=timeout_seconds),
        ) as session:
            await asyncio.wait_for(session.initialize(), timeout=init_timeout)
            yield await _session_context(session, server or url, timeout_seconds)


@asynccontextmanager
async def connect_streamable_http(
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    server: str = "",
    init_timeout: float = DEFAULT_INIT_TIMEOUT,
    timeout_seconds: float = DEFAULT_CALL_TIMEOUT,
) -> AsyncIterator[McpSdkClient]:
    """连接 Streamable HTTP 传输的 MCP server。"""

    from mcp import ClientSession
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

    async with create_mcp_http_client(headers=dict(headers) if headers else None) as http_client:
        async with streamable_http_client(url, http_client=http_client) as streams:
            read, write = streams[0], streams[1]
            async with ClientSession(
                read,
                write,
                read_timeout_seconds=timedelta(seconds=timeout_seconds),
            ) as session:
                await asyncio.wait_for(session.initialize(), timeout=init_timeout)
                yield await _session_context(session, server or url, timeout_seconds)
