"""新 API 组合根（Phase 0 切片 1d 第一刀：零行为变更）。

## 为什么是"重新挂载"而不是"重写入口"

旧入口 ``api/main.py`` 是一个 388 行的模块级对象：路由、中间件、lifespan、
startup 恢复、cron 线程都在 import 时构建。第一刀的目标**不是**搬走这些行为，
而是先把"入口"换成新包，同时把两件新代码真正需要的东西接上：

1. **日志**：由 :func:`app.platform.logging.configure_logging` 用 Settings 初始化
   （structlog 缺失时静默降级为 stdlib，输出路径与旧实现一致）；
2. **配置一致性闸门**：启动时比较 Settings 与 legacy ``agent.platform.config``
   的 ``allowed_origins`` / ``api_auth_roles`` / ``workdir``。两者不一致就直接失败 ——
   legacy 的 ``load_dotenv(override=True)`` 会覆盖真实环境变量，这种漂移以前只能
   在生产上靠现象发现。

行为等价性由"同一个路由对象/同一份中间件栈"保证，不靠复制粘贴：
``create_app()`` 复制 legacy app 的 route 列表、middleware 定义与 exception
handlers，因此 URL 表、依赖注入、鉴权顺序都与旧入口逐字节一致。

Phase 3 起路由本体逐个搬进 ``app/api/routes/``，届时逐个删除对本模块
``_legacy_app()`` 的依赖；搬完后本模块只剩组合逻辑。

入口用法（部署切换项，代码先行）：``uvicorn app.api.main:app``。
``api/main.py`` 保留不动，随时可切回。
"""

from __future__ import annotations

from typing import Any


def create_app(settings: Any | None = None) -> Any:
    """构建 ASGI 应用：初始化日志、校验配置一致性、复用旧 app 的全部行为。"""

    from fastapi import FastAPI

    from app.platform.logging import setup_safe

    settings = settings if settings is not None else _settings()
    setup_safe(str(getattr(settings, "log_level", None) or "INFO"))
    legacy = _legacy_app(settings)
    return _clone(legacy, FastAPI)


def _settings() -> Any:
    from app.platform.settings import get_settings

    return get_settings()


def _legacy_app(settings: Any) -> Any:
    from api.main import app as legacy_app

    _assert_config_parity(settings)
    return legacy_app


def _assert_config_parity(settings: Any) -> None:
    """两套配置读取路径必须得出同一组值；不一致说明有一边读到了不同的 env。

    这不是"多此一举的断言"：``load_dotenv(override=True)`` 会覆盖真实环境变量，
    而 Settings 走 pydantic-settings 的 env 解析。两者不一致时，最危险的不是报错，
    而是**静默**运行在错误的仓库目录或 CORS 白名单上。
    """

    from agent.platform import config as legacy_config

    problems: list[str] = []

    legacy_origins = [str(item) for item in getattr(legacy_config, "ALLOWED_ORIGINS", [])]
    new_origins = [str(item) for item in getattr(settings, "allowed_origins", [])]
    if legacy_origins != new_origins:
        problems.append(
            f"allowed_origins: legacy={legacy_origins!r} settings={new_origins!r}"
        )

    legacy_roles = sorted(str(item) for item in getattr(legacy_config, "API_AUTH_ROLES", []))
    new_roles = sorted(str(item) for item in getattr(settings, "api_auth_roles", []) or [])
    if legacy_roles != new_roles:
        problems.append(f"api_auth_roles: legacy={legacy_roles!r} settings={new_roles!r}")

    legacy_workdir = str(getattr(legacy_config, "WORKDIR", ""))
    new_workdir = str(getattr(settings, "workdir", ""))
    if legacy_workdir and new_workdir and legacy_workdir != new_workdir:
        problems.append(f"workdir: legacy={legacy_workdir!r} settings={new_workdir!r}")

    if problems:
        raise RuntimeError(
            "配置漂移：新 Settings 与 legacy config 不一致，拒绝启动（先修 env 读取顺序）：\n  "
            + "\n  ".join(problems)
        )


def _clone(legacy: Any, fastapi_cls: Any) -> Any:
    """复制 legacy app 的路由/中间件/异常处理器，得到一个行为等价的新 app。"""

    app = fastapi_cls(
        title=legacy.title,
        version=legacy.version,
        lifespan=legacy.router.lifespan_context,
        # 路由表随后被整体替换，这些开关保持与 legacy 默认一致即可。
        openapi_url=legacy.openapi_url,
        docs_url=legacy.docs_url,
        redoc_url=legacy.redoc_url,
        swagger_ui_oauth2_redirect_url=legacy.swagger_ui_oauth2_redirect_url,
    )
    # 直接复用同一批 route 对象：不重新注册、不复制装饰器，URL 表不可能漂移。
    app.router.routes = list(legacy.router.routes)

    # ``add_middleware`` 是 insert(0)；按 legacy 列表的逆序重放即可还原同一顺序
    # （legacy.user_middleware[0] 是外层中间件）。
    for middleware in reversed(list(legacy.user_middleware)):
        app.add_middleware(
            middleware.cls,
            *list(middleware.args),
            **dict(middleware.kwargs),
        )

    app.exception_handlers = dict(legacy.exception_handlers)
    app.dependency_overrides.update(legacy.dependency_overrides)
    return app


def __getattr__(name: str) -> Any:
    """``uvicorn app.api.main:app`` 在首次访问时才构建应用（延迟导入 fastapi）。"""

    if name == "app":
        global app
        app = create_app()
        return app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["create_app", "app"]
