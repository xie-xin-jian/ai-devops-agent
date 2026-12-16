"""审批票据持久化存储 + CAS 状态迁移 + 跨进程等待（Phase 3 4c/4d）。

与 `app/approvals/state.py`（纯内存状态机）的关系：

- `ApprovalTicket` 仍是唯一的状态机实现，本模块只负责把票据写进
  `approval_tickets` 表，并用 **比较并交换（CAS）** 更新状态：
  `UPDATE ... WHERE id = ? AND state = <读到的旧状态>`，影响行数为 0 就重读重试。
  两个进程同时 approve 同一张票据时只有一个能成功，另一个拿到
  `ApprovalStateError`；并发 consume 同理只有一次生效。
- `PersistentApprovalCoordinator` 是 `ApprovalCoordinator` 的持久化版本：裁决写入
  数据库，等待方轮询数据库状态，因此"进程 A 等待、进程 B（或另一个实例）裁决"
  可以成立，重启后票据与裁决结果都不丢。

SQLAlchemy 与驱动都是延迟导入的，导入本模块不需要数据库依赖。
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Iterator, Mapping

from app.approvals.state import (
    EVENT_APPROVE,
    EVENT_CANCEL,
    EVENT_CONSUME,
    EVENT_DENY,
    EVENT_EXPIRE,
    STATE_APPROVED,
    STATE_CANCELLED,
    STATE_CONSUMED,
    STATE_DENIED,
    STATE_EXPIRED,
    STATE_PENDING,
    ApprovalDecision,
    ApprovalStateError,
    ApprovalTicket,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from app.approvals.state import ApprovalDecision as TicketDecision

TABLE_NAME = "approval_tickets"
DEFAULT_POLL_INTERVAL = 0.2
DEFAULT_WAIT_TIMEOUT = 1800.0


class ApprovalNotFound(KeyError):
    """票据不存在。"""


class ApprovalConflict(RuntimeError):
    """CAS 重试耗尽：同一张票据被高频并发修改。"""


def _sa() -> Any:
    try:
        import sqlalchemy
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise RuntimeError(
            "SQLAlchemy is required for the approval store; install the 'db' extras"
        ) from exc
    return sqlalchemy


def _table_definition(table_name: str) -> Any:
    sa = _sa()
    meta = sa.MetaData()
    return sa.Table(
        table_name,
        meta,
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("action_code", sa.String(200), nullable=False, default=""),
        sa.Column("risk_level", sa.String(64), nullable=False, default=""),
        sa.Column("summary", sa.Text, nullable=False, default=""),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("decision", sa.JSON, nullable=True),
        sa.Column("created_at", sa.Float, nullable=False, default=0.0),
        sa.Column("expires_at", sa.Float, nullable=False, default=0.0),
        sa.Column("consumed_at", sa.Float, nullable=False, default=0.0),
        sa.Column("result", sa.Text, nullable=False, default=""),
        sa.Column("metadata", sa.JSON, nullable=False),
    )


def _decision_to_json(decision: "TicketDecision | None") -> Mapping[str, Any] | None:
    if decision is None:
        return None
    return {
        "approved": bool(decision.approved),
        "actor": str(decision.actor or ""),
        "reason": str(decision.reason or ""),
        "decided_at": float(decision.decided_at or 0.0),
    }


def _row_to_ticket(row: Mapping[str, Any]) -> ApprovalTicket:
    return ApprovalTicket.from_dict(
        {
            "id": row["id"],
            "action_code": row["action_code"] or "",
            "risk_level": row["risk_level"] or "",
            "summary": row["summary"] or "",
            "state": row["state"],
            "decision": row["decision"],
            "created_at": row["created_at"] or 0.0,
            "expires_at": row["expires_at"] or 0.0,
            "consumed_at": row["consumed_at"] or 0.0,
            "result": row["result"] or "",
            "metadata": dict(row["metadata"] or {}),
        }
    )


class ApprovalStore:
    """`approval_tickets` 表的读写与 CAS 迁移；同步 SQLAlchemy Engine/Connection 均可。"""

    def __init__(self, bind: Any, *, table_name: str = TABLE_NAME) -> None:
        self._bind = bind
        self._table_name = table_name
        self._table_obj: Any = None

    # ---- 构造 ---------------------------------------------------------
    @classmethod
    def from_url(cls, url: str, **engine_kwargs: Any) -> "ApprovalStore":
        sa = _sa()
        kwargs: dict[str, Any] = {"pool_pre_ping": True}
        if str(url).startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
        kwargs.update(engine_kwargs)
        return cls(sa.create_engine(url, **kwargs))

    def dispose(self) -> None:
        dispose = getattr(self._bind, "dispose", None)
        if dispose is not None:
            dispose()

    # ---- 表 -----------------------------------------------------------
    def table(self) -> Any:
        if self._table_obj is None:
            self._table_obj = _table_definition(self._table_name)
        return self._table_obj

    def ensure_schema(self) -> None:
        with self._write() as conn:
            self.table().create(bind=conn, checkfirst=True)

    @contextmanager
    def _read(self) -> Iterator[Any]:
        connect = getattr(self._bind, "connect", None)
        if connect is None:
            yield self._bind
            return
        with connect() as conn:
            yield conn

    @contextmanager
    def _write(self) -> Iterator[Any]:
        begin = getattr(self._bind, "begin", None)
        if begin is None:  # 已处于事务中的 Connection：由外层提交
            yield self._bind
            return
        with begin() as conn:
            yield conn

    # ---- 写入 ---------------------------------------------------------
    def create(self, ticket: ApprovalTicket) -> ApprovalTicket:
        row = {
            "id": ticket.id,
            "action_code": ticket.action_code,
            "risk_level": ticket.risk_level,
            "summary": ticket.summary,
            "state": ticket.state,
            "decision": _decision_to_json(ticket.decision),
            "created_at": float(ticket.created_at),
            "expires_at": float(ticket.expires_at),
            "consumed_at": float(ticket.consumed_at),
            "result": ticket.result,
            "metadata": dict(ticket.metadata),
        }
        with self._write() as conn:
            conn.execute(self.table().insert().values(**row))
        return ticket

    # ---- 读取 ---------------------------------------------------------
    def get(self, ticket_id: str) -> ApprovalTicket | None:
        table = self.table()
        with self._read() as conn:
            row = (
                conn.execute(table.select().where(table.c.id == str(ticket_id)))
                .mappings()
                .first()
            )
        return _row_to_ticket(row) if row is not None else None

    def require(self, ticket_id: str) -> ApprovalTicket:
        ticket = self.get(ticket_id)
        if ticket is None:
            raise ApprovalNotFound(str(ticket_id))
        return ticket

    def list_by_state(self, state: str) -> list[ApprovalTicket]:
        table = self.table()
        with self._read() as conn:
            rows = (
                conn.execute(
                    table.select()
                    .where(table.c.state == str(state))
                    .order_by(table.c.created_at, table.c.id)
                )
                .mappings()
                .all()
            )
        return [_row_to_ticket(row) for row in rows]

    def list_pending(self) -> list[ApprovalTicket]:
        return self.list_by_state(STATE_PENDING)

    # ---- CAS 迁移 -----------------------------------------------------
    def transition(
        self,
        ticket_id: str,
        event: str,
        *,
        actor: str = "",
        reason: str = "",
        result: str | None = None,
        max_attempts: int = 8,
    ) -> ApprovalTicket:
        """按状态机执行一次迁移；旧状态被并发改动时重读重试。

        非法迁移抛 `ApprovalStateError`（与内存状态机一致）；票据不存在抛
        `ApprovalNotFound`；连续 `max_attempts` 次 CAS 失败抛 `ApprovalConflict`。
        """

        table = self.table()
        for _ in range(max(1, int(max_attempts))):
            ticket = self.require(ticket_id)
            expected = ticket.state
            ticket.transition(event, actor=actor, reason=reason)
            if result is not None:
                ticket.result = str(result)
            values = {
                "action_code": ticket.action_code,
                "risk_level": ticket.risk_level,
                "summary": ticket.summary,
                "state": ticket.state,
                "decision": _decision_to_json(ticket.decision),
                "expires_at": float(ticket.expires_at),
                "consumed_at": float(ticket.consumed_at),
                "result": ticket.result,
                "metadata": dict(ticket.metadata),
            }
            with self._write() as conn:
                updated = conn.execute(
                    table.update()
                    .where(table.c.id == ticket.id, table.c.state == expected)
                    .values(**values)
                )
            if getattr(updated, "rowcount", 0) == 1:
                return ticket
        raise ApprovalConflict(
            f"could not apply {event!r} to approval {ticket_id!r} after "
            f"{max_attempts} CAS attempts"
        )

    def approve(self, ticket_id: str, *, actor: str = "", reason: str = "") -> ApprovalTicket:
        return self.transition(ticket_id, EVENT_APPROVE, actor=actor, reason=reason)

    def deny(self, ticket_id: str, *, actor: str = "", reason: str = "") -> ApprovalTicket:
        return self.transition(ticket_id, EVENT_DENY, actor=actor, reason=reason)

    def cancel(
        self, ticket_id: str, *, actor: str = "", reason: str = "cancelled"
    ) -> ApprovalTicket:
        return self.transition(ticket_id, EVENT_CANCEL, actor=actor, reason=reason)

    def expire(
        self, ticket_id: str, *, actor: str = "system", reason: str = "approval timed out"
    ) -> ApprovalTicket:
        return self.transition(ticket_id, EVENT_EXPIRE, actor=actor, reason=reason)

    def consume(self, ticket_id: str, result: str) -> ApprovalTicket:
        return self.transition(ticket_id, EVENT_CONSUME, result=result)

    def expire_due(self, *, now: float | None = None) -> list[ApprovalTicket]:
        """把 `expires_at > 0 且 <= now` 的 pending 票据迁移为 expired。"""

        moment = time.time() if now is None else float(now)
        expired: list[ApprovalTicket] = []
        for ticket in self.list_pending():
            if ticket.expires_at and ticket.expires_at <= moment:
                try:
                    expired.append(
                        self.transition(ticket.id, EVENT_EXPIRE, actor="system", reason="approval timed out")
                    )
                except ApprovalStateError:
                    continue  # 被并发裁决，维持现状
        return expired


class PersistentApprovalCoordinator:
    """`ApprovalCoordinator` 的持久化版本：裁决写 DB，等待方轮询 DB。"""

    def __init__(
        self,
        store: ApprovalStore,
        *,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        timeout_seconds: float = DEFAULT_WAIT_TIMEOUT,
    ) -> None:
        self.store = store
        self.poll_interval = max(0.01, float(poll_interval))
        self.timeout_seconds = float(timeout_seconds)

    # ---- 注册/查询 -----------------------------------------------------
    def register(self, ticket: ApprovalTicket) -> ApprovalTicket:
        return self.store.create(ticket)

    def registered(self, ticket_id: str) -> bool:
        return self.store.get(ticket_id) is not None

    def pending_ids(self) -> list[str]:
        return sorted(ticket.id for ticket in self.store.list_pending())

    # ---- 裁决 ---------------------------------------------------------
    def resolve(
        self,
        ticket_id: str,
        *,
        approved: bool,
        actor: str = "",
        reason: str = "",
    ) -> bool:
        event = EVENT_APPROVE if approved else EVENT_DENY
        try:
            self.store.transition(ticket_id, event, actor=actor, reason=reason)
        except (ApprovalNotFound, ApprovalStateError):
            return False
        return True

    # ---- 等待 ---------------------------------------------------------
    def wait(
        self,
        ticket_id: str,
        *,
        cancel_event=None,
        timeout_seconds: float | None = None,
        poll_interval: float | None = None,
    ) -> ApprovalDecision:
        ticket = self.store.get(ticket_id)
        if ticket is None:
            return ApprovalDecision(approved=False, reason="approval waiter is not registered")
        deadline = time.monotonic() + max(
            0.05,
            float(self.timeout_seconds if timeout_seconds is None else timeout_seconds),
        )
        interval = self.poll_interval if poll_interval is None else max(0.01, float(poll_interval))
        while time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                return ApprovalDecision(approved=False, actor="user", reason="cancelled")
            if ticket.state == STATE_PENDING:
                time.sleep(interval)
                ticket = self.store.require(ticket_id)
                continue
            if ticket.state == STATE_APPROVED:
                return _decision_of(ticket, approved=True)
            if ticket.state == STATE_CONSUMED:
                return _decision_of(ticket, approved=True)
            if ticket.state in {STATE_DENIED, STATE_CANCELLED, STATE_EXPIRED}:
                return _decision_of(ticket, approved=False)
            break
        deadline_miss = ApprovalDecision(approved=False, reason="approval timed out")
        try:
            self.store.expire(ticket_id)
        except (ApprovalNotFound, ApprovalStateError):
            pass
        return deadline_miss


def _decision_of(ticket: ApprovalTicket, *, approved: bool) -> ApprovalDecision:
    decision = ticket.decision
    return ApprovalDecision(
        approved=approved,
        actor=str(decision.actor if decision else ""),
        reason=str(decision.reason if decision else ""),
        decided_at=float(decision.decided_at if decision else 0.0),
    )


__all__ = [
    "ApprovalConflict",
    "ApprovalNotFound",
    "ApprovalStore",
    "DEFAULT_POLL_INTERVAL",
    "DEFAULT_WAIT_TIMEOUT",
    "PersistentApprovalCoordinator",
    "TABLE_NAME",
]
