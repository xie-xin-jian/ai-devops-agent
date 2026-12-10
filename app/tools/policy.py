"""策略引擎：工具可见性 + 审批判定（与 legacy ``agent/tools/policy.py`` 逐字对齐）。

为什么单独一层：迁移到 Pydantic AI 之后，"在哪里调"会变（框架钩子、deferred tool、
后台任务），但**决策语义不能由框架决定**——它属于产品/安全边界。这里把它保留成纯函数：

    spec = get_policy(name)                       # 静态表 → 动态 MCP → 保守兜底
    decision = evaluate_policy(name, ctx)         # (allowed, requires_approval, reason)

运行时只负责把 run context 翻译成 :class:`PolicyContext`（当前 runtime 全权限，
见 ``agent/platform/identity.py``；P4 引入租户后才会出现受限 context）。

依赖：仅 ``app.tools.catalog`` 与标准库。**不 import legacy**——行为一致性由
``tests/test_tool_policy.py`` 的逐项 parity 矩阵冻结（49 内置 + 动态 MCP + 未知工具 × 8 种 context）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .catalog import by_name
from .spec import ToolSpec

# ---- scopes（值必须与 legacy 一致；parity 测试共享同一串常量名） ----
FILESYSTEM_READ = "filesystem.read"
FILESYSTEM_WRITE = "filesystem.write"
SHELL_EXECUTE = "shell.execute"
OPS_READ = "ops.read"
TASK_READ = "task.read"
TASK_WRITE = "task.write"
MEMORY_READ = "memory.read"
MEMORY_WRITE = "memory.write"
MEMORY_MANAGE = "memory.manage"
SKILL_READ = "skill.read"
CONTEXT_WRITE = "context.write"
AGENT_EXECUTE = "agent.execute"
CRON_READ = "cron.read"
CRON_WRITE = "cron.write"
BACKGROUND_READ = "background.read"
MCP_EXECUTE = "mcp.execute"
UNKNOWN_TOOL = "tool.unknown"

#: 无上下文时的默认能力：全权限（legacy ``ToolPolicyContext()`` 的默认值）。
DEFAULT_PERMISSIONS = frozenset({"*"})

# 理由串是契约：API/审计/评估会断言它们，改写等于行为变更。
ALLOWED = "allowed"
NOT_ALLOWLISTED = "Tool is not in the run allowlist"
WRITE_DISABLED = "Write operations are disabled for this run"
EXECUTE_DISABLED = "High-risk execution is disabled for this run"

_HIGH_RISK = frozenset({"high", "critical"})
_MCP_READ_ONLY_NAME = re.compile(
    r"^(query|get|list|search|describe|read|show|check|inspect)([_\-.]|$)",
    re.IGNORECASE,
)
_MCP_WRITE_MARKER = re.compile(
    r"(^|[_\-.])(create|update|delete|remove|write|patch|mutate|execute|"
    r"run|apply|drop|truncate|grant|revoke)([_\-.]|$)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class PolicyContext:
    """一次 run 的能力集合。与 legacy ``ToolPolicyContext`` 字段一致。"""

    permissions: frozenset[str] = DEFAULT_PERMISSIONS
    allowed_tools: frozenset[str] | None = None
    write_enabled: bool = True
    execute_enabled: bool = True


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    tool_name: str
    allowed: bool
    requires_approval: bool
    reason: str
    spec: ToolSpec


def _mcp_spec(name: str, is_destructive) -> ToolSpec:
    """动态 MCP 工具策略（legacy ``_dynamic_mcp_policy``）。

    ``is_destructive`` 由运行时注入（legacy 读 MCP server 的 tool description）；
    为 None 时退回**按名字**判断 ``deploy``——比 legacy 保守（少拦），但不会放行 deploy。
    """

    tool_name = name.split("__", 2)[-1]
    read_only = bool(_MCP_READ_ONLY_NAME.match(tool_name)) and not _MCP_WRITE_MARKER.search(
        tool_name
    )
    if "deploy" in name.lower() or (is_destructive is not None and is_destructive(name)):
        read_only = False
    if read_only:
        return ToolSpec(
            name=name,
            read_only=True,
            risk_level="read_only",
            requires_approval=False,
            required_scopes=(MCP_EXECUTE,),
            origin="mcp",
        )
    return ToolSpec(
        name=name,
        read_only=False,
        risk_level="high",
        requires_approval=True,
        required_scopes=(MCP_EXECUTE,),
        idempotent=False,
        origin="mcp",
    )


def _fallback_spec(name: str) -> ToolSpec:
    """未知工具的保守兜底（legacy ``get_tool_policy`` 末尾）。"""

    return ToolSpec(
        name=name,
        read_only=False,
        risk_level="high",
        requires_approval=True,
        required_scopes=(UNKNOWN_TOOL,),
        idempotent=False,
    )


def get_policy(name: str, *, is_destructive=None) -> ToolSpec:
    """静态表 → 动态 MCP → 未知兜底。名字非法时同样返回保守兜底（不抛异常）。"""

    spec = by_name().get(name)
    if spec is not None:
        return spec
    if name.startswith("mcp__"):
        try:
            return _mcp_spec(name, is_destructive)
        except ValueError:
            return _fallback_spec(_safe_name(name))
    return _fallback_spec(_safe_name(name))


def _safe_name(name: str) -> str:
    """把非法名字压成可构造 spec 的形状；decision.tool_name 仍是调用方给的原名。"""

    cleaned = re.sub(r"[^a-z0-9_.\-]", "", name.lower())[:64]
    return cleaned if re.match(r"^[a-z][a-z0-9_.\-]{1,63}$", cleaned) else "invalid_tool"


def _has_permission(context: PolicyContext, scope: str) -> bool:
    return "*" in context.permissions or scope in context.permissions


def evaluate_policy(
    name: str,
    context: PolicyContext | None = None,
    *,
    is_destructive=None,
) -> PolicyDecision:
    """Evaluate visibility and the approval requirement for one tool call."""

    context = context or PolicyContext()
    spec = get_policy(name, is_destructive=is_destructive)
    approval = spec.requires_approval

    if context.allowed_tools is not None and name not in context.allowed_tools:
        return PolicyDecision(name, False, approval, NOT_ALLOWLISTED, spec)

    missing = [scope for scope in spec.required_scopes if not _has_permission(context, scope)]
    if missing:
        return PolicyDecision(name, False, approval, f"Missing permissions: {', '.join(missing)}", spec)

    if not spec.read_only and not context.write_enabled:
        return PolicyDecision(name, False, approval, WRITE_DISABLED, spec)

    if spec.risk_level in _HIGH_RISK and not context.execute_enabled:
        return PolicyDecision(name, False, approval, EXECUTE_DISABLED, spec)

    return PolicyDecision(name, True, approval, ALLOWED, spec)


def filter_definitions(
    tools: list[dict], context: PolicyContext | None = None, *, is_destructive=None
) -> list[dict]:
    """Filter model-visible tool definitions with the same policy decision."""

    return [
        tool
        for tool in tools
        if evaluate_policy(tool.get("name", ""), context, is_destructive=is_destructive).allowed
    ]


__all__ = [
    "ALLOWED",
    "DEFAULT_PERMISSIONS",
    "EXECUTE_DISABLED",
    "NOT_ALLOWLISTED",
    "PolicyContext",
    "PolicyDecision",
    "WRITE_DISABLED",
    "evaluate_policy",
    "filter_definitions",
    "get_policy",
]