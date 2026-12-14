"""``app.tools.run_context``：执行前闸门（取消/策略/审批）与 legacy 上下文的映射（零依赖）。"""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.tools import policy as pol  # noqa: E402
from app.tools import run_context as rc  # noqa: E402

LEGACY_POLICY = ROOT / "agent" / "tools" / "policy.py"


def _install_mcp_stub() -> None:
    pkg = types.ModuleType("agent.mcp")
    pkg.__path__ = []  # type: ignore[attr-defined]
    reg = types.ModuleType("agent.mcp.registry")
    reg.is_destructive_mcp_tool = lambda name: False  # type: ignore[attr-defined]
    pkg.registry = reg  # type: ignore[attr-defined]
    agent = sys.modules.get("agent") or types.ModuleType("agent")
    sys.modules["agent"] = agent
    sys.modules["agent.mcp"] = pkg
    sys.modules["agent.mcp.registry"] = reg


def _legacy():
    _install_mcp_stub()
    spec = importlib.util.spec_from_file_location("legacy_policy_for_run_context", LEGACY_POLICY)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["legacy_policy_for_run_context"] = module
    spec.loader.exec_module(module)
    return module


class _Principal:
    """duck-typed legacy ``Principal``：只需要 id + to_tool_policy_context。"""

    def __init__(self, user_id: str, legacy) -> None:
        self.id = user_id
        self._legacy = legacy

    def to_tool_policy_context(self):
        return self._legacy.ToolPolicyContext(permissions=frozenset({"*"}))


class _Recorder:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict]] = []

    def __call__(self, event: str, message: str, fields: dict) -> None:
        self.events.append((event, message, dict(fields)))

    @property
    def names(self) -> list[str]:
        return [event for event, _, _ in self.events]


class RunContextGateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.audit = _Recorder()

    def _context(self, **kwargs) -> rc.RunContext:
        kwargs.setdefault("audit", self.audit)
        return rc.RunContext(**kwargs)

    def test_read_only_tool_allowed_and_audited(self) -> None:
        ctx = self._context()
        decision = ctx.authorize("cpu_usage")
        self.assertTrue(decision.allowed)
        self.assertFalse(decision.requires_approval)
        self.assertEqual(self.audit.names, ["policy.allowed"])

    def test_high_risk_tool_requires_approval_without_handler(self) -> None:
        ctx = self._context()
        with self.assertRaises(rc.ApprovalRequired) as caught:
            ctx.authorize("bash", payload={"command": "systemctl restart nginx"})
        request = caught.exception.request
        self.assertEqual(request.tool_name, "bash")
        self.assertEqual(request.risk_level, "high")
        self.assertEqual(request.payload, {"command": "systemctl restart nginx"})
        self.assertEqual(request.run_id, "")
        self.assertEqual(self.audit.names, ["policy.approval_required"])

    def test_approval_handler_approves(self) -> None:
        seen: list[rc.ApprovalRequest] = []

        def approve(request: rc.ApprovalRequest) -> bool:
            seen.append(request)
            return True

        ctx = self._context(approval_handler=approve, run_id="run-1")
        decision = ctx.authorize("bash")
        self.assertTrue(decision.requires_approval)
        self.assertEqual([request.tool_name for request in seen], ["bash"])
        self.assertEqual(seen[0].run_id, "run-1")
        self.assertEqual(self.audit.names, ["policy.approval_required", "policy.allowed"])

    def test_approval_handler_denies(self) -> None:
        ctx = self._context(approval_handler=lambda request: False)
        with self.assertRaises(rc.PolicyDenied) as caught:
            ctx.authorize("bash")
        self.assertEqual(caught.exception.reason, "approval rejected")
        self.assertEqual(caught.exception.to_message(), "Policy denied: approval rejected")
        self.assertEqual(self.audit.names, ["policy.approval_required", "policy.blocked"])

    def test_approval_handler_failure_is_fail_closed(self) -> None:
        def broken(request: rc.ApprovalRequest) -> bool:
            raise RuntimeError("approval service down")

        ctx = self._context(approval_handler=broken)
        with self.assertRaises(rc.PolicyDenied) as caught:
            ctx.authorize("bash")
        self.assertIn("approval unavailable: approval service down", caught.exception.reason)

    def test_write_disabled_rejects_write_tool(self) -> None:
        ctx = self._context(policy=pol.PolicyContext(write_enabled=False))
        with self.assertRaises(rc.PolicyDenied) as caught:
            ctx.authorize("write_file")
        self.assertEqual(caught.exception.reason, pol.WRITE_DISABLED)
        self.assertEqual(caught.exception.to_message(), "Policy denied: Write operations are disabled for this run")
        self.assertEqual(self.audit.names, ["policy.blocked"])

    def test_execute_disabled_rejects_high_risk(self) -> None:
        ctx = self._context(policy=pol.PolicyContext(execute_enabled=False))
        with self.assertRaises(rc.PolicyDenied) as caught:
            ctx.authorize("bash")
        self.assertEqual(caught.exception.reason, pol.EXECUTE_DISABLED)

    def test_allowlist_blocks_unlisted_tool(self) -> None:
        ctx = self._context(policy=pol.PolicyContext(allowed_tools=frozenset({"read_file"})))
        with self.assertRaises(rc.PolicyDenied) as caught:
            ctx.authorize("bash")
        self.assertEqual(caught.exception.reason, pol.NOT_ALLOWLISTED)

    def test_unknown_tool_fails_closed_with_approval(self) -> None:
        ctx = self._context()
        with self.assertRaises(rc.ApprovalRequired) as caught:
            ctx.authorize("totally_unknown_tool")
        decision = caught.exception.request.decision
        self.assertTrue(decision.allowed)
        self.assertTrue(decision.requires_approval)
        self.assertEqual(decision.spec.required_scopes, (pol.UNKNOWN_TOOL,))

    def test_mcp_dynamic_tool_uses_dynamic_policy(self) -> None:
        ctx = self._context()
        self.assertTrue(ctx.authorize("mcp__fs__query_file").allowed)
        with self.assertRaises(rc.ApprovalRequired):
            ctx.authorize("mcp__ops__deploy_app")

    def test_cancelled_run_blocks_before_policy(self) -> None:
        token = rc.CancelToken()
        token.cancel()
        ctx = self._context(cancel=token)
        with self.assertRaises(rc.ToolCancelled):
            ctx.authorize("cpu_usage")
        self.assertEqual(self.audit.names, [])
        self.assertTrue(ctx.cancelled)

    def test_audit_failure_does_not_break_execution(self) -> None:
        def broken(event: str, message: str, fields: dict) -> None:
            raise RuntimeError("audit backend down")

        ctx = rc.RunContext(audit=broken)
        decision = ctx.authorize("cpu_usage")
        self.assertTrue(decision.allowed)


class LegacyMappingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.legacy = _legacy()

    def test_maps_legacy_context_fields(self) -> None:
        legacy_context = self.legacy.ToolPolicyContext(
            permissions=frozenset({"ops.read"}),
            allowed_tools=frozenset({"cpu_usage"}),
            write_enabled=False,
            execute_enabled=False,
        )
        ctx = rc.context_from_legacy(legacy_context, run_id="r-9")
        self.assertEqual(ctx.policy.permissions, frozenset({"ops.read"}))
        self.assertEqual(ctx.policy.allowed_tools, frozenset({"cpu_usage"}))
        self.assertFalse(ctx.policy.write_enabled)
        self.assertFalse(ctx.policy.execute_enabled)
        self.assertEqual(ctx.run_id, "r-9")

    def test_default_matches_legacy_default(self) -> None:
        legacy_default = self.legacy.ToolPolicyContext()
        ctx = rc.context_from_legacy(legacy_default)
        self.assertEqual(ctx.policy, pol.PolicyContext())

    def test_principal_maps_to_full_permissions(self) -> None:
        principal = _Principal("user-7", self.legacy)
        ctx = rc.context_from_legacy(principal=principal)
        self.assertEqual(ctx.principal_id, "user-7")
        self.assertEqual(ctx.policy.permissions, frozenset({"*"}))
        # 与 legacy Principal.to_tool_policy_context() 逐字段一致
        legacy_ctx = principal.to_tool_policy_context()
        self.assertEqual(ctx.policy.write_enabled, legacy_ctx.write_enabled)
        self.assertEqual(ctx.policy.execute_enabled, legacy_ctx.execute_enabled)

    def test_explicit_context_wins_over_principal(self) -> None:
        legacy_context = self.legacy.ToolPolicyContext(write_enabled=False)
        principal = _Principal("user-8", self.legacy)
        ctx = rc.context_from_legacy(legacy_context, principal=principal)
        self.assertFalse(ctx.policy.write_enabled)
        self.assertEqual(ctx.principal_id, "user-8")


if __name__ == "__main__":
    unittest.main()
