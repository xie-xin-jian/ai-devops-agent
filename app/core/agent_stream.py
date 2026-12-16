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

``iter_sse_frames`` 在此之上套 ``app.core.stream.StreamFramer``：事件分配单调 id、
写入重放窗口、产出与 legacy 同口径 SSE 字符串帧；传入 ``last_event_id`` 时先补发
断线期间的重放窗口帧（Last-Event-ID 续传）。
"""

from __future__ import annotations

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
) -> AsyncIterator[dict]:
    """运行 ``agent.run_stream_events`` 并产出 legacy 形状的事件 dict。

    ``result_sink`` 非空时，``AgentRunResultEvent`` 的 ``result`` 会被追加进去；
    会话层据此把 ``result.all_messages()`` 写回历史、把 ``DeferredToolRequests``
    留作审批恢复用（流事件本身保持 legacy 形状，不携带框架对象）。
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

    kwargs: dict[str, Any] = {"deps": deps}
    if message_history is not None:
        kwargs["message_history"] = message_history
    if deferred_tool_results is not None:
        kwargs["deferred_tool_results"] = deferred_tool_results
    if usage_limits is not None:
        kwargs["usage_limits"] = usage_limits

    turn = 0
    thinking_turn = 0
    start_times: dict[str, float] = {}
    if deps is not None and deps.cancelled:
        yield {"type": "cancelled", "text": CANCELLED_TEXT}
        return
    try:
        async for event in agent.run_stream_events(prompt, **kwargs):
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
                        yield {"type": "text_delta", "delta": initial}
                elif isinstance(part, ThinkingPart) and thinking_turn != turn:
                    thinking_turn = turn
                    yield {"type": "thinking", "turn": turn}
            elif isinstance(event, PartDeltaEvent):
                delta = getattr(event, "delta", None)
                if isinstance(delta, TextPartDelta):
                    chunk = getattr(delta, "content_delta", "") or ""
                    if chunk:
                        yield {"type": "text_delta", "delta": chunk}
                elif isinstance(delta, ThinkingPartDelta) and thinking_turn != turn:
                    thinking_turn = turn
                    yield {"type": "thinking", "turn": turn}
            elif isinstance(event, FunctionToolCallEvent):
                part = event.part
                call_id = str(getattr(part, "tool_call_id", "") or "")
                start_times[call_id] = time.time()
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
                duration_ms = int((time.time() - started) * 1000) if started else 0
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
                        yield {
                            "type": "pending_action",
                            "pending_action": {
                                "tool_name": approval.tool_name,
                                "arguments": _args_dict(getattr(approval, "args", None)),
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
                yield {
                    "type": "done",
                    "text": output if isinstance(output, str) else str(output),
                    "total_turns": max(turn, 1),
                    "usage": usage_summary,
                }
    except Exception as exc:  # noqa: BLE001 - 与 legacy 一致：流内异常转 error 事件
        yield {"type": "error", "message": str(exc)}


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
    ):
        event_type = str(event.get("type", "message"))
        yield active_framer.frame(event_type, event)


__all__ = [
    "CANCELLED_TEXT",
    "LEGACY_TOOL_OUTPUT_LIMIT",
    "iter_agent_events",
    "iter_sse_frames",
]
