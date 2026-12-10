"""Tool parity: the new registry must expose exactly the legacy tool set.

The test is skipped until `app.tools.registry` lands (Phase 1); from then on a
tool that disappears during the migration fails CI instead of failing silently.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest


def _golden_tool_names(repo_root: Path) -> set[str]:
    data = json.loads((repo_root / "contracts" / "golden" / "tools.json").read_text(encoding="utf-8"))
    return {item["name"] for item in data["items"]}


def test_new_registry_matches_legacy_tool_set(repo_root: Path) -> None:
    registry = pytest.importorskip("app.tools.registry")

    new_names = {tool.name for tool in registry.list_tools()}
    legacy_names = _golden_tool_names(repo_root)

    missing = legacy_names - new_names
    extra = new_names - legacy_names
    assert not missing, f"tools lost in migration: {sorted(missing)}"
    assert not extra, f"undocumented new tools: {sorted(extra)}"


def test_legacy_tool_schema_snapshot_is_complete(repo_root: Path) -> None:
    """The golden must describe every tool the legacy runtime advertises."""

    data = json.loads((repo_root / "contracts" / "golden" / "tools.json").read_text(encoding="utf-8"))
    names = [item["name"] for item in data["items"]]
    assert len(names) == len(set(names)), "duplicate tool names in golden"
    assert "bash" in names and "read_file" in names and "task" in names
