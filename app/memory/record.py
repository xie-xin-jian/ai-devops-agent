"""记忆记录与作用域规则：legacy `agent/memory/models.py` + `policy.py` 的移植。

`MemoryRecord` 与 legacy 字段一一对应，`to_dict()/from_dict()` 的**输出必须逐键相等**
（包括对老数据的字段补全、非法值回退），由 `tests/test_memory.py` 对拍。
作用域规则用鸭子类型接收 principal（legacy 的 `Principal` 依赖 dotenv，测试用同形对象）。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

from app.memory.scoring import (
    VALID_MEMORY_TYPES,
    VALID_STATUSES,
    content_hash,
    normalize_content,
)


def normalize_tags(tags: Any) -> list[str]:
    """逗号字符串或序列 → 去空、去重、保序（legacy models.py:155-170）。"""

    if tags is None:
        return []
    if isinstance(tags, str):
        tags = tags.split(",")
    if not isinstance(tags, list):
        return []
    normalized: list[str] = []
    seen: set[str] = set()
    for tag in tags:
        value = str(tag).strip()
        if value and value not in seen:
            normalized.append(value)
            seen.add(value)
    return normalized


def _legacy_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(result, maximum))


def _legacy_float(value: Any, default: float, minimum: float, maximum: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(result, maximum))


def validate_importance(value: Any) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("importance must be an integer from 1 to 5") from exc
    if not 1 <= result <= 5:
        raise ValueError("importance must be between 1 and 5")
    return result


def validate_confidence(value: Any) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("confidence must be between 0 and 1") from exc
    if not 0.0 <= result <= 1.0:
        raise ValueError("confidence must be between 0 and 1")
    return result


@dataclass
class MemoryRecord:
    id: str
    content: str
    memory_type: str = "semantic"
    entity_type: str = ""
    entity_key: str = ""
    entity_value: str = ""
    category: str = "general"
    tags: list[str] = field(default_factory=list)
    scope: str = "global"
    owner_id: str = ""
    session_id: str = ""
    run_id: str = ""
    source: str = "agent"
    confidence: float = 0.8
    importance: int = 3
    status: str = "active"
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    last_accessed_at: float = 0.0
    access_count: int = 0
    content_hash: str = ""
    version: int = 1
    supersedes: list[str] = field(default_factory=list)
    superseded_by: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["content"] = normalize_content(self.content)
        data["tags"] = normalize_tags(self.tags)
        data["content_hash"] = self.content_hash or content_hash(self.content)
        data["supersedes"] = normalize_tags(self.supersedes)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MemoryRecord":
        content = normalize_content(data.get("content", ""))
        if not content:
            raise ValueError("Memory content cannot be empty")

        created_at = float(data.get("created_at") or time.time())
        updated_at = float(data.get("updated_at") or created_at)
        memory_type = str(data.get("memory_type") or "semantic").strip().lower()
        if memory_type not in VALID_MEMORY_TYPES:
            memory_type = "semantic"
        status = str(data.get("status") or "active").strip().lower()
        if status not in VALID_STATUSES:
            status = "active"

        return cls(
            id=str(data.get("id") or f"mem_{uuid.uuid4().hex}"),
            content=content,
            memory_type=memory_type,
            entity_type=str(data.get("entity_type") or "").strip(),
            entity_key=str(data.get("entity_key") or "").strip(),
            entity_value=str(data.get("entity_value") or "").strip(),
            category=str(data.get("category") or "general").strip() or "general",
            tags=normalize_tags(data.get("tags")),
            scope=str(data.get("scope") or "global").strip() or "global",
            owner_id=str(data.get("owner_id") or "").strip(),
            session_id=str(data.get("session_id") or "").strip(),
            run_id=str(data.get("run_id") or "").strip(),
            source=str(data.get("source") or "legacy").strip() or "legacy",
            confidence=_legacy_float(data.get("confidence"), 0.8, 0.0, 1.0),
            importance=_legacy_int(data.get("importance"), 3, 1, 5),
            status=status,
            created_at=created_at,
            updated_at=updated_at,
            last_accessed_at=float(data.get("last_accessed_at") or 0.0),
            access_count=max(0, _legacy_int(data.get("access_count"), 0, 0, 2**31 - 1)),
            content_hash=str(data.get("content_hash") or content_hash(content)),
            version=max(1, _legacy_int(data.get("version"), 1, 1, 2**31 - 1)),
            supersedes=normalize_tags(data.get("supersedes")),
            superseded_by=str(data.get("superseded_by") or "").strip(),
        )


# ---- 作用域规则（legacy agent/memory/policy.py） ----------------------


def _is_admin(principal) -> bool:
    return bool({"admin", "platform-admin"} & set(principal.roles))


def _is_read_only(principal) -> bool:
    return "viewer" in principal.roles


def can_read_scope(
    principal,
    scope: str,
    *,
    owner_id: str = "",
    session_id: str = "",
) -> bool:
    if not principal.authenticated:
        return False
    if _is_admin(principal):
        return True
    scope = str(scope or "global")
    if scope.startswith("user:"):
        return scope == f"user:{principal.id}"
    if scope.startswith("session:"):
        return bool(session_id) and scope == f"session:{session_id}"
    if owner_id and owner_id != principal.id:
        return False
    return True


def can_write_scope(
    principal,
    scope: str,
    *,
    owner_id: str = "",
    session_id: str = "",
) -> bool:
    if not principal.authenticated or _is_read_only(principal):
        return False
    if owner_id and owner_id != principal.id and not _is_admin(principal):
        return False
    scope = str(scope or "global")
    if scope.startswith("user:"):
        return scope == f"user:{principal.id}" or _is_admin(principal)
    if scope.startswith("session:"):
        return (bool(session_id) and scope == f"session:{session_id}") or _is_admin(principal)
    if scope == "global":
        return _is_admin(principal)
    return True


def can_manage_record(principal, memory: dict[str, Any], *, session_id: str = "") -> bool:
    if _is_admin(principal):
        return True
    if not principal.authenticated or _is_read_only(principal):
        return False
    owner_id = str(memory.get("owner_id") or "")
    if owner_id and owner_id != principal.id:
        return False
    scope = str(memory.get("scope") or "global")
    if scope.startswith("user:"):
        return scope == f"user:{principal.id}"
    if scope.startswith("session:"):
        return bool(session_id) and scope == f"session:{session_id}"
    return False


def readable_scopes(
    principal,
    *,
    default_scope: str,
    session_id: str = "",
) -> set[str]:
    if _is_admin(principal):
        return {default_scope}
    scopes = {"global", default_scope}
    scopes.add(f"user:{principal.id}")
    if session_id:
        scopes.add(f"session:{session_id}")
    return scopes


__all__ = [
    "MemoryRecord",
    "can_manage_record",
    "can_read_scope",
    "can_write_scope",
    "normalize_tags",
    "readable_scopes",
    "validate_confidence",
    "validate_importance",
]
