"""Tool parity: the new registry must expose exactly the legacy tool set.

The golden ``tools.json`` holds the statically extractable schemas (the
module-level ``*_SCHEMA`` constants). The business tools are built inside
methods, so they are absent from the AST snapshot; the full legacy runtime set
(49 tools) is recorded in ``app/tools/catalog.json`` and is compared against
the legacy runtime registry when the dependency stack is importable.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest


def _golden_tool_names(repo_root: Path) -> set[str]:
    data = json.loads((repo_root / "contracts" / "golden" / "tools.json").read_text(encoding="utf-8"))
    return {item["name"] for item in data["items"]}


def _catalog_tool_names(repo_root: Path) -> set[str]:
    data = json.loads((repo_root / "app" / "tools" / "catalog.json").read_text(encoding="utf-8"))
    return {item["name"] for item in data["tools"]}


def test_new_registry_matches_legacy_tool_set(repo_root: Path) -> None:
    registry = pytest.importorskip("app.tools.registry")

    new_names = {tool.name for tool in registry.ToolRegistry.from_catalog().list_tools()}
    legacy_names = _catalog_tool_names(repo_root)

    missing = legacy_names - new_names
    extra = new_names - legacy_names
    assert not missing, f"tools lost in migration: {sorted(missing)}"
    assert not extra, f"undocumented new tools: {sorted(extra)}"


def test_static_golden_is_subset_of_catalog(repo_root: Path) -> None:
    """Every AST-extracted schema must be one of the legacy tools."""

    golden = _golden_tool_names(repo_root)
    catalog = _catalog_tool_names(repo_root)
    assert golden <= catalog, f"golden names missing from catalog: {sorted(golden - catalog)}"
    assert {"bash", "read_file", "write_file", "target_deploy"} <= golden


def test_legacy_tool_schema_snapshot_is_wellformed(repo_root: Path) -> None:
    """The static golden has unique names and the key tools the model sees."""

    data = json.loads((repo_root / "contracts" / "golden" / "tools.json").read_text(encoding="utf-8"))
    names = [item["name"] for item in data["items"]]
    assert len(names) == len(set(names)), "duplicate tool names in golden"
    for item in data["items"]:
        assert {"name", "required", "properties"} <= set(item), item.get("name")
        assert isinstance(item["required"], list) and isinstance(item["properties"], dict)


def test_catalog_covers_legacy_builtin_registry(repo_root: Path) -> None:
    """Static builtin schemas must all be in the catalog.

    ``ToolRegistry.builtin()`` only holds the 24 module-level schemas; the 25
    business tools are registered by mixins when an agent instance starts and
    are extracted into the catalog by ``scripts/tool_catalog.py``.
    """

    legacy = pytest.importorskip("agent.tools.registry")
    runtime = set(legacy.ToolRegistry.builtin().names())
    catalog = _catalog_tool_names(repo_root)
    assert runtime <= catalog, f"builtin tools missing from catalog: {sorted(runtime - catalog)}"
    assert len(catalog) == 49
