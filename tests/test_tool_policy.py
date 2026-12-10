"""策略引擎 parity：新 ``app.tools.policy`` 必须与 legacy 决策**逐项相同**（零依赖）。

矩阵：49 个内置工具 + 9 个动态 MCP 名 + 4 个未知/非法名 × 8 种 context。
legacy 模块用 importlib 裸加载；``agent.mcp.registry`` 用 stub 顶替（真实模块要 MCP SDK）。
"""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.tools import policy as new_policy  # noqa: E402

POLICY = ROOT / "agent" / "tools" / "policy.py"

MCP_NAMES = [
    "mcp__fs__query_file",
    "mcp__fs__write_file",
    "mcp__ops__create_task",
    "mcp__ops__deploy_app",
    "mcp__srv__list_things",
    "mcp__srv__get_thing",
    "mcp__srv__run_job",
    "mcp__srv__destroy",
    "mcp__srv__inspect__query",
]
EXTRA_NAMES = ["unknown_tool", "weird.tool-name", "a", "UPPER name"]


def _install_mcp_stub(destructive: bool) -> None:
    pkg = types.ModuleType("agent.mcp")
    pkg.__path__ = []  # type: ignore[attr-defined]
    reg = types.ModuleType("agent.mcp.registry")
    reg.is_destructive_mcp_tool = lambda name: destructive  # type: ignore[attr-defined]
    pkg.registry = reg  # type: ignore[attr-defined]
    agent = sys.modules.get("agent")
    if agent is None:
        agent = types.ModuleType("agent")
        agent.__path__ = [str(ROOT / "agent")]  # type: ignore[attr-defined]
        sys.modules["agent"] = agent
    sys.modules["agent.mcp"] = pkg
    sys.modules["agent.mcp.registry"] = reg


def _legacy():
    spec = importlib.util.spec_from_file_location("legacy_tool_policy_parity2", POLICY)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["legacy_tool_policy_parity2"] = module
    spec.loader.exec_module(module)
    return module


def _contexts(legacy):
    return {
        "default": legacy.ToolPolicyContext(),
        "no-permissions": legacy.ToolPolicyContext(permissions=frozenset()),
        "fs-read-only": legacy.ToolPolicyContext(permissions=frozenset({"filesystem.read"})),
        "allowlist-two": legacy.ToolPolicyContext(allowed_tools=frozenset({"read_file", "bash"})),
        "allowlist-empty": legacy.ToolPolicyContext(allowed_tools=frozenset()),
        "no-write": legacy.ToolPolicyContext(write_enabled=False),
        "no-execute": legacy.ToolPolicyContext(execute_enabled=False),
        "no-write-no-execute": legacy.ToolPolicyContext(write_enabled=False, execute_enabled=False),
    }


def _mirror(context) -> new_policy.PolicyContext:
    return new_policy.PolicyContext(
        permissions=context.permissions,
        allowed_tools=context.allowed_tools,
        write_enabled=context.write_enabled,
        execute_enabled=context.execute_enabled,
    )


def _shape(decision) -> tuple:
    spec = decision.spec if hasattr(decision, "spec") else decision.policy
    return (
        decision.allowed,
        decision.requires_approval,
        decision.reason,
        spec.read_only,
        spec.risk_level,
        spec.requires_approval,
        tuple(spec.required_scopes),
        spec.timeout_seconds,
        spec.idempotent,
        spec.sandbox_required,
    )


class ToolPolicyParityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _install_mcp_stub(destructive=False)
        cls.legacy = _legacy()
        cls.names = sorted(cls.legacy.BUILTIN_TOOL_POLICIES) + MCP_NAMES + EXTRA_NAMES

    def test_decision_matrix_matches_legacy(self) -> None:
        for label, context in _contexts(self.legacy).items():
            for name in self.names:
                with self.subTest(context=label, tool=name):
                    expected = self.legacy.evaluate_tool_policy(name, context)
                    actual = new_policy.evaluate_policy(name, _mirror(context))
                    self.assertEqual(actual.tool_name, expected.tool_name)
                    self.assertEqual(_shape(actual), _shape(expected))

    def test_dynamic_mcp_matches_legacy_when_destructive(self) -> None:
        _install_mcp_stub(destructive=True)
        try:
            for name in MCP_NAMES:
                with self.subTest(tool=name):
                    expected = self.legacy.evaluate_tool_policy(name)
                    actual = new_policy.evaluate_policy(name, is_destructive=lambda n: True)
                    self.assertEqual(_shape(actual), _shape(expected))
        finally:
            _install_mcp_stub(destructive=False)

    def test_deploy_name_is_never_read_only(self) -> None:
        for name in ("mcp__ops__deploy_app", "mcp__ops__deploy"):
            decision = new_policy.evaluate_policy(name)
            self.assertTrue(decision.requires_approval, name)
            self.assertFalse(decision.spec.read_only, name)

    def test_unknown_tool_fails_closed(self) -> None:
        decision = new_policy.evaluate_policy("unknown_tool")
        self.assertTrue(decision.requires_approval)
        self.assertEqual(decision.spec.required_scopes, (new_policy.UNKNOWN_TOOL,))
        self.assertEqual(decision.spec.risk_level, "high")

    def test_invalid_names_do_not_raise_and_stay_conservative(self) -> None:
        for name in ("a", "UPPER name", "有中文", ""):
            with self.subTest(tool=name):
                decision = new_policy.evaluate_policy(name)
                self.assertTrue(decision.requires_approval)

    def test_filter_definitions_matches_legacy(self) -> None:
        definitions = [{"name": name} for name in self.names]
        for label, context in _contexts(self.legacy).items():
            with self.subTest(context=label):
                expected = self.legacy.filter_tool_definitions(definitions, context)
                actual = new_policy.filter_definitions(definitions, _mirror(context))
                self.assertEqual(actual, expected)

    def test_reason_strings_are_contract_values(self) -> None:
        self.assertEqual(
            new_policy.evaluate_policy(
                "bash", new_policy.PolicyContext(permissions=frozenset())
            ).reason,
            "Missing permissions: shell.execute",
        )
        self.assertEqual(
            new_policy.evaluate_policy(
                "write_file", new_policy.PolicyContext(write_enabled=False)
            ).reason,
            new_policy.WRITE_DISABLED,
        )
        self.assertEqual(
            new_policy.evaluate_policy(
                "bash", new_policy.PolicyContext(execute_enabled=False)
            ).reason,
            new_policy.EXECUTE_DISABLED,
        )
        self.assertEqual(
            new_policy.evaluate_policy(
                "bash", new_policy.PolicyContext(allowed_tools=frozenset())
            ).reason,
            new_policy.NOT_ALLOWLISTED,
        )


if __name__ == "__main__":
    unittest.main()
