"""P3 4c/4d：审批票据持久化 + CAS 并发 + 跨实例等待（SQLite 文件库）。"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from app.approvals.coordinator import ApprovalCoordinator
from app.approvals.state import (
    STATE_APPROVED,
    STATE_CONSUMED,
    STATE_DENIED,
    STATE_EXPIRED,
    STATE_PENDING,
    ApprovalStateError,
    ApprovalTicket,
)
from app.approvals.store import (
    ApprovalNotFound,
    ApprovalStore,
    PersistentApprovalCoordinator,
)


def _url(tmp_path) -> str:
    return "sqlite:///" + (tmp_path / "approvals.db").as_posix()


def _ticket(ticket_id: str = "t1", **kwargs) -> ApprovalTicket:
    return ApprovalTicket(
        id=ticket_id,
        action_code="file.write",
        risk_level="high",
        summary="write file",
        metadata=kwargs.pop("metadata", {"run_id": "run-1"}),
        **kwargs,
    )


def _store(tmp_path) -> ApprovalStore:
    store = ApprovalStore.from_url(_url(tmp_path))
    store.ensure_schema()
    return store


def test_create_get_roundtrip_and_pending_list(tmp_path):
    store = _store(tmp_path)
    try:
        store.create(_ticket("t1"))
        store.create(_ticket("t2", expires_at=time.time() + 60))
        loaded = store.require("t1")
        assert loaded.id == "t1"
        assert loaded.action_code == "file.write"
        assert loaded.risk_level == "high"
        assert loaded.state == STATE_PENDING
        assert loaded.metadata == {"run_id": "run-1"}
        assert [t.id for t in store.list_pending()] == ["t1", "t2"]
        with pytest.raises(ApprovalNotFound):
            store.require("missing")
    finally:
        store.dispose()


def test_approve_then_consume_and_illegal_moves(tmp_path):
    store = _store(tmp_path)
    try:
        store.create(_ticket("t1"))
        with pytest.raises(ApprovalStateError):
            store.consume("t1", "too early")
        approved = store.approve("t1", actor="alice", reason="looks fine")
        assert approved.state == STATE_APPROVED
        assert approved.decision is not None
        assert approved.decision.approved is True
        assert approved.decision.actor == "alice"
        assert approved.decision.decided_at > 0
        with pytest.raises(ApprovalStateError):
            store.deny("t1", actor="bob")
        consumed = store.consume("t1", "result body")
        assert consumed.state == STATE_CONSUMED
        assert consumed.result == "result body"
        assert consumed.consumed_at > 0
        assert store.require("t1").state == STATE_CONSUMED
        # 终态不可再变
        with pytest.raises(ApprovalStateError):
            store.approve("t1")
    finally:
        store.dispose()


def test_concurrent_approve_and_deny_exactly_one_wins(tmp_path):
    store = _store(tmp_path)
    try:
        store.create(_ticket("t1"))
        barrier = threading.Barrier(8)
        outcomes: list[bool] = []
        lock = threading.Lock()

        def worker(index: int) -> None:
            barrier.wait()
            try:
                store.transition(
                    "t1",
                    "approve" if index % 2 == 0 else "deny",
                    actor=f"user-{index}",
                    reason="race",
                )
                won = True
            except ApprovalStateError:
                won = False
            with lock:
                outcomes.append(won)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        assert sum(outcomes) == 1
        final = store.require("t1")
        assert final.state in {STATE_APPROVED, STATE_DENIED}
        assert final.decision is not None
        assert final.decision.actor in {f"user-{i}" for i in range(8)}
    finally:
        store.dispose()


def test_concurrent_consume_executes_only_once(tmp_path):
    store = _store(tmp_path)
    try:
        store.create(_ticket("t1"))
        store.approve("t1", actor="alice")
        barrier = threading.Barrier(6)
        successes: list[str] = []
        failures: list[BaseException] = []
        lock = threading.Lock()

        def worker(index: int) -> None:
            barrier.wait()
            try:
                store.consume("t1", f"result-{index}")
                with lock:
                    successes.append(f"result-{index}")
            except ApprovalStateError as exc:
                with lock:
                    failures.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        assert len(successes) == 1
        assert len(failures) == 5
        final = store.require("t1")
        assert final.state == STATE_CONSUMED
        assert final.result == successes[0]
    finally:
        store.dispose()


def test_restart_keeps_ticket_and_decision(tmp_path):
    first = _store(tmp_path)
    first.create(_ticket("t1"))
    first.approve("t1", actor="alice", reason="ok")
    first.dispose()

    second = ApprovalStore.from_url(_url(tmp_path))
    try:
        second.ensure_schema()
        ticket = second.require("t1")
        assert ticket.state == STATE_APPROVED
        assert ticket.decision is not None
        assert ticket.decision.approved is True
        assert ticket.decision.actor == "alice"
        assert ticket.decision.reason == "ok"
        # 重启后仍可继续消费
        assert second.consume("t1", "output").state == STATE_CONSUMED
    finally:
        second.dispose()


def test_wait_sees_decision_from_another_instance(tmp_path):
    waiter_store = _store(tmp_path)
    resolver_store = ApprovalStore.from_url(_url(tmp_path))
    try:
        waiter = PersistentApprovalCoordinator(waiter_store, poll_interval=0.02)
        resolver = PersistentApprovalCoordinator(resolver_store, poll_interval=0.02)
        waiter.register(_ticket("t1"))
        result: dict[str, object] = {}

        def wait_loop() -> None:
            result["decision"] = waiter.wait("t1", timeout_seconds=5)

        thread = threading.Thread(target=wait_loop)
        thread.start()
        time.sleep(0.1)
        assert resolver.resolve("t1", approved=True, actor="bob", reason="go") is True
        thread.join(10)
        decision = result["decision"]
        assert decision.approved is True
        assert decision.actor == "bob"
        assert decision.reason == "go"
        # 已经裁决的票据再裁决返回 False，状态不变
        assert resolver.resolve("t1", approved=False, actor="eve") is False
        assert waiter_store.require("t1").state == STATE_APPROVED
    finally:
        waiter_store.dispose()
        resolver_store.dispose()


def test_wait_denied_and_cancelled(tmp_path):
    store = _store(tmp_path)
    try:
        coordinator = PersistentApprovalCoordinator(store, poll_interval=0.02)
        coordinator.register(_ticket("t1"))
        coordinator.register(_ticket("t2"))
        assert coordinator.resolve("t1", approved=False, actor="bob", reason="no") is True
        decision = coordinator.wait("t1", timeout_seconds=1)
        assert decision.approved is False
        assert decision.actor == "bob"
        assert decision.reason == "no"
        assert store.require("t1").state == STATE_DENIED

        cancel = threading.Event()
        cancel.set()
        cancelled = coordinator.wait("t2", cancel_event=cancel, timeout_seconds=1)
        assert cancelled.approved is False
        assert cancelled.actor == "user"
        assert cancelled.reason == "cancelled"
        assert store.require("t2").state == STATE_PENDING
        assert coordinator.resolve("unknown", approved=True) is False
        assert coordinator.pending_ids() == ["t2"]
    finally:
        store.dispose()


def test_wait_timeout_expires_ticket(tmp_path):
    store = _store(tmp_path)
    try:
        coordinator = PersistentApprovalCoordinator(store, poll_interval=0.02)
        coordinator.register(_ticket("t1"))
        started = time.monotonic()
        decision = coordinator.wait("t1", timeout_seconds=0.3)
        assert time.monotonic() - started >= 0.25
        assert decision.approved is False
        assert decision.reason == "approval timed out"
        ticket = store.require("t1")
        assert ticket.state == STATE_EXPIRED
        assert ticket.decision is not None
        assert ticket.decision.reason == "approval timed out"
    finally:
        store.dispose()


def test_wait_unknown_matches_legacy_message(tmp_path):
    store = _store(tmp_path)
    try:
        coordinator = PersistentApprovalCoordinator(store)
        decision = coordinator.wait("missing", timeout_seconds=1)
        assert decision.approved is False
        assert decision.reason == "approval waiter is not registered"
    finally:
        store.dispose()


def test_expire_due_only_expires_passed_deadlines(tmp_path):
    store = _store(tmp_path)
    try:
        now = time.time()
        store.create(_ticket("old", expires_at=now - 10))
        store.create(_ticket("fresh", expires_at=now + 60))
        store.create(_ticket("forever", expires_at=0))
        expired = store.expire_due(now=now)
        assert [t.id for t in expired] == ["old"]
        assert store.require("old").state == STATE_EXPIRED
        assert store.require("fresh").state == STATE_PENDING
        assert store.require("forever").state == STATE_PENDING
    finally:
        store.dispose()


def test_cross_process_resolve(tmp_path):
    root = Path(__file__).resolve().parents[1]
    url = _url(tmp_path)
    store = _store(tmp_path)
    try:
        coordinator = PersistentApprovalCoordinator(store, poll_interval=0.02)
        coordinator.register(_ticket("t1"))
        script = (
            "import sys\n"
            "from app.approvals.store import ApprovalStore, PersistentApprovalCoordinator\n"
            "store = ApprovalStore.from_url(sys.argv[1])\n"
            "resolver = PersistentApprovalCoordinator(store)\n"
            "print(resolver.resolve(sys.argv[2], approved=True, actor='child', reason='from another process'))\n"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(root) + os.pathsep + env.get("PYTHONPATH", "")
        result = subprocess.run(
            [sys.executable, "-c", script, url, "t1"],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "True"
        decision = coordinator.wait("t1", timeout_seconds=2)
        assert decision.approved is True
        assert decision.actor == "child"
        assert decision.reason == "from another process"
    finally:
        store.dispose()


def test_persistent_coordinator_matches_legacy_interface(tmp_path):
    store = _store(tmp_path)
    try:
        legacy = ApprovalCoordinator()
        persistent = PersistentApprovalCoordinator(store, poll_interval=0.02)
        legacy.register("a1")
        persistent.register(_ticket("a1"))
        assert legacy.registered("a1") == persistent.registered("a1") is True
        assert legacy.pending_ids() == persistent.pending_ids() == ["a1"]
        assert (
            legacy.resolve("a1", approved=True, actor="alice", reason="ok")
            == persistent.resolve("a1", approved=True, actor="alice", reason="ok")
            is True
        )
        legacy_decision = legacy.wait("a1", timeout_seconds=1)
        persistent_decision = persistent.wait("a1", timeout_seconds=1)
        assert legacy_decision.approved == persistent_decision.approved is True
        assert legacy_decision.actor == persistent_decision.actor == "alice"
        assert legacy_decision.reason == persistent_decision.reason == "ok"
    finally:
        store.dispose()
