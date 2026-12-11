"""渲染 / 校验 P1-2b 的工具迁移矩阵（docs/15）。

用法：
    python scripts/tool_matrix.py --write   # 把矩阵表写回 docs/15 的 MATRIX 标记之间
    python scripts/tool_matrix.py --check   # 校验文档与 catalog 同步（selfcheck 第 10 项）

校验内容：每个 catalog 工具在矩阵里恰好出现一次；矩阵里没有 catalog 之外的工具名；
E 批（MCP 动态族）作为一行显式占位但不算 catalog 工具。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "app" / "tools" / "catalog.json"
DOC = ROOT / "docs" / "15-P1-工具迁移矩阵.md"
BEGIN = "<!-- MATRIX:BEGIN -->"
END = "<!-- MATRIX:END -->"

HEADER = (
    "| 批次 | 工具 | 风险 / 审批 | 沙箱 | 超时(s) | 迁移形态 | 关键断言 | 状态 |\n"
    "|---|---|---|---|---|---|---|---|"
)


def _load_tools() -> list[dict]:
    return json.loads(CATALOG.read_text(encoding="utf-8"))["tools"]


def classify(tool: dict) -> str:
    """把工具分到批次；规则就是 docs/15 §2 的判据，顺序敏感。"""
    name = tool["name"]
    if name.startswith("mcp__"):
        return "E"
    if tool["read_only"]:
        return "A2" if tool["sandbox_required"] else "A"
    if tool["requires_approval"] or tool["risk_level"] in {"high", "critical"}:
        return "C"
    return "B"


FORM = {
    "A": "`@agent.tool` 只读函数；RunContext 只取依赖",
    "A2": "同上 + `file_ops` 沙箱校验保留",
    "B": "`@agent.tool` 写函数；`write_enabled` 拦截",
    "C": "`@agent.tool` + approval 钩子 + scope 强制",
    "E": "不迁移（动态策略路径）",
}

ASSERT = {
    "A": "I1–I6；双跑输出 diff 为空",
    "A2": "I1–I6；越权路径用例",
    "B": "I1–I6；写关闭拒绝用例",
    "C": "I1–I6；审批两路 + 取消传播",
    "E": "动态名不得进静态 catalog",
}

STATUS = {"A": "待迁移", "A2": "待迁移", "B": "待迁移", "C": "待迁移", "E": "保持"}

BATCH_ORDER = ["A", "A2", "B", "C", "E"]


def _risk_cell(tool: dict) -> str:
    approval = "需审批" if tool["requires_approval"] else "—"
    return f"{tool['risk_level']} / {approval}"


def _sandbox_cell(tool: dict) -> str:
    return "是" if tool["sandbox_required"] else "—"


def render() -> list[str]:
    tools = _load_tools()
    grouped: dict[str, list[dict]] = {batch: [] for batch in BATCH_ORDER}
    for tool in tools:
        grouped[classify(tool)].append(tool)

    lines = HEADER.split("\n")
    for batch in BATCH_ORDER:
        if batch == "E":
            lines.append(
                f"| E | `mcp__*`（动态族，未进 catalog） | 按名判定 | — | 动态 | "
                f"{FORM['E']} | {ASSERT['E']} | {STATUS['E']} |"
            )
            continue
        for tool in sorted(grouped[batch], key=lambda item: item["name"]):
            lines.append(
                f"| {batch} | `{tool['name']}` | {_risk_cell(tool)} | {_sandbox_cell(tool)} "
                f"| {int(tool['timeout_seconds'])} | {FORM[batch]} | {ASSERT[batch]} | {STATUS[batch]} |"
            )
    return lines


def _doc_block(text: str) -> list[str]:
    if BEGIN not in text or END not in text:
        raise SystemExit(f"markers {BEGIN}/{END} not found in {DOC}")
    inner = text.split(BEGIN, 1)[1].split(END, 1)[0]
    return [line for line in inner.strip("\n").splitlines() if line.strip()]


def _write(lines: list[str]) -> None:
    text = DOC.read_text(encoding="utf-8")
    before, rest = text.split(BEGIN, 1)
    _, after = rest.split(END, 1)
    body = "\n".join(lines)
    DOC.write_text(f"{before}{BEGIN}\n{body}\n{END}{after}", encoding="utf-8")
    print(f"wrote matrix ({len(lines) - 2} rows, {len(_load_tools())} catalog tools) into {DOC.relative_to(ROOT)}")

def _check() -> int:
    expected = render()
    actual = _doc_block(DOC.read_text(encoding="utf-8"))
    problems: list[str] = []
    if actual != expected:
        for line in expected:
            if line not in actual:
                problems.append(f"missing/outdated row: {line[:80]}")
        for line in actual:
            if line not in expected:
                problems.append(f"unknown/stale row: {line[:80]}")
    # 覆盖性：catalog 工具在文档里恰好一次
    text = "\n".join(actual)
    for tool in _load_tools():
        occurrences = text.count(f"`{tool['name']}`")
        if occurrences != 1:
            problems.append(f"{tool['name']}: appears {occurrences} time(s), expected 1")
    if problems:
        print(f"tool-matrix drift ({len(problems)} problem(s)):")
        for problem in problems[:10]:
            print(f"  - {problem}")
        print("run: python scripts/tool_matrix.py --write")
        return 1
    print(f"ok   tool-matrix: {len(expected) - 2} rows, {len(_load_tools())} tools in sync with catalog")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="P1-2b 工具迁移矩阵渲染/校验")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true", help="写回 docs/15")
    group.add_argument("--check", action="store_true", help="校验文档与 catalog 同步")
    args = parser.parse_args(argv)
    if args.write:
        _write(render())
        return 0
    return _check()


if __name__ == "__main__":
    sys.exit(main())
