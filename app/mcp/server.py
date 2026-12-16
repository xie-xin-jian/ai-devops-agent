"""P5 6a：MCP 服务端（JSON-RPC 2.0 合规子集）。

把应用自己的工具暴露成 MCP 服务器，方法覆盖：

* ``initialize`` → ``protocolVersion`` / ``capabilities.tools`` / ``serverInfo``；
* ``notifications/initialized`` 等通知 → 无响应（返回 ``None``）；
* ``ping`` → ``{}``；
* ``tools/list`` → 工具 ``name/description/inputSchema``；
* ``tools/call`` → ``{"content":[{"type":"text","text":...}],"isError":bool}``；
* 错误码遵循 JSON-RPC：``-32700`` 解析错误、``-32600`` 非法请求、
  ``-32601`` 方法不存在、``-32602`` 参数错误；工具执行异常按 MCP 约定放进
  ``isError: true`` 结果而不是 JSON-RPC 错误。

依赖 ``app.mcp.rpc`` 的消息构造与 ``app.mcp.framing`` 的 SSE 帧；不依赖官方
``mcp`` 包，零依赖环境（selfcheck）可导入。``mcp_router`` 提供 FastAPI 路由
工厂（POST JSON-RPC + GET SSE），与 legacy ``/mcp`` 路由风格一致。
"""

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from app.mcp.rpc import (
    RpcError,
    error_response,
    initialize_params,  # noqa: F401 - 对外导出便于测试/客户端复用
    notification,
    request,
    result_response,
)

__all__ = [
    "McpServer",
    "McpTool",
    "SERVER_PROTOCOL_VERSION",
    "mcp_router",
]

SERVER_PROTOCOL_VERSION = "2026-07-28"
SERVER_INFO = {"name": "ai-devops-agent", "version": "0.1.0"}


def _parse_payload(payload: Any) -> dict[str, Any]:
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", errors="replace")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise RpcError(-32700, f"Parse error: {exc}") from exc
    if not isinstance(payload, dict):
        raise RpcError(-32600, "Invalid Request: expected a JSON object")
    if payload.get("jsonrpc") not in (None, "2.0"):
        raise RpcError(-32600, "Invalid Request: jsonrpc must be '2.0'")
    if not isinstance(payload.get("method"), str):
        if "method" not in payload and ("result" in payload or "error" in payload):
            raise RpcError(-32600, "Invalid Request: responses are not accepted by server")
        raise RpcError(-32600, "Invalid Request: method must be a string")
    return payload


@dataclass
class McpTool:
    name: str
    handler: Callable[..., Any]
    description: str = ""
    input_schema: dict[str, Any] = field(
        default_factory=lambda: {"type": "object", "properties": {}, "required": []}
    )
    read_only: bool = True

    def to_mcp(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": {"readOnlyHint": bool(self.read_only)},
        }


class McpServer:
    def __init__(
        self,
        name: str = SERVER_INFO["name"],
        version: str = SERVER_INFO["version"],
        *,
        protocol_version: str = SERVER_PROTOCOL_VERSION,
        tools: list[McpTool] | None = None,
    ) -> None:
        self.name = name
        self.version = version
        self.protocol_version = protocol_version
        self.tools: dict[str, McpTool] = {}
        for tool in tools or ():
            self.register_tool(tool)

    def register_tool(self, tool: McpTool) -> McpTool:
        if not tool.name or not callable(tool.handler):
            raise ValueError("tool requires a name and callable handler")
        self.tools[tool.name] = tool
        return tool

    def server_info(self) -> dict[str, Any]:
        return {"name": self.name, "version": self.version}

    async def _call_tool(self, params: Mapping[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise RpcError(-32602, "Invalid params: tool name is required")
        tool = self.tools.get(name)
        if tool is None:
            raise RpcError(-32602, f"Unknown tool: {name}")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, Mapping):
            raise RpcError(-32602, "Invalid params: arguments must be an object")
        try:
            value = tool.handler(**dict(arguments))
            if hasattr(value, "__await__"):
                value = await value
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
            return {"content": [{"type": "text", "text": text}], "isError": False}
        except TypeError as exc:
            return {
                "content": [{"type": "text", "text": f"Invalid arguments for {name}: {exc}"}],
                "isError": True,
            }
        except Exception as exc:  # noqa: BLE001 - MCP 约定：工具失败 = isError 结果
            return {
                "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                "isError": True,
            }

    async def _dispatch_method(self, method: str, params: Mapping[str, Any]) -> Any:
        if method == "initialize":
            return {
                "protocolVersion": str(params.get("protocolVersion") or self.protocol_version),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": self.server_info(),
                "instructions": "ai-devops-agent tools exposed over MCP",
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [tool.to_mcp() for tool in self.tools.values()]}
        if method == "tools/call":
            return await self._call_tool(params)
        raise RpcError(-32601, f"Method not found: {method}")

    async def handle(self, payload: Any) -> dict[str, Any] | None:
        """处理单条 JSON-RPC 消息；通知返回 ``None``（HTTP 层应答 202）。"""

        try:
            message = _parse_payload(payload)
        except RpcError as exc:
            return error_response(None, exc.code, exc.message, exc.data)

        method = message["method"]
        params = message.get("params") or {}
        is_notification = "id" not in message
        if not isinstance(params, Mapping):
            if is_notification:
                return None
            return error_response(message.get("id"), -32602, "Invalid params: must be an object")
        if is_notification:
            # 通知没有响应；初始化通知等直接忽略即可（不抛错，避免客户端误判）
            return None
        try:
            result = await self._dispatch_method(method, params)
        except RpcError as exc:
            return error_response(message.get("id"), exc.code, exc.message, exc.data)
        except Exception as exc:  # noqa: BLE001
            return error_response(message.get("id"), -32603, f"Internal error: {exc}")
        return result_response(message.get("id"), result)


def mcp_router(
    server: McpServer,
    *,
    prefix: str = "/mcp",
    require_auth: Callable[..., Any] | None = None,
) -> Any:
    """FastAPI 路由工厂：POST JSON-RPC；GET 返回保持连接的 SSE 注释心跳。"""

    from fastapi import APIRouter, Request
    from fastapi.responses import JSONResponse, StreamingResponse

    router = APIRouter(prefix=prefix, tags=["mcp"])
    dependencies = [__import__("fastapi").Depends(require_auth)] if require_auth else []

    @router.post("", dependencies=dependencies)
    async def rpc_endpoint(request: Request):
        raw = await request.body()
        response = await server.handle(raw)
        if response is None:
            return JSONResponse(status_code=202, content={})
        return JSONResponse(content=response)

    @router.get("", dependencies=dependencies)
    async def sse_endpoint(request: Request):
        async def stream():
            yield ": connected\n\n"
            while not await request.is_disconnected():
                await asyncio.sleep(15)
                yield ": ping\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    return router
