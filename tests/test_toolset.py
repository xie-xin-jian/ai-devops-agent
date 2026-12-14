"""Toolset 契约：与 legacy ``ToolRegistry`` 交给模型的工具字典逐条对拍。"""

import json
import unittest
from pathlib import Path

from app.tools.toolset import Toolset

GOLDEN = json.loads(
    (Path(__file__).resolve().parent.parent / "contracts" / "golden" / "tools.json").read_text(
        encoding="utf-8"
    )
)["items"]


class ToolsetTest(unittest.TestCase):
    def setUp(self):
        self.toolset = Toolset.from_catalog()

    def test_every_golden_tool_is_present_with_same_schema(self):
        # golden 只含 28 个"有执行体"的工具；目录里另有 21 个仅登记策略、
        # 执行体延后的工具，所以这里要求 golden 是子集，而不是相等。
        for item in GOLDEN:
            self.assertIn(item["name"], self.toolset.names())
        for item in GOLDEN:
            entry = self.toolset.get(item["name"])
            self.assertIsNotNone(entry, item["name"])
            self.assertEqual(entry.description, item["description"])
            self.assertEqual(list(entry.required), item["required"])
            self.assertEqual(entry.properties, item["properties"])

    def test_anthropic_dict_shape_matches_legacy_registry(self):
        golden_names = {item["name"] for item in GOLDEN}
        for schema in self.toolset.anthropic_tools():
            if schema["name"] not in golden_names:
                continue
            self.assertEqual(set(schema), {"name", "description", "input_schema"})
            self.assertEqual(schema["input_schema"]["type"], "object")
            golden = next(item for item in GOLDEN if item["name"] == schema["name"])
            self.assertEqual(schema["input_schema"]["properties"], golden["properties"])
            self.assertEqual(schema["input_schema"]["required"], golden["required"])

    def test_pydantic_ai_spec_is_plain_data(self):
        for spec in self.toolset.pydantic_ai_specs():
            self.assertEqual(set(spec), {"name", "description", "parameters"})
            self.assertEqual(spec["parameters"]["type"], "object")

    def test_subset_selection_ignores_unknown_names(self):
        subset = self.toolset.anthropic_tools(["bash", "nope", "read_file"])
        self.assertEqual([item["name"] for item in subset], ["bash", "read_file"])


if __name__ == "__main__":
    unittest.main()
