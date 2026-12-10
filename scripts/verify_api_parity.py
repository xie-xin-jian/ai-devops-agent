"""运行时等价性验证：新组合根 vs legacy 入口（需要 fastapi；CI 里跑）。

本机没有 fastapi 时打印 SKIP 并返回 0，所以可以安全地放进本地脚本链。

    python scripts/verify_api_parity.py            # 人读输出
    python scripts/verify_api_parity.py --json     # 机器可读

比对四样东西（任何一项不一致 → exit 1）：
1. route 签名（类名 + path + methods），顺序敏感；
2. user_middleware 的类序列（顺序即执行顺序）；
3. exception_handlers 的 key 集合；
4. 生成的 OpenAPI 文档（paths/operationId 一并比对，最接近"线上契约"）。

这是 `app.api.main:app` 可以替换 `api.main:app` 的硬证据，也是 Phase 0 的
"零行为变更"验收项。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _signature(app) -> dict:
    routes = []
    for route in app.router.routes:
        routes.append(
            {
                "kind": type(route).__name__,
                "path": getattr(route, "path", None),
                "methods": sorted(getattr(route, "methods", None) or ()),
                "name": getattr(route, "name", None),
            }
        )
    return {
        "routes": routes,
        "middleware": [mw.cls.__module__ + "." + mw.cls.__qualname__ for mw in app.user_middleware],
        "exception_handlers": sorted(
            f"{exc.__module__}.{exc.__qualname__}" for exc in app.exception_handlers
        ),
        "title": app.title,
        "version": app.version,
    }


def _diff(expected: dict, actual: dict) -> list[str]:
    problems: list[str] = []
    for key in ("title", "version", "middleware", "exception_handlers"):
        if expected[key] != actual[key]:
            problems.append(f"{key}: legacy={expected[key]!r} new={actual[key]!r}")

    if len(expected["routes"]) != len(actual["routes"]):
        problems.append(f"route 数不同：legacy={len(expected['routes'])} new={len(actual['routes'])}")
    for index, (left, right) in enumerate(zip(expected["routes"], actual["routes"])):
        if left != right:
            problems.append(f"route[{index}] 不同：legacy={left} new={right}")
    return problems


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:  # pragma: no cover - Windows cp1252 console
        pass

    try:
        import fastapi  # noqa: F401
    except ImportError:
        print("SKIP verify-api-parity: 本机没有 fastapi（CI 会执行真正的比对）")
        return 0

    from api.main import app as legacy
    from app.api.main import create_app

    new = create_app()
    problems = _diff(_signature(legacy), _signature(new))

    legacy_openapi = legacy.openapi()
    new_openapi = new.openapi()
    if legacy_openapi != new_openapi:
        problems.append("OpenAPI 文档不同（paths/operationId/schema 有漂移）")

    if problems:
        for line in problems:
            print(f"FAIL {line}")
        return 1

    print(f"ok   verify-api-parity: {len(_signature(new)['routes'])} routes, "
          f"{len(new.user_middleware)} middleware, OpenAPI identical")
    if "--json" in sys.argv:
        print(json.dumps({"routes": len(_signature(new)["routes"])}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
