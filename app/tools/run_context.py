"""工具运行上下文（零依赖）：Pydantic AI 工具函数将拿到的 ``RunContext`` 依赖。

设计目标与边界：

* **只描述一次 run 的"执行契约"**：能力集合（:class:`PolicyContext`）、审批回调、
  取消令牌、审计/事件出口、run/principal 标识。不 import legacy 运行时（否则测试要
  pydantic/httpx），legacy 适配放在 :func:`context_from_legacy` 里按 duck-typing 做。
* **与 legacy 行为逐字对齐**：判定沿用 :func:`app.tools.policy.evaluate_policy`；
  阻断时抛 :class:`PolicyDenied`（对应 legacy 返回 ``Policy denied: ...`` 字符串），
  需要审批时抛 :class:`ApprovalRequired`（对应 legacy ``ToolApprovalRequired``）。
* **新增能力只做加法**：审批请求以 :class:`ApprovalRequest` 结构化携带（P3 挂起-恢复
  的接口），并额外发出 ``policy.approval_required`` 事件；``policy.allowed`` /
  ``policy.blocked`` 的事件名与 legacy 一致。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable

from app.tools.policy import (
    PolicyContext,
    PolicyDecision,
    evaluate_policy,
)

__all__ = [
    "ApprovalHandler",
    "ApprovalRequest",
    "ApprovalRequired",
    "AuditSink",
    "CancelToken",
    "PolicyDenied",
    "PreToolHook",
    "RunContext",
    "ToolCancelled",
    "ToolExecutorFn",
    "context_from_legacy",
]


class ToolCancelled(Exception):
    """运行已被用户/超时取消；执行器必须在动手前检查。"""


class PolicyDenied(Exception):
    """策略拒绝：与 legacy 的 ``Policy denied: {reason}`` 对应。"""

    def __init__(self, decision: PolicyDecision, reason: str = "") -> None:
        self.decision = decision
        self.tool_name = decision.tool_name
        self.reason = reason or decision.reason
        super().__init__(f"Policy denied: {self.reason}")

    def to_message(self) -> str:
        return f"Policy denied: {self.reason}"


class ApprovalRequired(Exception):
    """需要人工审批：与 legacy ``ToolApprovalRequired(record)`` 语义对应。"""

    def __init__(self, request: "ApprovalRequest") -> None:
        self.request = request
        super().__init__(f"Approval required: {request.tool_name}")


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    """交给审批层的请求体；P3 用它创建挂起记录并恢复。"""

    tool_name: str
    decision: PolicyDecision
    payload: dict[str, Any] = field(default_factory=dict)
    run_id: str = ""

    @property
    def risk_level(self) -> str:
        return self.decision.spec.risk_level

    @property
    def requires_approval(self) -> bool:
        return self.decision.requires_approval


#: 审批回调：返回 True 表示批准，False 表示拒绝；抛异常按"审批不可用"处理。
ApprovalHandler = Callable[[ApprovalRequest], bool]
#: 审计/事件回调：``(event, message, fields)``。失败不应影响工具执行。
AuditSink = Callable[[str, str, dict[str, Any]], None]
#: 执行回调：``(tool_name, arguments) -> output``。生产环境接 legacy ``ToolExecutor.execute``
#: （保留 sandbox / target / bash 的副作用路径），测试可注入假实现。
ToolExecutorFn = Callable[[str, dict[str, Any]], Any]
#: 调用前钩子：返回非 None 字符串时直接作为工具结果（如 bash 重定向、重复调用守卫）。
PreToolHook = Callable[[str, dict[str, Any]], "str | None"]


class CancelToken:
    """线程安全的取消令牌（与 legacy ``cancel_event`` 对应）。"""

    __slots__ = ("_event",)

    def __init__(self, event: threading.Event | None = None) -> None:
        self._event = event or threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise ToolCancelled("run cancelled")

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout)


@dataclass(slots=True)
class RunContext:
    """一次 run 的执行契约；作为 Pydantic AI 工具的 ``RunContext`` 依赖。"""

    policy: PolicyContext = field(default_factory=PolicyContext)
    run_id: str = ""
    principal_id: str = ""
    approval_handler: ApprovalHandler | None = None
    cancel: CancelToken | None = None
    audit: AuditSink | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    executor: ToolExecutorFn | None = None
    pre_hooks: tuple[PreToolHook, ...] = ()

    @property
    def cancelled(self) -> bool:
        return bool(self.cancel and self.cancel.cancelled)

    def emit(self, event: str, message: str, **fields: Any) -> None:
        """审计出口；回调异常被吞掉（审计失败不能改变工具语义）。"""

        if self.audit is None:
            return
        try:
            self.audit(event, message, fields)
        except Exception:  # noqa: BLE001 - 审计是旁路
            pass

    def authorize(
        self,
        tool_name: str,
        *,
        payload: dict[str, Any] | None = None,
        is_destructive: bool | None = None,
        approved: bool = False,
    ) -> PolicyDecision:
        """执行前闸门：取消 → 策略 → 审批。返回放行的决策，否则抛异常。

        ``approved=True`` 表示审批已在框架层完成（例如 Pydantic AI
        ``DeferredToolResults`` 续跑时 ``RunContext.tool_call_approved`` 为真），
        此时跳过本地的审批回调，但**策略拒绝依旧生效**。

        与 legacy 顺序的差异只有一处：审批工具在 ``policy.allowed`` 之前额外发
        ``policy.approval_required``（legacy 是先建挂起记录再阻塞等待）。非审批工具的
        事件序列与 legacy 完全一致。
        """

        if self.cancel is not None:
            self.cancel.raise_if_cancelled()

        decision = evaluate_policy(tool_name, self.policy, is_destructive=is_destructive)
        if not decision.allowed:
            self.emit(
                "policy.blocked",
                f"Tool policy blocked: {tool_name}",
                tool_name=tool_name,
                reason=decision.reason,
                risk_level=decision.spec.risk_level,
                run_id=self.run_id,
            )
            raise PolicyDenied(decision)

        if decision.requires_approval and not approved:
            request = ApprovalRequest(
                tool_name=tool_name,
                decision=decision,
                payload=dict(payload or {}),
                run_id=self.run_id,
            )
            self.emit(
                "policy.approval_required",
                f"Tool approval required: {tool_name}",
                tool_name=tool_name,
                risk_level=decision.spec.risk_level,
                run_id=self.run_id,
            )
            if self.approval_handler is None:
                raise ApprovalRequired(request)
            try:
                approved = bool(self.approval_handler(request))
            except Exception as exc:  # noqa: BLE001 - 审批层故障按拒绝处理（fail closed）
                raise PolicyDenied(
                    decision, reason=f"approval unavailable: {exc}"
                ) from exc
            if not approved:
                self.emit(
                    "policy.blocked",
                    f"Tool approval rejected: {tool_name}",
                    tool_name=tool_name,
                    reason="approval rejected",
                    risk_level=decision.spec.risk_level,
                    run_id=self.run_id,
                )
                raise PolicyDenied(decision, reason="approval rejected")

        self.emit(
            "policy.allowed",
            f"Tool policy allowed: {tool_name}",
            tool_name=tool_name,
            risk_level=decision.spec.risk_level,
            run_id=self.run_id,
        )
        return decision


def _legacy_policy_context(policy_context: Any) -> PolicyContext:
    """把 legacy ``ToolPolicyContext``（或任何同字段对象）映射成新 ``PolicyContext``。"""

    if policy_context is None:
        return PolicyContext()
    return PolicyContext(
        permissions=frozenset(getattr(policy_context, "permissions", frozenset({"*"}))),
        allowed_tools=getattr(policy_context, "allowed_tools", None),
        write_enabled=bool(getattr(policy_context, "write_enabled", True)),
        execute_enabled=bool(getattr(policy_context, "execute_enabled", True)),
    )


def context_from_legacy(
    policy_context: Any = None,
    *,
    principal: Any = None,
    run_id: str = "",
    approval_handler: ApprovalHandler | None = None,
    audit: AuditSink | None = None,
    cancel: CancelToken | None = None,
    metadata: dict[str, Any] | None = None,
    executor: ToolExecutorFn | None = None,
    pre_hooks: tuple[PreToolHook, ...] = (),
) -> RunContext:
    """从 legacy ``Principal`` / ``ToolPolicyContext`` 构造运行上下文。

    优先级：显式 ``policy_context`` > ``principal.to_tool_policy_context()`` > 默认全权限。
    ``principal`` 只需要 ``id`` 属性（duck-typing）；没有 ``to_tool_policy_context``
    时按 ``Principal`` 的语义给全权限（当前 runtime 行为：``frozenset({"*"})``）。
    """

    principal_id = ""
    if policy_context is None and principal is not None:
        principal_id = str(getattr(principal, "id", "") or "")
        to_context = getattr(principal, "to_tool_policy_context", None)
        policy_context = to_context() if callable(to_context) else None
    elif principal is not None:
        principal_id = str(getattr(principal, "id", "") or "")

    return RunContext(
        policy=_legacy_policy_context(policy_context),
        run_id=run_id,
        principal_id=principal_id,
        approval_handler=approval_handler,
        cancel=cancel,
        audit=audit,
        metadata=dict(metadata or {}),
        executor=executor,
        pre_hooks=tuple(pre_hooks),
    )
