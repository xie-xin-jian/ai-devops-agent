"""Dependency-free self check (Phase 0).

Runs with the plain standard library, so it works in environments where the
third-party stack cannot be installed. Covers the pieces that are pure Python:
SSE framing, the error taxonomy, and the frozen contract surface.

    python scripts/selfcheck.py            # exits 1 on failure
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def check_sse() -> None:
    from app.api import sse

    frame = sse.format_sse(
        {"type": "text_delta", "delta": "你好\nworld", "turn": 1}, event_id=7
    )
    assert frame.startswith("id: 7\n"), frame
    assert "retry: 3000" in frame, frame
    assert frame.endswith("\n\n"), frame
    payload = json.loads(frame.split("data: ", 1)[1].strip())
    assert payload == {"type": "text_delta", "delta": "你好\nworld", "turn": 1}, payload
    assert "\\u4f60" not in frame, "payload must stay UTF-8, not ascii-escaped"
    assert "\n\n" not in frame.split("data: ", 1)[1].strip()

    assert sse.parse_last_event_id({"Last-Event-ID": "12"}) == 12
    assert sse.parse_last_event_id({"last-event-id": "oops"}) is None
    assert sse.parse_last_event_id({}) is None
    assert sse.is_resume({"Last-Event-ID": "0"}) is True


def check_errors() -> None:
    from app.platform import errors

    denied = errors.PolicyDenied("blocked", scope="tool")
    assert denied.to_payload() == {
        "code": "policy_denied",
        "message": "blocked",
        "context": {"scope": "tool"},
    }
    assert denied.http_status == 403
    assert errors.AppError().code is errors.ErrorCode.INTERNAL
    assert len(list(errors.ErrorCode)) == 23
    assert errors.HTTP_STATUS[errors.ErrorCode.CANCELLED] == 499


def check_settings_parity() -> None:
    """Every env var the legacy code reads must be a field on the new Settings.

    Uses AST only, so it runs without pydantic installed.
    """

    import ast

    settings_src = (ROOT / "app" / "platform" / "settings.py").read_text(encoding="utf-8-sig")
    tree = ast.parse(settings_src)
    settings_cls = next(
        node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Settings"
    )
    fields = {
        node.target.id
        for node in settings_cls.body
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
    }
    # API_KEY is the only legacy name whose field is spelled differently (alias).
    aliases = {"API_KEY": "api_key_plain"}

    config = json.loads((ROOT / "contracts" / "golden" / "config.json").read_text(encoding="utf-8"))
    legacy = [item["name"] for item in config["items"]]
    missing = [
        name for name in legacy if aliases.get(name, name.lower()) not in fields
    ]
    assert not missing, f"Settings is missing legacy env vars: {missing}"
    assert "api_key" in {
        node.name for node in settings_cls.body if isinstance(node, ast.FunctionDef)
    }, "Settings.api_key fallback property is part of the contract"


def check_contract_surface() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "contract_surface.py"), "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def main() -> int:
    checks = [
        ("sse", check_sse),
        ("errors", check_errors),
        ("settings-parity", check_settings_parity),
        ("contracts", check_contract_surface),
    ]
    failed = 0
    for name, fn in checks:
        try:
            fn()
            print(f"ok   {name}")
        except Exception as exc:  # noqa: BLE001 - self check reports everything
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
