"""配置契约（零依赖，AST 读取，不需要安装 pydantic）。

``.env.example`` 里写的每个键都必须真的被 ``Settings`` 读取。反向不强制（大量字段
有默认值），但**不允许示例里出现没人读的键**——那类键最危险：用户以为改了配置，
其实没有任何代码消费它。

``POSTGRES_*`` 是 docker-compose 的初始化变量，明确不进 Settings，单独 allowlist。
手工跑：``python tests/test_contract_env.py``。
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

ENV_EXAMPLE = ROOT / ".env.example"
SETTINGS = ROOT / "app" / "platform" / "settings.py"

#: 由 compose 消费、不进进程 Settings 的变量（只用来初始化 PG 容器）。
COMPOSE_ONLY = {"POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_PORT"}


def _env_keys() -> set[str]:
    keys: set[str] = set()
    for line in ENV_EXAMPLE.read_text(encoding="utf-8-sig").splitlines():
        match = re.match(r"^([A-Z][A-Z0-9_]*)=", line)
        if match:
            keys.add(match.group(1))
    return keys


def _settings_model() -> tuple[dict[str, str], dict[str, str]]:
    """``({field: annotation}, {field: env_alias})`` from the ``Settings`` class body."""

    tree = ast.parse(SETTINGS.read_text(encoding="utf-8-sig"))
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name != "Settings":
            continue
        annotations: dict[str, str] = {}
        aliases: dict[str, str] = {}
        for stmt in node.body:
            if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.target, ast.Name):
                continue
            name = stmt.target.id
            annotations[name] = ast.unparse(stmt.annotation)
            call = stmt.value
            if isinstance(call, ast.Call):
                for keyword in call.keywords:
                    if keyword.arg == "alias" and isinstance(keyword.value, ast.Constant):
                        aliases[name] = str(keyword.value.value).upper()
        return annotations, aliases
    raise AssertionError("settings.py 里找不到 Settings 类")


def test_every_documented_env_key_is_consumed() -> None:
    fields, aliases = _settings_model()
    accepted = {name.upper() for name in fields} | set(aliases.values())
    unknown = _env_keys() - accepted - COMPOSE_ONLY
    assert not unknown, f".env.example 中存在无人读取的键：{sorted(unknown)}"


def test_api_key_alias_maps_to_its_own_field() -> None:
    fields, aliases = _settings_model()
    assert aliases.get("api_key_plain") == "API_KEY", "API_KEY 别名必须落在 api_key_plain"
    assert "anthropic_api_key" in fields and "deepseek_api_key" in fields


def test_security_flags_are_booleans() -> None:
    annotations, _ = _settings_model()
    for name in ("sandbox_enabled", "enable_unsafe_mcp_shell", "enable_mock_mcp"):
        assert annotations[name] == "bool", f"{name} 必须是 bool（{annotations[name]}）"


if __name__ == "__main__":
    test_every_documented_env_key_is_consumed()
    test_api_key_alias_maps_to_its_own_field()
    test_security_flags_are_booleans()
    print("ok   contract-env")
