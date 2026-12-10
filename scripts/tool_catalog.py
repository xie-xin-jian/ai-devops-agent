"""生成/校验 ``app/tools/catalog.json``（工具契约快照）。

    python scripts/tool_catalog.py --write   # 重新生成（并人工 review diff）
    python scripts/tool_catalog.py --check   # CI：失败=有人改了旧工具语义却没过这里
    python scripts/tool_catalog.py --print bash

数据来源（全部是**旧代码**，所以它是"地面真值"）：
- ``agent/tools/policy.py`` 的 ``BUILTIN_TOOL_POLICIES``：风险等级、是否需审批、
  能力 scope、超时、幂等、沙箱要求；
- ``contracts/golden/tools.json``：JSON Schema（28 个可静态抽取的工具）。

legacy 的 5 个聚合 schema（``ALL_TOOL_SCHEMAS`` 拼接）暂时抽不出来，对应工具进入
``DEFERRED_SCHEMAS``：有策略元数据、无 Schema。P1 迁移时必须清零。

policy.py 只依赖标准库，这里用 importlib 裸加载，绕开 ``agent.tools.__init__`` 的三方依赖。
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "app" / "tools" / "catalog.json"
GOLDEN = ROOT / "contracts" / "golden" / "tools.json"
POLICY = ROOT / "agent" / "tools" / "policy.py"


def _load_policy():
    spec = importlib.util.spec_from_file_location("legacy_tool_policy", POLICY)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["legacy_tool_policy"] = module
    spec.loader.exec_module(module)
    return module


def _golden() -> dict[str, dict[str, Any]]:
    items = json.loads(GOLDEN.read_text(encoding="utf-8"))["items"]
    return {item["name"]: item for item in items}


def _scan_business_schemas() -> dict[str, dict[str, Any]]:
    """从 ``agent/tools/business/*.py`` 静态抽 dict 字面量里的工具 schema。

    这些工具的 schema 由各 Mixin 的 ``_add_*_tools()`` 在运行时注册，不在
    ``ALL_TOOL_SCHEMAS`` 聚合列表里，所以契约抽取器（只跑模块级表达式）漏掉了。
    这里用 AST 直接找形如 ``{"name": "...", "description": "...", "input_schema": {...}}`` 的字面量。
    只要有人改成动态拼 schema，``--check`` 就会把它识别成 DEFERRED（测试会红）。
    """

    out: dict[str, dict[str, Any]] = {}
    for path in sorted((ROOT / "agent" / "tools" / "business").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            pairs = {
                key.value: value
                for key, value in zip(node.keys, node.values)
                if isinstance(key, ast.Constant) and isinstance(key.value, str)
            }
            name_node = pairs.get("name")
            schema_node = pairs.get("input_schema")
            if not (
                isinstance(name_node, ast.Constant)
                and isinstance(name_node.value, str)
                and isinstance(schema_node, ast.Dict)
            ):
                continue
            try:
                schema = ast.literal_eval(schema_node)
            except (ValueError, SyntaxError):
                continue
            if not isinstance(schema, dict):
                continue
            desc = _literal_str(pairs.get("description"))
            out[name_node.value] = {
                "description": desc,
                "properties": schema.get("properties") or {},
                "required": schema.get("required") or [],
            }
    return out


def _literal_str(node: ast.AST | None) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return ""


def _merged_schemas() -> dict[str, dict[str, Any]]:
    merged = dict(_golden())
    scanned = _scan_business_schemas()
    for name, item in scanned.items():
        other = merged.get(name)
        if other is not None and (
            other.get("properties") != item["properties"]
            or (other.get("required") or []) != item["required"]
        ):
            raise SystemExit(f"schema conflict for {name}: golden and business scan disagree")
        merged[name] = item
    return merged


def build() -> dict[str, Any]:
    policy = _load_policy()
    schemas = _merged_schemas()
    tools = []
    for name in sorted(policy.BUILTIN_TOOL_POLICIES):
        entry = policy.BUILTIN_TOOL_POLICIES[name]
        item = schemas.get(name)
        parameters: dict[str, Any] = {}
        description = ""
        if item is not None:
            parameters = {
                "type": "object",
                "properties": item.get("properties") or {},
                "required": item.get("required") or [],
            }
            description = item.get("description") or ""
        tools.append(
            {
                "name": name,
                "description": description,
                "parameters": parameters,
                "read_only": entry.read_only,
                "risk_level": entry.risk_level,
                "requires_approval": entry.requires_approval,
                "required_scopes": list(entry.required_scopes),
                "timeout_seconds": entry.timeout_seconds,
                "idempotent": entry.idempotent,
                "sandbox_required": entry.sandbox_required,
                "origin": "builtin",
            }
        )
    return {
        "generated_from": [
            "agent/tools/policy.py",
            "contracts/golden/tools.json",
            "agent/tools/business/*.py",
        ],
        "tools": tools,
    }


def _render(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:  # pragma: no cover
        pass

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--print", dest="name")
    args = parser.parse_args(argv)

    data = build()
    if args.name:
        for entry in data["tools"]:
            if entry["name"] == args.name:
                print(json.dumps(entry, indent=2, ensure_ascii=False))
                return 0
        print(f"unknown tool {args.name}", file=sys.stderr)
        return 1

    if args.write:
        OUT.write_text(_render(data), encoding="utf-8", newline="\n")
        print(f"wrote {OUT.relative_to(ROOT)} ({len(data['tools'])} tools)")
        return 0

    expected = _render(data)
    actual = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
    if actual == expected:
        print(f"ok   tool-catalog: {len(data['tools'])} tools")
        return 0
    current = {entry["name"] for entry in json.loads(actual or '{"tools": []}')["tools"]}
    wanted = {entry["name"] for entry in data["tools"]}
    print("FAIL tool catalog 已漂移：", file=sys.stderr)
    if wanted - current:
        print(f"  新增（旧代码有、快照没有）：{sorted(wanted - current)}", file=sys.stderr)
    if current - wanted:
        print(f"  删除（快照有、旧代码没有）：{sorted(current - wanted)}", file=sys.stderr)
    if not (wanted - current) and not (current - wanted):
        print("  工具集合相同，但元数据（风险/审批/scope/schema）有变化", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
