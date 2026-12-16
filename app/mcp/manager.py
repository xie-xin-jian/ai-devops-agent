"""P5 6a：MCP 服务器连接管理（超时、重连、生命周期）。

在 :mod:`app.mcp.sdk` 的官方 SDK 客户端之上补上层状态机：

* ``connect(name, connector)``：按 :class:`app.mcp.rpc.ReconnectPolicy` 重试建连；
* 每次 ``list_tools`` / ``call_tool`` 都有超时（默认 60s），超时记为连接异常；
* 连接异常时按策略自动重连一次（可注入 ``connector`` 便于测试，不需要真实子进程）；
* 对外错误文本统一为 ``"MCP error: ..."``（legacy 契约，不把异常抛进 Agent 循环）；
* ``disconnect`` / ``close`` 通过 ``AsyncExitStack`` 关闭传输。
"""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any, AsyncContextManager, Awaitable, Callable, Mapping

from app.mcp.rpc import ReconnectPolicy
from app.mcp.sdk import DEFAULT_CALL_TIMEOUT, McpSdkClient, mcp_tool_name

__all__ = [
    "McpConnectionError",
    "McpManager",
    "McpServerConnection",
]

Connector = Callable[[], AsyncContextManager[McpSdkClient]]
Sleep = Callable[[float], Awaitable[Any]]


class McpConnectionError(RuntimeError):
    """建连重试耗尽。"""


@dataclass
class McpServerConnection:
    name: str
    client: McpSdkClient
    stack: AsyncExitStack
    connector: Connector
    policy: ReconnectPolicy = field(default_factory=ReconnectPolicy)
    reconnects: int = 0


class McpManager:
    def __init__(
        self,
        *,
        policy: ReconnectPolicy | None = None,
        connect_timeout: float = 30.0,
        call_timeout: float = DEFAULT_CALL_TIMEOUT,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self.policy = policy or ReconnectPolicy()
        self.connect_timeout = float(connect_timeout)
        self.call_timeout = float(call_timeout)
        self._sleep = sleep
        self._connections: dict[str, McpServerConnection] = {}

    # ---- 查询 -----------------------------------------------------------
    def names(self) -> list[str]:
        return list(self._connections)

    def get(self, name: str) -> McpServerConnection | None:
        return self._connections.get(name)

    def __contains__(self, name: object) -> bool:
        return name in self._connections

    def connected(self) -> list[dict[str, Any]]:
        result = []
        for name, conn in self._connections.items():
            tools = getattr(conn.client, "_tools", None) or {}
            result.append(
                {
                    "name": name,
                    "tools": [mcp_tool_name(name, str(getattr(t, "name", k))) for k, t in tools.items()]
                    if isinstance(tools, dict)
                    else [mcp_tool_name(name, str(getattr(t, "name", ""))) for t in tools],
                }
            )
        return result

    # ---- 连接 / 重连 ----------------------------------------------------
    async def _open(self, name: str, connector: Connector) -> McpServerConnection:
        attempts = 0
        last_exc: BaseException | None = None
        while True:
            stack = AsyncExitStack()
            try:
                client = await asyncio.wait_for(
                    stack.enter_async_context(connector()), timeout=self.connect_timeout
                )
                return McpServerConnection(name=name, client=client, stack=stack, connector=connector, policy=self.policy)
            except BaseException as exc:  # noqa: BLE001 - 统一收敛为连接失败
                last_exc = exc
                try:
                    await stack.aclose()
                except Exception:  # noqa: BLE001
                    pass
                if isinstance(exc, asyncio.CancelledError):
                    raise
                delay = self.policy.delay_after(attempts)
                if delay is None:
                    break
                attempts += 1
                await self._sleep(delay)
        raise McpConnectionError(f"MCP error: connect server '{name}' failed: {last_exc}")

    async def connect(self, name: str, connector: Connector) -> McpSdkClient:
        if name in self._connections:
            await self.disconnect(name)
        conn = await self._open(name, connector)
        self._connections[name] = conn
        return conn.client

    async def _reconnect(self, conn: McpServerConnection) -> bool:
        try:
            await conn.stack.aclose()
        except Exception:  # noqa: BLE001
            pass
        try:
            fresh = await self._open(conn.name, conn.connector)
        except McpConnectionError:
            self._connections.pop(conn.name, None)
            return False
        fresh.reconnects = conn.reconnects + 1
        self._connections[conn.name] = fresh
        connection = self._connections[conn.name]
        del connection  # 仅提示新对象已入表
        return True

    async def disconnect(self, name: str) -> str:
        conn = self._connections.pop(name, None)
        if conn is None:
            return f"MCP server '{name}' not connected"
        try:
            await conn.stack.aclose()
        except Exception:  # noqa: BLE001
            pass
        return f"Disconnected MCP server '{name}'"

    async def close(self) -> None:
        for name in list(self._connections):
            await self.disconnect(name)

    # ---- 工具 -----------------------------------------------------------
    async def list_tools(self, name: str, *, refresh: bool = False, timeout: float | None = None):
        conn = self._connections.get(name)
        if conn is None:
            raise McpConnectionError(f"MCP error: server '{name}' not connected")
        return await asyncio.wait_for(
            conn.client.list_tools(refresh=refresh),
            timeout=self.call_timeout if timeout is None else timeout,
        )

    async def catalog(self, name: str, *, refresh: bool = False) -> list[dict[str, Any]]:
        conn = self._connections.get(name)
        if conn is None:
            raise McpConnectionError(f"MCP error: server '{name}' not connected")
        items = await asyncio.wait_for(
            conn.client.catalog(), timeout=self.call_timeout
        )
        return list(items)

    async def call_tool(
        self,
        name: str,
        tool: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> str:
        """调用服务器工具；超时/异常时尝试重连一次，失败返回 ``MCP error: ...``。"""

        conn = self._connections.get(name)
        if conn is None:
            return f"MCP error: server '{name}' not connected"
        limit = self.call_timeout if timeout is None else float(timeout)
        try:
            return await asyncio.wait_for(
                conn.client.call_tool(tool, dict(arguments or {})), timeout=limit
            )
        except asyncio.TimeoutError:
            reason = f"call tool '{tool}' on server '{name}' timed out after {limit:g}s"
        except Exception as exc:  # noqa: BLE001 - 连接层错误统一走重连
            reason = f"call tool '{tool}' on server '{name}' failed: {exc}"

        if await self._reconnect(conn):
            migrated = self._connections.get(name)
            if migrated is not None:
                try:
                    return await asyncio.wait_for(
                        migrated.client.call_tool(tool, dict(arguments or {})), timeout=limit
                    )
                except asyncio.TimeoutError:
                    return f"MCP error: call tool '{tool}' on server '{name}' timed out after {limit:g}s"
                except Exception as exc:  # noqa: BLE001
                    return f"MCP error: call tool '{tool}' on server '{name}' failed: {exc}"
        return f"MCP error: {reason}"
