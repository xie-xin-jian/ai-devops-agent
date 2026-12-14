"""JSON-RPC 2.0 消息模型与会话语义。

覆盖 MCP 实际用到的三种消息：request（有 id、有 method）、notification（无
id、有 method）、response（有 id、有 result 或 error）。``ClientSession`` 只管
"请求 id 分配 + 未完成请求登记 + 超时口径"，不碰网络；stdio/HTTP 传输各自
读帧后把消息交给 ``complete``。

超时与 legacy 一致：单个 MCP 请求 30 秒；SSE 建立 endpoint 10 秒。重连退避在
``ReconnectPolicy``，默认 0.5s 起、2 倍递增、上限 5s、最多 3 次——与 legacy
"失败即报错、不自动重试"相比是**加法**，由调用方决定是否启用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

JSONRPC_VERSION = "2.0"
DEFAULT_REQUEST_TIMEOUT = 30.0
SSE_ENDPOINT_TIMEOUT = 10.0

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


class RpcError(Exception):
    """服务端返回的 JSON-RPC error，或本地协议错误。"""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def request(message_id: int, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "jsonrpc": JSONRPC_VERSION,
        "id": message_id,
        "method": method,
    }
    if params is not None:
        payload["params"] = params
    return payload


def notification(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"jsonrpc": JSONRPC_VERSION, "method": method}
    if params is not None:
        payload["params"] = params
    return payload


def result_response(message_id: int, result: Any) -> dict[str, Any]:
    return {"jsonrpc": JSONRPC_VERSION, "id": message_id, "result": result}


def error_response(message_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": JSONRPC_VERSION, "id": message_id, "error": error}


@dataclass(frozen=True)
class Message:
    kind: str  # "request" | "notification" | "response" | "invalid"
    id: int | str | None = None
    method: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    result: Any = None
    error: dict[str, Any] | None = None


def classify(payload: dict[str, Any]) -> Message:
    """把原始字典归一成 ``Message``；无法归类时 ``kind="invalid"``。"""
    if payload.get("jsonrpc") != JSONRPC_VERSION:
        return Message(kind="invalid")
    has_id = "id" in payload
    if "method" in payload:
        if not isinstance(payload.get("method"), str):
            return Message(kind="invalid")
        if has_id:
            return Message(
                kind="request",
                id=payload.get("id"),
                method=str(payload["method"]),
                params=dict(payload.get("params") or {}),
            )
        return Message(
            kind="notification",
            method=str(payload["method"]),
            params=dict(payload.get("params") or {}),
        )
    if has_id and ("result" in payload or "error" in payload):
        return Message(
            kind="response",
            id=payload.get("id"),
            result=payload.get("result"),
            error=payload.get("error"),
        )
    return Message(kind="invalid")


@dataclass
class PendingCall:
    message_id: int
    method: str


class ClientSession:
    """请求登记表；超时语义由调用方用 ``DEFAULT_REQUEST_TIMEOUT`` 控制。"""

    def __init__(self) -> None:
        self._next_id = 1
        self._pending: dict[int, PendingCall] = {}

    def begin(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        message_id = self._next_id
        self._next_id += 1
        self._pending[message_id] = PendingCall(message_id=message_id, method=method)
        return request(message_id, method, params)

    def pending(self) -> list[PendingCall]:
        return list(self._pending.values())

    def complete(self, payload: dict[str, Any]) -> Message:
        """收到一条帧：若是对 pending 的响应则登记完成并返回它。"""
        message = classify(payload)
        if message.kind == "response" and isinstance(message.id, int):
            self._pending.pop(message.id, None)
        return message


def initialize_params(
    client_name: str = "ai-devops-agent",
    client_version: str = "0.1.0",
    protocol_version: str = "2026-07-28",
    capabilities: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "protocolVersion": protocol_version,
        "capabilities": dict(capabilities or {}),
        "clientInfo": {"name": client_name, "version": client_version},
    }

@dataclass(frozen=True)
class ReconnectPolicy:
    """指数退避重连策略（调用方决定是否启用；默认值即"最多 3 次、0.5s 起）。"""

    max_attempts: int = 3
    initial_delay: float = 0.5
    factor: float = 2.0
    max_delay: float = 5.0

    def delay_after(self, failed_attempts: int) -> float | None:
        """第 ``failed_attempts`` 次失败后应等待的秒数；耗尽返回 ``None``。"""
        if failed_attempts < 0:
            raise ValueError("failed_attempts must be >= 0")
        if failed_attempts >= self.max_attempts:
            return None
        return min(self.max_delay, self.initial_delay * (self.factor ** failed_attempts))
