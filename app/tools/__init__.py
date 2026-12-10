"""工具契约层（Phase 1 起步）。

职责边界：
- 这里**只描述工具**（名字、JSON Schema、风险/审批/能力/超时/幂等/沙箱元数据），
  不执行工具，也不依赖 pydantic / pydantic-ai；
- 执行器仍由 legacy ``agent/tools/*`` 提供，迁移时逐个把 handler 绑到本层的 spec 上；
- ``catalog.json`` 由 ``scripts/tool_catalog.py`` 从**旧代码**生成（policy 表 + golden
  schema），因此任何"新层偷偷改工具语义"都会在 `--check` 与 parity 测试里暴露。

为什么先做这一层：Pydantic AI 的 Tool 需要"类型化参数 + 元数据"，旧代码是手写 dict
Schema + 运行时字符串判断。把两者解耦后，框架迁移是机械替换，而审批/风险语义
（最不能出错的部分）保持冻结、可验证。
"""

from __future__ import annotations

from .catalog import DEFERRED_SCHEMAS, all_tools, by_name, names, tool_count
from .policy import PolicyContext, PolicyDecision, evaluate_policy, filter_definitions, get_policy
from .spec import RISK_LEVELS, ToolSpec

__all__ = [
    "DEFERRED_SCHEMAS",
    "PolicyContext",
    "PolicyDecision",
    "RISK_LEVELS",
    "ToolSpec",
    "all_tools",
    "by_name",
    "evaluate_policy",
    "filter_definitions",
    "get_policy",
    "names",
    "tool_count",
]
