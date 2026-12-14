"""生成 / 校验 P1-2b 的工具执行绑定清单（app/tools/bindings.json）。

用法：
    python scripts/tool_bindings.py --write   # 静态扫描 legacy 源码，写快照
    python scripts/tool_bindings.py --check   # 与源码对比（selfcheck 第 12 项）

清单回答 2b 迁移时每个工具"到底调谁"：handler 所在模块、函数名/行号、
是模块函数 / mixin 内嵌函数 / lambda 三种形态之一；以及执行模式
（handler / sandbox / bash / target 注入 target_id）。注册壳换掉、实现函数
不动，靠这张表逐个对照，工具改名或 handler 被挪走会立刻变红。
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "app" / "tools" / "catalog.json"
OUT = ROOT / "app" / "tools" / "bindings.json"
EXECUTOR = ROOT / "agent" / "tools" / "executor.py"
TARGETS = ROOT / "agent" / "targets" / "tools.py"
BUSINESS_DIR = ROOT / "agent" / "tools" / "business"
MAP_FILES = [
    "agent/tools/shell.py",
    "agent/tools/ops.py",
    "agent/tools/file_tools.py",
    "agent/targets/tools.py",
]

EXECUTION_CONTRACT = {
    "gate_policy_denied": "PermissionError(decision.reason) raised by ToolExecutor before any handler",
    "gate_unknown_tool": "ValueError(f\"No executor registered for tool '{name}'\")",
    "gate_invalid_input": "ValueError(f\"Invalid input for tool '{name}'\")",
    "handler_type_error": "returned as tool output 'Error: {exc}', not raised",
    "target_injection": "handler(target_id=self.target_id, **tool_input)",
    "bash": "run_host_bash(command, cwd, default_cwd=target_root or WORKDIR, timeout=policy.timeout_seconds)",
    "sandbox": "sandbox_manager session + workspace; output=str(output); sandbox_used=True",
}


def _rel(path: Path) -> str:
    return path.resolve().relative_to(ROOT).as_posix()


def _module_name(path: str) -> str:
    return path[:-3].replace("/", ".") if path.endswith(".py") else path


def _load_tools() -> list[dict]:
    return json.loads(CATALOG.read_text(encoding="utf-8-sig"))["tools"]


def classify(tool: dict) -> str:
    """批次判据与 docs/15 §2、scripts/tool_matrix.py 保持一致，顺序敏感。"""
    name = tool["name"]
    if name.startswith("mcp__"):
        return "E"
    if tool["read_only"]:
        return "A2" if tool["sandbox_required"] else "A"
    if tool["requires_approval"] or tool["risk_level"] in {"high", "critical"}:
        return "C"
    return "B"


def _module_defs(tree: ast.Module) -> dict[str, ast.FunctionDef]:
    return {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}


def _nested_defs(fn: ast.FunctionDef) -> dict[str, ast.FunctionDef]:
    return {node.name: node for node in fn.body if isinstance(node, ast.FunctionDef)}


def _literal_set(tree: ast.Module, name: str) -> set[str]:
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name for target in node.targets
        ):
            value = ast.literal_eval(node.value)
            if isinstance(value, (set, frozenset)):
                return set(value)
    return set()


def _scan_top_level_maps() -> dict[str, dict]:
    found: dict[str, dict] = {}
    for rel_path in MAP_FILES:
        path = ROOT / rel_path
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        defs = _module_defs(tree)
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            target = node.targets[0] if node.targets else None
            if not (isinstance(target, ast.Name) and target.id.endswith("_TOOL_HANDLERS")):
                continue
            if not isinstance(node.value, ast.Dict):
                raise SystemExit(f"{rel_path}:{node.lineno} {target.id} must be a dict literal")
            for key, value in zip(node.value.keys, node.value.values):
                if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                    raise SystemExit(f"{rel_path}: non-literal tool name in {target.id}")
                if not isinstance(value, ast.Name):
                    raise SystemExit(
                        f"{rel_path}: handler for {key.value!r} must be a bare function name"
                    )
                func = defs.get(value.id)
                if func is None:
                    raise SystemExit(
                        f"{rel_path}: handler {value.id!r} for {key.value!r} is not defined in this module"
                    )
                found[key.value] = {
                    "handler_kind": "module_function",
                    "handler_module": rel_path,
                    "handler_function": value.id,
                    "handler_line": func.lineno,
                    "handler_expression": "",
                }
    return found


def _schema_name(fn: ast.FunctionDef, value: ast.expr) -> str:
    """Resolve the tool name from a schema dict literal or a local schema variable."""
    if isinstance(value, ast.Name):
        assigned = None
        for node in fn.body:
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Dict)
                and any(
                    isinstance(target, ast.Name) and target.id == value.id
                    for target in node.targets
                )
            ):
                assigned = node.value
                break
        if assigned is None:
            raise SystemExit(f"cannot resolve schema variable {value.id!r} in {fn.name}")
        value = assigned
    if not isinstance(value, ast.Dict):
        raise SystemExit(f"unsupported schema form in {fn.name}")
    for key, item in zip(value.keys, value.values):
        if isinstance(key, ast.Constant) and key.value == "name":
            if isinstance(item, ast.Constant) and isinstance(item.value, str):
                return item.value
            raise SystemExit(f"schema name in {fn.name} is not a string literal")
    raise SystemExit(f"schema in {fn.name} has no 'name' key")


def _scan_business() -> dict[str, dict]:
    found: dict[str, dict] = {}
    for path in sorted(BUSINESS_DIR.glob("*.py")):
        rel_path = _rel(path)
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for fn in [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]:
            nested = _nested_defs(fn)
            for node in fn.body:
                if not isinstance(node, ast.Expr) or not isinstance(node.value, ast.Call):
                    continue
                call = node.value
                func = call.func
                if not (isinstance(func, ast.Attribute) and func.attr == "register"):
                    continue
                if len(call.args) < 2:
                    raise SystemExit(f"{rel_path}:{call.lineno} register() needs schema + handler")
                name = _schema_name(fn, call.args[0])
                value = call.args[1]
                if isinstance(value, ast.Name):
                    def_node = nested.get(value.id)
                    if def_node is None:
                        raise SystemExit(
                            f"{rel_path}:{call.lineno} handler {value.id!r} for {name!r} "
                            "is not a nested def"
                        )
                    entry = {
                        "handler_kind": "nested_function",
                        "handler_module": rel_path,
                        "handler_function": value.id,
                        "handler_line": def_node.lineno,
                        "handler_expression": "",
                    }
                elif isinstance(value, ast.Lambda):
                    entry = {
                        "handler_kind": "lambda",
                        "handler_module": rel_path,
                        "handler_function": "",
                        "handler_line": value.lineno,
                        "handler_expression": ast.unparse(value),
                    }
                else:
                    raise SystemExit(
                        f"{rel_path}:{call.lineno} unsupported handler form for {name!r}"
                    )
                found[name] = entry
            for node in fn.body:
                if (
                    isinstance(node, ast.Assign)
                    and any(
                        isinstance(target, ast.Name) and target.id == "handlers"
                        for target in node.targets
                    )
                    and isinstance(node.value, ast.Dict)
                ):
                    handlers = node.value
                    for key, value in zip(handlers.keys, handlers.values):
                        if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                            raise SystemExit(f"{rel_path}:{fn.lineno} non-literal business tool name")
                        if isinstance(value, ast.Name):
                            func = nested.get(value.id)
                            if func is None:
                                raise SystemExit(
                                    f"{rel_path}:{fn.lineno} handler {value.id!r} for "
                                    f"{key.value!r} is not a nested def"
                                )
                            entry = {
                                "handler_kind": "nested_function",
                                "handler_module": rel_path,
                                "handler_function": value.id,
                                "handler_line": func.lineno,
                                "handler_expression": "",
                            }
                        elif isinstance(value, ast.Lambda):
                            entry = {
                                "handler_kind": "lambda",
                                "handler_module": rel_path,
                                "handler_function": "",
                                "handler_line": value.lineno,
                                "handler_expression": ast.unparse(value),
                            }
                        else:
                            raise SystemExit(
                                f"{rel_path}:{fn.lineno} unsupported handler form for {key.value!r}"
                            )
                        found[key.value] = entry
    return found


def build() -> dict:
    tools = _load_tools()
    handlers = _scan_top_level_maps()
    handlers.update(_scan_business())

    sandbox_names = _literal_set(
        ast.parse(EXECUTOR.read_text(encoding="utf-8-sig")), "SANDBOX_TOOL_NAMES"
    )
    target_names = _literal_set(
        ast.parse(TARGETS.read_text(encoding="utf-8-sig")), "TARGET_TOOL_NAMES"
    )

    missing = [tool["name"] for tool in tools if tool["name"] not in handlers]
    if missing:
        raise SystemExit("no execution binding found for: " + ", ".join(sorted(missing)))

    entries: dict[str, dict] = {}
    for tool in tools:
        name = tool["name"]
        handler = dict(handlers[name])
        if name == "bash":
            mode = "bash"
        elif name in sandbox_names:
            mode = "sandbox"
        elif name in target_names:
            mode = "target"
        else:
            mode = "handler"
        entries[name] = {
            "batch": classify(tool),
            "mode": mode,
            **handler,
            "target_id_injected": mode == "target",
            "read_only": bool(tool["read_only"]),
            "risk_level": tool["risk_level"],
            "requires_approval": bool(tool["requires_approval"]),
            "sandbox_required": bool(tool["sandbox_required"]),
            "timeout_seconds": float(tool["timeout_seconds"]),
        }

    extra = sorted(set(handlers) - {tool["name"] for tool in tools})
    if extra:
        raise SystemExit("handlers registered but not in catalog: " + ", ".join(extra))

    return {
        "generated_from": sorted(
            ["agent/tools/executor.py", "agent/targets/tools.py"]
            + MAP_FILES
            + [_rel(path) for path in sorted(BUSINESS_DIR.glob("*.py"))]
        ),
        "static_tools": len(entries),
        "dynamic_prefix": "mcp__",
        "execution_contract": EXECUTION_CONTRACT,
        "tools": dict(sorted(entries.items())),
    }


def _dump(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False) + "\n"


def _check() -> int:
    sys.path.insert(0, str(ROOT))
    from app.tools.bindings import BindingsError, check_catalog, load, resolve_handler_line

    expected = build()
    try:
        snapshot = load(OUT)
    except BindingsError as exc:
        print(f"tool_bindings: FAIL ({exc})")
        return 1
    current = json.loads(OUT.read_text(encoding="utf-8-sig"))
    if current != expected:
        current_tools = current.get("tools", {})
        expected_tools = expected["tools"]
        problems = []
        for name in sorted(set(expected_tools) | set(current_tools)):
            if expected_tools.get(name) != current_tools.get(name):
                problems.append(name)
        print("tool_bindings: FAIL (snapshot out of date, run --write)")
        for name in problems[:20]:
            print(f"  - {name}")
        return 1
    catalog = _load_tools()
    problems = check_catalog(snapshot, catalog)
    for name, binding in snapshot.tools.items():
        if binding.handler_kind != "lambda":
            line = resolve_handler_line(binding.handler_module, binding.handler_function)
            if line != binding.handler_line:
                problems.append(
                    f"{name!r}: handler line moved ({binding.handler_line} -> {line})"
                )
    if problems:
        print(f"tool_bindings: FAIL ({len(problems)} contract violation(s))")
        for problem in problems[:20]:
            print(f"  - {problem}")
        return 1
    print(
        f"tool_bindings: ok ({snapshot.static_tools} static tools, "
        f"{sum(1 for b in snapshot.tools.values() if b.handler_kind == 'lambda')} lambda)"
    )
    return 0


def _write() -> None:
    data = build()
    OUT.write_text(_dump(data), encoding="utf-8")
    counts: dict[str, int] = {}
    for entry in data["tools"].values():
        counts[entry["batch"]] = counts.get(entry["batch"], 0) + 1
    print(
        f"wrote {OUT.relative_to(ROOT)} ({data['static_tools']} tools; "
        + ", ".join(f"{batch}={counts.get(batch, 0)}" for batch in ("A", "A2", "B", "C"))
        + ")"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true", help="regenerate bindings.json")
    group.add_argument("--check", action="store_true", help="verify snapshot vs source")
    args = parser.parse_args(argv)
    if args.write:
        _write()
        return 0
    return _check()


if __name__ == "__main__":
    raise SystemExit(main())
