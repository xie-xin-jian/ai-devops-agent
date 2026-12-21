"""P2 流式接缝：把 Pydantic AI 事件流翻译成 legacy SSE 事件（前端帧格式不变）。

legacy 的 ``AgentPipeline.stream`` 产出 ``{"type": ...}`` dict；这里
``iter_agent_events`` 用 ``agent.run_stream_events(...)`` 产出同样形状的事件，
语义对齐：

* 每个模型响应开始（``PartStartEvent(index=0)``）``turn`` +1；
* 文本增量 → ``{"type": "text_delta", "delta": ...}``；
* thinking 块 → 每个响应首个 thinking 块发一次 ``{"type": "thinking", "turn": n}``；
* 工具调用开始 → ``{"type": "tool_use", "tool", "input", "turn"}``（执行前）；
* 工具结果 → ``{"type": "tool_result", "tool", "output", "turn", "duration_ms"}``，
  输出按 legacy 口径截断到 2000 字符（重试提示加 ``Error: `` 前缀）；
* ``AgentRunResultEvent``：审批暂停时每个审批项发 ``pending_action``（不落盘、
  不发 done，由调用方带 ``message_history`` + ``deferred_tool_results`` 续跑，
  见 P3）；正常结束时发 ``{"type": "done", "text", "total_turns", "usage"}``，
  usage 与 legacy ``_usage_summary()`` 字段一致（calls/input/output/cache_read/
  cache_write/est_cost_cny/compactions）；
* 异常 → ``{"type": "error", "message": ...}``；``RunContext`` 取消 → legacy
  ``{"type": "cancelled", "text": "已停止生成。"}``。

传入 ``recovery_state`` 时启用流式错误恢复（与 ``run_agent_with_recovery`` 同一
口径）：429/529 在尚未向调用方吐出任何事件时退避重试、连续 529 切 fallback；
prompt-too-long 先压缩历史再重试（最多 ``max_recoveries`` 次）；output-limit
升级 max_tokens 重试一次。已经吐出事件后再失败不重试（避免重复文本），直接发
error 事件——与 legacy 只对建立流之前的调用做重试、流内异常转 error 一致。

``iter_sse_frames`` 在此之上套 ``app.core.stream.StreamFramer``：事件分配单调 id、
写入重放窗口、产出与 legacy 同口径 SSE 字符串帧；传入 ``last_event_id`` 时先补发
断线期间的重放窗口帧（Last-Event-ID 续传）。
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any

from app.core.agent import record_run_usage
from app.core.stream import StreamFramer
from app.core.usage import RunUsageLedger
from app.tools.run_context import RunContext

LEGACY_TOOL_OUTPUT_LIMIT = 2000
CANCELLED_TEXT = "已停止生成。"


def _legacy_truncate(text: str) -> str:
    if len(text) > LEGACY_TOOL_OUTPUT_LIMIT:
        return text[:LEGACY_TOOL_OUTPUT_LIMIT] + "\n... (truncated)"
    return text


def _args_dict(raw: Any) -> dict:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return {"input": raw}
        if isinstance(parsed, dict):
            return parsed
        return {"input": raw}
    return {"input": "" if raw is None else str(raw)}


def _tool_input(part: Any) -> dict:
    return _args_dict(getattr(part, "args", None))


async def iter_agent_events(
    agent: Any,
    prompt: str | None = None,
    *,
    deps: RunContext | None = None,
    usage: RunUsageLedger | None = None,
    message_history: Sequence[Any] | None = None,
    deferred_tool_results: Any = None,
    usage_limits: Any = None,
    result_sink: list[Any] | None = None,
    recovery_state: Any = None,
    fallback_model: Any = None,
    model_settings: Any = None,
    max_retries: int = 3,
    max_recoveries: int = 2,
    sleep: Any = None,
    goal: str = "",
    summarizer: Any = None,
    persist_dir: str | None = None,
    rng: Any = None,
) -> AsyncIterator[dict]:
    """运行 ``agent.run_stream_events`` 并产出 legacy 形状的事件 dict。

    ``result_sink`` 非空时，``AgentRunResultEvent`` 的 ``result`` 会被追加进去；
    会话层据此把 ``result.all_messages()`` 写回历史、把 ``DeferredToolRequests``
    留作审批恢复用（流事件本身保持 legacy 形状，不携带框架对象）。

    ``recovery_state`` 非空时启用流式错误恢复（见模块 docstring）。
    """
    from pydantic_ai import AgentRunResultEvent, DeferredToolRequests
    from pydantic_ai.messages import (
        FunctionToolCallEvent,
        FunctionToolResultEvent,
        PartDeltaEvent,
        PartStartEvent,
        RetryPromptPart,
        TextPart,
        TextPartDelta,
        ThinkingPart,
        ThinkingPartDelta,
        ToolReturnPart,
    )

    history = list(message_history) if message_history is not None else None
    recoveries = 0
    if deps is not None and deps.cancelled:
        yield {"type": "cancelled", "text": CANCELLED_TEXT}
        return

    def _build_kwargs() -> dict[str, Any]:
        built: dict[str, Any] = {"deps": deps}
        if history is not None:
            built["message_history"] = history
        if deferred_tool_results is not None:
            built["deferred_tool_results"] = deferred_tool_results
        if usage_limits is not None:
            built["usage_limits"] = usage_limits
        if recovery_state is not None:
            from app.core.recovery import model_settings_for

            settings = model_settings_for(recovery_state, model_settings)
            if settings is not None:
                built["model_settings"] = settings
            if (
                fallback_model is not None
                and recovery_state.fallback_model_id
                and recovery_state.current_model == recovery_state.fallback_model_id
            ):
                built["model"] = fallback_model
        elif model_settings is not None:
            built["model_settings"] = model_settings
        return built

    while True:
        retries = max(1, max_retries) if recovery_state is not None else 1
        restart = False
        for attempt in range(retries):
            emitted = False
            turn = 0
            thinking_turn = 0
            start_times: dict[str, float] = {}
            try:
                async for event in agent.run_stream_events(
                    prompt, **_build_kwargs()
                ):
                    if deps is not None and deps.cancelled:
                        yield {"type": "cancelled", "text": CANCELLED_TEXT}
                        return
                    if isinstance(event, PartStartEvent):
                        if getattr(event, "index", 0) == 0:
                            turn += 1
                        part = getattr(event, "part", None)
                        if isinstance(part, TextPart):
                            # 流式文本的首个分片随 PartStartEvent.part 到达，后续增量才是 delta。
                            initial = getattr(part, "content", "") or ""
                            if initial:
                                emitted = True
                                yield {"type": "text_delta", "delta": initial}
                        elif isinstance(part, ThinkingPart) and thinking_turn != turn:
                            thinking_turn = turn
                            emitted = True
                            yield {"type": "thinking", "turn": turn}
                    elif isinstance(event, PartDeltaEvent):
                        delta = getattr(event, "delta", None)
                        if isinstance(delta, TextPartDelta):
                            chunk = getattr(delta, "content_delta", "") or ""
                            if chunk:
                                emitted = True
                                yield {"type": "text_delta", "delta": chunk}
                        elif isinstance(delta, ThinkingPartDelta) and thinking_turn != turn:
                            thinking_turn = turn
                            emitted = True
                            yield {"type": "thinking", "turn": turn}
                    elif isinstance(event, FunctionToolCallEvent):
                        part = event.part
                        call_id = str(getattr(part, "tool_call_id", "") or "")
                        start_times[call_id] = time.time()
                        emitted = True
                        yield {
                            "type": "tool_use",
                            "tool": getattr(part, "tool_name", "") or "",
                            "input": _tool_input(part),
                            "turn": max(turn, 1),
                        }
                    elif isinstance(event, FunctionToolResultEvent):
                        result = event.result
                        is_retry = isinstance(result, RetryPromptPart)
                        call_id = str(getattr(result, "tool_call_id", "") or "")
                        output_str = str(getattr(result, "content", "") or "")
                        if is_retry and not output_str.startswith("Error:"):
                            output_str = f"Error: {output_str}"
                        started = start_times.pop(call_id, None)
                        duration_ms = (
                            int((time.time() - started) * 1000) if started else 0
                        )
                        emitted = True
                        yield {
                            "type": "tool_result",
                            "tool": getattr(result, "tool_name", "") or "",
                            "output": _legacy_truncate(output_str),
                            "turn": max(turn, 1),
                            "duration_ms": duration_ms,
                        }
                    elif isinstance(event, AgentRunResultEvent):
                        result = event.result
                        if result_sink is not None:
                            result_sink.append(result)
                        if usage is not None:
                            record_run_usage(usage, result)
                        output = result.output
                        if isinstance(output, DeferredToolRequests):
                            for approval in output.approvals:
                                emitted = True
                                yield {
                                    "type": "pending_action",
                                    "pending_action": {
                                        "tool_name": approval.tool_name,
                                        "arguments": _args_dict(
                                            getattr(approval, "args", None)
                                        ),
                                        "tool_call_id": approval.tool_call_id,
                                        "status": "pending",
                                    },
                                    "turn": max(turn, 1),
                                }
                            return
                        if usage is not None:
                            usage_summary = usage.summary()
                        else:
                            temp = RunUsageLedger()
                            record_run_usage(temp, result)
                            usage_summary = temp.summary()
                        emitted = True
                        yield {
                            "type": "done",
                            "text": output if isinstance(output, str) else str(output),
                            "total_turns": max(turn, 1),
                            "usage": usage_summary,
                        }
                return
            except Exception as exc:  # noqa: BLE001 - 与 legacy 一致：流内异常转 error 事件
                if emitted or recovery_state is None:
                    yield {"type": "error", "message": str(exc)}
                    return
                from app.core import recovery as rc

                if rc.is_rate_limit_error(exc) or rc.is_overloaded_error(exc):
                    if rc.is_overloaded_error(exc):
                        rc._consume_overloaded(recovery_state, None)
                    if attempt < retries - 1:
                        active_sleep = sleep or asyncio.sleep
                        await active_sleep(rc.retry_delay(attempt, rng=rng))
                        continue
                    yield {"type": "error", "message": str(exc)}
                    return
                if rc.is_prompt_too_long_error(exc):
                    if recoveries < max_recoveries and history:
                        history, _stats = await rc.recover_context_overflow(
                            history,
                            summarizer=summarizer,
                            goal=goal,
                            persist_dir=persist_dir,
                        )
                        recovery_state.recovery_count += 1
                        recoveries += 1
                        restart = True
                        break
                    yield {"type": "error", "message": str(exc)}
                    return
                if rc.is_output_limit_error(exc):
                    if (
                        recoveries < max_recoveries
                        and not recovery_state.has_escalated
                        and rc.escalate_tokens(recovery_state)
                    ):
                        recovery_state.recovery_count += 1
                        recoveries += 1
                        restart = True
                        break
                    yield {"type": "error", "message": str(exc)}
                    return
                yield {"type": "error", "message": str(exc)}
                return
        if not restart:
            return


async def iter_sse_frames(
    agent: Any,
    prompt: str | None = None,
    *,
    deps: RunContext | None = None,
    usage: RunUsageLedger | None = None,
    message_history: Sequence[Any] | None = None,
    deferred_tool_results: Any = None,
    usage_limits: Any = None,
    framer: StreamFramer | None = None,
    last_event_id: int | None = None,
    result_sink: list[Any] | None = None,
    recovery_state: Any = None,
    fallback_model: Any = None,
    model_settings: Any = None,
    max_retries: int = 3,
    max_recoveries: int = 2,
    sleep: Any = None,
    goal: str = "",
    summarizer: Any = None,
    persist_dir: str | None = None,
    rng: Any = None,
) -> AsyncIterator[str]:
    """产出 SSE 帧；传入 ``framer`` 时按 Last-Event-ID 先补发重放帧。"""
    active_framer = framer or StreamFramer()
    if last_event_id is not None:
        for frame in active_framer.replay(last_event_id):
            yield frame
    async for event in iter_agent_events(
        agent,
        prompt,
        deps=deps,
        usage=usage,
        message_history=message_history,
        deferred_tool_results=deferred_tool_results,
        usage_limits=usage_limits,
        result_sink=result_sink,
        recovery_state=recovery_state,
        fallback_model=fallback_model,
        model_settings=model_settings,
        max_retries=max_retries,
        max_recoveries=max_recoveries,
        sleep=sleep,
        goal=goal,
        summarizer=summarizer,
        persist_dir=persist_dir,
        rng=rng,
    ):
        event_type = str(event.get("type", "message"))
        yield active_framer.frame(event_type, event)


__all__ = [
    "CANCELLED_TEXT",
    "LEGACY_TOOL_OUTPUT_LIMIT",
    "iter_agent_events",
    "iter_sse_frames",
]
