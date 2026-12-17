"""P2 收尾：错误恢复接缝 —— 429/529 重试、fallback 切换、上下文溢出压缩、输出上限升级。

对应 legacy ``agent/core/error_recovery.py``，但历史消息与压缩路径换成
``app.core.history`` 的 Pydantic AI ``ModelMessage`` 原生实现：

* ``with_retry`` / ``with_retry_async``：429（RateLimit）与 529（Overloaded）指数退避，
  连续 529 达到 ``MAX_CONSECUTIVE_529`` 且配置了 fallback 时把
  ``state.current_model`` 切到 fallback（``run_agent_with_recovery`` 随后通过
  ``agent.run(model=...)`` 真正切换模型）。
* ``recover_context_overflow``：一次压缩（summary 可用走 checkpoint，否则 fresh window），
  压不下去（>= 0.9 * before）再按字节硬裁剪，统计字段与 legacy 完全一致。
* ``escalate_tokens``：输出被服务端截断时把 ``max_tokens`` 从 8000 升到 16000（只升一次）。
* ``run_agent_with_recovery``：把上述策略包在一个 ``Agent.run`` 循环里，
  成功时仍通过 ``record_run_usage`` 记账。
"""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Sequence

from pydantic_ai.messages import ModelMessage

from app.core.history import (
    COMPACT_USER_MESSAGE_BUDGET,
    CONTEXT_LIMIT,
    _ensure_ends_with_request,
    compact_messages,
    compact_messages_sync,
    estimate_size,
    message_text,
    tool_result_budget,
    trim_by_size,
)

DEFAULT_MAX_TOKENS = 8000
ESCALATED_MAX_TOKENS = 16000
MAX_RETRIES = 3
MAX_CONSECUTIVE_529 = 2
BASE_DELAY_MS = 500

__all__ = [
    "BASE_DELAY_MS",
    "DEFAULT_MAX_TOKENS",
    "ESCALATED_MAX_TOKENS",
    "MAX_CONSECUTIVE_529",
    "MAX_RETRIES",
    "RecoveryState",
    "escalate_tokens",
    "is_output_limit_error",
    "is_overloaded_error",
    "is_prompt_too_long_error",
    "is_rate_limit_error",
    "make_agent_summarizer",
    "model_settings_for",
    "recover_context_overflow",
    "recover_context_overflow_sync",
    "retry_delay",
    "run_agent_with_recovery",
    "with_retry",
    "with_retry_async",
]


@dataclass
class RecoveryState:
    """一次对话内的恢复状态（与 legacy ``RecoveryState`` 字段一一对应，另带模型名）。"""

    has_escalated: bool = False
    recovery_count: int = 0
    consecutive_529: int = 0
    current_model: str = ""
    current_max_tokens: int = DEFAULT_MAX_TOKENS
    primary_model: str = ""
    fallback_model_id: str = ""

    @classmethod
    def from_settings(cls, settings: Any) -> "RecoveryState":
        model = str(getattr(settings, "model_id", "") or getattr(settings, "primary_model", "") or "")
        fallback = str(getattr(settings, "fallback_model_id", "") or "")
        try:
            max_tokens = int(getattr(settings, "default_max_tokens", DEFAULT_MAX_TOKENS) or DEFAULT_MAX_TOKENS)
        except (TypeError, ValueError):
            max_tokens = DEFAULT_MAX_TOKENS
        return cls(
            current_model=model,
            primary_model=model,
            fallback_model_id=fallback,
            current_max_tokens=max_tokens,
        )


# --- 重试 ---------------------------------------------------------------------------


def retry_delay(
    attempt: int,
    *,
    base_delay_ms: int = BASE_DELAY_MS,
    max_delay_ms: int = 32000,
    rng: Any = None,
) -> float:
    """legacy 语义：``min(BASE_DELAY_MS * 2**attempt, 32000) / 1000`` + 最多 25% 抖动。"""

    rng = rng or random
    base = min(base_delay_ms * (2**attempt), max_delay_ms) / 1000
    return base + rng.uniform(0, base * 0.25)


def is_rate_limit_error(exc: BaseException) -> bool:
    return "ratelimit" in type(exc).__name__.lower() or "429" in str(exc).lower()


def is_overloaded_error(exc: BaseException) -> bool:
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    return "overloaded" in name or "529" in msg or "overloaded" in msg


def _consume_overloaded(state: RecoveryState, fallback_model_id: str | None) -> None:
    state.consecutive_529 += 1
    fallback = state.fallback_model_id if fallback_model_id is None else fallback_model_id
    if state.consecutive_529 >= MAX_CONSECUTIVE_529 and fallback:
        state.current_model = fallback
        state.consecutive_529 = 0


def with_retry(
    fn: Callable[[], Any],
    state: RecoveryState | None = None,
    *,
    max_retries: int = MAX_RETRIES,
    fallback_model_id: str | None = None,
    sleep: Callable[[float], Any] = time.sleep,
    rng: Any = None,
) -> Any:
    """同步重试（与 legacy 循环逐行等价，可注入 ``sleep`` 以便测试）。"""

    state = state or RecoveryState()
    for attempt in range(max_retries):
        try:
            result = fn()
            state.consecutive_529 = 0
            return result
        except Exception as exc:
            if is_rate_limit_error(exc):
                if attempt < max_retries - 1:
                    sleep(retry_delay(attempt, rng=rng))
                    continue
            if is_overloaded_error(exc):
                _consume_overloaded(state, fallback_model_id)
                if attempt < max_retries - 1:
                    sleep(retry_delay(attempt, rng=rng))
                    continue
            raise
    raise RuntimeError(f"Max retries ({max_retries}) exceeded")


async def with_retry_async(
    fn: Callable[[], Any],
    state: RecoveryState | None = None,
    *,
    max_retries: int = MAX_RETRIES,
    fallback_model_id: str | None = None,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    rng: Any = None,
) -> Any:
    """异步重试；``fn`` 可返回 awaitable 或普通值。"""

    state = state or RecoveryState()
    for attempt in range(max_retries):
        try:
            result = fn()
            if hasattr(result, "__await__"):
                result = await result
            state.consecutive_529 = 0
            return result
        except Exception as exc:
            if is_rate_limit_error(exc):
                if attempt < max_retries - 1:
                    await sleep(retry_delay(attempt, rng=rng))
                    continue
            if is_overloaded_error(exc):
                _consume_overloaded(state, fallback_model_id)
                if attempt < max_retries - 1:
                    await sleep(retry_delay(attempt, rng=rng))
                    continue
            raise
    raise RuntimeError(f"Max retries ({max_retries}) exceeded")


# --- 错误分类 -----------------------------------------------------------------------


def is_prompt_too_long_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return (
        ("prompt" in msg and "long" in msg)
        or "context_length_exceeded" in msg
        or "max_context_window" in msg
    )


def is_output_limit_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return any(
        marker in msg
        for marker in (
            "max_tokens",
            "max output",
            "maximum output",
            "output token",
            "output length",
            "completion token",
        )
    )


# --- 上下文溢出恢复 -----------------------------------------------------------------


def _overflow_stats(before: int, after: int, after_checkpoint: int, limit: int) -> dict[str, Any]:
    return {
        "before": before,
        "after": after,
        "after_checkpoint": after_checkpoint,
        "limit": limit,
        "reduced": after < before * 0.9,
        "within_limit": after <= limit,
    }


def recover_context_overflow_sync(
    messages: Sequence[ModelMessage],
    *,
    summary: str | None = None,
    goal: str = "",
    context_limit: int | None = None,
    persist_dir: str | None = None,
    budget: int = COMPACT_USER_MESSAGE_BUDGET,
) -> tuple[list[ModelMessage], dict[str, Any]]:
    """同步溢出恢复：checkpoint/fresh-window 压缩 → 不够则用原消息做字节硬裁剪。"""

    limit = CONTEXT_LIMIT if context_limit is None else context_limit
    original = list(messages)
    before = estimate_size(original)
    recovered = compact_messages_sync(original, summary=summary, goal=goal, budget=budget)
    after_checkpoint = estimate_size(recovered)
    if after_checkpoint >= before * 0.9:
        recovered = trim_by_size(
            tool_result_budget(original, max_bytes=limit, persist_dir=persist_dir),
            max_bytes=limit,
        )
    recovered = _ensure_ends_with_request(recovered)
    after = estimate_size(recovered)
    return recovered, _overflow_stats(before, after, after_checkpoint, limit)


async def recover_context_overflow(
    messages: Sequence[ModelMessage],
    *,
    summarizer: Callable[[Sequence[ModelMessage]], str | Awaitable[str]] | None = None,
    goal: str = "",
    context_limit: int | None = None,
    persist_dir: str | None = None,
    budget: int = COMPACT_USER_MESSAGE_BUDGET,
) -> tuple[list[ModelMessage], dict[str, Any]]:
    """异步溢出恢复：``summarizer`` 失败/为空时退回 fresh-window，其余同同步版本。"""

    limit = CONTEXT_LIMIT if context_limit is None else context_limit
    original = list(messages)
    before = estimate_size(original)
    recovered = await compact_messages(original, summarizer=summarizer, goal=goal, budget=budget)
    after_checkpoint = estimate_size(recovered)
    if after_checkpoint >= before * 0.9:
        recovered = trim_by_size(
            tool_result_budget(original, max_bytes=limit, persist_dir=persist_dir),
            max_bytes=limit,
        )
    recovered = _ensure_ends_with_request(recovered)
    after = estimate_size(recovered)
    return recovered, _overflow_stats(before, after, after_checkpoint, limit)


def escalate_tokens(state: RecoveryState) -> bool:
    if state.current_max_tokens < ESCALATED_MAX_TOKENS:
        state.current_max_tokens = ESCALATED_MAX_TOKENS
        state.has_escalated = True
        return True
    return False


def model_settings_for(state: RecoveryState, base: Any = None) -> Any:
    """把当前 ``current_max_tokens`` 合入调用方给的 ``ModelSettings``/dict。

    pydantic-ai 1.30 的 ``ModelSettings`` 是 ``TypedDict``（运行时就是 dict），
    所以统一按 dict 处理；其他非映射对象原样返回。
    """

    if base is None:
        return {"max_tokens": state.current_max_tokens}
    if isinstance(base, dict):
        merged = dict(base)
        merged["max_tokens"] = state.current_max_tokens
        return merged
    return base


def make_agent_summarizer(agent: Any, *, instructions: str | None = None) -> Callable[[Sequence[ModelMessage]], Awaitable[str]]:
    """用另一个（或同一个）Pydantic AI Agent 把历史压成交接摘要。"""

    prompt_prefix = instructions or (
        "请把下面这段对话压缩成交接摘要，只保留：本轮目标、已确认的事实、"
        "做过的改动、待办事项、用户原话要点。不要编造，控制在 800 字以内。\n\n"
    )

    async def _summarize(messages: Sequence[ModelMessage]) -> str:
        transcript = "\n\n".join(message_text(m) for m in messages)
        result = await agent.run(prompt_prefix + transcript)
        output = getattr(result, "output", result)
        return str(output or "").strip()

    return _summarize


# --- 带恢复的 Agent 调用 -------------------------------------------------------------


async def run_agent_with_recovery(
    agent: Any,
    prompt: Any = None,
    *,
    deps: Any = None,
    state: RecoveryState | None = None,
    message_history: Sequence[ModelMessage] | None = None,
    deferred_tool_results: Any = None,
    usage_limits: Any = None,
    ledger: Any = None,
    fallback_model: Any = None,
    model_settings: Any = None,
    max_retries: int = MAX_RETRIES,
    max_recoveries: int = 2,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    goal: str = "",
    summarizer: Callable[[Sequence[ModelMessage]], str | Awaitable[str]] | None = None,
    persist_dir: str | None = None,
    rng: Any = None,
) -> Any:
    """带错误恢复的 ``Agent.run``：429/529 退避、fallback 切换、溢出压缩、输出升级。

    * 429/529：交给 ``with_retry_async``；连续 529 达到阈值时 ``state.current_model``
      切到 fallback，若调用方传了 ``fallback_model`` 实例，后续尝试用
      ``agent.run(model=fallback_model)``。
    * prompt-too-long：有历史时压缩后重试（最多 ``max_recoveries`` 次），无历史直接抛。
    * output-limit：``escalate_tokens`` 升到 16000 后重试；已升过再抛。
    * 成功：有 ``ledger`` 时 ``record_run_usage`` 记账后返回原 ``AgentRunResult``。
    """

    state = state if state is not None else RecoveryState()
    history: list[ModelMessage] | None = list(message_history) if message_history is not None else None
    recoveries = 0

    while True:

        async def _attempt() -> Any:
            kwargs: dict[str, Any] = {"deps": deps}
            if history is not None:
                kwargs["message_history"] = history
            if deferred_tool_results is not None:
                kwargs["deferred_tool_results"] = deferred_tool_results
            if usage_limits is not None:
                kwargs["usage_limits"] = usage_limits
            settings = model_settings_for(state, model_settings)
            if settings is not None:
                kwargs["model_settings"] = settings
            if (
                fallback_model is not None
                and state.fallback_model_id
                and state.current_model == state.fallback_model_id
            ):
                kwargs["model"] = fallback_model
            return await agent.run(prompt, **kwargs)

        try:
            result = await with_retry_async(
                _attempt,
                state,
                max_retries=max_retries,
                sleep=sleep,
                rng=rng,
            )
        except Exception as exc:
            if is_prompt_too_long_error(exc):
                if recoveries < max_recoveries and history:
                    history, _stats = await recover_context_overflow(
                        history,
                        summarizer=summarizer,
                        goal=goal,
                        persist_dir=persist_dir,
                    )
                    state.recovery_count += 1
                    recoveries += 1
                    continue
                raise
            if is_output_limit_error(exc) and recoveries < max_recoveries and not state.has_escalated:
                if escalate_tokens(state):
                    state.recovery_count += 1
                    recoveries += 1
                    continue
            raise

        if ledger is not None:
            from app.core.agent import record_run_usage

            record_run_usage(ledger, result)
        return result
