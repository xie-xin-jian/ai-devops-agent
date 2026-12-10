"""工具契约层 parity 测试：新 spec 必须与旧 policy 表逐字段一致（零依赖）。

跑法：``python -m pytest tests/test_tool_catalog.py``（或 ``tests/run_contracts.py``）。
不 import ``agent.tools``（它需要 pydantic 等三方包），只裸加载 ``policy.py``。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app.tools  # noqa: E402
from app.tools.spec import ToolSpec  # noqa: E402

POLICY = ROOT / "agent" / "tools" / "policy.py"
GOLDEN = ROOT / "contracts" / "golden" / "tools.json"


def _legacy_policy():
    spec = importlib.util.spec_from_file_location("legacy_tool_policy_parity", POLICY)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["legacy_tool_policy_parity"] = module
    spec.loader.exec_module(module)
    return module


def _golden_tools() -> dict[str, dict]:
    items = json.loads(GOLDEN.read_text(encoding="utf-8"))["items"]
    return {item["name"]: item for item in items}


class ToolCatalogParityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.policy = _legacy_policy()
        cls.golden = _golden_tools()
        cls.specs = app.tools.by_name()

    def test_catalog_covers_every_tool_in_policy_table(self) -> None:
        expected = set(self.policy.BUILTIN_TOOL_POLICIES)
        self.assertEqual(set(app.tools.names()), expected)
        self.assertEqual(app.tools.tool_count(), 49)
        # golden 是 policy 的子集；差值那 21 个由 business/*.py 静态扫描补齐（DEFERRED 已清零）
        gaps = expected - set(self.golden)
        self.assertEqual(len(gaps), 21)
        self.assertTrue(all(self.specs[name].has_schema for name in gaps))

    def test_policy_metadata_preserved(self) -> None:
        for name, entry in self.policy.BUILTIN_TOOL_POLICIES.items():
            with self.subTest(tool=name):
                spec = self.specs[name]
                self.assertEqual(spec.read_only, entry.read_only)
                self.assertEqual(spec.risk_level, entry.risk_level)
                self.assertEqual(spec.requires_approval, entry.requires_approval)
                self.assertEqual(tuple(spec.required_scopes), tuple(entry.required_scopes))
                self.assertEqual(spec.timeout_seconds, entry.timeout_seconds)
                self.assertEqual(spec.idempotent, entry.idempotent)
                self.assertEqual(spec.sandbox_required, entry.sandbox_required)
                self.assertEqual(spec.origin, "builtin")

    def test_schema_parity_with_golden(self) -> None:
        for name, item in self.golden.items():
            with self.subTest(tool=name):
                spec = self.specs[name]
                self.assertEqual(
                    dict(spec.parameters),
                    {
                        "type": "object",
                        "properties": item.get("properties") or {},
                        "required": item.get("required") or [],
                    },
                )
                self.assertEqual(spec.description, item.get("description") or "")

    def test_business_schemas_are_resolved(self) -> None:
        """原先缺 Schema 的 21 个 business 工具必须由静态扫描补齐（债务清零）。"""

        self.assertEqual(app.tools.DEFERRED_SCHEMAS, ())
        missing = [spec.name for spec in app.tools.all_tools() if not spec.has_schema]
        self.assertEqual(missing, [])
        self.assertEqual(len(app.tools.all_tools()), 49)

        # 抽查几个此前抽不出来的工具：schema 结构必须来自 business 模块的字面量
        create = self.specs["create_task"]
        self.assertEqual(create.parameters["required"], ["subject"])
        self.assertEqual(
            set(create.parameters["properties"]),
            {"subject", "description", "blockedBy", "priority"},
        )
        self.assertTrue(create.description.startswith("Create a task"))
        for name in ("search_memory", "spawn_subagent", "schedule_cron", "load_skill"):
            with self.subTest(tool=name):
                self.assertTrue(self.specs[name].parameters, name)
                self.assertTrue(self.specs[name].description, name)

    def test_spec_rejects_invalid_definitions(self) -> None:
        with self.assertRaises(ValueError):
            ToolSpec(name="Not Valid")
        with self.assertRaises(ValueError):
            ToolSpec(name="x_tool", read_only=True, risk_level="low")
        with self.assertRaises(ValueError):
            ToolSpec(
                name="x_tool",
                parameters={"type": "object", "properties": {}, "required": ["missing"]},
            )
        with self.assertRaises(ValueError):
            ToolSpec(name="x_tool", required_scopes=("badscope",))
        with self.assertRaises(ValueError):
            ToolSpec(name="x_tool", timeout_seconds=0)
        with self.assertRaises(ValueError):
            ToolSpec(name="x_tool", risk_level="unknown")

    def test_llm_schema_shape(self) -> None:
        schema = self.specs["bash"].to_llm_schema()
        self.assertEqual(schema["name"], "bash")
        self.assertIsInstance(schema["description"], str)
        self.assertEqual(schema["input_schema"]["type"], "object")
        self.assertIn("command", schema["input_schema"]["properties"])
        self.assertEqual(
            sorted(schema["input_schema"]["required"]),
            sorted(self.golden["bash"].get("required") or []),
        )


if __name__ == "__main__":
    unittest.main()
