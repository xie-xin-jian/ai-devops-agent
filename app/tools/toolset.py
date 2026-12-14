"""Toolset view.  ``toolset`` 是本项目里工具元数据与"框架工具对象"之间的
适配层。

Pydantic AI 把每个工具声明成带 ``description`` 和 ``parameters`` schema 的
Python 函数；legacy 把同样的信息存在字典里。这个模块把两边对齐：同一份
目录(`app/tools/catalog.json`)既能生成 Anthropic 形态的
``{"name", "description", "input_schema"}``（与 legacy ``ToolRegistry`` 的输出
逐字相同），也能生成 Pydantic AI / OpenAI 形态的工具声明。

它不执行工具、不做鉴权——执行与鉴权在 ``run_context``，这里只回答"工具长
什么样"。换框架时这一层被替换成框架的装饰器或 ``ToolDefinition`` 注册，语义
由本模块的测试守住。
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Iterable


CATALOG_PATH = Path(__file__).with_name("catalog.json")


@dataclass(frozen=True)
class ToolEntry:
    name: str
    description: str
    required: tuple[str, ...]
    properties: dict[str, Any]

    @property
    def input_schema(self) -> dict[str, Any]:
        """JSON Schema，形状与 legacy ``ALL_TOOL_SCHEMAS`` 的 ``input_schema`` 一致。"""
        return {
            "type": "object",
            "properties": dict(self.properties),
            "required": list(self.required),
        }

    def anthropic_dict(self) -> dict[str, Any]:
        """legacy ``ToolRegistry`` 交给 Anthropic messages API 的工具字典。"""
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
        }

    def pydantic_ai_dict(self) -> dict[str, Any]:
        """Pydantic AI / OpenAI 风格的函数声明（纯数据，可喂给框架适配层）。"""
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.input_schema,
        }


class Toolset:
    def __init__(self, entries: Iterable[ToolEntry]) -> None:
        self._entries: dict[str, ToolEntry] = {}
        for entry in entries:
            if entry.name in self._entries:
                raise ValueError(f"duplicate tool in toolset: {entry.name}")
            self._entries[entry.name] = entry

    @classmethod
    def from_catalog(cls, path: str | Path = CATALOG_PATH) -> "Toolset":
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        entries = []
        for item in payload.get("tools") or []:
            schema = item.get("parameters") if isinstance(item.get("parameters"), dict) else None
            properties = dict((schema or {}).get("properties") or item.get("properties") or {})
            required = tuple((schema or {}).get("required") or item.get("required") or [])
            entries.append(
                ToolEntry(
                    name=str(item.get("name") or ""),
                    description=str(item.get("description") or ""),
                    required=required,
                    properties=properties,
                )
            )
        return cls(entries)

    def names(self) -> list[str]:
        return sorted(self._entries)

    def get(self, name: str) -> ToolEntry | None:
        return self._entries.get(str(name or ""))

    def anthropic_tools(self, names: Iterable[str] | None = None) -> list[dict[str, Any]]:
        selected = self.names() if names is None else sorted(str(n) for n in names)
        return [
            self._entries[name].anthropic_dict()
            for name in selected
            if name in self._entries
        ]

    def pydantic_ai_specs(self, names: Iterable[str] | None = None) -> list[dict[str, Any]]:
        selected = self.names() if names is None else sorted(str(n) for n in names)
        return [
            self._entries[name].pydantic_ai_dict()
            for name in selected
            if name in self._entries
        ]
