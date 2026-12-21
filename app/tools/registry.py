"""Pydantic AI 工具注册器：catalog → 框架 Tool / FunctionToolset。

这是 P1 的"迁移接缝"：工具定义不再手写 ``ToolRegistry(schema, handler, policy)`` 三件套，
而是由 catalog（冻结的工具契约）一次性生成 Pydantic AI 原生的 ``Tool``，把框架负责的事
全部交给框架：

* **参数校验**：从 catalog 的 JSON Schema 生成 pydantic 模型（``schema_to_model``），
  校验失败抛 ``ModelRetry``，模型下一轮收到字段级错误重试——不再靠 handler 的
  ``TypeError`` 兜底。
* **策略 / 审批**：沿用零依赖层 ``app.tools.run_context.RunContext``（deps）。
  拒绝 → 返回 legacy 的 ``"Policy denied: {reason}"`` 字符串结果；需要审批且没有审批
  回调 → 抛 Pydantic AI 原生 ``ApprovalRequired``，由 Agent 以 ``DeferredToolRequests``
  返回（P3 挂起-恢复的入口）。
* **调用前钩子**：``deps.pre_hooks`` 可返回字符串直接作为结果（bash 重定向、重复调用
  守卫等 legacy 行为，不写进工具本体）。
* **副作用路径不变**（I5）：真正执行交给注入的 executor（生产 = legacy
  ``ToolExecutor.execute``，保留 sandbox/target/bash 路由），本层只做校验/闸门/映射。

catalog 的读取与元数据方法（``from_catalog`` / ``list_tools``）不 import 三方包，
无依赖环境（CI 契约 job）与零依赖 selfcheck 可直接使用；只有 ``pydantic_tools`` /
``pydantic_toolset`` 才 import pydantic / pydantic_ai。
"""

from __future__ import annotations

import inspect
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from app.tools.policy import get_policy
from app.tools.run_context import (
    ApprovalRequired,
    PolicyDenied,
    PreToolHook,
    RunContext,
    ToolExecutorFn,
)
from app.tools.spec import ToolSpec
from app.tools.toolset import CATALOG_PATH

__all__ = [
    "ToolBinding",
    "ToolRegistry",
    "schema_to_model",
]


@dataclass(frozen=True, slots=True)
class ToolBinding:
    """一个工具的可执行契约：catalog 里的 schema/描述 + 策略元数据。"""

    name: str
    description: str
    parameters: dict[str, Any]
    spec: ToolSpec

    @property
    def properties(self) -> dict[str, Any]:
        return dict(self.parameters.get("properties") or {})

    @property
    def required(self) -> tuple[str, ...]:
        return tuple(self.parameters.get("required") or ())

    def input_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": dict(self.parameters.get("properties") or {}),
            "required": list(self.parameters.get("required") or []),
        }


def _spec_from_item(item: Mapping[str, Any]) -> ToolSpec:
    name = str(item.get("name") or "").strip()
    policy = get_policy(name)
    return ToolSpec(
        name=name,
        description=str(item.get("description") or ""),
        parameters=dict(item.get("parameters") or {}),
        read_only=bool(item.get("read_only", policy.read_only)),
        risk_level=str(item.get("risk_level") or policy.risk_level),
        requires_approval=bool(item.get("requires_approval", policy.requires_approval)),
        required_scopes=tuple(item.get("required_scopes") or policy.required_scopes),
        timeout_seconds=int(item.get("timeout_seconds") or policy.timeout_seconds),
        idempotent=bool(item.get("idempotent", policy.idempotent)),
        sandbox_required=bool(item.get("sandbox_required", policy.sandbox_required)),
        origin=str(item.get("origin") or policy.origin),
    )


class ToolRegistry:
    """catalog 驱动的工具注册器。构造期校验：重复/空 catalog 直接报错。"""

    def __init__(self, bindings: Iterable[ToolBinding], *, guard: Any = None) -> None:
        self._bindings: dict[str, ToolBinding] = {}
        for binding in bindings:
            if binding.name in self._bindings:
                raise ValueError(f"duplicate tool in registry: {binding.name}")
            self._bindings[binding.name] = binding
        # 可选的重复调用守卫（``app.core.history.RepeatGuard``）：在 pre-hooks 之后、
        # 授权之前检查，只在工具真正执行后记数，与 legacy ``tool_loop`` 顺序一致。
        self._guard = guard

    @classmethod
    def from_catalog(
        cls, path: str | Path = CATALOG_PATH, *, guard: Any = None
    ) -> "ToolRegistry":
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        items = payload.get("tools") if isinstance(payload, dict) else payload
        registry = cls.from_items(items, guard=guard)
        if not registry._bindings:
            raise ValueError(f"empty tool catalog: {path}")
        return registry

    @classmethod
    def from_items(
        cls, items: Iterable[Mapping[str, Any]], *, guard: Any = None
    ) -> "ToolRegistry":
        """由 catalog 风格条目（含 MCP 动态条目）构造注册器。"""

        registry = cls((), guard=guard)
        registry.add_items(items)
        return registry

    def add_items(
        self,
        items: Iterable[Mapping[str, Any]],
        *,
        replace: bool = False,
        skip_existing: bool = False,
    ) -> list[str]:
        """把 catalog 风格条目并入当前注册器，返回新增/替换的工具名。

        同名工具默认报错（``ValueError``）；``skip_existing=True`` 时保留既有绑定
        并跳过（MCP server 刷新重放同一目录用）；``replace=True`` 时覆盖旧绑定。
        """

        added: list[str] = []
        for item in items:
            if not isinstance(item, Mapping):
                raise ValueError("tool catalog item must be an object")
            name = str(item.get("name") or "").strip()
            if not name:
                raise ValueError("tool catalog item requires a name")
            if name in self._bindings:
                if skip_existing:
                    continue
                if not replace:
                    raise ValueError(f"duplicate tool in registry: {name}")
            self._bindings[name] = ToolBinding(
                name=name,
                description=str(item.get("description") or ""),
                parameters=dict(item.get("parameters") or {}),
                spec=_spec_from_item(item),
            )
            added.append(name)
        return sorted(set(added))

    def list_tools(self) -> list[ToolBinding]:
        return [self._bindings[name] for name in sorted(self._bindings)]

    def names(self) -> list[str]:
        return sorted(self._bindings)

    def get(self, name: str) -> ToolBinding | None:
        return self._bindings.get(str(name or ""))

    def __contains__(self, name: object) -> bool:
        return str(name) in self._bindings

    def pydantic_tools(
        self,
        *,
        executor: ToolExecutorFn | None = None,
        model_retries: int | None = None,
    ) -> list[Any]:
        """生成 Pydantic AI 原生 ``Tool`` 列表（每个 catalog 工具一个）。

        ``executor`` 缺省时用 ``deps.executor``；两者都没有则调用时抛
        ``ModelRetry``（配置错误会以重试提示暴露给模型，而不是静默吞掉）。
        """

        from pydantic_ai import ModelRetry
        from pydantic_ai.exceptions import ApprovalRequired as PaiApprovalRequired
        from pydantic_ai.tools import Tool

        tools: list[Any] = []
        for binding in self.list_tools():
            model = schema_to_model(binding.name, binding.parameters)
            schema = binding.input_schema()

            async def _call(
                pai_ctx: Any,
                *,
                _binding: ToolBinding = binding,
                _model: Any = model,
                _executor: ToolExecutorFn | None = executor,
                **kwargs: Any,
            ) -> str:
                from pydantic import ValidationError

                try:
                    validated = _model.model_validate(kwargs)
                except ValidationError as exc:
                    raise ModelRetry(_format_validation(_binding.name, exc)) from exc

                payload = {
                    key: getattr(validated, key)
                    for key in kwargs
                    if key in _model.model_fields
                }
                deps: RunContext = pai_ctx.deps
                for hook in deps.pre_hooks:
                    early = hook(_binding.name, payload)
                    if early is not None:
                        return str(early)

                guard = self._guard
                if guard is not None:
                    blocked = guard.check(_binding.name, payload)
                    if blocked is not None:
                        return str(blocked)

                # 经由 DeferredToolResults 批准后的续跑：框架会重新调用工具并置
                # ``tool_call_approved=True``。此时不再要求本地审批回调，但策略校验保持。
                approved_by_framework = bool(getattr(pai_ctx, "tool_call_approved", False))
                try:
                    deps.authorize(
                        _binding.name, payload=payload, approved=approved_by_framework
                    )
                except PolicyDenied as exc:
                    return exc.to_message()
                except ApprovalRequired as exc:
                    raise PaiApprovalRequired(
                        metadata={
                            "tool_name": _binding.name,
                            "arguments": payload,
                            "risk_level": exc.request.risk_level,
                            "run_id": exc.request.run_id,
                        }
                    ) from exc

                exec_fn: ToolExecutorFn | None = _executor or deps.executor
                if exec_fn is None:
                    raise ModelRetry(
                        f"No executor configured for tool '{_binding.name}'"
                    )
                result = exec_fn(_binding.name, payload)
                if inspect.isawaitable(result):
                    result = await result
                if guard is not None:
                    guard.record(_binding.name, payload)
                output = getattr(result, "output", result)
                return str(output)

            tool = Tool.from_schema(
                _call,
                name=binding.name,
                description=binding.description,
                json_schema=schema,
                takes_ctx=True,
            )
            if model_retries is not None:
                tool.max_retries = model_retries
            tools.append(tool)
        return tools

    def pydantic_toolset(
        self,
        *,
        executor: ToolExecutorFn | None = None,
        max_retries: int = 2,
    ) -> Any:
        """把全部工具装进一个 ``FunctionToolset``，可直接传给 ``Agent(toolsets=...)``。"""

        from pydantic_ai.toolsets import FunctionToolset

        return FunctionToolset(
            self.pydantic_tools(executor=executor),
            max_retries=max_retries,
        )


# --------------------------------------------------------------------------- schema → pydantic


def _format_validation(tool_name: str, exc: Any) -> str:
    parts: list[str] = []
    for error in exc.errors():
        loc = ".".join(str(p) for p in error.get("loc", ())) or "<arguments>"
        parts.append(f"{loc}: {error.get('msg', 'invalid value')}")
    return f"Invalid arguments for tool '{tool_name}': " + "; ".join(parts)


def _python_type(node: Mapping[str, Any], name: str) -> Any:
    """把 catalog 用到的 JSON Schema 子集映射为 Python 类型（含 enum/array）。"""

    from typing import Literal

    enum = node.get("enum")
    if enum:
        values = tuple(enum)
        return Literal[values]  # type: ignore[valid-type]
    kind = node.get("type")
    if kind == "string":
        return str
    if kind == "integer":
        return int
    if kind == "number":
        return float
    if kind == "boolean":
        return bool
    if kind == "array":
        items = node.get("items")
        if isinstance(items, Mapping) and items:
            return list[_python_type(items, f"{name}_item")]  # type: ignore[valid-type]
        return list[Any]
    if kind == "object":
        properties = node.get("properties")
        if isinstance(properties, Mapping) and properties:
            nested = _model_from_schema(f"{name}_value", node)
            return nested
        return dict[str, Any]
    return Any


def _model_from_schema(name: str, schema: Mapping[str, Any]) -> Any:
    from pydantic import ConfigDict, Field, create_model
    from typing import Optional

    properties = schema.get("properties") or {}
    required = set(schema.get("required") or ())
    fields: dict[str, Any] = {}
    for field_name, node in properties.items():
        if not isinstance(node, Mapping):
            node = {}
        base = _python_type(node, f"{name}_{field_name}")
        if field_name in required:
            fields[field_name] = (base, ...)
        elif "default" in node:
            fields[field_name] = (base, node["default"])
        else:
            fields[field_name] = (Optional[base], None)  # type: ignore[valid-type]
    model_name = "".join(part.capitalize() for part in name.replace("-", "_").split("_")) or "Args"
    if not model_name[0].isalpha():
        model_name = "T" + model_name
    return create_model(
        f"{model_name}_Args",
        __config__=ConfigDict(extra="forbid"),
        **fields,
    )


def schema_to_model(name: str, schema: Mapping[str, Any]):
    """由工具参数 JSON Schema 生成严格（extra=forbid）的 pydantic 模型。"""

    model = _model_from_schema(name, schema)
    # 顶层模型名带上工具名，错误信息/重试提示里可读
    model.__name__ = f"{name}_Args"
    return model
