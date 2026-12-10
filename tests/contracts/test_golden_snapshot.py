"""CI guard: the frozen contract surface must not drift.

`scripts/contract_surface.py --check` recomputes the extracted surface from the
current source tree and compares it with `contracts/golden/*.json`.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def _run(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "contract_surface.py"), *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )


def test_golden_snapshot_is_up_to_date(repo_root: Path) -> None:
    result = _run(repo_root, "--check")
    assert result.returncode == 0, (
        f"contract surface drifted; run `python scripts/contract_surface.py` and review the diff.\n"
        f"{result.stdout}\n{result.stderr}"
    )


def test_manifest_matches_golden_files(repo_root: Path) -> None:
    import hashlib

    manifest = json.loads(
        (repo_root / "contracts" / "golden" / "manifest.json").read_text(encoding="utf-8")
    )
    for section, meta in manifest["sections"].items():
        data = (repo_root / "contracts" / "golden" / f"{section}.json").read_bytes()
        assert hashlib.sha256(data).hexdigest() == meta["sha256"], section


def test_sections_have_expected_shape(repo_root: Path) -> None:
    golden = repo_root / "contracts" / "golden"
    tools = json.loads((golden / "tools.json").read_text(encoding="utf-8"))
    events = json.loads((golden / "events.json").read_text(encoding="utf-8"))
    routes = json.loads((golden / "routes.json").read_text(encoding="utf-8"))
    config = json.loads((golden / "config.json").read_text(encoding="utf-8"))

    assert len(tools["items"]) >= 20
    assert all({"name", "required", "properties"} <= set(item) for item in tools["items"])
    assert {"text_delta", "tool_use", "tool_result", "done", "error"} <= {
        item["type"] for item in events["items"]
    }
    assert len(routes["items"]) >= 40
    assert len(config["items"]) >= 20
