"""P3 审批地基：状态机、票据、延迟结果文本、协调器与 legacy 行为等价。"""

from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.approvals.coordinator import ApprovalCoordinator  # noqa: E402
from app.approvals.deferred import (  # noqa: E402
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_EXPIRED,
    STATUS_REJECTED,
    DeferredToolResult,
)
from app.approvals.state import (  # noqa: E402
    STATE_APPROVED,
    STATE_CANCELLED,
    STATE_CONSUMED,
    STATE_DENIED,
    STATE_EXPIRED,
    STATE_PENDING,
    ApprovalStateError,
    ApprovalTicket,
)

LEGACY_REJECTED_TEXT = (
    "Approval rejected or cancelled: {reason}. The command was not executed."
)


class TicketStateTest(unittest.TestCase):
    def ticket(self) -> ApprovalTicket:
        return ApprovalTicket(id="act_1", action_code="command.execute", risk_level="high")

    def test_happy_path_approve_consume(self) -> None:
        ticket = self.ticket()
        self.assertTrue(ticket.is_pending)
        ticket.approve(actor="alice")
        self.assertEqual(ticket.state, STATE_APPROVED)
        self.assertTrue(ticket.is_approved)
        self.assertTrue(ticket.is_resolved)
        self.assertEqual(ticket.decision.actor, "alice")
        ticket.consume("done")
        self.assertEqual(ticket.state, STATE_CONSUMED)
        self.assertTrue(ticket.is_terminal)
        self.assertEqual(ticket.deferred_result().status, STATUS_COMPLETED)
        self.assertEqual(ticket.deferred_result().to_tool_result_text(), "done")

    def test_deny_cancel_expire_are_terminal(self) -> None:
        for event, expected in (
            ("deny", STATE_DENIED),
            ("cancel", STATE_CANCELLED),
            ("expire", STATE_EXPIRED),
        ):
            ticket = self.ticket()
            getattr(ticket, event)(reason="r")
            self.assertEqual(ticket.state, expected)
            self.assertTrue(ticket.is_terminal)
            with self.assertRaises(ApprovalStateError):
                ticket.approve(actor="late")
            self.assertFalse(ticket.deferred_result().approved)

    def test_illegal_transitions(self) -> None:
        ticket = self.ticket()
        with self.assertRaises(ApprovalStateError):
            ticket.consume("x")  # pending 不能 consume
        ticket.approve()
        with self.assertRaises(ApprovalStateError):
            ticket.approve()  # 不能重复 approve
        with self.assertRaises(ApprovalStateError):
            ticket.deny()  # approved 不能再 deny
        ticket.consume("x")
        with self.assertRaises(ApprovalStateError):
            ticket.consume("x")  # 只能 consume 一次

    def test_unknown_state_and_missing_id_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ApprovalTicket(id="")
        with self.assertRaises(ValueError):
            ApprovalTicket(id="a", state="weird")

    def test_ticket_dict_round_trip(self) -> None:
        ticket = self.ticket()
        ticket.approve(actor="bob", reason="ok")
        ticket.consume("result")
        restored = ApprovalTicket.from_dict(ticket.to_dict())
        self.assertEqual(restored.to_dict(), ticket.to_dict())

    def test_from_request(self) -> None:
        class Request:
            action_id = "act_9"
            action_code = "file.write"
            risk_level = "medium"
            summary = "write /etc/x"

        ticket = ApprovalTicket.from_request(Request(), ttl_seconds=60, created_at=100.0)
        self.assertEqual(ticket.id, "act_9")
        self.assertEqual(ticket.expires_at, 160.0)
        self.assertEqual(ticket.metadata, {})


class DeferredResultTest(unittest.TestCase):
    def test_rejected_text_matches_legacy(self) -> None:
        for status in (STATUS_REJECTED, STATUS_CANCELLED, STATUS_EXPIRED):
            result = DeferredToolResult("a", status=status, reason="denied by policy")
            self.assertEqual(
                result.to_tool_result_text(),
                LEGACY_REJECTED_TEXT.format(reason="denied by policy"),
            )
        self.assertEqual(
            DeferredToolResult("a", STATUS_REJECTED, reason="").to_tool_result_text(),
            LEGACY_REJECTED_TEXT.format(reason="not approved"),
        )

    def test_completed_text(self) -> None:
        self.assertEqual(
            DeferredToolResult("a", STATUS_COMPLETED, output="ok").to_tool_result_text(),
            "ok",
        )
        self.assertEqual(
            DeferredToolResult("a", STATUS_COMPLETED).to_tool_result_text(),
            "(no output)",
        )

    def test_unknown_status_rejected(self) -> None:
        with self.assertRaises(ValueError):
            DeferredToolResult("a", "maybe")


class CoordinatorParityTest(unittest.TestCase):
    def test_parity_with_legacy(self) -> None:
        from agent.orchestration.approval_coordinator import (
            ApprovalCoordinator as LegacyCoordinator,
        )

        ours = ApprovalCoordinator()
        legacy = LegacyCoordinator()
        for coordinator in (ours, legacy):
            coordinator.register("act_1")
            self.assertTrue(coordinator.resolve("act_1", approved=True, actor="alice"))
            # legacy 不弹 waiter，重复 resolve 仍返回 True —— 行为保持一致
            self.assertTrue(coordinator.resolve("act_1", approved=True, actor="alice"))

        ours_decision = ours.wait("act_1", timeout_seconds=1)
        legacy_decision = legacy.wait("act_1", timeout_seconds=1)
        self.assertEqual(
            (ours_decision.approved, ours_decision.actor, ours_decision.reason),
            (legacy_decision.approved, legacy_decision.actor, legacy_decision.reason),
        )

        # 未注册
        self.assertEqual(
            ours.wait("nope", timeout_seconds=1).reason,
            legacy.wait("nope", timeout_seconds=1).reason,
        )

    def test_cancel_and_timeout_parity(self) -> None:
        from agent.orchestration.approval_coordinator import (
            ApprovalCoordinator as LegacyCoordinator,
        )

        ours, legacy = ApprovalCoordinator(), LegacyCoordinator()
        for coordinator in (ours, legacy):
            coordinator.register("act_c")
            coordinator.register("act_t")
        cancel = threading.Event()
        cancel.set()
        self.assertEqual(
            (ours.wait("act_c", cancel_event=cancel, timeout_seconds=1).reason),
            (legacy.wait("act_c", cancel_event=cancel, timeout_seconds=1).reason),
        )
        ours_decision = ours.wait("act_t", timeout_seconds=1)
        legacy_decision = legacy.wait("act_t", timeout_seconds=1)
        self.assertEqual(ours_decision.reason, legacy_decision.reason)
        self.assertFalse(ours_decision.approved)

    def test_resolve_unblocks_waiter(self) -> None:
        coordinator = ApprovalCoordinator()
        coordinator.register("act_w")
        threading.Thread(
            target=lambda: (time.sleep(0.05), coordinator.resolve("act_w", approved=True, actor="u")),
            daemon=True,
        ).start()
        decision = coordinator.wait("act_w", timeout_seconds=5)
        self.assertTrue(decision.approved)
        self.assertEqual(decision.actor, "u")


if __name__ == "__main__":
    unittest.main()
