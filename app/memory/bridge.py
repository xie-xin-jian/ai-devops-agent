"""P5 6b：记忆后端桥（本地兜底 / Mem0 客户端 / MCP memory server）。

docs/16 §3 的接缝：换 Mem0/Letta 或 MCP memory server 时，**打分与作用域检查
永远是本地安全边界**，外部后端只负责"按 query 返回候选"。本模块：

* :class:`MemoryBackend`：外部/本地后端的统一搜索协议
  （``search(query, limit=, scopes=, memory_type=) -> list[dict]``）；
* :class:`LocalMemoryBackend`：用 :mod:`app.memory.retrieval` 的纯函数在本地
  memory 列表上检索（零依赖兜底，打分公式与 legacy 逐位一致）；
* :class:`Mem0Backend`：桥接 Mem0 风格客户端（``client.search`` / ``client.add``，
  同步或异步、返回 key 为 ``memory`` 或 ``content`` 的结果都归一化）；
* :class:`McpMemoryBackend`：把 MCP memory server 的 ``search_memories`` /
  ``add_memory`` 工具包成同一协议（底层走 :class:`app.mcp.manager.McpManager`）；
* :class:`MemoryBridge`：对外统一入口。搜索先经后端、再逐条
  :func:`app.memory.record.can_read_scope` 过滤（scope 不外包），并输出与
  legacy ``context_manager`` 一致的 ``"Relevant memories:\\n" + extract`` 提示文本；
  ``instruction_provider`` 可直接作为 Pydantic AI ``Agent(instructions=...)`` 的
  动态指令回调（每轮按最后一条 user 问题检索，不污染前缀缓存）。

模块级不 import 三方包；Mem0/MCP 依赖都由调用方注入。
"""

from __future__ import annotations

import inspect
import json
import time
import uuid
from typing import Any, Awaitable, Callable, Iterable, Mapping, Protocol, runtime_checkable

from app.memory.record import MemoryRecord, can_read_scope, readable_scopes
from app.memory.retrieval import (
    MEMORY_TOP_K,
    extract_memories,
    select_memories,
)

__all__ = [
    "LocalMemoryBackend",
    "McpMemoryBackend",
    "Mem0Backend",
    "MemoryBackend",
    "MemoryBridge",
]


@runtime_checkable
class MemoryBackend(Protocol):
    async def search(
        self,
        query: str,
        *,
        limit: int = MEMORY_TOP_K,
        scopes: Iterable[str] | None = None,
        memory_type: str | None = None,
    ) -> list[dict[str, Any]]: ...

    async def add(
        self,
        content: str,
        *,
        scope: str = "global",
        memory_type: str = "semantic",
        owner_id: str = "",
        session_id: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]: ...


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _normalize_external(
    item: Mapping[str, Any], *, default_scope: str = "global"
) -> dict[str, Any]:
    """把 Mem0/MCP 返回的结果归一成 legacy memory dict 的关键字段。"""

    meta = item.get("metadata")
    metadata: Mapping[str, Any] = meta if isinstance(meta, Mapping) else {}
    content = item.get("content")
    if content is None:
        content = item.get("memory")
    if content is None:
        content = item.get("text")
    record: dict[str, Any] = {
        "id": str(item.get("id") or metadata.get("id") or ""),
        "content": "" if content is None else str(content),
        "memory_type": str(
            item.get("memory_type") or metadata.get("memory_type") or "semantic"
        ),
        "category": str(item.get("category") or metadata.get("category") or "general"),
        "scope": str(
            item.get("scope") or metadata.get("scope") or default_scope or "global"
        ),
        "owner_id": str(
            item.get("owner_id")
            or metadata.get("owner_id")
            or metadata.get("user_id")
            or ""
        ),
        "importance": _to_int(item.get("importance", metadata.get("importance", 3)), 3),
        "confidence": _to_float(
            item.get("confidence", metadata.get("confidence", 0.8)), 0.8
        ),
        "status": str(item.get("status") or metadata.get("status") or "active"),
        "access_count": _to_int(item.get("access_count"), 0),
        "last_accessed_at": _to_float(item.get("last_accessed_at"), 0.0),
        "created_at": _to_float(
            item.get("created_at", metadata.get("created_at", 0.0)), 0.0
        ),
        "updated_at": _to_float(
            item.get("updated_at", metadata.get("updated_at", 0.0)), 0.0
        ),
    }
    if "score" in item:
        record["score"] = item.get("score")
    return record


class LocalMemoryBackend:
    """本地 memory 列表后端：检索完全复用 ``select_memories``（打分 parity）。"""

    def __init__(
        self,
        memories: list[dict[str, Any]] | None = None,
        *,
        now: Callable[[], float] = time.time,
    ) -> None:
        self.memories = memories if memories is not None else []
        self._now = now

    async def search(
        self,
        query: str,
        *,
        limit: int = MEMORY_TOP_K,
        scopes: Iterable[str] | None = None,
        memory_type: str | None = None,
    ) -> list[dict[str, Any]]:
        selected = select_memories(
            self.memories,
            query,
            top_k=limit,
            scopes=set(scopes) if scopes is not None else None,
            memory_type=memory_type,
            now=self._now(),
        )
        return [dict(item) for item in selected]

    async def add(
        self,
        content: str,
        *,
        scope: str = "global",
        memory_type: str = "semantic",
        owner_id: str = "",
        session_id: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        meta = dict(metadata or {})
        now = self._now()
        record = MemoryRecord(
            id=str(meta.pop("id", "") or f"mem_{uuid.uuid4().hex}"),
            content=str(content),
            memory_type=str(meta.pop("memory_type", memory_type) or "semantic"),
            category=str(meta.pop("category", "general") or "general"),
            scope=str(meta.pop("scope", scope) or "global"),
            owner_id=str(meta.pop("owner_id", owner_id) or ""),
            session_id=str(meta.pop("session_id", session_id) or ""),
            importance=_to_int(meta.pop("importance", 3), 3),
            confidence=_to_float(meta.pop("confidence", 0.8), 0.8),
            created_at=now,
            updated_at=now,
        )
        stored = record.to_dict()
        self.memories.append(stored)
        return dict(stored)


class Mem0Backend:
    """Mem0 风格客户端适配（``client.search`` / ``client.add``）。"""

    def __init__(
        self,
        client: Any,
        *,
        user_id: str = "",
        agent_id: str = "",
        run_id: str = "",
        infer: bool = False,
        default_scope: str = "global",
    ) -> None:
        self.client = client
        self.user_id = str(user_id or "")
        self.agent_id = str(agent_id or "")
        self.run_id = str(run_id or "")
        self.infer = bool(infer)
        self.default_scope = str(default_scope or "global")

    def _scope_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {}
        if self.user_id:
            kwargs["user_id"] = self.user_id
        if self.agent_id:
            kwargs["agent_id"] = self.agent_id
        if self.run_id:
            kwargs["run_id"] = self.run_id
        return kwargs

    async def search(
        self,
        query: str,
        *,
        limit: int = MEMORY_TOP_K,
        scopes: Iterable[str] | None = None,
        memory_type: str | None = None,
    ) -> list[dict[str, Any]]:
        kwargs = {"limit": limit, **self._scope_kwargs()}
        try:
            result = self.client.search(query, **kwargs)
        except TypeError:
            result = self.client.search(query, limit=limit)
        result = await _maybe_await(result)
        if isinstance(result, Mapping):
            result = result.get("results") or result.get("memories") or []
        items = [
            _normalize_external(item, default_scope=self.default_scope)
            for item in (result or ())
            if isinstance(item, Mapping)
        ]
        # 外部后端未必按 scope/memory_type 过滤，桥层在返回前再筛一遍
        if scopes is not None:
            allowed = set(scopes)
            items = [item for item in items if item.get("scope") in allowed]
        if memory_type:
            items = [item for item in items if item.get("memory_type") == memory_type]
        return items

    async def add(
        self,
        content: str,
        *,
        scope: str = "global",
        memory_type: str = "semantic",
        owner_id: str = "",
        session_id: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        meta = dict(metadata or {})
        meta.setdefault("scope", scope or "global")
        meta.setdefault("memory_type", memory_type or "semantic")
        kwargs: dict[str, Any] = {"metadata": meta, "infer": self.infer}
        kwargs.update(self._scope_kwargs())
        if owner_id and "user_id" not in kwargs:
            kwargs["user_id"] = owner_id
        try:
            result = self.client.add(content, **kwargs)
        except TypeError:
            result = self.client.add(content, metadata=meta)
        result = await _maybe_await(result)
        return dict(result) if isinstance(result, Mapping) else {"result": result}


def _parse_json_text(text: str) -> Any:
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


class McpMemoryBackend:
    """把 MCP memory server 的 search/add 工具包成 ``MemoryBackend``。"""

    def __init__(
        self,
        manager: Any,
        server: str,
        *,
        search_tool: str = "search_memories",
        add_tool: str = "add_memory",
        default_scope: str = "global",
    ) -> None:
        self.manager = manager
        self.server = str(server)
        self.search_tool = str(search_tool)
        self.add_tool = str(add_tool)
        self.default_scope = str(default_scope or "global")

    async def search(
        self,
        query: str,
        *,
        limit: int = MEMORY_TOP_K,
        scopes: Iterable[str] | None = None,
        memory_type: str | None = None,
    ) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"query": query, "limit": int(limit)}
        if scopes is not None:
            payload["scopes"] = sorted(set(scopes))
        if memory_type:
            payload["memory_type"] = memory_type
        text = await self.manager.call_tool(self.server, self.search_tool, payload)
        if not isinstance(text, str) or text.startswith("MCP error:"):
            return []
        parsed = _parse_json_text(text)
        if isinstance(parsed, Mapping):
            parsed = parsed.get("memories") or parsed.get("results") or []
        if isinstance(parsed, list):
            items = [
                _normalize_external(item, default_scope=self.default_scope)
                for item in parsed
                if isinstance(item, Mapping)
            ]
        elif parsed is None and text.strip():
            # server 返回纯文本（每行一条）时兜底成无 id 记录
            items = [
                {
                    "id": "",
                    "content": line.strip(),
                    "memory_type": memory_type or "semantic",
                    "category": "general",
                    "scope": self.default_scope,
                    "status": "active",
                    "importance": 3,
                    "confidence": 0.8,
                }
                for line in text.splitlines()
                if line.strip()
            ]
        else:
            items = []
        if scopes is not None:
            allowed = set(scopes)
            items = [item for item in items if item.get("scope") in allowed]
        if memory_type:
            items = [item for item in items if item.get("memory_type") == memory_type]
        return items

    async def add(
        self,
        content: str,
        *,
        scope: str = "global",
        memory_type: str = "semantic",
        owner_id: str = "",
        session_id: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload = {
            "content": str(content),
            "scope": str(scope or "global"),
            "memory_type": str(memory_type or "semantic"),
            "owner_id": str(owner_id or ""),
            "session_id": str(session_id or ""),
            "metadata": dict(metadata or {}),
        }
        text = await self.manager.call_tool(self.server, self.add_tool, payload)
        parsed = _parse_json_text(text) if isinstance(text, str) else None
        if isinstance(parsed, Mapping):
            return dict(parsed)
        return {"result": text}


class MemoryBridge:
    """对外统一入口：后端候选 → 本地 scope 过滤 → legacy 提示文本。"""

    def __init__(
        self,
        backend: MemoryBackend,
        *,
        limit: int = MEMORY_TOP_K,
        now: Callable[[], float] = time.time,
    ) -> None:
        self.backend = backend
        self.limit = int(limit)
        self._now = now

    async def search(
        self,
        query: str,
        *,
        principal: Any = None,
        session_id: str = "",
        scopes: Iterable[str] | None = None,
        limit: int | None = None,
        memory_type: str | None = None,
    ) -> list[dict[str, Any]]:
        if not str(query or "").strip():
            return []
        limit_value = max(1, int(limit)) if limit is not None else self.limit
        allowed: set[str] | None = None
        if principal is not None:
            if scopes is not None:
                # 显式作用域与 legacy memory 工具一致：逐 scope 过 can_read_scope
                # （admin 可指定任意作用域），不再与默认可见集求交。
                allowed = {
                    str(scope)
                    for scope in scopes
                    if can_read_scope(principal, str(scope), session_id=session_id)
                }
            else:
                allowed = readable_scopes(
                    principal,
                    default_scope=f"session:{session_id}" if session_id else "global",
                    session_id=session_id,
                )
        elif scopes is not None:
            allowed = {str(s) for s in scopes}
        candidates = await self.backend.search(
            str(query),
            limit=limit_value,
            scopes=sorted(allowed) if allowed is not None else None,
            memory_type=memory_type,
        )
        result: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in candidates or ():
            if not isinstance(raw, Mapping):
                continue
            item = _normalize_external(raw)
            if not item["content"]:
                continue
            scope = str(item.get("scope") or "global")
            owner_id = str(item.get("owner_id") or "")
            # 安全边界：scope 检查不外包给外部后端
            if principal is not None and not can_read_scope(
                principal, scope, owner_id=owner_id, session_id=session_id
            ):
                continue
            if (
                principal is None
                and allowed is not None
                and scope not in allowed
            ):
                continue
            if item["status"] != "active":
                continue
            key = item["id"] or item["content"]
            if key in seen:
                continue
            seen.add(key)
            result.append(item)
        return result[:limit_value]

    async def format_context(
        self,
        query: str,
        *,
        principal: Any = None,
        session_id: str = "",
        scopes: Iterable[str] | None = None,
        limit: int | None = None,
        memory_type: str | None = None,
    ) -> str:
        """检索并格式化成 legacy ``_runtime_tail_note`` 的注入片段；无命中返回 ``""``。"""

        selected = await self.search(
            query,
            principal=principal,
            session_id=session_id,
            scopes=scopes,
            limit=limit,
            memory_type=memory_type,
        )
        if not selected:
            return ""
        text = extract_memories(selected)
        if text.startswith("(no relevant"):
            return ""
        return "Relevant memories:\n" + text

    async def add(self, content: str, **kwargs: Any) -> dict[str, Any]:
        return await self.backend.add(content, **kwargs)

    def instruction_provider(
        self,
        query: str | Callable[[Any], Any],
        *,
        principal: Any = None,
        session_id: str = "",
        limit: int | None = None,
        memory_type: str | None = None,
    ) -> Callable[[Any], Awaitable[str]]:
        """Pydantic AI 动态指令回调：``Agent(instructions=bridge.instruction_provider(q))``。

        ``query`` 可以是固定字符串，也可以是 ``callable(ctx) -> str``（例如取当前
        用户消息）；``principal`` 不传时从 ``ctx.deps.principal`` 取，``session_id``
        不传时从 ``ctx.deps.session_id`` 取。每轮都只生成尾部上下文，不改变 system
        prompt 前缀。
        """

        async def provide(ctx: Any = None) -> str:
            deps = getattr(ctx, "deps", None)
            text = query(ctx) if callable(query) else query
            text = await _maybe_await(text)
            if not text:
                return ""
            who = principal if principal is not None else getattr(deps, "principal", None)
            sid = session_id or str(getattr(deps, "session_id", "") or "")
            return await self.format_context(
                str(text),
                principal=who,
                session_id=sid,
                limit=limit,
                memory_type=memory_type,
            )

        return provide
