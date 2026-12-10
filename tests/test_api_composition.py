"""组合根行为等价性测试。

分两层：

1. **零依赖**（本机能跑）：静态断言 ``app/api/main.py`` 的组合策略没有被悄悄
   换成"重新注册一遍路由"或"手写中间件顺序"；
2. **有 fastapi 时**（CI / 安装依赖后）：把新 app 与 legacy app 的 route 签名、
   中间件顺序、异常处理器逐项比对 —— 这是"零行为变更"的直接证据。

手工跑：``python tests/test_api_composition.py``。
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MAIN = ROOT / "app" / "api" / "main.py"


def _tree() -> ast.Module:
    return ast.parse(MAIN.read_text(encoding="utf-8-sig"))


def test_composition_root_contract() -> None:
    tree = _tree()
    functions = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    assert {"create_app", "_clone", "_assert_config_parity", "__getattr__"} <= functions

    source = MAIN.read_text(encoding="utf-8-sig")
    # 复用同一批 route 对象，而不是重新 include_router（后者会产生两份实现）。
    assert "app.router.routes = list(legacy.router.routes)" in source
    # 中间件按逆序重放，才能还原 legacy.user_middleware 的顺序。
    assert "reversed(list(legacy.user_middleware))" in source
    assert "setup_safe" in source
    assert "include_router" not in source, "第一刀不得重新注册路由"


def test_config_parity_fails_fast_on_drift() -> None:
    try:
        import dotenv  # noqa: F401
    except ImportError:
        return  # legacy config 需要 python-dotenv；本机无依赖时由 CI 执行

    from types import SimpleNamespace

    from app.api.main import _assert_config_parity
    from agent.platform import config as legacy_config

    good = SimpleNamespace(
        allowed_origins=list(legacy_config.ALLOWED_ORIGINS),
        api_auth_roles=list(getattr(legacy_config, "API_AUTH_ROLES", [])),
        workdir=str(legacy_config.WORKDIR),
    )
    _assert_config_parity(good)  # 一致时不得抛错

    bad = SimpleNamespace(
        allowed_origins=["https://wrong.example"],
        api_auth_roles=[],
        workdir=str(legacy_config.WORKDIR),
    )
    try:
        _assert_config_parity(bad)
    except RuntimeError as exc:
        assert "配置漂移" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("CORS 白名单不一致时必须拒绝启动")


def test_legacy_entrypoint_still_available() -> None:
    """``api/main.py`` 必须保持原样可用，回滚只需切 uvicorn 目标。"""

    source = (ROOT / "api" / "main.py").read_text(encoding="utf-8-sig")
    assert "\napp = FastAPI(" in source


def test_clone_is_route_identical_when_fastapi_available() -> None:
    try:
        import fastapi  # noqa: F401
    except ImportError:
        return  # 本机无 fastapi：由 CI 执行这一段

    from api.main import app as legacy
    from app.api.main import create_app

    app = create_app()

    def signature(target):
        rows = []
        for route in target.router.routes:
            rows.append(
                (
                    type(route).__name__,
                    getattr(route, "path", None),
                    tuple(sorted(getattr(route, "methods", None) or ())),
                )
            )
        return rows

    assert signature(app) == signature(legacy), "route 表必须逐项一致"
    assert [mw.cls for mw in app.user_middleware] == [mw.cls for mw in legacy.user_middleware]
    assert set(app.exception_handlers) == set(legacy.exception_handlers)
    assert app.title == legacy.title and app.version == legacy.version


if __name__ == "__main__":
    test_composition_root_contract()
    test_config_parity_fails_fast_on_drift()
    test_legacy_entrypoint_still_available()
    test_clone_is_route_identical_when_fastapi_available()
    print("ok   api-composition")
