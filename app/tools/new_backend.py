"""P1 2b：新执行后端 —— Pydantic AI 注册壳直接调用 handler，不经 legacy ``ToolExecutor.execute``。

职责划分与 legacy ``ToolExecutor`` 逐条对齐（docs/15 §8 execution_contract）：

* **策略/审批**：由注册壳（:mod:`app.tools.registry` + ``RunContext.authorize``）负责；
  本层不再重复闸门（否则 ``TOOL_BACKEND=both`` 双跑会双判，且 ``new`` 路径会二次拒绝）。
* **执行路径**（与 legacy 四条一致）：
  - ``mode=handler``：``handler(**arguments)``；
  - ``mode=target``：``handler(target_id=..., **arguments)``；
  - ``mode=sandbox``：``SandboxManager`` 的 read_file/write_file/edit_file/glob；
  - ``mode=bash``：``run_host_bash``（默认 cwd = 目标根或 WORKDIR，超时取绑定策略）。
* **错误面**：handler 的 ``TypeError`` → ``"Error: {exc}"`` 文本；未知工具 ``ValueError``；
  沙箱不可用/沙箱工具失败 → legacy 同文案。
* **handler 来源（I5 实现函数不改）**：优先取注入的 legacy handler 注册表
  （business mixin 的闭包只能这样拿）；没有注册表时，对 ``module_function`` 绑定按
  ``bindings.json`` 的模块路径直接 import 解析。
"""

from __future__ import annotations

import asyncio
import importlib
import os
from pathlib import Path
from typing import Any, Callable, Mapping

from app.tools.bindings import (
    KIND_MODULE,
    MODE_BASH,
    MODE_HANDLER,
    MODE_SANDBOX,
    MODE_TARGET,
    Bindings,
    load as load_bindings,
)
from app.tools.legacy_backend import (
    TOOL_BACKENDS,
    DualToolBackend,
    LegacyToolBackend,
    legacy_executor_fn,
)

__all__ = [
    "NewToolBackend",
    "new_backend_from_env",
    "select_tool_backend",
]

_SANDBOX_TOOL_NAMES = frozenset({"read_file", "write_file", "edit_file", "glob"})


def _module_name(binding_module: str) -> str:
    raw = str(binding_module or "").strip()
    if raw.endswith(".py"):
        raw = raw[:-3]
    return raw.replace("/", ".").replace("\\", ".")


class NewToolBackend:
    """新执行壳：把 ``(tool_name, arguments)`` 映射到 handler / 执行路径。

    与 :class:`app.tools.legacy_backend.LegacyToolBackend` 保持同签名（异步 ``__call__``
    交给 ``RunContext.executor`` 使用），便于 ``TOOL_BACKEND=new|both`` 直接切换。
    """

    def __init__(
        self,
        *,
        handler_registry: Any = None,
        handlers: Mapping[str, Callable[..., Any]] | None = None,
        bindings: Bindings | None = None,
        sandbox_manager: Any = None,
        sandbox_source: str = "",
        target_id: str = "",
        audit: Callable[..., None] | None = None,
        principal_id: str = "",
        workdir: str | Path | None = None,
        run_id: str = "",
        source: str = "chat",
        use_thread: bool = True,
    ) -> None:
        self.handler_registry = handler_registry
        self._handlers = dict(handlers or {})
        self._bindings = bindings if bindings is not None else load_bindings()
        self.sandbox_manager = sandbox_manager
        self.sandbox_source = str(sandbox_source or "")
        self.target_id = str(target_id or "")
        self.audit = audit
        self.principal_id = str(principal_id or "")
        self._workdir = workdir
        self.run_id = str(run_id or "")
        self.source = source
        self.use_thread = bool(use_thread)

    # ------------------------------------------------------------------ binding
    @property
    def bindings(self) -> Bindings:
        return self._bindings

    def binding(self, tool_name: str):
        return self._bindings.get(tool_name)

    def is_mutating(self, tool_name: str) -> bool:
        binding = self.binding(tool_name)
        if binding is None:
            return True
        return not binding.read_only

    # ------------------------------------------------------------------ helpers
    @property
    def workdir(self) -> str:
        if self._workdir is not None:
            return str(self._workdir)
        from agent.platform.config import WORKDIR

        return str(WORKDIR)

    @property
    def _sandbox(self) -> Any:
        if self.sandbox_manager is None:
            from agent.sandbox.manager import SandboxManager

            self.sandbox_manager = SandboxManager()
        return self.sandbox_manager

    def _resolve_handler(self, tool_name: str, binding: Any) -> Callable[..., Any]:
        handler = self._handlers.get(tool_name)
        if callable(handler):
            return handler
        registry = self.handler_registry
        if registry is not None:
            getter = getattr(registry, "get", None)
            spec = getter(tool_name) if callable(getter) else None
            if spec is not None and callable(getattr(spec, "handler", None)):
                return spec.handler
        if binding.handler_kind == KIND_MODULE and binding.handler_function:
            module = importlib.import_module(_module_name(binding.handler_module))
            resolved = getattr(module, binding.handler_function, None)
            if callable(resolved):
                return resolved
        raise ValueError(f"No executor registered for tool '{tool_name}'")

    def _ensure_sandbox_workspace(self, run_id: str, *, source: str | None = None):
        manager = self._sandbox
        getter = getattr(manager, "get", None)
        session = getter(run_id) if callable(getter) else None
        if session is not None:
            return session
        if self.audit:
            self.audit(
                "sandbox.creating",
                "Creating sandbox workspace",
                result="success",
                severity="info",
                actor="agent",
                correlation_id=run_id,
                payload={"base_dir": str(getattr(manager, "base_dir", ""))},
            )
        from agent.sandbox.manager import SandboxUnavailable

        try:
            session = manager.create(
                run_id,
                source_workspace=self.sandbox_source or None,
                owner_id=self.principal_id,
                source=source or self.source or "chat",
            )
        except SandboxUnavailable as exc:
            if self.audit:
                self.audit(
                    "sandbox.failed",
                    "Sandbox workspace unavailable",
                    summary=str(exc),
                    result="failed",
                    severity="high",
                    actor="agent",
                    correlation_id=run_id,
                )
            raise
        if self.audit:
            self.audit(
                "sandbox.created",
                "Sandbox workspace created",
                result="success",
                severity="info",
                actor="agent",
                correlation_id=run_id,
                payload=session.to_dict() if hasattr(session, "to_dict") else {},
            )
        return session

    def _run_sandboxed_tool(
        self, run_id: str, tool_name: str, tool_input: dict[str, Any]
    ) -> str:
        from agent.sandbox.manager import SandboxUnavailable

        manager = self._sandbox
        try:
            if tool_name == "read_file":
                return manager.read_file(
                    run_id,
                    tool_input.get("path", ""),
                    limit=tool_input.get("limit"),
                    offset=tool_input.get("offset", 0),
                )
            if tool_name == "write_file":
                return manager.write_file(
                    run_id,
                    tool_input.get("path", ""),
                    tool_input.get("content", ""),
                )
            if tool_name == "edit_file":
                return manager.edit_file(
                    run_id,
                    tool_input.get("path", ""),
                    tool_input.get("old_text", ""),
                    tool_input.get("new_text", ""),
                )
            if tool_name == "glob":
                return manager.glob(run_id, tool_input.get("pattern", ""))
        except SandboxUnavailable as exc:
            return f"Error: Sandbox workspace unavailable: {exc}"
        except Exception as exc:  # noqa: BLE001 - legacy 同文案
            return f"Error: sandbox tool failed: {exc}"
        raise ValueError(f"Tool '{tool_name}' is not supported in Sandbox")

    # ------------------------------------------------------------------ execute
    def call(self, tool_name: str, arguments: Mapping[str, Any]) -> str:
        if not isinstance(arguments, Mapping):
            raise ValueError(f"Invalid input for tool '{tool_name}'")
        payload = dict(arguments)
        binding = self.binding(tool_name)
        if binding is None:
            raise ValueError(f"No executor registered for tool '{tool_name}'")
        handler = self._resolve_handler(tool_name, binding)

        if binding.mode == MODE_SANDBOX and binding.sandbox_required:
            self._ensure_sandbox_workspace(self.run_id, source=self.source)
            return str(self._run_sandboxed_tool(self.run_id, tool_name, payload))

        if binding.mode == MODE_BASH:
            target_root = ""
            if self.target_id:
                from agent.targets.store import TargetStore

                target = TargetStore().get(self.target_id)
                if target is not None:
                    target_root = getattr(target, "root", "") or ""
            from agent.tools.shell import run_host_bash

            output = run_host_bash(
                payload.get("command", ""),
                cwd=payload.get("cwd"),
                default_cwd=target_root or self.workdir,
                timeout=binding.timeout_seconds,
            )
            return str(output)

        try:
            if binding.mode == MODE_TARGET or binding.target_id_injected:
                output = handler(target_id=self.target_id, **payload)
            elif binding.mode == MODE_HANDLER:
                output = handler(**payload)
            else:  # pragma: no cover - bindings.json 校验后不会到这里
                raise ValueError(f"Unknown execution mode {binding.mode!r}")
        except TypeError as exc:
            output = f"Error: {exc}"
        return str(output)

    async def __call__(self, tool_name: str, arguments: Mapping[str, Any]) -> str:
        if not self.use_thread:
            return self.call(tool_name, arguments)
        return await asyncio.to_thread(self.call, tool_name, arguments)


def new_backend_from_env(
    environ: Mapping[str, str] | None = None,
    *,
    run_id: str = "",
    **kwargs: Any,
) -> NewToolBackend:
    """``TOOL_BACKEND=new`` 时构造新执行壳（run_id 绑定本次 run）。"""

    source = os.environ if environ is None else environ
    raw = str(source.get("TOOL_BACKEND", "new") or "new").strip().lower()
    if raw not in TOOL_BACKENDS:
        raise ValueError(
            f"invalid TOOL_BACKEND={raw!r}; expected one of {', '.join(TOOL_BACKENDS)}"
        )
    return NewToolBackend(run_id=run_id, **kwargs)


def select_tool_backend(
    backend: str,
    *,
    legacy_executor: Any = None,
    handler_registry: Any = None,
    handlers: Mapping[str, Callable[..., Any]] | None = None,
    bindings: Bindings | None = None,
    sandbox_manager: Any = None,
    sandbox_source: str = "",
    target_id: str = "",
    audit: Callable[..., None] | None = None,
    principal_id: str = "",
    workdir: str | Path | None = None,
    run_id: str = "",
    source: str = "chat",
    use_thread: bool = True,
    on_diff: Callable[[Any], None] | None = None,
) -> Any:
    """按 ``TOOL_BACKEND=legacy|new|both`` 组装执行器（异步 ``(name, args) -> str``）。

    * ``legacy``：:class:`LegacyToolBackend`（包装 ``ToolExecutor.execute``）；
    * ``new``：:class:`NewToolBackend`（直接调 handler / sandbox / bash / target 路径）；
    * ``both``：主路径 ``new`` + 对照路径 ``legacy``；只读工具双跑，写/副作用工具
      （`bindings.read_only == False`）只跑主路径，避免双写（docs/15 §5）。
    """

    raw = str(backend or "legacy").strip().lower()
    if raw not in TOOL_BACKENDS:
        raise ValueError(
            f"invalid TOOL_BACKEND={raw!r}; expected one of {', '.join(TOOL_BACKENDS)}"
        )

    legacy: LegacyToolBackend | None = None
    if raw in ("legacy", "both"):
        if legacy_executor is None:
            raise ValueError(f"TOOL_BACKEND={raw} requires a legacy executor")
        legacy = legacy_executor_fn(
            legacy_executor, run_id=run_id, source=source
        )

    new: NewToolBackend | None = None
    if raw in ("new", "both"):
        new = NewToolBackend(
            handler_registry=handler_registry,
            handlers=handlers,
            bindings=bindings,
            sandbox_manager=sandbox_manager,
            sandbox_source=sandbox_source,
            target_id=target_id,
            audit=audit,
            principal_id=principal_id,
            workdir=workdir,
            run_id=run_id,
            source=source,
            use_thread=use_thread,
        )

    if raw == "legacy":
        return legacy
    if raw == "new":
        return new
    assert new is not None and legacy is not None

    def _skip_secondary(tool_name: str, _payload: Mapping[str, Any]) -> bool:
        return new.is_mutating(tool_name)

    return DualToolBackend(
        new, legacy, mutating=_skip_secondary, on_diff=on_diff
    )
