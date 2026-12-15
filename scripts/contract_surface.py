"""Extract the *behavioural surface* of the legacy implementation, without importing it.

Why this exists
---------------
The refactor's first job is to freeze what the current code promises to the outside
world: tool names and their parameter schemas, SSE event types, HTTP routes, and the
environment variables whose names/defaults are part of the deploy contract.

Importing the legacy app to collect those facts would require the full dependency
stack (FastAPI, Anthropic SDK, Postgres driver, ...). That makes the extraction
impossible in a bare environment and slow in CI, and it couples the *contract* to
whatever the app happens to import. So we read the AST instead.

Output (``contracts/golden/*.json``) is deterministic and sorts every collection, so
a diff in git means somebody changed the contract on purpose.

Usage
-----
    python scripts/contract_surface.py            # regenerate goldens
    python scripts/contract_surface.py --check    # exit 1 if goldens are stale
    python scripts/contract_surface.py --print tools
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Iterable

REPO_ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = REPO_ROOT / "contracts" / "golden"

# Directories that define the contract. Deliberately excludes alembic/tests/frontend.
SCAN_DIRS = ("agent", "api", "mcp_servers")

# Module-level names that hold tool schemas, e.g. READ_FILE_SCHEMA / FILE_TOOL_SCHEMAS.
SCHEMA_SUFFIXES = ("_SCHEMA", "_SCHEMAS")

# FastAPI verb decorators.
ROUTE_VERBS = ("get", "post", "put", "patch", "delete", "head", "options")

# Dict keys that mark a JSON-Schema property spec rather than an SSE event payload.
# Without this filter, {"type": "string", "description": ...} would be reported as an event.
SCHEMA_SPEC_KEYS = frozenset(
    {"properties", "required", "enum", "default", "items", "additionalProperties", "description"}
)

# Bare {"type": "string"} literals are JSON-Schema fragments, not events.
JSON_PRIMITIVES = frozenset({"string", "integer", "number", "boolean", "array", "object", "null"})


# --------------------------------------------------------------------------- helpers
def _py_files(*dirs: str) -> list[Path]:
    out: list[Path] = []
    for d in dirs:
        base = REPO_ROOT / d
        if not base.is_dir():
            continue
        out.extend(sorted(p for p in base.rglob("*.py") if "__pycache__" not in p.parts))
    return out


def _rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def _literal(node: ast.AST) -> Any:
    """literal_eval, returning a sentinel on failure (BinOp, f-string, call...)."""
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        return _UNRESOLVED


class _Unresolved:
    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "<unresolved>"


_UNRESOLVED = _Unresolved()


def _digest(payload: Any) -> str:
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


# --------------------------------------------------------------------------- tools
def _normalise_schema(raw: Any) -> list[dict[str, Any]]:
    """Accept either one schema dict or a list/tuple of them."""
    if isinstance(raw, dict):
        return [raw]
    if isinstance(raw, (list, tuple)):
        return [item for item in raw if isinstance(item, dict)]
    return []


def _schema_record(schema: dict[str, Any], source: str, var: str) -> dict[str, Any] | None:
    name = schema.get("name")
    if not isinstance(name, str) or not name:
        return None
    params = schema.get("input_schema") or schema.get("parameters") or {}
    properties = params.get("properties") if isinstance(params, dict) else {}
    required = params.get("required") if isinstance(params, dict) else []
    prop_rows: dict[str, Any] = {}
    for key, spec in sorted((properties or {}).items()):
        if not isinstance(spec, dict):
            prop_rows[key] = {"type": None}
            continue
        row: dict[str, Any] = {"type": spec.get("type")}
        if "enum" in spec:
            row["enum"] = spec["enum"]
        if "default" in spec:
            row["default"] = spec["default"]
        if "items" in spec and isinstance(spec["items"], dict):
            row["items_type"] = spec["items"].get("type")
        prop_rows[key] = row
    return {
        "name": name,
        "description": schema.get("description", ""),
        "required": list(required or []),
        "properties": prop_rows,
        "source": source,
        "variable": var,
    }


def extract_tools() -> tuple[list[dict[str, Any]], list[str]]:
    tools: dict[str, dict[str, Any]] = {}
    unresolved: list[str] = []
    for path in _py_files(*SCAN_DIRS):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        except SyntaxError as exc:  # pragma: no cover - repo should parse
            unresolved.append(f"{_rel(path)}: syntax error: {exc}")
            continue
        for node in tree.body:
            if isinstance(node, ast.Assign):
                targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
                value = node.value
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                targets = [node.target.id]
                value = node.value
            else:
                continue
            for var in targets:
                if not var.endswith(SCHEMA_SUFFIXES):
                    continue
                raw = _literal(value)
                if raw is _UNRESOLVED:
                    unresolved.append(f"{_rel(path)}::{var}")
                    continue
                for schema in _normalise_schema(raw):
                    record = _schema_record(schema, _rel(path), var)
                    if record is None:
                        unresolved.append(f"{_rel(path)}::{var} (no 'name')")
                        continue
                    existing = tools.get(record["name"])
                    if existing is not None and existing["required"] != record["required"]:
                        raise SystemExit(
                            f"conflicting schema for tool {record['name']!r}: "
                            f"{existing['source']} vs {record['source']}"
                        )
                    tools[record["name"]] = record
    return [tools[k] for k in sorted(tools)], sorted(unresolved)


# --------------------------------------------------------------------------- events
def extract_events() -> tuple[list[dict[str, Any]], list[str]]:
    """Collect distinct SSE event shapes: every dict literal with a literal 'type'."""
    shapes: dict[str, set[str]] = {}
    sources: dict[str, set[str]] = {}
    for path in _py_files(*SCAN_DIRS):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            keys = [_literal(k) for k in node.keys]
            values = [_literal(v) for v in node.values]
            if "type" not in keys:
                continue
            idx = keys.index("type")
            event_type = values[idx]
            if not isinstance(event_type, str):
                continue
            if any(isinstance(k, str) and k in SCHEMA_SPEC_KEYS for k in keys):
                continue
            present_keys = {k for k in keys if isinstance(k, str)}
            if present_keys == {"type"} and event_type in JSON_PRIMITIVES:
                continue
            fields = {
                k for k in keys if isinstance(k, str) and k != "type"
            }
            shapes.setdefault(event_type, set()).update(fields)
            sources.setdefault(event_type, set()).add(_rel(path))
    rows = [
        {
            "type": etype,
            "fields": sorted(fields),
            "sources": sorted(sources[etype]),
        }
        for etype, fields in sorted(shapes.items())
    ]
    return rows, []


# --------------------------------------------------------------------------- routes
def extract_routes() -> tuple[list[dict[str, Any]], list[str]]:
    routes: dict[tuple[str, str], dict[str, Any]] = {}
    for path in _py_files("api"):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for deco in node.decorator_list:
                if not isinstance(deco, ast.Call) or not isinstance(deco.func, ast.Attribute):
                    continue
                owner = deco.func.value
                if not isinstance(owner, ast.Name) or owner.id not in {"router", "app"}:
                    continue
                verb = deco.func.attr.lower()
                if verb not in ROUTE_VERBS:
                    continue
                if not deco.args:
                    continue
                route_path = _literal(deco.args[0])
                if not isinstance(route_path, str):
                    continue
                prefix = _router_prefix(tree)
                full = _join(prefix, route_path)
                key = (verb.upper(), full)
                routes[key] = {
                    "method": key[0],
                    "path": full,
                    "handler": f"{node.name}",
                    "source": _rel(path),
                }
    return [routes[k] for k in sorted(routes)], []


def _router_prefix(tree: ast.Module) -> str:
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        value = getattr(node, "value", None)
        if not isinstance(value, ast.Call):
            continue
        func = value.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name != "APIRouter":
            continue
        for kw in value.keywords:
            if kw.arg == "prefix":
                lit = _literal(kw.value)
                if isinstance(lit, str):
                    return lit
    return ""


def _join(prefix: str, suffix: str) -> str:
    prefix = prefix.rstrip("/")
    suffix = "/" + suffix.lstrip("/") if suffix else ""
    return (prefix + suffix) or "/"


# --------------------------------------------------------------------------- config
def extract_config() -> tuple[list[dict[str, Any]], list[str]]:
    """Env vars read by agent/platform/config.py, with defaults when literal."""
    path = REPO_ROOT / "agent" / "platform" / "config.py"
    rows: dict[str, dict[str, Any]] = {}
    unresolved: list[str] = []
    if not path.is_file():
        return [], [f"missing {_rel(path)}"]
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute):
            continue
        if func.attr != "get":
            continue
        owner = func.value
        if not (isinstance(owner, ast.Attribute) and owner.attr == "environ"):
            continue
        if not node.args:
            continue
        name = _literal(node.args[0])
        if not isinstance(name, str):
            continue
        default = _literal(node.args[1]) if len(node.args) > 1 else _UNRESOLVED
        if default is _UNRESOLVED and len(node.args) > 1:
            default = "<dynamic>"
        elif default is _UNRESOLVED:
            default = None
        rows[name] = {"name": name, "default": default, "source": _rel(path)}
    return [rows[k] for k in sorted(rows)], unresolved


# --------------------------------------------------------------------------- main
SECTIONS = {
    "tools": extract_tools,
    "events": extract_events,
    "routes": extract_routes,
    "config": extract_config,
}


def _render() -> dict[str, Any]:
    manifest: dict[str, str] = {}
    payloads: dict[str, Any] = {}
    for name, fn in SECTIONS.items():
        rows, unresolved = fn()
        payloads[name] = {"items": rows, "unresolved": unresolved}
        manifest[name] = _digest(rows)
    payloads["manifest"] = manifest
    payloads["meta"] = {"generated_by": "scripts/contract_surface.py", "version": 1}
    return payloads


def _write(payloads: dict[str, Any]) -> None:
    GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
    sections: dict[str, dict[str, str]] = {}
    for name in SECTIONS:
        target = GOLDEN_DIR / f"{name}.json"
        blob = json.dumps(payloads[name], indent=2, ensure_ascii=False) + "\n"
        target.write_bytes(blob.encode("utf-8"))
        sections[name] = {"sha256": hashlib.sha256(blob.encode("utf-8")).hexdigest()}
    manifest = {"version": 1, "sections": sections}
    (GOLDEN_DIR / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _load(name: str) -> dict[str, Any]:
    target = GOLDEN_DIR / f"{name}.json"
    if not target.is_file():
        return {}
    return json.loads(target.read_text(encoding="utf-8"))


def _check(payloads: dict[str, Any]) -> int:
    problems: list[str] = []
    for name in SECTIONS:
        current = payloads[name]["items"]
        saved = _load(name).get("items")
        if saved is None:
            problems.append(f"{name}: no golden file")
            continue
        if _digest(current) != _digest(saved):
            problems.append(f"{name}: drifted ({len(saved)} -> {len(current)} items)")
    if problems:
        print("contract surface drifted:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        print("run `python scripts/contract_surface.py` to regenerate", file=sys.stderr)
        return 1
    print("contract surface: up to date")
    return 0


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="exit 1 when goldens are stale")
    parser.add_argument("--print", dest="show", choices=sorted(SECTIONS), help="print one section")
    args = parser.parse_args(list(argv) if argv is not None else None)

    payloads = _render()
    if args.show:
        print(json.dumps(payloads[args.show], indent=2, ensure_ascii=False))
        return 0
    if args.check:
        return _check(payloads)

    _write(payloads)
    for name in SECTIONS:
        unresolved = payloads[name]["unresolved"]
        print(f"{name:8s} {len(payloads[name]['items']):4d} items"
              + (f", {len(unresolved)} unresolved" if unresolved else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
