"""P5 6b：记忆检索与注入文本（``agent/memory/retrieval.py`` 的纯函数版）。

legacy 的 ``MemoryRetrievalMixin`` 把检索绑在 mixin 的 ``self.memories`` /
``_access_deltas`` / ``flush_access_stats`` 上。这里改成显式输入：

* :func:`select_memories` 接收 memory 列表并原地更新命中记录的
  ``access_count`` / ``last_accessed_at``（legacy 同），通过 ``on_access`` 回调把
  增量交给调用方（对应该 mixin 的 delta 字典 + flush 持久化）；
* :func:`extract_memories` 输出注入系统提示的文本，格式逐字一致；
* :func:`best_near_duplicate` 对应 mixin 的同名方法（写入前的重复检测）；
* 默认阈值/条数沿用 legacy ``MEMORY_MIN_SCORE=0.25`` / ``MEMORY_TOP_K=5``。

治理（``can_read_scope`` 等）已在 :mod:`app.memory.record`，这里补一个按
principal 过滤可见记录的 :func:`readable_memories`。
"""

from __future__ import annotations

import time
from typing import Any, Callable, Iterable

from app.memory.record import can_read_scope, readable_scopes
from app.memory.scoring import memory_score, similarity_score

__all__ = [
    "MEMORY_MIN_SCORE",
    "MEMORY_TOP_K",
    "best_near_duplicate",
    "extract_memories",
    "format_relevant",
    "readable_memories",
    "select_memories",
]

MEMORY_MIN_SCORE = 0.25
MEMORY_TOP_K = 5


def best_near_duplicate(
    memories: Iterable[dict[str, Any]],
    content: str,
    *,
    scope: str,
    memory_type: str,
    entity_type: str,
    entity_key: str,
) -> tuple[dict | None, float]:
    """在 active 同作用域同类型记忆里找最相似的一条（legacy 同规则）。"""

    best_memory: dict | None = None
    best_similarity = 0.0
    for memory in memories:
        if memory.get("status") != "active":
            continue
        if memory.get("scope", "global") != scope:
            continue
        if memory.get("memory_type") != memory_type:
            continue
        if (
            entity_type
            and entity_key
            and memory.get("entity_type") == entity_type
            and memory.get("entity_key")
            and memory.get("entity_key") != entity_key
        ):
            continue
        similarity = similarity_score(content, memory.get("content", ""))
        if similarity > best_similarity:
            best_memory = memory
            best_similarity = similarity
    return best_memory, best_similarity


def select_memories(
    memories: Iterable[dict[str, Any]],
    query: str,
    top_k: int | None = None,
    *,
    scope: str | None = None,
    scopes: set[str] | tuple[str, ...] | list[str] | None = None,
    memory_type: str | None = None,
    status: str = "active",
    min_score: float | None = None,
    now: float | None = None,
    on_access: Callable[[str, float], None] | None = None,
) -> list[dict[str, Any]]:
    """按关键词+元数据打分选记忆；命中记录原地累加访问次数。"""

    now_value = time.time() if now is None else float(now)
    threshold = MEMORY_MIN_SCORE if min_score is None else min_score
    limit = MEMORY_TOP_K if top_k is None else max(1, top_k)

    scored: list[tuple[float, dict[str, Any]]] = []
    for memory in memories:
        if status and memory.get("status", "active") != status:
            continue
        if scope and memory.get("scope", "global") != scope:
            continue
        if scopes and memory.get("scope", "global") not in scopes:
            continue
        if memory_type and memory.get("memory_type") != memory_type:
            continue
        score, relevance = memory_score(query, memory, now=now_value)
        if relevance > 0 and score >= threshold:
            scored.append((score, memory))

    scored.sort(key=lambda item: item[0], reverse=True)
    result = [memory for _, memory in scored[:limit]]
    for memory in result:
        memory["access_count"] = int(memory.get("access_count", 0)) + 1
        memory["last_accessed_at"] = now_value
        if on_access is not None:
            on_access(str(memory.get("id", "")), now_value)
    return result


def extract_memories(memories: list[dict[str, Any]]) -> str:
    """把选中的记忆格式化成注入系统提示的文本（逐字 parity）。"""

    if not memories:
        return "(no relevant memories)"
    lines = []
    for index, memory in enumerate(memories, 1):
        lines.append(
            f"[{index}] "
            f"(id={memory.get('id', '')}, "
            f"{memory.get('memory_type', 'semantic')}, "
            f"{memory.get('category', 'general')}, "
            f"importance={memory.get('importance', 3)}) "
            f"{memory.get('content', '')}"
        )
    return "\n".join(lines)


def format_relevant(
    memories: Iterable[dict[str, Any]],
    query: str,
    *,
    scope: str | None = None,
    scopes: set[str] | tuple[str, ...] | list[str] | None = None,
    memory_type: str | None = None,
    now: float | None = None,
    on_access: Callable[[str, float], None] | None = None,
) -> str:
    """select + extract（legacy ``format_relevant`` 的语义）。"""

    selected = select_memories(
        memories,
        query,
        scope=scope,
        scopes=scopes,
        memory_type=memory_type,
        now=now,
        on_access=on_access,
    )
    return extract_memories(selected)


def readable_memories(
    principal: Any,
    memories: Iterable[dict[str, Any]],
    *,
    session_id: str = "",
) -> list[dict[str, Any]]:
    """按 principal 的读权限与可见作用域过滤（调用 :func:`can_read_scope`）。"""

    allowed = readable_scopes(
        principal,
        default_scope=f"session:{session_id}" if session_id else "global",
        session_id=session_id,
    )
    visible: list[dict[str, Any]] = []
    for memory in memories:
        scope = str(memory.get("scope") or "global")
        if scope not in allowed:
            # 管理员/owner 规则仍可放行（与 can_read_scope 保持一致）。
            if not can_read_scope(
                principal,
                scope,
                owner_id=str(memory.get("owner_id") or ""),
                session_id=session_id,
            ):
                continue
        if memory.get("status", "active") != "active":
            continue
        if not can_read_scope(
            principal,
            scope,
            owner_id=str(memory.get("owner_id") or ""),
            session_id=session_id,
        ):
            continue
        visible.append(memory)
    return visible
