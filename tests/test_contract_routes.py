"""路由表契约（零依赖）。

golden 是从 ``api/main.py`` 与 ``api/routes/*.py`` 的 AST 抽取结果
（``scripts/contract_surface.py --check`` 负责哈希复核）。本文件补语义层：

- 路由数量/唯一性（防止装饰器写重复或漏挂）；
- 每个 handler 都能在某个已知源文件里找到；
- 入口文件的内联端点一个都不能少（chat/stream/cancel 这些 SSE 相关必须在表里）。
手工跑：``python tests/test_contract_routes.py``。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

GOLDEN = ROOT / "contracts" / "golden" / "routes.json"

#: SSE/会话相关内联端点：前端与 CLI 直接依赖，不能从路由表消失。
REQUIRED_INLINE = [
    "/",
    "/health",
    "/tools",
    "/api/chat/",
    "/api/chat/stream",
    "/api/chat/cancel",
    "/api/messages/",
    "/api/chat/sessions",
    "/api/chat/sessions/{session_id}/rename",
    "/api/reset/",
]


def _items() -> list[dict]:
    return json.loads(GOLDEN.read_text(encoding="utf-8"))["items"]


def test_route_table_is_complete_and_unique() -> None:
    data = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert not data.get("unresolved"), f"抽取器有未解析路由：{data['unresolved']}"
    items = data["items"]
    assert len(items) == 52, f"路由数变化（{len(items)}）：如属预期请刷新 golden 并在 MR 说明"
    keys = [(item["method"], item["path"], item["handler"], item["source"]) for item in items]
    assert len(keys) == len(set(keys)), "存在重复路由"
    for item in items:
        assert item["path"].startswith("/"), item
        assert item["method"].isupper(), item


def test_every_route_has_a_known_source() -> None:
    known = {"api/main.py"} | {
        f"api/routes/{path.name}" for path in (ROOT / "api" / "routes").glob("*.py")
    }
    unknown = {item["source"] for item in _items()} - known
    assert not unknown, f"路由定义在未知文件：{sorted(unknown)}"


def test_inline_sse_endpoints_stay_in_table() -> None:
    paths = {item["path"] for item in _items()}
    missing = [path for path in REQUIRED_INLINE if path not in paths]
    assert not missing, f"内联端点从路由表消失：{missing}"


def test_handler_names_are_snake_case() -> None:
    for item in _items():
        assert re.fullmatch(r"[a-z][a-z0-9_]*", item["handler"]), item["handler"]


if __name__ == "__main__":
    test_route_table_is_complete_and_unique()
    test_every_route_has_a_known_source()
    test_inline_sse_endpoints_stay_in_table()
    test_handler_names_are_snake_case()
    print("ok   contract-routes")
