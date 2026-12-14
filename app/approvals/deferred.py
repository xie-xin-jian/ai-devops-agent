"""被推迟的工具调用（deferred tool）结果契约（Phase 3）。

背景：legacy 用"阻塞等待"实现审批——主循环卡在 `approval_coordinator.wait()`
最多 30 分钟；P3 换成"挂起-恢复"后，工具不能真阻塞，而是先返回一个占位结果
（deferred），审批落地后由持久化层续跑并把真实结果回填给模型。本模块定义
那个占位结果与最终结果的统一文本形态，**与 legacy 的模型可见文本逐字一致**，
保证换实现后模型读到的内容不变：

* 拒绝/取消/超时：`Approval rejected or cancelled: {reason}. The command was not executed.`
  （`agent/core/tool_loop.py:338-342` 原文）；
* 通过：工具真实输出（legacy `execute_pending_action` 的 `summary`）。

`status` 用字符串而非 Enum，是为了能直接写进消息历史/DB JSON，不与框架枚举耦合。
"""

from __future__ import annotations

from dataclasses import dataclass

STATUS_COMPLETED = "completed"
STATUS_REJECTED = "rejected"
STATUS_EXPIRED = "expired"
STATUS_CANCELLED = "cancelled"

_REJECTED_TEMPLATE = (
    "Approval rejected or cancelled: {reason}. The command was not executed."
)

__all__ = [
    "STATUS_CANCELLED",
    "STATUS_COMPLETED",
    "STATUS_EXPIRED",
    "STATUS_REJECTED",
    "DeferredToolResult",
]


@dataclass(frozen=True)
class DeferredToolResult:
    """一次需要审批的工具调用的最终结果。

    ``output`` 只在 ``status == completed`` 时有意义；其余状态的文本由
    ``to_tool_result_text()`` 统一生成，避免各处拼字符串漂移。
    """

    action_id: str
    status: str
    output: str = ""
    reason: str = ""
    approved: bool = False

    def __post_init__(self) -> None:
        if self.status not in {
            STATUS_COMPLETED,
            STATUS_REJECTED,
            STATUS_EXPIRED,
            STATUS_CANCELLED,
        }:
            raise ValueError(f"unknown deferred status: {self.status!r}")

    @property
    def resolved(self) -> bool:
        return self.status == STATUS_COMPLETED

    def to_tool_result_text(self) -> str:
        """渲染成模型可见的 tool_result 文本（legacy 逐字一致）。"""

        if self.status == STATUS_COMPLETED:
            return self.output or "(no output)"
        return _REJECTED_TEMPLATE.format(reason=self.reason or "not approved")
