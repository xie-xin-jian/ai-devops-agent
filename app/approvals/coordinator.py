"""进程内审批协调器（Phase 3）。

与 legacy `agent/orchestration/approval_coordinator.py` **行为等价**（注册/裁决/
等待/超时/取消/清理），差别只在：它是应用侧的独立实现，Pydantic AI 与 legacy
两条主循环共用同一份代码，避免 P3 期间出现"两套等待语义"。持久化部分（DBOS
`@DBOS.step` 恢复）不在这里，见 `app/approvals/state.py` 与 P3 施工图。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

DEFAULT_TIMEOUT_SECONDS = 1800


@dataclass(frozen=True)
class ApprovalDecision:
    approved: bool
    actor: str = ""
    reason: str = ""


class ApprovalCoordinator:
    """A thread waiting for a decision and the API route that resolves it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiters: dict[str, dict] = {}

    # ---- 注册/查询 -----------------------------------------------------
    def register(self, action_id: str) -> None:
        with self._lock:
            self._waiters[str(action_id)] = {
                "event": threading.Event(),
                "decision": None,
            }

    def registered(self, action_id: str) -> bool:
        with self._lock:
            return str(action_id) in self._waiters

    def pending_ids(self) -> list[str]:
        with self._lock:
            return sorted(self._waiters)

    # ---- 裁决 ---------------------------------------------------------
    def resolve(
        self,
        action_id: str,
        *,
        approved: bool,
        actor: str = "",
        reason: str = "",
    ) -> bool:
        with self._lock:
            waiter = self._waiters.get(str(action_id))
            if waiter is None:
                return False
            waiter["decision"] = ApprovalDecision(
                approved=bool(approved),
                actor=str(actor or ""),
                reason=str(reason or ""),
            )
            waiter["event"].set()
            return True

    # ---- 等待 ---------------------------------------------------------
    def wait(
        self,
        action_id: str,
        *,
        cancel_event=None,
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    ) -> ApprovalDecision:
        with self._lock:
            waiter = self._waiters.get(str(action_id))
        if waiter is None:
            return ApprovalDecision(
                approved=False,
                reason="approval waiter is not registered",
            )

        deadline = time.monotonic() + max(1, int(timeout_seconds))
        while time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                return ApprovalDecision(
                    approved=False,
                    actor="user",
                    reason="cancelled",
                )
            if waiter["event"].wait(0.2):
                return waiter["decision"] or ApprovalDecision(
                    approved=False,
                    reason="approval decision missing",
                )
        return ApprovalDecision(
            approved=False,
            reason="approval timed out",
        )

    def clear(self, action_id: str) -> None:
        with self._lock:
            self._waiters.pop(str(action_id), None)


__all__ = [
    "ApprovalCoordinator",
    "ApprovalDecision",
    "DEFAULT_TIMEOUT_SECONDS",
]
