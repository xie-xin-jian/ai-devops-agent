"""P5 6a：MCP 工具目录并入 :class:`app.tools.registry.ToolRegistry`。

legacy 的 MCP 工具是"连接到 server 后动态塞进 ``ToolRegistry``"的运行时条目；
这里把这一步做成显式的两层接缝：

* :meth:`McpToolbox.refresh` 从 :class:`app.mcp.manager.McpManager` 拉取各 server 的
  ``catalog()``（名字 ``mcp__{server}__{tool}``、description、``inputSchema``），
  通过 ``ToolRegistry.add_items(replace=True)`` 并入注册器。策略元数据不来自
  server，而是由 :func:`app.tools.policy.get_policy` 对 ``mcp__*`` 名字动态给出
  （高风险、需审批），scope 检查始终留在本地安全边界；
* :meth:`McpToolbox.execute` 作为 ``ToolRegistry.pydantic_toolset(executor=...)``
  的异步执行器，把 ``mcp__{server}__{tool}`` 映射回 ``manager.call_tool(server,
  raw_tool, args)``，错误文本沿用 legacy 的 ``"MCP error: ..."`` 契约。

模块级不 import ``pydantic`` / ``pydantic_ai`` / ``mcp``（注册器与 manager 都是
延迟导入），零依赖 selfcheck 可直接 import。
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from app.tools.registry import ToolRegistry

__all__ = [
    "McpToolbox",
]


class McpToolbox:
    """把 ``McpManager`` 的工具目录接到 Pydantic AI 工具集。"""

    def __init__(
        self,
        manager: Any,
        *,
        registry: ToolRegistry | None = None,
        max_retries: int = 2,
    ) -> None:
        self.manager = manager
        self.registry = registry if registry is not None else ToolRegistry.from_items(())
        self._routes: dict[str, tuple[str, str]] = {}
        self._max_retries = int(max_retries)

    # ---- 目录 -----------------------------------------------------------
    async def refresh(self, *servers: str) -> list[str]:
        """拉取指定 server（缺省为全部已连接 server）的工具并注册。

        返回本次新增/替换的工具名（排序）；单个 server 拉取失败不影响其它 server
        （连接层错误文本已在 ``McpManager.catalog`` 收敛）。
        """

        names = [str(s) for s in (servers or self.manager.names()) if str(s)]
        added: list[str] = []
        for server in names:
            try:
                items = await self.manager.catalog(server)
            except Exception:  # noqa: BLE001 - 单 server 失败不拖垮整个刷新
                continue
            prepared: list[dict[str, Any]] = []
            for item in items or ():
                if not isinstance(item, Mapping):
                    continue
                name = str(item.get("name") or "").strip()
                if not name:
                    continue
                raw_tool = str(item.get("mcp_tool") or name)
                self._routes[name] = (str(item.get("server") or server), raw_tool)
                prepared.append(dict(item))
            if prepared:
                added.extend(self.registry.add_items(prepared, replace=True))
        return sorted(set(added))

    def routes(self) -> dict[str, tuple[str, str]]:
        """``mcp__server__tool`` → ``(server, raw_tool)`` 的只读副本。"""

        return dict(self._routes)

    def names(self) -> list[str]:
        return sorted(self._routes)

    # ---- 执行 -----------------------------------------------------------
    async def execute(self, name: str, arguments: Mapping[str, Any] | None = None) -> str:
        route = self._routes.get(str(name))
        if route is None:
            return f"MCP error: unknown tool '{name}'"
        server, tool = route
        return await self.manager.call_tool(server, tool, dict(arguments or {}))

    # ---- Pydantic AI 入口 -----------------------------------------------
    def tools(self) -> list[Any]:
        return self.registry.pydantic_tools(executor=self.execute)

    def toolset(self, *, max_retries: int | None = None) -> Any:
        """返回可直接传给 ``Agent(toolsets=[...])`` 的 ``FunctionToolset``。"""

        return self.registry.pydantic_toolset(
            executor=self.execute,
            max_retries=self._max_retries if max_retries is None else int(max_retries),
        )

    def merged_with(self, base: ToolRegistry) -> ToolRegistry:
        """把 MCP 绑定并入一个既有注册器（返回新注册器，原地不改 ``base``）。"""

        merged = ToolRegistry(
            list(base.list_tools()) + list(self.registry.list_tools())
        )
        return merged
