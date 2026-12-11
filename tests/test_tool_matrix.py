"""迁移矩阵（docs/15）与 catalog 的同步测试：批次分类覆盖全量、文档不漂移。"""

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

import tool_matrix  # noqa: E402


class ToolMatrixTest(unittest.TestCase):
    def test_every_catalog_tool_is_classified(self) -> None:
        tools = tool_matrix._load_tools()
        self.assertEqual(len(tools), 49)
        got = {tool["name"]: tool_matrix.classify(tool) for tool in tools}
        for bad in ("Q", None):
            self.assertNotIn(bad, set(got.values()))
        # 抽查判据边界：只读→A、沙箱只读→A2、普通写→B、高危/审批→C
        self.assertEqual(got["cpu_usage"], "A")
        self.assertEqual(got["glob"], "A2")
        self.assertEqual(got["read_file"], "A2")
        self.assertEqual(got["create_task"], "B")
        self.assertEqual(got["archive_memory"], "C")  # high 风险但无审批
        self.assertEqual(got["bash"], "C")
        self.assertEqual(got["target_deploy"], "C")  # critical + 审批

    def test_doc_matrix_in_sync(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "tool_matrix.py"), "--check"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
