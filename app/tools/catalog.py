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

#: 缺 schema 的工具集合。**当前为空**：21 个 business 工具（memory/task/cron/skill/
#: subagent/compact）的 Schema 由 ``scripts/tool_catalog.py`` 从 ``agent/tools/business/*.py``
#: 的 dict 字面量静态扫描补齐（原先被聚合列表拼接挡住）。保持空集合是 P1 的验收项：
#: 一旦有人把某个 schema 改成动态拼装，它就会掉回这里，parity 测试立刻变红。
DEFERRED_SCHEMAS: tuple[str, ...] = ()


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
