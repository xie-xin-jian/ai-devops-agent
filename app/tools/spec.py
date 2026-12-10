"""``ToolSpec``：一个工具的不可变契约（schema + 策略元数据）。

字段与 legacy ``agent/tools/policy.py:ToolPolicy`` 一一对应（名字见 ``scripts/tool_catalog.py``
的生成逻辑），并加上 JSON Schema 本身。**校验放在构造期**——坏 spec 不允许存在，
而不是等模型调用时才报错。

零依赖：只用标准库，便于在没有三方包的机器上跑 parity 测试。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping

#: 与 legacy ``policy.VALID_RISK_LEVELS`` 一致；变化会被 parity 测试拦下。
RISK_LEVELS = frozenset({"read_only", "low", "medium", "high", "critical"})

#: ``shell.execute`` / ``filesystem.read`` 形状；legacy 的 required_scopes 都长这样。
_SCOPE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
#: 名字只限制"像标识符"：小写字母开头，允许 ``_ . -``（动态 MCP 工具是 ``mcp__srv__tool``）。
#: 不允许空白——空白名说明调用方在编造工具，应该在策略层被拒（见 policy.get_policy）。
_NAME = re.compile(r"^[a-z][a-z0-9_.\-]{1,63}$")

ORIGINS = frozenset({"builtin", "mcp", "target", "skill"})


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """One tool's contract. Construct-through-validation; no half-valid specs."""

    name: str
    description: str = ""
    parameters: Mapping[str, Any] = field(default_factory=dict)
    read_only: bool = False
    risk_level: str = "medium"
    requires_approval: bool = False
    required_scopes: tuple[str, ...] = ()
    timeout_seconds: int = 30
    idempotent: bool = True
    sandbox_required: bool = False
    origin: str = "builtin"

    def __post_init__(self) -> None:
        if not _NAME.match(self.name):
            raise ValueError(f"invalid tool name {self.name!r}")
        if self.risk_level not in RISK_LEVELS:
            raise ValueError(f"{self.name}: unknown risk level {self.risk_level!r}")
        if self.read_only and self.risk_level != "read_only":
            raise ValueError(f"{self.name}: read_only tool must use risk level 'read_only'")
        if self.origin not in ORIGINS:
            raise ValueError(f"{self.name}: unknown origin {self.origin!r}")
        if self.timeout_seconds <= 0:
            raise ValueError(f"{self.name}: timeout_seconds must be positive")
        for scope in self.required_scopes:
            if not isinstance(scope, str) or not _SCOPE.match(scope):
                raise ValueError(f"{self.name}: invalid scope {scope!r}")
        schema = dict(self.parameters or {})
        if schema:
            if schema.get("type") != "object":
                raise ValueError(f"{self.name}: parameters must be a JSON Schema object")
            properties = schema.get("properties", {})
            required = schema.get("required", [])
            if not isinstance(properties, dict) or not isinstance(required, list):
                raise ValueError(f"{self.name}: malformed properties/required")
            unknown = set(required) - set(properties)
            if unknown:
                raise ValueError(f"{self.name}: required fields not declared: {sorted(unknown)}")

    @property
    def has_schema(self) -> bool:
        return bool(dict(self.parameters or {}))

    def to_llm_schema(self) -> dict[str, Any]:
        """Anthropic/OpenAI 通用形状：``name`` + ``description`` + ``input_schema``。"""

        return {
            "name": self.name,
            "description": self.description,
            "input_schema": dict(self.parameters or {"type": "object", "properties": {}}),
        }
