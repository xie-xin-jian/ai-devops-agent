"""把现有表结构冻结成契约快照（零依赖，只解析 AST）。

Phase 0 的 19 张表仍定义在 ``agent/persistence/models.py``。在无法安装
SQLAlchemy 的环境里，"这份模型没有被意外改动"只能靠源码级快照来守：

    python scripts/schema_snapshot.py            # 打印当前快照
    python scripts/schema_snapshot.py --write    # 重写 contracts/golden/schema.json
    python scripts/schema_snapshot.py --check    # 与 golden 比对，漂移则退出码 1

快照内容刻意只保留**契约相关**的部分：表名、列名、列类型（按源码书写形式）、
是否可空、表级约束（唯一约束/索引）的声明文本。改注释、改顺序都不算漂移；
加列、改可空、改约束会立刻报出来 —— 那正是需要走 ``docs/06-DB迁移方案.md``
expand/backfill/contract 流程的改动。
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "agent" / "persistence" / "models.py"
GOLDEN = ROOT / "contracts" / "golden" / "schema.json"


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _annotation_text(node: ast.AST) -> str:
    return ast.unparse(node)


def _is_optional(annotation: str) -> bool:
    """``Mapped[str | None]`` / ``Mapped[Optional[str]]`` 视为可空。"""

    text = annotation.replace(" ", "")
    return "None" in text or "Optional[" in text


def _mapped_column_info(assign: ast.AnnAssign) -> dict[str, object] | None:
    """解析一条 ``name: Mapped[...] = mapped_column(...)``。"""

    value = assign.value
    if not isinstance(value, ast.Call):
        return None
    func = value.func
    func_name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    if func_name != "mapped_column":
        return None

    name = None
    for arg in value.args:
        if candidate := _const_str(arg):
            name = candidate
            break
    if name is None and isinstance(assign.target, ast.Name):
        name = assign.target.id
    if name is None:  # pragma: no cover - defensive
        return None

    annotation = _annotation_text(assign.annotation)
    inner = (
        annotation[len("Mapped[") : -1]
        if annotation.startswith("Mapped[") and annotation.endswith("]")
        else annotation
    )
    nullable = _is_optional(annotation)
    primary_key = False
    for keyword in value.keywords:
        if keyword.arg == "nullable":
            nullable = isinstance(keyword.value, ast.Constant) and keyword.value.value is True
        elif keyword.arg == "primary_key":
            primary_key = isinstance(keyword.value, ast.Constant) and keyword.value.value is True
    foreign_keys: list[str] = []
    for arg in value.args:
        if isinstance(arg, ast.Call):
            callee = arg.func
            callee_name = (
                callee.attr if isinstance(callee, ast.Attribute) else getattr(callee, "id", "")
            )
            if callee_name == "ForeignKey" and arg.args:
                target = _const_str(arg.args[0])
                if target:
                    foreign_keys.append(target)
    return {
        "name": name,
        "type": inner,
        "nullable": nullable,
        "pk": primary_key,
        "fk": foreign_keys,
    }


def _table_constraints(class_def: ast.ClassDef) -> list[str]:
    """``__table_args__`` 里的 UniqueConstraint / Index 原文（去掉行号噪音）。"""

    for node in class_def.body:
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "__table_args__" not in targets:
                continue
            elements = (
                node.value.elts if isinstance(node.value, (ast.Tuple, ast.List)) else [node.value]
            )
            found = []
            for element in elements:
                if isinstance(element, ast.Call):
                    callee = element.func
                    callee_name = (
                        callee.attr if isinstance(callee, ast.Attribute) else getattr(callee, "id", "")
                    )
                    if callee_name in {"UniqueConstraint", "Index"}:
                        found.append(ast.unparse(element))
            return found
    return []


def extract(source: Path = SOURCE) -> dict[str, object]:
    tree = ast.parse(source.read_text(encoding="utf-8-sig"))
    tables: dict[str, object] = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        table_name = None
        for statement in node.body:
            if isinstance(statement, ast.Assign):
                for target in statement.targets:
                    if isinstance(target, ast.Name) and target.id == "__tablename__":
                        table_name = _const_str(statement.value)
        if not table_name:
            continue
        columns = []
        for statement in node.body:
            if isinstance(statement, ast.AnnAssign):
                info = _mapped_column_info(statement)
                if info is not None:
                    columns.append(info)
        tables[table_name] = {
            "columns": columns,
            "constraints": _table_constraints(node),
        }
    return {
        "source": str(source.relative_to(ROOT)).replace("\\", "/"),
        "table_count": len(tables),
        "tables": tables,
    }


def render(snapshot: dict[str, object]) -> str:
    return json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def diff(expected: dict[str, object], actual: dict[str, object]) -> list[str]:
    """返回人类可读的差异行（表/列/可空/约束）。"""

    problems: list[str] = []
    expected_tables = expected.get("tables", {})
    actual_tables = actual.get("tables", {})
    for name in sorted(set(expected_tables) | set(actual_tables)):
        if name not in actual_tables:
            problems.append(f"- 表被删除: {name}")
            continue
        if name not in expected_tables:
            problems.append(f"+ 表被新增: {name}")
            continue
        expected_cols = {c["name"]: c for c in expected_tables[name]["columns"]}
        actual_cols = {c["name"]: c for c in actual_tables[name]["columns"]}
        for column in sorted(set(expected_cols) | set(actual_cols)):
            if column not in actual_cols:
                problems.append(f"- {name}.{column} 被删除")
            elif column not in expected_cols:
                problems.append(f"+ {name}.{column} 被新增")
            elif expected_cols[column] != actual_cols[column]:
                problems.append(
                    f"~ {name}.{column} 变化: {expected_cols[column]} -> {actual_cols[column]}"
                )
        if expected_tables[name]["constraints"] != actual_tables[name]["constraints"]:
            problems.append(f"~ {name} 表级约束变化")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="重写 golden 快照")
    parser.add_argument("--check", action="store_true", help="与 golden 比对，漂移则失败")
    args = parser.parse_args(argv)

    actual = extract()
    if args.write:
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(render(actual), encoding="utf-8", newline="\n")
        print(f"wrote {GOLDEN.relative_to(ROOT)} ({actual['table_count']} tables)")
        return 0
    if args.check:
        expected = json.loads(GOLDEN.read_text(encoding="utf-8"))
        problems = diff(expected, actual)
        if problems:
            print("schema drift detected:")
            print("\n".join(f"  {line}" for line in problems))
            return 1
        print(f"schema ok: {actual['table_count']} tables match golden")
        return 0
    print(render(actual))
    return 0


__all__ = ["extract", "render", "diff", "main"]


if __name__ == "__main__":
    raise SystemExit(main())
