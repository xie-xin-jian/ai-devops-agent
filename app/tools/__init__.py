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

``run_context`` 是执行契约（零依赖）：Pydantic AI 工具函数的 ``RunContext`` 依赖，
负责取消 → 策略 → 审批 → 审计的顺序闸门；legacy ``Principal``/``ToolPolicyContext``
经 ``context_from_legacy()`` 映射进来。
"""

from __future__ import annotations

from .bindings import Bindings, BindingsError, ToolBinding, check_catalog, load
from .catalog import DEFERRED_SCHEMAS, all_tools, by_name, names, tool_count
from .policy import PolicyContext, PolicyDecision, evaluate_policy, filter_definitions, get_policy
from .run_context import (
    ApprovalHandler,
    ApprovalRequest,
    ApprovalRequired,
    CancelToken,
    PolicyDenied,
    RunContext,
    ToolCancelled,
    context_from_legacy,
)
from .spec import RISK_LEVELS, ToolSpec

__all__ = [
    "DEFERRED_SCHEMAS",
    "ApprovalHandler",
    "ApprovalRequest",
    "ApprovalRequired",
    "Bindings",
    "BindingsError",
    "CancelToken",
    "PolicyContext",
    "PolicyDecision",
    "PolicyDenied",
    "RISK_LEVELS",
    "RunContext",
    "ToolBinding",
    "ToolCancelled",
    "ToolSpec",
    "all_tools",
    "by_name",
    "check_catalog",
    "context_from_legacy",
    "evaluate_policy",
    "filter_definitions",
    "get_policy",
    "load",
    "names",
    "tool_count",
]
