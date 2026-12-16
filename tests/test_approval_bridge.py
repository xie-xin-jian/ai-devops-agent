"""P3：Pydantic AI deferred tools ↔ 持久化审批票据的桥。

覆盖：deferred → 票据注册的字段与幂等；PENDING 时拒绝恢复；approve → ToolApproved
（框架重新调用工具且只执行一次）；deny/expire/cancel → ToolDenied（legacy 文案）；
consume 后恢复走 calls（已完成结果）不再执行工具；缺票据 KeyError。
"""

from __future__ import annotations

import asyncio

import pytest

from app.approvals.bridge import ApprovalBridge, ApprovalPendingError, ticket_summary
from app.approvals.state import (
    STATE_APPROVED,
    STATE_CONSUMED,
    ApprovalTicket,
)
from app.approvals.store import ApprovalStore

pydantic_ai = pytest.importorskip("pydantic_ai")
from pydantic_ai import Agent, DeferredToolRequests, DeferredToolResults  # noqa: E402
from pydantic_ai.messages import (  # noqa: E402
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import FunctionModel  # noqa: E402
from pydantic_ai.tools import ToolApproved, ToolDenied  # noqa: E402

from app.tools.registry import ToolRegistry  # noqa: E402
from app.tools.run_context import RunContext  # noqa: E402

LEGACY_DENIED = (
    "Approval rejected or cancelled: {reason}. The command was not executed."
)


@pytest.fixture()
def store(tmp_path):
    store = ApprovalStore.from_url("sqlite:///" + (tmp_path / "bridge.db").as_posix())
    store.ensure_schema()
    yield store
    store.dispose()


def _deferred(call_id="call-1", tool_name="bash", args=None):
    call = ToolCallPart(tool_name, args or {"command": "rm -rf /tmp/x"}, tool_call_id=call_id)
    return DeferredToolRequests(
        approvals=[call],
        metadata={call_id: {"risk_level": "high", "run_id": "run-1"}},
    )


def test_register_creates_ticket_with_metadata_and_is_idempotent(store):
    bridge = ApprovalBridge(store, ttl_seconds=60.0, now=lambda: 1000.0)
    deferred = _deferred()
    tickets = bridge.register(deferred, run_id="ignored", metadata={"origin": "test"})
    assert len(tickets) == 1
    ticket = tickets[0]
    assert ticket.id == "call-1"
    assert ticket.action_code == "bash"
    assert ticket.risk_level == "high"
    assert ticket.state == "pending"
    assert ticket.created_at == 1000.0
    assert ticket.expires_at == 1060.0
    assert ticket.metadata == {
        "tool_call_id": "call-1",
        "tool_name": "bash",
        "arguments": {"command": "rm -rf /tmp/x"},
        "run_id": "run-1",
        "extra": {"origin": "test"},
    }
    assert ticket.summary == ticket_summary(
        deferred.approvals[0], {"risk_level": "high"}
    )

    again = bridge.register(deferred)
    assert [t.to_dict() for t in again] == [t.to_dict() for t in tickets]
    assert len(store.list_pending()) == 1


def test_resume_results_requires_decided_tickets(store):
    bridge = ApprovalBridge(store)
    deferred = _deferred()
    with pytest.raises(KeyError):
        bridge.resume_results(deferred)  # 没注册票据
    bridge.register(deferred)
    with pytest.raises(ApprovalPendingError) as pending:
        bridge.resume_results(deferred)
    assert pending.value.pending_ids == ["call-1"]

    store.approve("call-1", actor="ops", reason="ok")
    results = bridge.resume_results(deferred)
    assert isinstance(results.approvals["call-1"], ToolApproved)
    assert bridge.pending_ids(deferred) == []


@pytest.mark.parametrize(
    ("action", "reason"),
    [("deny", "too dangerous"), ("expire", "approval timed out"), ("cancel", "cancelled")],
)
def test_denied_expired_cancelled_map_to_tool_denied_with_legacy_text(store, action, reason):
    bridge = ApprovalBridge(store)
    deferred = _deferred()
    bridge.register(deferred)
    getattr(store, action)("call-1", actor="ops", reason=reason)
    results = bridge.resume_results(deferred)
    denied = results.approvals["call-1"]
    assert isinstance(denied, ToolDenied)
    assert denied.message == LEGACY_DENIED.format(reason=reason)


def test_consumed_ticket_resumes_as_tool_return_without_execution(store):
    bridge = ApprovalBridge(store)
    deferred = _deferred()
    bridge.register(deferred)
    store.approve("call-1")
    ticket = bridge.consume("call-1", "ran")
    assert ticket.state == STATE_CONSUMED
    results = bridge.resume_results(deferred)
    assert "call-1" not in results.approvals
    assert results.calls["call-1"] == "ran"
    assert bridge.result_text("call-1") == "ran"
    assert [t.id for t in bridge.tickets(deferred)] == ["call-1"]


def _approval_agent(registry, responses, calls):
    def fn(messages, info):
        return responses.pop(0)

    return Agent(
        FunctionModel(fn),
        deps_type=RunContext,
        toolsets=[registry.pydantic_toolset(
            executor=lambda name, args: calls.append((name, args)) or "ran",
            max_retries=2,
        )],
        output_type=[str, DeferredToolRequests],
        retries=2,
    )


def _tool_outputs(messages):
    return [
        p.content
        for m in messages
        for p in getattr(m, "parts", ())
        if isinstance(p, ToolReturnPart)
    ]


def _script():
    return [
        ModelResponse(parts=[
            ToolCallPart("bash", {"command": "rm -rf /tmp/x"}, tool_call_id="call-1")
        ]),
        ModelResponse(parts=[TextPart("done")]),
    ]


def test_end_to_end_approve_executes_once_then_consume_blocks_reexecution(store):
    registry = ToolRegistry.from_catalog()
    bridge = ApprovalBridge(store)
    calls = []

    agent = _approval_agent(registry, _script(), calls)
    first = asyncio.run(agent.run("hi", deps=RunContext()))
    assert isinstance(first.output, DeferredToolRequests)
    calls_seen = [t.id for t in bridge.register(first.output)]
    assert calls_seen == ["call-1"]
    assert calls == []

    store.approve("call-1", actor="ops", reason="ok")
    second = asyncio.run(
        agent.run(
            message_history=first.all_messages(),
            deps=RunContext(),
            deferred_tool_results=bridge.resume_results(first.output),
        )
    )
    assert second.output == "done"
    assert calls == [("bash", {"command": "rm -rf /tmp/x"})]
    assert _tool_outputs(second.all_messages()) == ["ran"]

    # 落库后第三次恢复：从最初的历史重放，输出直接取票据结果，不再执行工具
    bridge.consume("call-1", "ran")
    agent3 = _approval_agent(registry, [ModelResponse(parts=[TextPart("done")])], calls)
    third = asyncio.run(
        agent3.run(
            message_history=first.all_messages(),
            deps=RunContext(),
            deferred_tool_results=bridge.resume_results(first.output),
        )
    )
    assert third.output == "done"
    assert calls == [("bash", {"command": "rm -rf /tmp/x"})]
    assert _tool_outputs(third.all_messages()) == ["ran"]


def test_end_to_end_denied_never_executes(store):
    registry = ToolRegistry.from_catalog()
    bridge = ApprovalBridge(store)
    calls = []
    agent = _approval_agent(registry, _script(), calls)
    first = asyncio.run(agent.run("hi", deps=RunContext()))
    bridge.register(first.output)
    store.deny("call-1", actor="ops", reason="too dangerous")
    second = asyncio.run(
        agent.run(
            message_history=first.all_messages(),
            deps=RunContext(),
            deferred_tool_results=bridge.resume_results(first.output),
        )
    )
    assert second.output == "done"
    assert calls == []
    assert _tool_outputs(second.all_messages()) == [LEGACY_DENIED.format(reason="too dangerous")]


def test_ticket_summary_truncates_and_includes_risk():
    call = ToolCallPart("bash", {"command": "x" * 400}, tool_call_id="c")
    summary = ticket_summary(call, {"risk_level": "high"})
    assert summary.startswith("bash: {")
    assert summary.endswith("... [high]")
    assert len(summary) <= 240 + len("bash: ") + len(" [high]")
