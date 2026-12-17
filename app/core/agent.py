"""Pydantic AI 主循环装配（P2 Step 1：框架接缝）。

把三件事接到 Pydantic AI ``Agent`` 上：

* 模型构建：legacy 用 Anthropic SDK + ``ANTHROPIC_BASE_URL``（DeepSeek 等
  兼容端点）；这里用 ``AnthropicProvider`` / ``AnthropicModel`` 保持同一
  路由，``fallback_model_id`` 存在时用 ``FallbackModel``。
* 工具：P1 的 ``app.tools.registry.ToolRegistry``（catalog 49 工具）生成
  的 Pydantic AI ``Tool``，连同 ``RunContext``（策略校验、审批、pre-hooks、
  executor）一起作为 toolset。
* 结果：``output_type=[str, DeferredToolRequests]``，审批中的工具调用进入
  ``DeferredToolRequests.approvals``；调用方拿到审批结果后带
  ``message_history`` 再 ``run_agent(deferred_tool_results=...)`` 继续。
* 用量：``result.usage()``（``RunUsage``）经 ``Usage.from_run_usage`` 记入
  ``RunUsageLedger``（整次 run 聚合，``calls=requests``）。

本模块不要求零依赖运行（只有在 ``build_model`` 内才 import 模型类），但
``app.core.agent`` 的 import 不触发 pydantic-ai 加载，selfcheck 的零依赖
路径不受影响；单测用 ``FunctionModel`` 注入，不访问网络。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from app.core.usage import RunUsageLedger, Usage
from app.tools.registry import ToolRegistry
from app.tools.run_context import RunContext, ToolExecutorFn

InstructionFn = Any


@dataclass(frozen=True)
class AgentSpec:
    """从 Settings 抽出的、构建 Agent 需要的字段快照。"""

    model_id: str = "claude-3-5-sonnet-20240620"
    fallback_model_id: str = ""
    api_key: str = ""
    base_url: str = ""
    max_tokens: int = 8000
    max_retries: int = 3


def agent_spec(settings: Any) -> AgentSpec:
    """从 ``app.platform.settings.Settings``（或任意同名属性对象）取配置。"""
    return AgentSpec(
        model_id=str(getattr(settings, "model_id", AgentSpec.model_id)),
        fallback_model_id=str(getattr(settings, "fallback_model_id", "") or ""),
        api_key=str(getattr(settings, "api_key", "") or ""),
        base_url=str(getattr(settings, "anthropic_base_url", "") or ""),
        max_tokens=int(getattr(settings, "default_max_tokens", 8000) or 8000),
        max_retries=int(getattr(settings, "max_retries", 3) or 3),
    )


def build_model(
    model_id: str,
    *,
    api_key: str = "",
    base_url: str = "",
    fallback_model_id: str = "",
    fallback_api_key: str = "",
    fallback_base_url: str = "",
) -> Any:
    """构建 Anthropic 兼容模型；配置了 fallback 时返回 ``FallbackModel``。"""
    from pydantic_ai.models.anthropic import AnthropicModel
    from pydantic_ai.providers.anthropic import AnthropicProvider

    def _one(name: str, key: str, url: str) -> Any:
        return AnthropicModel(
            name,
            provider=AnthropicProvider(
                api_key=key or None,
                base_url=url or None,
            ),
        )

    primary = _one(model_id, api_key, base_url)
    if fallback_model_id:
        from pydantic_ai.models.fallback import FallbackModel

        return FallbackModel(
            primary,
            _one(
                fallback_model_id,
                fallback_api_key or api_key,
                fallback_base_url or base_url,
            ),
        )
    return primary


def build_agent(
    model: Any,
    *,
    registry: ToolRegistry | None = None,
    executor: ToolExecutorFn | None = None,
    instructions: str = "",
    max_tokens: int | None = None,
    max_retries: int = 3,
    toolset_max_retries: int = 2,
    output_type: Any = None,
    history_processors: Sequence[Any] | None = None,
    name: str | None = None,
) -> Any:
    """装配 Agent。

    Args:
        model: ``build_model()`` 的返回值或测试用 ``FunctionModel``。
        registry: P1 工具注册表；None 表示不挂工具（纯文本测试）。
        executor: ``(name, arguments) -> result``（awaitable 或普通返回值）；
            None 时回退到 ``RunContext.executor``。
        instructions: 系统指令。
        max_tokens: ``ModelSettings(max_tokens=...)``。
        max_retries: pydantic-ai 的输出/工具校验重试次数。
        output_type: 默认 ``[str, DeferredToolRequests]``，允许审批暂停。
    """
    from pydantic_ai import Agent, DeferredToolRequests

    toolsets: list[Any] = []
    if registry is not None:
        toolsets.append(
            registry.pydantic_toolset(executor=executor, max_retries=toolset_max_retries)
        )
    kwargs: dict[str, Any] = {
        "deps_type": RunContext,
        "toolsets": toolsets,
        "output_type": output_type if output_type is not None else [str, DeferredToolRequests],
        "retries": max_retries,
    }
    if instructions:
        kwargs["instructions"] = instructions
    if max_tokens:
        kwargs["model_settings"] = {"max_tokens": int(max_tokens)}
    if history_processors:
        kwargs["history_processors"] = list(history_processors)
    if name:
        kwargs["name"] = name
    return Agent(model, **kwargs)


async def run_agent(
    agent: Any,
    prompt: str | None = None,
    *,
    deps: RunContext | None = None,
    usage: RunUsageLedger | None = None,
    message_history: Sequence[Any] | None = None,
    deferred_tool_results: Any = None,
    usage_limits: Any = None,
    recovery_state: Any = None,
    fallback_model: Any = None,
    max_retries: int = 3,
    max_recoveries: int = 2,
    goal: str = "",
    summarizer: Any = None,
    persist_dir: Any = None,
) -> Any:
    """运行 Agent；有 ``usage`` 账本时记录整次 run 的用量（不抛错覆盖原结果）。

    传入 ``recovery_state``（``app.core.recovery.RecoveryState``）时走
    :func:`app.core.recovery.run_agent_with_recovery`：429/529 退避重试、529 切换
    fallback 模型、上下文溢出压缩/裁剪恢复、output-limit max_tokens 升级。
    """
    if recovery_state is not None:
        from app.core.recovery import run_agent_with_recovery

        return await run_agent_with_recovery(
            agent,
            prompt,
            deps=deps,
            state=recovery_state,
            message_history=message_history,
            deferred_tool_results=deferred_tool_results,
            usage_limits=usage_limits,
            ledger=usage,
            fallback_model=fallback_model,
            max_retries=max_retries,
            max_recoveries=max_recoveries,
            goal=goal,
            summarizer=summarizer,
            persist_dir=persist_dir,
        )
    kwargs: dict[str, Any] = {"deps": deps}
    if message_history is not None:
        kwargs["message_history"] = message_history
    if deferred_tool_results is not None:
        kwargs["deferred_tool_results"] = deferred_tool_results
    if usage_limits is not None:
        kwargs["usage_limits"] = usage_limits
    result = await agent.run(prompt, **kwargs)
    if usage is not None:
        record_run_usage(usage, result)
    return result


def record_run_usage(ledger: RunUsageLedger, usage_or_result: Any) -> Usage | None:
    """把 ``AgentRunResult`` 或 ``RunUsage`` 转成 ``Usage`` 并记入账本。"""
    raw = usage_or_result.usage() if hasattr(usage_or_result, "usage") else usage_or_result
    converted = Usage.from_run_usage(raw)
    calls = int(getattr(raw, "requests", 0) or 0) or 1
    ledger.record_aggregate(converted, calls=calls)
    return converted


__all__ = [
    "AgentSpec",
    "agent_spec",
    "build_agent",
    "build_model",
    "record_run_usage",
    "run_agent",
]
