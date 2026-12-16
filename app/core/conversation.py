"""P2 3b：会话历史存储（模型历史先发后流的基础）。

路由层每次 run 结束后把 ``result.all_messages()`` 写回会话，下一轮把它作为
``message_history`` 传给 Pydantic AI —— 等价于 legacy ``session["messages"]``，
但历史是框架原生的 ``ModelMessage`` 列表，不再做 dict 互转。

两种实现：

* ``InMemoryConversationStore``：测试与单进程轻量部署；
* ``JsonFileConversationStore``：每会话一个 JSON 文件（原子替换写入），用 Pydantic AI
  的 ``ModelMessagesTypeAdapter`` 做消息序列化，进程重启后历史仍在。

审批挂起状态（``ConversationState.pending``）只保存在内存对象里：跨进程/重启的审批
恢复由 P3 的 ``ApprovalStore`` 票据 + ``ApprovalBridge`` 负责，避免两套真相。
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "ConversationState",
    "ConversationStore",
    "InMemoryConversationStore",
    "JsonFileConversationStore",
    "new_session_id",
]


def new_session_id() -> str:
    return uuid.uuid4().hex


@dataclass
class ConversationState:
    """一个会话的可变状态；``messages`` 是 Pydantic AI 的 ``ModelMessage`` 列表。"""

    session_id: str
    messages: list[Any] = field(default_factory=list)
    pending: Any = None  # DeferredToolRequests | None（仅内存）
    target_id: str = ""
    usage: dict[str, Any] = field(default_factory=dict)
    updated_at: float = 0.0
    version: int = 0

    def touch(self) -> None:
        self.updated_at = time.time()
        self.version += 1


@runtime_checkable
class ConversationStore(Protocol):
    async def get(self, session_id: str) -> ConversationState: ...

    async def save(self, state: ConversationState) -> None: ...

    async def reset(self, session_id: str) -> ConversationState: ...


class InMemoryConversationStore:
    """进程内会话表；同一 session 的读写用锁串行化。"""

    def __init__(self) -> None:
        self._states: dict[str, ConversationState] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock(self, session_id: str) -> asyncio.Lock:
        lock = self._locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[session_id] = lock
        return lock

    async def get(self, session_id: str) -> ConversationState:
        async with self._lock(session_id):
            state = self._states.get(session_id)
            if state is None:
                state = ConversationState(session_id=session_id)
                self._states[session_id] = state
            return state

    async def save(self, state: ConversationState) -> None:
        async with self._lock(state.session_id):
            state.touch()
            self._states[state.session_id] = state

    async def reset(self, session_id: str) -> ConversationState:
        async with self._lock(session_id):
            state = ConversationState(session_id=session_id)
            self._states[session_id] = state
            return state

    def sessions(self) -> list[str]:
        return sorted(self._states)


class JsonFileConversationStore:
    """每会话一个 JSON 文件的持久化实现（消息用 Pydantic AI 适配器序列化）。"""

    def __init__(self, directory: Path | str) -> None:
        self.directory = Path(directory)
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock(self, session_id: str) -> asyncio.Lock:
        lock = self._locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[session_id] = lock
        return lock

    def _path(self, session_id: str) -> Path:
        safe = "".join(ch for ch in session_id if ch.isalnum() or ch in "-_")
        if not safe or safe != session_id:
            raise ValueError(f"invalid session id: {session_id!r}")
        return self.directory / f"{safe}.json"

    def _read(self, session_id: str) -> ConversationState:
        path = self._path(session_id)
        state = ConversationState(session_id=session_id)
        if not path.exists():
            return state
        from pydantic_ai.messages import ModelMessagesTypeAdapter

        raw = path.read_text(encoding="utf-8")
        import json

        data = json.loads(raw)
        state.messages = list(ModelMessagesTypeAdapter.validate_json(
            json.dumps(data.get("messages", [])).encode("utf-8")
        ))
        state.target_id = str(data.get("target_id") or "")
        state.usage = dict(data.get("usage") or {})
        state.updated_at = float(data.get("updated_at") or 0.0)
        state.version = int(data.get("version") or 0)
        return state

    def _write(self, state: ConversationState) -> None:
        from pydantic_ai.messages import ModelMessagesTypeAdapter

        self.directory.mkdir(parents=True, exist_ok=True)
        messages = ModelMessagesTypeAdapter.dump_json(list(state.messages)).decode("utf-8")
        import json

        payload = {
            "session_id": state.session_id,
            "messages": json.loads(messages),
            "target_id": state.target_id,
            "usage": state.usage,
            "updated_at": state.updated_at,
            "version": state.version,
        }
        path = self._path(state.session_id)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)

    async def get(self, session_id: str) -> ConversationState:
        async with self._lock(session_id):
            return self._read(session_id)

    async def save(self, state: ConversationState) -> None:
        async with self._lock(state.session_id):
            state.touch()
            self._write(state)

    async def reset(self, session_id: str) -> ConversationState:
        async with self._lock(session_id):
            path = self._path(session_id)
            if path.exists():
                path.unlink()
            return ConversationState(session_id=session_id)

    def sessions(self) -> list[str]:
        if not self.directory.exists():
            return []
        return sorted(p.stem for p in self.directory.glob("*.json"))
