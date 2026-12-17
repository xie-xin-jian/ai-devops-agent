"""P1 2b：把 legacy ``ToolExecutor`` 接到框架注册壳上（副作用路径不变）。

``agent.ToolExecutor.execute(name, input, *, run_id, registry=, source=)`` 干三件事：
策略闸门、sandbox/target/bash 四条执行路径分发、handler 异常转文本。新注册壳
（:mod:`app.tools.registry`）已经负责参数校验与策略闸门，因此这里只做**调用适配**：

* 把 ``RunContext.executor`` 需要的 ``(name, arguments) -> str`` 签名接到
  ``ToolExecutor.execute``（run_id/source/registry 由适配器绑定）；
* ``asyncio.to_thread`` 包装，避免同步的 Bash/网络/沙箱阻塞事件循环；
* 返回 ``str(result.output)``，并把 legacy 的异常面保留（策略拒绝 ``PermissionError``
  转成 legacy 的 ``Policy denied: ...`` 文本；未知工具/非法输入 ``ValueError`` 原样抛）。

灰度开关按 ``docs/15-P1-工具迁移矩阵.md`` §5：``TOOL_BACKEND=legacy|new|both``
（默认 legacy）。``both`` 通过 :class:`DualToolBackend` 双跑对比：输出 JSON 归一化
后比较，差异交给 ``on_diff`` 回调；``mutating=True``（写文件/目标机操作）时
**只跑主路径**，避免双写。
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol

__all__ = [
    "TOOL_BACKENDS",
    "DualRunRecord",
    "DualToolBackend",
    "LegacyToolBackend",
    "ToolExecutorFn",
    "legacy_executor_fn",
    "normalize_tool_output",
    "tool_backend_from_env",
]

TOOL_BACKENDS = ("legacy", "new", "both")


class _Executor(Protocol):  # pragma: no cover - typing only
    def execute(
        self,
        tool_name: str,
        tool_input: dict,
        *,
        run_id: str,
        registry: Any = None,
        source: str | None = None,
    ) -> Any: ...


ToolExecutorFn = Callable[[str, dict[str, Any]], Any]
DiffCallback = Callable[["DualRunRecord"], None]


def tool_backend_from_env(environ: Mapping[str, str] | None = None) -> str:
    """读取 ``TOOL_BACKEND``（默认 legacy）；非法值直接报错，不做静默回退。"""

    source = os.environ if environ is None else environ
    raw = str(source.get("TOOL_BACKEND", "legacy") or "legacy").strip().lower()
    if raw not in TOOL_BACKENDS:
        raise ValueError(
            f"invalid TOOL_BACKEND={raw!r}; expected one of {', '.join(TOOL_BACKENDS)}"
        )
    return raw


class LegacyToolBackend:
    """``ToolExecutor.execute`` 的调用适配器（绑定 run_id/source/registry）。"""

    def __init__(
        self,
        executor: _Executor,
        *,
        run_id: str = "",
        source: str = "chat",
        registry: Any = None,
        use_thread: bool = True,
    ) -> None:
        self.executor = executor
        self.run_id = str(run_id or "")
        self.source = source
        self.registry = registry
        self.use_thread = bool(use_thread)

    def call(self, tool_name: str, arguments: Mapping[str, Any]) -> str:
        payload = dict(arguments or {})
        try:
            result = self.executor.execute(
                tool_name,
                payload,
                run_id=self.run_id,
                registry=self.registry,
                source=self.source,
            )
            return str(getattr(result, "output", result))
        except PermissionError as exc:
            return f"Policy denied: {exc}"

    async def __call__(self, tool_name: str, arguments: Mapping[str, Any]) -> str:
        if not self.use_thread:
            return self.call(tool_name, arguments)
        return await asyncio.to_thread(self.call, tool_name, arguments)


def legacy_executor_fn(
    executor: _Executor,
    *,
    run_id: str = "",
    source: str = "chat",
    registry: Any = None,
) -> LegacyToolBackend:
    """构造可传给 ``build_agent(executor=...)`` / ``RunContext.executor`` 的异步执行器。"""

    return LegacyToolBackend(
        executor, run_id=run_id, source=source, registry=registry
    )


def normalize_tool_output(output: Any) -> Any:
    """双跑对比口径：能解析成 JSON 的按 JSON 结构比较，否则按字符串比较。"""

    text = str(output)
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return text


@dataclass(frozen=True)
class DualRunRecord:
    """一次双跑对比结果（差异会写入调用方回调 / progress-log notes）。"""

    tool_name: str
    arguments: dict[str, Any]
    primary_output: Any
    secondary_output: Any = None
    same: bool = True
    skipped_secondary: bool = False
    error: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class DualToolBackend:
    """``TOOL_BACKEND=both``：主路径（新）跑完再跑对照路径（legacy），只返回主路径结果。

    * ``mutating=True`` 时只跑主路径（副作用工具不能双写，见 docs/15 §5）。
    * 主路径抛异常时记录 error 并原样抛出；对照路径异常记为差异（以主路径为准）。
    """

    def __init__(
        self,
        primary: ToolExecutorFn,
        secondary: ToolExecutorFn,
        *,
        mutating: bool | Callable[[str, Mapping[str, Any]], bool] = False,
        on_diff: DiffCallback | None = None,
    ) -> None:
        self.primary = primary
        self.secondary = secondary
        self.mutating = mutating
        self.on_diff = on_diff

    def _skip_secondary(self, tool_name: str, payload: Mapping[str, Any]) -> bool:
        if callable(self.mutating):
            return bool(self.mutating(tool_name, payload))
        return bool(self.mutating)

    async def _maybe_await(self, value: Any) -> Any:
        if hasattr(value, "__await__"):
            return await value
        return value

    async def __call__(self, tool_name: str, arguments: Mapping[str, Any]) -> str:
        payload = dict(arguments or {})
        try:
            primary_output = await self._maybe_await(self.primary(tool_name, payload))
        except Exception as exc:
            record = DualRunRecord(
                tool_name=tool_name,
                arguments=payload,
                primary_output=None,
                same=False,
                skipped_secondary=True,
                error=f"primary failed: {exc}",
            )
            self._emit(record)
            raise

        if self._skip_secondary(tool_name, payload):
            return str(primary_output)

        try:
            secondary_output = await self._maybe_await(
                self.secondary(tool_name, payload)
            )
            same = normalize_tool_output(primary_output) == normalize_tool_output(
                secondary_output
            )
            record = DualRunRecord(
                tool_name=tool_name,
                arguments=payload,
                primary_output=primary_output,
                secondary_output=secondary_output,
                same=same,
            )
        except Exception as exc:  # 对照路径故障按差异记录，主路径结果照常返回
            record = DualRunRecord(
                tool_name=tool_name,
                arguments=payload,
                primary_output=primary_output,
                same=False,
                error=f"secondary failed: {exc}",
            )
        if not record.same:
            self._emit(record)
        return str(primary_output)

    def _emit(self, record: DualRunRecord) -> None:
        if self.on_diff is None:
            return
        try:
            self.on_diff(record)
        except Exception:  # noqa: BLE001 - 对比是旁路
            pass
