"""API 组合根（新入口 ``app.api.main:app``）。

旧入口 ``api/main.py`` 在 Phase 0 仍是行为来源；本包负责：

- 用 :class:`app.platform.settings.Settings` 初始化日志；
- 启动时校验两套配置读取路径一致（防止 ``load_dotenv(override=True)`` 静默漂移）；
- 提供 ``create_app()`` 组合根，Phase 3 起在此逐个挂载搬过来的路由。

零依赖约束：本包 ``__init__`` 不导入 fastapi/pydantic，只有访问 ``main.app``
或调用 ``main.create_app()`` 时才加载。
"""

from __future__ import annotations

__all__: list[str] = []
