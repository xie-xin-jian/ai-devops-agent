"""工具执行绑定清单（app/tools/bindings.json）与 catalog/legacy 源码的同步测试。

守的是 2b 迁移的对照关系：每个 catalog 工具都有且只有一个 handler 绑定，
绑定形态（模块函数 / mixin 内嵌函数 / lambda）与执行模式（handler / sandbox /
bash / target 注入）与 legacy 执行器一致；快照过期时 subprocess 检查必须失败。
"""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import tool_bindings  # noqa: E402
from app.tools import bindings as bindings_module  # noqa: E402


class ToolBindingsTest(unittest.TestCase):
    def test_snapshot_in_sync(self) -> None:
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "tool_bindings.py"), "--check"],
            capture_output=True,
            text=True,
            encoding="utf-8-sig",
            cwd=str(ROOT),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("tool_bindings: ok", result.stdout)

    def test_every_catalog_tool_has_one_binding(self) -> None:
        tools = tool_bindings._load_tools()
        snapshot = bindings_module.load()
        self.assertEqual(snapshot.static_tools, 49)
        self.assertEqual(len(tools), 49)
        self.assertEqual({tool["name"] for tool in tools}, set(snapshot.tools))
        self.assertEqual(bindings_module.check_catalog(snapshot, tools), [])

    def test_batch_counts_match_matrix(self) -> None:
        snapshot = bindings_module.load()
        counts: dict[str, int] = {}
        for binding in snapshot.tools.values():
            counts[binding.batch] = counts.get(binding.batch, 0) + 1
        self.assertEqual(counts, {"A": 27, "A2": 2, "B": 11, "C": 9})

    def test_handler_lines_resolve(self) -> None:
        snapshot = bindings_module.load()
        for name, binding in snapshot.tools.items():
            if binding.handler_kind == "lambda":
                self.assertTrue(binding.handler_expression, name)
                continue
            line = bindings_module.resolve_handler_line(
                binding.handler_module, binding.handler_function
            )
            self.assertEqual(line, binding.handler_line, name)

    def test_execution_modes_match_legacy_executor(self) -> None:
        snapshot = bindings_module.load()
        for name in ("read_file", "write_file", "edit_file", "glob"):
            self.assertEqual(snapshot.tools[name].mode, "sandbox", name)
        self.assertEqual(snapshot.tools["bash"].mode, "bash")
        self.assertEqual(snapshot.tools["bash"].handler_function, "run_host_bash")
        for name in (
            "target_status",
            "target_deploy",
            "target_restart",
        ):
            binding = snapshot.tools[name]
            self.assertEqual(binding.mode, "target", name)
            self.assertTrue(binding.target_id_injected, name)
        self.assertEqual(snapshot.tools["target_deploy"].handler_function, "run_target_deploy")
        self.assertEqual(snapshot.tools["cpu_usage"].mode, "handler")

    def test_business_handler_forms(self) -> None:
        snapshot = bindings_module.load()
        create_task = snapshot.tools["create_task"]
        self.assertEqual(create_task.handler_kind, "nested_function")
        self.assertEqual(create_task.handler_module, "agent/tools/business/tasks.py")
        self.assertEqual(create_task.handler_function, "_create")

        cancel = snapshot.tools["cancel_cron"]
        self.assertEqual(cancel.handler_kind, "lambda")
        self.assertIn("cancel_job", cancel.handler_expression)

        spawn = snapshot.tools["spawn_subagent"]
        self.assertEqual(spawn.handler_kind, "lambda")
        self.assertIn("spawn_subagent", spawn.handler_expression)

        compact = snapshot.tools["compact"]
        self.assertEqual(compact.handler_kind, "nested_function")
        self.assertEqual(compact.handler_function, "_compact")

        background = snapshot.tools["list_background_tasks"]
        self.assertEqual(background.handler_kind, "lambda")
        self.assertIn("list_background_tasks", background.handler_expression)

    def test_execution_contract_documented(self) -> None:
        snapshot = bindings_module.load()
        contract = snapshot.execution_contract
        for key in (
            "gate_policy_denied",
            "gate_unknown_tool",
            "gate_invalid_input",
            "handler_type_error",
            "target_injection",
            "bash",
            "sandbox",
        ):
            self.assertIn(key, contract)
        self.assertIn("PermissionError", contract["gate_policy_denied"])


if __name__ == "__main__":
    unittest.main()
