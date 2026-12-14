"""审批票据与状态机（Phase 3，框架无关）。

legacy 的审批是"阻塞等待 + 内存 waiter"（`agent/orchestration/approval_coordinator.py`），
状态只活在 `pending_actions` 的一条记录里，进程重启就丢。P3 改成持久化票据后，
每次工具审批都有明确的生命周期，DBOS 的 step 恢复时按状态决定是"直接取结果"还是
"继续等待"：

    PENDING ── approve ──► APPROVED ── consume ──► CONSUMED（终态）
       │  │  │
       │  │  └─ expire ──► EXPIRED（终态）
       │  └─ cancel ─────► CANCELLED（终态）
       └─ deny ──────────► DENIED（终态）

规则刻意很少：终态不可再变；只有 APPROVED 可以 consume 一次（防重复执行）。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Mapping

from app.approvals.deferred import (
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_EXPIRED,
    STATUS_REJECTED,
    DeferredToolResult,
)

STATE_PENDING = "pending"
STATE_APPROVED = "approved"
STATE_DENIED = "denied"
STATE_EXPIRED = "expired"
STATE_CANCELLED = "cancelled"
STATE_CONSUMED = "consumed"

STATES = frozenset(
    {
        STATE_PENDING,
        STATE_APPROVED,
        STATE_DENIED,
        STATE_EXPIRED,
        STATE_CANCELLED,
        STATE_CONSUMED,
    }
)
TERMINAL_STATES = frozenset(
    {STATE_DENIED, STATE_EXPIRED, STATE_CANCELLED, STATE_CONSUMED}
)

EVENT_APPROVE = "approve"
EVENT_DENY = "deny"
EVENT_CANCEL = "cancel"
EVENT_EXPIRE = "expire"
EVENT_CONSUME = "consume"

# (当前状态, 事件) -> 下一状态；表里没有的组合一律非法。
TRANSITIONS: dict[tuple[str, str], str] = {
    (STATE_PENDING, EVENT_APPROVE): STATE_APPROVED,
    (STATE_PENDING, EVENT_DENY): STATE_DENIED,
    (STATE_PENDING, EVENT_CANCEL): STATE_CANCELLED,
    (STATE_PENDING, EVENT_EXPIRE): STATE_EXPIRED,
    (STATE_APPROVED, EVENT_CONSUME): STATE_CONSUMED,
}

EVENT_STATES = {
    EVENT_APPROVE: STATE_APPROVED,
    EVENT_DENY: STATE_DENIED,
    EVENT_CANCEL: STATE_CANCELLED,
    EVENT_EXPIRE: STATE_EXPIRED,
    EVENT_CONSUME: STATE_CONSUMED,
}


class ApprovalStateError(ValueError):
    """非法状态迁移（例如对已拒绝的票据再 approve）。"""


@dataclass(frozen=True)
class ApprovalDecision:
    """一次审批的最终裁决（与 legacy `ApprovalDecision` 同字段）。"""

    approved: bool
    actor: str = ""
    reason: str = ""
    decided_at: float = 0.0


@dataclass
class ApprovalTicket:
    """一次待审批动作的持久化视图。"""

    id: str
    action_code: str = ""
    risk_level: str = ""
    summary: str = ""
    state: str = STATE_PENDING
    decision: ApprovalDecision | None = None
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    consumed_at: float = 0.0
    result: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not str(self.id or "").strip():
            raise ValueError("approval ticket id is required")
        if self.state not in STATES:
            raise ValueError(f"unknown approval state: {self.state!r}")

    # ---- 构造 ---------------------------------------------------------
    @classmethod
    def from_request(
        cls,
        request,
        *,
        ticket_id: str = "",
        created_at: float | None = None,
        ttl_seconds: float = 0.0,
        metadata: Mapping[str, Any] | None = None,
    ) -> "ApprovalTicket":
        """从 `app.tools.run_context.ApprovalRequest`（或同形对象）建票据。"""

        now = time.time() if created_at is None else float(created_at)
        request_id = str(ticket_id or getattr(request, "action_id", "") or "").strip()
        if not request_id:
            raise ValueError("approval ticket id is required")
        expires_at = now + float(ttl_seconds) if ttl_seconds else 0.0
        return cls(
            id=request_id,
            action_code=str(getattr(request, "action_code", "") or ""),
            risk_level=str(getattr(request, "risk_level", "") or ""),
            summary=str(getattr(request, "summary", "") or ""),
            created_at=now,
            expires_at=expires_at,
            metadata=dict(metadata or {}),
        )

    # ---- 状态查询 -----------------------------------------------------
    @property
    def is_pending(self) -> bool:
        return self.state == STATE_PENDING

    @property
    def is_approved(self) -> bool:
        return self.state == STATE_APPROVED

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    @property
    def is_resolved(self) -> bool:
        return self.is_terminal or self.state == STATE_APPROVED

    # ---- 迁移 ---------------------------------------------------------
    def transition(self, event: str, *, actor: str = "", reason: str = "") -> str:
        """执行一次迁移并返回新状态；非法迁移抛 `ApprovalStateError`。"""

        event = str(event or "").strip().lower()
        next_state = TRANSITIONS.get((self.state, event))
        if next_state is None:
            raise ApprovalStateError(
                f"cannot {event or '?'} approval {self.id!r} in state {self.state!r}"
            )
        self.state = next_state
        if event == EVENT_APPROVE:
            self.decision = ApprovalDecision(
                approved=True,
                actor=str(actor or ""),
                reason=str(reason or ""),
                decided_at=time.time(),
            )
        elif event in {EVENT_DENY, EVENT_CANCEL, EVENT_EXPIRE}:
            self.decision = ApprovalDecision(
                approved=False,
                actor=str(actor or ""),
                reason=str(reason or ""),
                decided_at=time.time(),
            )
        elif event == EVENT_CONSUME:
            self.consumed_at = time.time()
        return next_state

    def approve(self, *, actor: str = "", reason: str = "") -> str:
        return self.transition(EVENT_APPROVE, actor=actor, reason=reason)

    def deny(self, *, actor: str = "", reason: str = "") -> str:
        return self.transition(EVENT_DENY, actor=actor, reason=reason)

    def cancel(self, *, actor: str = "", reason: str = "cancelled") -> str:
        return self.transition(EVENT_CANCEL, actor=actor, reason=reason)

    def expire(self, *, actor: str = "system", reason: str = "approval timed out") -> str:
        return self.transition(EVENT_EXPIRE, actor=actor, reason=reason)

    def consume(self, result: str) -> str:
        next_state = self.transition(EVENT_CONSUME)
        self.result = str(result or "")
        return next_state

    # ---- 视图 ---------------------------------------------------------
    def deferred_result(self) -> DeferredToolResult:
        """把票据状态映射成"工具结果"（拒绝/取消/超时文本与 legacy 一致）。"""

        if self.state == STATE_CONSUMED:
            return DeferredToolResult(
                action_id=self.id,
                status=STATUS_COMPLETED,
                output=self.result,
                approved=True,
                reason=str((self.decision.reason if self.decision else "") or ""),
            )
        if self.state == STATE_APPROVED:
            return DeferredToolResult(
                action_id=self.id,
                status=STATUS_COMPLETED,
                output=self.result,
                approved=True,
                reason=str((self.decision.reason if self.decision else "") or ""),
            )
        status = {
            STATE_DENIED: STATUS_REJECTED,
            STATE_EXPIRED: STATUS_EXPIRED,
            STATE_CANCELLED: STATUS_CANCELLED,
        }.get(self.state, STATUS_REJECTED)
        return DeferredToolResult(
            action_id=self.id,
            status=status,
            approved=False,
            reason=str((self.decision.reason if self.decision else "") or ""),
        )

    def to_dict(self) -> dict[str, Any]:
        decision = None
        if self.decision is not None:
            decision = {
                "approved": self.decision.approved,
                "actor": self.decision.actor,
                "reason": self.decision.reason,
                "decided_at": self.decision.decided_at,
            }
        return {
            "id": self.id,
            "action_code": self.action_code,
            "risk_level": self.risk_level,
            "summary": self.summary,
            "state": self.state,
            "decision": decision,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "consumed_at": self.consumed_at,
            "result": self.result,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ApprovalTicket":
        raw_decision = data.get("decision")
        decision = None
        if isinstance(raw_decision, Mapping):
            decision = ApprovalDecision(
                approved=bool(raw_decision.get("approved")),
                actor=str(raw_decision.get("actor") or ""),
                reason=str(raw_decision.get("reason") or ""),
                decided_at=float(raw_decision.get("decided_at") or 0.0),
            )
        return cls(
            id=str(data.get("id") or ""),
            action_code=str(data.get("action_code") or ""),
            risk_level=str(data.get("risk_level") or ""),
            summary=str(data.get("summary") or ""),
            state=str(data.get("state") or STATE_PENDING),
            decision=decision,
            created_at=float(data.get("created_at") or 0.0),
            expires_at=float(data.get("expires_at") or 0.0),
            consumed_at=float(data.get("consumed_at") or 0.0),
            result=str(data.get("result") or ""),
            metadata=dict(data.get("metadata") or {}),
        )


__all__ = [
    "ApprovalDecision",
    "ApprovalStateError",
    "ApprovalTicket",
    "EVENT_APPROVE",
    "EVENT_CANCEL",
    "EVENT_CONSUME",
    "EVENT_DENY",
    "EVENT_EXPIRE",
    "EVENT_STATES",
    "STATE_APPROVED",
    "STATE_CANCELLED",
    "STATE_CONSUMED",
    "STATE_DENIED",
    "STATE_EXPIRED",
    "STATE_PENDING",
    "STATES",
    "TERMINAL_STATES",
    "TRANSITIONS",
]
