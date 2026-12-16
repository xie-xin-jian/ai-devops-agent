"""P3：Pydantic AI 挂起-恢复 ↔ 持久化审批票据的桥。

工作流（与 Pydantic AI deferred tools 对齐）::

    模型调用需审批工具
        → 工具抛 ``ApprovalRequired``
        → Agent 返回 ``DeferredToolRequests.approvals``
        → ``ApprovalBridge.register()`` 写入 ``ApprovalStore``（id = tool_call_id）
        → 审批人 ``store.approve()`` / ``store.deny()``（可跨进程、可重启）
        → ``ApprovalBridge.resume_results()`` 生成 ``DeferredToolResults``
            * APPROVED        → ``ToolApproved()``：框架重新调用工具（此时
                                ``RunContext.tool_call_approved`` 为真，registry 放行执行）
            * CONSUMED        → 已执行过，直接把 ``ticket.result`` 作为已完成的工具结果，**不再执行**
            * DENIED/EXPIRED/CANCELLED → ``ToolDenied(message=legacy 文案)``
        → 执行成功后再 ``bridge.consume(call_id, output)`` 落库（防重复执行的最后一道闸）
    仍有 PENDING 的票据 → ``ApprovalPendingError``（不能恢复，也不能让模型看到半成品）

这一层只做“契约映射”，状态机与持久化全部复用 ``state.py`` / ``store.py``。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from pydantic_ai import DeferredToolRequests, DeferredToolResults
from pydantic_ai.tools import ToolApproved, ToolDenied

from app.approvals.state import (
    STATE_APPROVED,
    STATE_CONSUMED,
    ApprovalTicket,
)
from app.approvals.store import ApprovalStore

__all__ = [
    "ApprovalBridge",
    "ApprovalPendingError",
    "ticket_summary",
]


class ApprovalPendingError(RuntimeError):
    """还有审批未裁决，不能恢复 Agent run。"""

    def __init__(self, pending_ids: list[str]) -> None:
        self.pending_ids = list(pending_ids)
        super().__init__(
            "approval still pending for tool call(s): " + ", ".join(self.pending_ids)
        )


def ticket_summary(call: Any, metadata: Mapping[str, Any] | None = None) -> str:
    """人类可读的审批摘要（写入票据 summary，供前端/通知展示）。"""

    args = getattr(call, "args", None)
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except (TypeError, ValueError):
            args = {}
    text = json.dumps(args or {}, ensure_ascii=False, sort_keys=True, default=str)
    if len(text) > 240:
        text = text[:237] + "..."
    risk = str((metadata or {}).get("risk_level") or "")
    return f"{getattr(call, 'tool_name', '')}: {text}" + (f" [{risk}]" if risk else "")


@dataclass
class ApprovalBridge:
    """``DeferredToolRequests`` 与 ``ApprovalStore`` 之间的双向映射。"""

    store: ApprovalStore
    ttl_seconds: float = 0.0
    now: Callable[[], float] = time.time

    # ---- 注册 ---------------------------------------------------------
    def register(
        self,
        deferred: DeferredToolRequests,
        *,
        run_id: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> list[ApprovalTicket]:
        """为每个待审批工具调用建一张持久化票据；已存在的返回已有票据（幂等）。"""

        tickets: list[ApprovalTicket] = []
        created_at = float(self.now())
        for call in deferred.approvals:
            existing = self.store.get(call.tool_call_id)
            if existing is not None:
                tickets.append(existing)
                continue
            call_meta = dict(deferred.metadata.get(call.tool_call_id) or {})
            args = call.args if isinstance(call.args, dict) else {}
            ticket_meta: dict[str, Any] = {
                "tool_call_id": call.tool_call_id,
                "tool_name": call.tool_name,
                "arguments": dict(args),
                "run_id": str(call_meta.get("run_id") or run_id or ""),
                "extra": dict(metadata or {}),
            }
            ticket = ApprovalTicket(
                id=call.tool_call_id,
                action_code=call.tool_name,
                risk_level=str(call_meta.get("risk_level") or ""),
                summary=ticket_summary(call, call_meta),
                created_at=created_at,
                expires_at=created_at + float(self.ttl_seconds) if self.ttl_seconds else 0.0,
                metadata=ticket_meta,
            )
            tickets.append(self.store.create(ticket))
        return tickets

    def tickets(self, deferred: DeferredToolRequests) -> list[ApprovalTicket]:
        """按 ``deferred.approvals`` 顺序返回已存在的票据（缺失跳过）。"""

        result: list[ApprovalTicket] = []
        for call in deferred.approvals:
            ticket = self.store.get(call.tool_call_id)
            if ticket is not None:
                result.append(ticket)
        return result

    def pending_ids(self, deferred: DeferredToolRequests) -> list[str]:
        return [t.id for t in self.tickets(deferred) if t.is_pending]

    # ---- 恢复 ---------------------------------------------------------
    def resume_results(self, deferred: DeferredToolRequests) -> DeferredToolResults:
        """把票据状态翻译成 ``DeferredToolResults``；仍有 PENDING 时拒绝恢复。"""

        pending: list[str] = []
        approvals: dict[str, Any] = {}
        calls: dict[str, Any] = {}
        for call in deferred.approvals:
            ticket = self.store.get(call.tool_call_id)
            if ticket is None:
                raise KeyError(
                    f"no approval ticket for tool call {call.tool_call_id!r}"
                )
            if ticket.is_pending:
                pending.append(call.tool_call_id)
                continue
            if ticket.state == STATE_APPROVED:
                approvals[call.tool_call_id] = ToolApproved()
            elif ticket.state == STATE_CONSUMED:
                # 注意：pydantic-ai 会把 ``calls`` 里的非结果类型值包成 ToolReturn；
                # 传 ToolReturnPart 会被再包一层（content 变成另一个 part）。这里
                # 直接传字符串，框架生成规范的单层 ToolReturnPart。
                calls[call.tool_call_id] = ticket.result or ""
            else:  # denied / expired / cancelled
                approvals[call.tool_call_id] = ToolDenied(
                    message=ticket.deferred_result().to_tool_result_text()
                )
        if pending:
            raise ApprovalPendingError(pending)
        return DeferredToolResults(calls=calls, approvals=approvals)

    # ---- 执行后落库 ---------------------------------------------------
    def consume(self, ticket_id: str, output: str) -> ApprovalTicket:
        """记录工具**已执行**的输出（只有 APPROVED 票据可 consume 一次）。"""

        self.store.consume(ticket_id, str(output))
        ticket = self.store.require(ticket_id)
        return ticket

    def consume_outputs(self, outputs: Mapping[str, str]) -> list[ApprovalTicket]:
        return [self.consume(ticket_id, output) for ticket_id, output in outputs.items()]

    def result_text(self, ticket_id: str) -> str:
        """票据对应的模型可见文本（完成输出或 legacy 拒绝文案）。"""

        return self.store.require(ticket_id).deferred_result().to_tool_result_text()
