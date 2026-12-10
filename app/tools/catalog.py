"""从 ``catalog.json`` 加载 ``ToolSpec``（零依赖、构造期校验）。

``catalog.json`` 是生成物：``scripts/tool_catalog.py --write``。不要手改。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from .spec import ToolSpec

DATA = Path(__file__).with_name("catalog.json")

#: 旧 Schema 以聚合列表拼接、暂时无法静态抽取的 21 个工具。
#: 它们有 policy 元数据但没有 JSON Schema；P1 正式迁移时必须清零（测试会失败提醒）。
DEFERRED_SCHEMAS: tuple[str, ...] = (
    "add_memory",
    "approve_memory",
    "archive_memory",
    "cancel_cron",
    "claim_task",
    "compact",
    "complete_task",
    "create_task",
    "delete_memory",
    "get_task",
    "list_background_tasks",
    "list_cron_logs",
    "list_crons",
    "list_skills",
    "list_tasks",
    "load_skill",
    "restore_memory",
    "schedule_cron",
    "search_memory",
    "spawn_subagent",
    "update_memory",
)


def _raw() -> list[dict[str, Any]]:
    return json.loads(DATA.read_text(encoding="utf-8"))["tools"]


@lru_cache(maxsize=1)
def all_tools() -> tuple[ToolSpec, ...]:
    specs = []
    seen: set[str] = set()
    for entry in _raw():
        spec = ToolSpec(**entry)
        if spec.name in seen:
            raise ValueError(f"duplicate tool in catalog: {spec.name}")
        seen.add(spec.name)
        specs.append(spec)
    return tuple(specs)


@lru_cache(maxsize=1)
def _index() -> dict[str, ToolSpec]:
    return {spec.name: spec for spec in all_tools()}


def by_name() -> dict[str, ToolSpec]:
    return dict(_index())


def names() -> tuple[str, ...]:
    return tuple(spec.name for spec in all_tools())


def tool_count() -> int:
    return len(all_tools())
