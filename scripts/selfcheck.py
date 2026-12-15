"""Dependency-free self check (Phase 0).

Runs with the plain standard library, so it works in environments where the
third-party stack cannot be installed. Covers the pieces that are pure Python:
SSE framing, the error taxonomy, and the frozen contract surface.

    python scripts/selfcheck.py            # exits 1 on failure
"""

from __future__ import annotations

import json
import subprocess
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def check_sse() -> None:
    from app.api import sse

    frame = sse.format_sse(
        {"type": "text_delta", "delta": "你好\nworld", "turn": 1}, event_id=7
    )
    assert frame.startswith("id: 7\n"), frame
    assert "retry: 3000" in frame, frame
    assert frame.endswith("\n\n"), frame
    payload = json.loads(frame.split("data: ", 1)[1].strip())
    assert payload == {"type": "text_delta", "delta": "你好\nworld", "turn": 1}, payload
    assert "\\u4f60" not in frame, "payload must stay UTF-8, not ascii-escaped"
    assert "\n\n" not in frame.split("data: ", 1)[1].strip()

    assert sse.parse_last_event_id({"Last-Event-ID": "12"}) == 12
    assert sse.parse_last_event_id({"last-event-id": "oops"}) is None
    assert sse.parse_last_event_id({}) is None
    assert sse.is_resume({"Last-Event-ID": "0"}) is True


def check_errors() -> None:
    from app.platform import errors

    denied = errors.PolicyDenied("blocked", scope="tool")
    assert denied.to_payload() == {
        "code": "policy_denied",
        "message": "blocked",
        "context": {"scope": "tool"},
    }
    assert denied.http_status == 403
    assert errors.AppError().code is errors.ErrorCode.INTERNAL
    assert len(list(errors.ErrorCode)) == 23
    assert errors.HTTP_STATUS[errors.ErrorCode.CANCELLED] == 499


def check_settings_parity() -> None:
    """Every env var the legacy code reads must be a field on the new Settings.

    Uses AST only, so it runs without pydantic installed.
    """

    import ast

    settings_src = (ROOT / "app" / "platform" / "settings.py").read_text(encoding="utf-8-sig")
    tree = ast.parse(settings_src)
    settings_cls = next(
        node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Settings"
    )
    fields = {
        node.target.id
        for node in settings_cls.body
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
    }
    # API_KEY is the only legacy name whose field is spelled differently (alias).
    aliases = {"API_KEY": "api_key_plain"}

    config = json.loads((ROOT / "contracts" / "golden" / "config.json").read_text(encoding="utf-8"))
    legacy = [item["name"] for item in config["items"]]
    missing = [
        name for name in legacy if aliases.get(name, name.lower()) not in fields
    ]
    assert not missing, f"Settings is missing legacy env vars: {missing}"
    assert "api_key" in {
        node.name for node in settings_cls.body if isinstance(node, ast.FunctionDef)
    }, "Settings.api_key fallback property is part of the contract"


def check_events() -> None:
    import asyncio

    from app.platform import events as ev

    golden = json.loads((ROOT / "contracts" / "golden" / "events.json").read_text(encoding="utf-8"))
    golden_types = {item["type"] for item in golden["items"]}
    assert {kind.value for kind in ev.EventType} == golden_types, "event vocabulary drifted"
    golden_fields = {item["type"]: frozenset(item["fields"]) for item in golden["items"]}
    assert {k.value: frozenset(v) for k, v in ev.EVENT_FIELDS.items()} == golden_fields, (
        "per-event payload keys drifted"
    )

    event = ev.Event.of("text_delta", delta="hi")
    assert event.to_wire() == {"type": "text_delta", "delta": "hi"}
    assert event.frame(seq=3).startswith("id: 3\n")
    for bad in (lambda: ev.Event.of("nope", x=1), lambda: ev.Event.of("text_delta", bogus=1)):
        try:
            bad()
        except ev.UnknownEventError:
            pass
        else:
            raise AssertionError("invalid event accepted")

    stream = ev.StreamLog(capacity=4)
    for delta in ("a", "b", "c"):
        stream.append(ev.Event.of("text_delta", delta=delta))
    assert stream.last_seq == 3
    assert [frame.split("\n", 1)[0] for frame in stream.replay_after(0)] == ["id: 1", "id: 2", "id: 3"]
    assert len(stream.replay_after(2)) == 1 and "id: 3" in stream.replay_after(2)[0]
    assert stream.gap(0) is False and stream.gap(-1) is True

    async def bus_roundtrip() -> None:
        bus = ev.EventBus(max_queue=1)
        sub = bus.subscribe()
        bus.publish(ev.Event.of("status", message="one"))
        bus.publish(ev.Event.of("status", message="two"))
        bus.publish(ev.Event.of("status", message="three"))
        first = await sub.__anext__()
        assert first.payload["message"] == "three", "queue-full must drop older frames"
        assert sub.dropped == 2
        bus.publish(ev.Event.of("done", total_turns=1))
        assert (await sub.__anext__()).type is ev.EventType.DONE
        await bus.close()
        try:
            await sub.__anext__()
        except StopAsyncIteration:
            pass
        else:  # pragma: no cover
            raise AssertionError("closed bus stream must stop")

    asyncio.run(bus_roundtrip())


def check_contract_surface() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "contract_surface.py"), "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def check_db_schema() -> None:
    """``app.db`` 登记表与旧模型一致，且 schema 快照没有漂移（零依赖）。"""

    import ast

    from app.db import models

    source = (ROOT / "agent" / "persistence" / "models.py").read_text(encoding="utf-8-sig")
    legacy: list[str] = []
    for node in ast.parse(source).body:
        if not isinstance(node, ast.ClassDef):
            continue
        for statement in node.body:
            if isinstance(statement, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "__tablename__"
                for target in statement.targets
            ):
                legacy.append(statement.value.value)
    assert len(legacy) == 19, legacy
    assert tuple(legacy) == models.TABLES, "app.db.models.TABLES 与旧模型表清单不一致"

    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "schema_snapshot.py"), "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def check_tool_catalog() -> None:
    """``app/tools/catalog.json`` 必须与旧 policy 表 + golden schema 完全一致（零依赖）。"""

    from app.tools import DEFERRED_SCHEMAS, all_tools, tool_count

    assert tool_count() == 49, tool_count()
    assert DEFERRED_SCHEMAS == (), DEFERRED_SCHEMAS
    assert all(spec.has_schema for spec in all_tools()), "every tool must carry a JSON schema"

    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "tool_catalog.py"), "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def check_tool_policy() -> None:
    """策略引擎的默认决策（零依赖）：全权限上下文下，只把审批留给高风险工具。"""

    from app.tools import policy as pol

    full = pol.PolicyContext()
    assert pol.evaluate_policy("read_file", full).allowed
    assert pol.evaluate_policy("read_file", full).requires_approval is False
    decision = pol.evaluate_policy("bash", full)
    assert decision.allowed and decision.requires_approval, decision
    assert pol.evaluate_policy("write_file", pol.PolicyContext(write_enabled=False)).reason == (
        pol.WRITE_DISABLED
    )
    assert pol.evaluate_policy("bash", pol.PolicyContext()).allowed
    assert not pol.evaluate_policy(
        "bash", pol.PolicyContext(execute_enabled=False)
    ).allowed
    assert pol.evaluate_policy(
        "bash", pol.PolicyContext(permissions=frozenset())
    ).reason.startswith("Missing permissions: shell.execute")
    unknown = pol.evaluate_policy("totally_unknown_tool")
    assert unknown.allowed and unknown.requires_approval
    assert unknown.spec.required_scopes == (pol.UNKNOWN_TOOL,)


def check_run_context() -> None:
    """执行契约基线：取消 → 策略 → 审批的闸门顺序与 legacy 映射（零依赖）。"""

    from app.tools import (
        ApprovalRequired,
        CancelToken,
        PolicyContext,
        PolicyDenied,
        RunContext,
        ToolCancelled,
        context_from_legacy,
    )

    events: list[str] = []
    ctx = RunContext(audit=lambda event, message, fields: events.append(event))
    assert ctx.authorize("cpu_usage").allowed
    try:
        ctx.authorize("bash")
    except ApprovalRequired as exc:
        assert exc.request.risk_level == "high"
    else:  # pragma: no cover - 明确失败信息
        raise AssertionError("bash must require approval")

    try:
        RunContext(policy=PolicyContext(write_enabled=False)).authorize("write_file")
    except PolicyDenied as exc:
        assert exc.reason == "Write operations are disabled for this run", exc.reason
    else:
        raise AssertionError("write must be blocked when write_enabled=False")

    token = CancelToken()
    token.cancel()
    try:
        RunContext(cancel=token).authorize("cpu_usage")
    except ToolCancelled:
        pass
    else:
        raise AssertionError("cancelled run must not execute tools")

    legacy_like = types.SimpleNamespace(
        permissions=frozenset({"*"}),
        allowed_tools=None,
        write_enabled=True,
        execute_enabled=True,
    )
    assert context_from_legacy(legacy_like).policy == PolicyContext()
    assert events[0] == "policy.allowed", events


def check_api_composition() -> None:
    """组合根必须复用 legacy app 的路由对象，而不是重新注册一遍（零依赖静态断言）。"""

    source = (ROOT / "app" / "api" / "main.py").read_text(encoding="utf-8-sig")
    assert "app.router.routes = list(legacy.router.routes)" in source, (
        "组合根必须复用同一批 route 对象"
    )
    assert "reversed(list(legacy.user_middleware))" in source, "中间件必须按逆序重放"
    assert "include_router" not in source, "第一刀不得重新 include_router"
    assert "setup_safe" in source, "日志必须走 app.platform.logging.setup_safe"


def check_tool_matrix() -> None:
    """docs/15 迁移矩阵必须与 catalog 同步：新增/删除工具却没登记批次 → 红。"""

    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "tool_matrix.py"), "--check"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def check_tool_bindings() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "tool_bindings.py"), "--check"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def check_messages() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "unittest", "tests.test_messages", "-q"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        cwd=str(ROOT),
    )
    assert result.returncode == 0, result.stdout + result.stderr


def check_unittest_module(module: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "unittest", module, "-q"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        cwd=str(ROOT),
    )
    assert result.returncode == 0, result.stdout + result.stderr


def check_approvals() -> None:
    check_unittest_module("tests.test_approvals")


def check_approval_store() -> None:
    """Store/协调器模块在无 SQLAlchemy 环境也必须可导入（依赖延迟加载）。"""

    from app.approvals import store
    from app.approvals.state import ApprovalTicket

    assert callable(getattr(store.ApprovalStore, "transition", None))
    assert callable(getattr(store.ApprovalStore, "expire_due", None))
    assert callable(getattr(store.PersistentApprovalCoordinator, "wait", None))
    assert ApprovalTicket(id="t1").to_dict()["state"] == "pending"


def check_memory() -> None:
    check_unittest_module("tests.test_memory_contract")


def check_evals() -> None:
    check_unittest_module("tests.test_evals")


def check_runtime() -> None:
    check_unittest_module("tests.test_runtime")


def check_stream() -> None:
    check_unittest_module("tests.test_stream")


def check_toolset() -> None:
    from app.tools.toolset import Toolset

    golden = json.loads(
        (ROOT / "contracts" / "golden" / "tools.json").read_text(encoding="utf-8")
    )["items"]
    toolset = Toolset.from_catalog()
    assert len(toolset.names()) == 49, len(toolset.names())
    for item in golden:
        entry = toolset.get(item["name"])
        assert entry is not None, item["name"]
        assert entry.properties == item["properties"], item["name"]
        assert list(entry.required) == item["required"], item["name"]
    check_unittest_module("tests.test_toolset")


def check_usage() -> None:
    from app.core.usage import Usage, UsageTotals

    totals = UsageTotals()
    totals.add(
        Usage(
            input_tokens=1_000_000,
            output_tokens=500_000,
            cache_read_input_tokens=2_000_000,
        )
    )
    assert abs(totals.est_cost_cny() - (2.0 + 4.0 + 1.0)) < 1e-9
    summary = totals.summary(compactions=2)
    assert summary["est_cost_cny"] == 7.0, summary
    assert summary["compactions"] == 2
    check_unittest_module("tests.test_usage")


def check_cron() -> None:
    from datetime import datetime

    from app.runtime import cron

    golden = json.loads(
        (ROOT / "contracts" / "golden" / "cron_vectors.json").read_text(encoding="utf-8")
    )
    for expression in golden["expressions"]:
        for moment, expected in zip(golden["moments"], golden["matches"][expression]):
            assert cron.matches(expression, datetime.fromisoformat(moment)) is expected, (
                expression,
                moment,
            )
        assert cron.validate(expression) is golden["valid"][expression], expression
    assert cron.next_fire("*/5 * * * *", datetime(2026, 3, 13, 10, 3)) == datetime(
        2026, 3, 13, 10, 5
    )
    check_unittest_module("tests.test_cron_contract")


def check_eval_report() -> None:
    from app.evals.baseline import compare_reports, wilson_ci
    from app.evals.report import BatchReport, TrialRecord

    report = BatchReport(
        batch_id="selfcheck",
        started_at=0.0,
        finished_at=1.0,
        trials=[
            TrialRecord(case_id="a", passed=True, cost_cny=0.1).to_dict(),
            TrialRecord(case_id="a", passed=False, cost_cny=0.2).to_dict(),
        ],
    )
    payload = report.to_dict()
    assert payload["completed"] == 2 and payload["passed"] == 1, payload
    assert abs(payload["agent_cost_cny"] - 0.3) < 1e-9, payload
    assert wilson_ci(1, 2) == [0.0945, 0.9055], wilson_ci(1, 2)
    assert compare_reports({"results": []}, {"results": []})["regressions"] == []
    check_unittest_module("tests.test_eval_report")
    check_unittest_module("tests.test_eval_baseline")


def check_mcp() -> None:
    from app.mcp import framing, rpc

    frame = framing.format_sse_message(rpc.result_response(1, {"ok": True}))
    assert frame.startswith("event: message\n"), frame
    assert framing.parse_sse_messages(frame) == [
        {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}
    ]
    decoder = framing.JsonLineDecoder()
    messages = decoder.feed(framing.encode_line(rpc.request(1, "tools/list")))
    assert len(messages) == 1 and messages[0]["method"] == "tools/list"
    check_unittest_module("tests.test_mcp_framing")


def main() -> int:
    # Windows CI（en-US）控制台是 cp1252，中文输出会 UnicodeEncodeError。
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:  # pragma: no cover
        pass
    checks = [
        ("sse", check_sse),
        ("errors", check_errors),
        ("settings-parity", check_settings_parity),
        ("events", check_events),
        ("db-schema", check_db_schema),
        ("tool-catalog", check_tool_catalog),
        ("tool-policy", check_tool_policy),
        ("tool-matrix", check_tool_matrix),
        ("tool-bindings", check_tool_bindings),
        ("messages", check_messages),
        ("approvals", check_approvals),
        ("approval-store", check_approval_store),
        ("memory", check_memory),
        ("evals", check_evals),
        ("runtime", check_runtime),
        ("stream", check_stream),
        ("run-context", check_run_context),
        ("api-composition", check_api_composition),
        ("contracts", check_contract_surface),
        ("toolset", check_toolset),
        ("usage", check_usage),
        ("cron", check_cron),
        ("eval-report", check_eval_report),
        ("mcp", check_mcp),
    ]
    failed = 0
    for name, fn in checks:
        try:
            fn()
            print(f"ok   {name}")
        except Exception as exc:  # noqa: BLE001 - self check reports everything
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
