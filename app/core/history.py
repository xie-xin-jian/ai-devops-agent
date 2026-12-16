"""P2 3c：上下文管理接缝 —— Pydantic AI 原生历史修复 / 压缩 / 大输出持久化 / 重复调用守卫。

对应 legacy 的 ``agent/core/tool_loop.py``（消息修复、重复调用守卫）与
``agent/core/context_compact.py`` + ``agent/core/context_manager.py``（压缩）。
这里的输入输出都是 Pydantic AI 的 ``ModelMessage``，可以直接作为
``Agent(history_processors=[...])`` 使用，不需要再手工拼 dict 或改写 legacy 循环。

设计约束（与 legacy 对齐）：

* 尺寸估算 = ``len(json.dumps(messages, default=str))``，阈值沿用 legacy：
  ``CONTEXT_SOFT_LIMIT=30000`` / ``CONTEXT_LIMIT=50000`` / ``PERSIST_THRESHOLD=8000``
  / ``COMPACT_USER_MESSAGE_BUDGET=12000``。
* 大输出只在超过阈值时才会被替换为“持久化文件 + 500 字预览”；小输出保持原样。
* 压缩摘要必须带固定前缀，防止后续把摘要当成用户原话；摘要不可用时退回
  fresh-window（只保留本轮目标 + 最近用户原话）。
* 重复调用守卫只统计“真正执行过”的调用；策略拒绝、钩子重定向、待审批都不计数。
"""

from __future__ import annotations

import dataclasses
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Mapping, Sequence

from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

__all__ = [
    "CONTEXT_LIMIT",
    "CONTEXT_SOFT_LIMIT",
    "COMPACT_USER_MESSAGE_BUDGET",
    "PERSIST_THRESHOLD",
    "REPEAT_GUARD_EXEMPT",
    "REPEAT_GUARD_LIMIT",
    "GOAL_SECTION",
    "SUMMARY_PREFIX",
    "RepeatGuard",
    "collect_user_texts",
    "compact_messages",
    "estimate_size",
    "make_compaction_processor",
    "persist_large_output",
    "repair_tool_calls",
    "repeat_guard_hook",
    "select_recent_user_texts",
    "tool_result_budget",
    "trim_by_size",
]

# --- 与 legacy agent/platform/config.py 一致的阈值 ---------------------------------
CONTEXT_LIMIT = 50000
CONTEXT_SOFT_LIMIT = 30000
PERSIST_THRESHOLD = 8000
COMPACT_USER_MESSAGE_BUDGET = 12000
REPEAT_GUARD_LIMIT = 3
REPEAT_GUARD_EXEMPT = ("list_background_tasks", "list_tasks", "get_task")

SUMMARY_PREFIX = (
    "以下内容是对此前对话的压缩摘要，不是用户原话。"
    "若摘要与用户原话冲突，以用户原话和本轮目标为准。\n\n"
)
GOAL_SECTION = "## 本轮目标"
INTERRUPTED_TOOL_RESULT_TEXT = (
    "Error: the previous tool call was interrupted before a result was produced."
)
_LARGE_OUTPUT_LIMIT = 500
_INTERNAL_DROPPED_RE = re.compile(r"^\[\d+ earlier messages dropped")


# --- 序列化 / 尺寸估算 -------------------------------------------------------------


def _jsonable(value: Any) -> Any:
    """把 pydantic-ai 消息对象转成可 json.dumps 的结构（用于尺寸估算）。"""

    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _jsonable(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    if hasattr(value, "model_dump"):
        try:
            return _jsonable(value.model_dump())
        except Exception:  # pragma: no cover - 自定义对象兜底
            return str(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def estimate_size(messages: Sequence[ModelMessage]) -> int:
    """历史大小（字节），估算方式与 legacy ``estimate_size`` 相同。"""

    return len(json.dumps([_jsonable(m) for m in messages], default=str, ensure_ascii=False))


def message_text(message: ModelMessage) -> str:
    """提取一条消息里的纯文本（user prompt / text part）。"""

    parts: list[str] = []
    for part in getattr(message, "parts", ()):
        content = getattr(part, "content", None)
        if isinstance(part, UserPromptPart):
            if isinstance(content, str):
                parts.append(content)
            elif isinstance(content, (list, tuple)):
                parts.extend(
                    item if isinstance(item, str) else str(getattr(item, "text", item))
                    for item in content
                )
        elif isinstance(part, TextPart) and isinstance(content, str):
            parts.append(content)
    return "\n".join(p for p in parts if p)


def is_internal_text(text: str) -> bool:
    """判断一段 user 文本是否为内部生成（摘要 / 目标 / 截断占位）。"""

    stripped = (text or "").strip()
    if not stripped:
        return True
    if stripped.startswith("[snipped") or stripped == "[Compacted]":
        return True
    if stripped == GOAL_SECTION or GOAL_SECTION in stripped:
        return True
    if stripped == SUMMARY_PREFIX.strip() or stripped.startswith(SUMMARY_PREFIX):
        return True
    if _INTERNAL_DROPPED_RE.match(stripped):
        return True
    return False


def collect_user_texts(messages: Sequence[ModelMessage]) -> list[str]:
    """收集真实的用户原话（跳过工具结果与内部消息）。"""

    texts: list[str] = []
    for message in messages:
        if not isinstance(message, ModelRequest):
            continue
        for part in message.parts:
            if isinstance(part, UserPromptPart):
                text = message_text(ModelRequest(parts=[part]))
                if not is_internal_text(text):
                    texts.append(text)
    return texts


def select_recent_user_texts(
    messages: Sequence[ModelMessage],
    *,
    budget: int = COMPACT_USER_MESSAGE_BUDGET,
    goal: str = "",
) -> list[str]:
    """从新到旧挑选用户原话，直到预算用完（超预算时保留前缀并标注 truncated）。"""

    selected: list[str] = []
    remaining = budget
    for text in reversed(collect_user_texts(messages)):
        if goal and text == goal:
            continue
        size = len(json.dumps(text, ensure_ascii=False))
        if size <= remaining:
            selected.append(text)
            remaining -= size
            continue
        if remaining > 80:
            selected.append(text[: remaining - 60].rstrip() + "\n...(truncated)")
        break
    selected.reverse()
    return selected


# --- 消息修复 ----------------------------------------------------------------------


def repair_tool_calls(messages: Sequence[ModelMessage]) -> list[ModelMessage]:
    """补齐缺失结果的 tool call，保证发回模型的历史是合法消息序列。

    * ``ModelResponse`` 里的每个 ``ToolCallPart`` 在后续 ``ModelRequest`` 中必须有
      对应的 ``ToolReturnPart`` / ``RetryPromptPart``；
    * 缺失时补一条 ``"Error: the previous tool call was interrupted..."`` 结果；
    * 没有任何改动时返回**原列表对象**（与 legacy ``_repair_message_sequence`` 一致）。
    """

    result: list[ModelMessage] = []
    pending: dict[str, str] = {}
    changed = False

    def flush_pending() -> None:
        nonlocal changed
        if not pending:
            return
        result.append(
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name=name,
                        content=INTERRUPTED_TOOL_RESULT_TEXT,
                        tool_call_id=call_id,
                    )
                    for call_id, name in pending.items()
                ]
            )
        )
        pending.clear()
        changed = True

    for message in messages:
        if isinstance(message, ModelResponse):
            flush_pending()
            result.append(message)
            for part in message.parts:
                if isinstance(part, ToolCallPart):
                    call_id = part.tool_call_id or ""
                    pending[call_id] = part.tool_name
            continue

        if isinstance(message, ModelRequest):
            answered: set[str] = set()
            for part in message.parts:
                if isinstance(part, (ToolReturnPart, RetryPromptPart)):
                    answered.add(getattr(part, "tool_call_id", "") or "")
            extra = [
                ToolReturnPart(
                    tool_name=name,
                    content=INTERRUPTED_TOOL_RESULT_TEXT,
                    tool_call_id=call_id,
                )
                for call_id, name in pending.items()
                if call_id not in answered
            ]
            if extra:
                message = dataclasses.replace(message, parts=[*message.parts, *extra])
                changed = True
            for call_id in list(pending):
                if call_id in answered or any(
                    p.tool_call_id == call_id for p in extra if isinstance(p, ToolReturnPart)
                ):
                    pending.pop(call_id, None)
            result.append(message)
            continue

        result.append(message)

    if pending:
        flush_pending()

    return result if changed else list(messages)


# --- 大输出持久化 ------------------------------------------------------------------


def _safe_tool_id(tool_call_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", tool_call_id or "") or "output"


def persist_large_output(
    output: str,
    tool_call_id: str,
    persist_dir: str | Path | None = None,
    *,
    threshold: int = PERSIST_THRESHOLD,
) -> str:
    """超过阈值的工具输出写入文件并返回预览；小输出原样返回。"""

    if len(output) < threshold:
        return output
    if persist_dir is None:
        return (
            "[Large tool output omitted]\n"
            f"Size: {len(output)} bytes\n"
            f"Preview:\n{output[:_LARGE_OUTPUT_LIMIT]}..."
        )
    directory = Path(persist_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{_safe_tool_id(tool_call_id)}_{int(time.time())}.txt"
    path.write_text(output, encoding="utf-8")
    return (
        f"[Large tool output persisted to {path}]\n"
        f"Size: {len(output)} bytes\n"
        f"Preview:\n{output[:_LARGE_OUTPUT_LIMIT]}..."
    )


def tool_result_budget(
    messages: Sequence[ModelMessage],
    *,
    max_bytes: int = CONTEXT_SOFT_LIMIT,
    persist_dir: str | Path | None = None,
) -> list[ModelMessage]:
    """如果全部工具结果超出预算，就按大小降序把大结果替换为持久化预览。"""

    refs: list[tuple[int, int, int, str, str]] = []  # (msg_idx, part_idx, len, call_id, text)
    total = 0
    for msg_idx, message in enumerate(messages):
        if not isinstance(message, ModelRequest):
            continue
        for part_idx, part in enumerate(message.parts):
            if isinstance(part, ToolReturnPart) and isinstance(part.content, str):
                size = len(part.content)
                total += size
                refs.append((msg_idx, part_idx, size, part.tool_call_id or "", part.content))
    if total <= max_bytes:
        return list(messages)

    working = list(messages)
    for msg_idx, part_idx, size, call_id, text in sorted(refs, key=lambda r: r[2], reverse=True):
        if total <= max_bytes:
            break
        replacement = persist_large_output(text, call_id, persist_dir)
        if replacement == text:
            continue
        message = working[msg_idx]
        assert isinstance(message, ModelRequest)
        parts = list(message.parts)
        parts[part_idx] = dataclasses.replace(parts[part_idx], content=replacement)
        working[msg_idx] = dataclasses.replace(message, parts=parts)
        total += len(replacement) - size
    return working


def trim_by_size(
    messages: Sequence[ModelMessage],
    *,
    max_bytes: int,
    keep_head: int = 1,
) -> list[ModelMessage]:
    """保留头部若干条 + 预算内尽量多的尾部，且不拆开 tool_call / tool_result 对。"""

    items = list(messages)
    if not items:
        return []
    sizes = [estimate_size([m]) for m in items]

    head_end = min(max(keep_head, 0), len(items))
    # 头部不能停在带未决 tool call 的 ModelResponse 上：把紧随其后的结果一并带上
    while head_end < len(items):
        last = items[head_end - 1]
        if isinstance(last, ModelResponse) and any(isinstance(p, ToolCallPart) for p in last.parts):
            head_end += 1
            continue
        break
    used = sum(sizes[:head_end])

    tail_start = len(items)
    while tail_start > head_end and used + sizes[tail_start - 1] <= max_bytes:
        used += sizes[tail_start - 1]
        tail_start -= 1

    if tail_start == head_end and head_end < len(items):
        # 一个都装不下时至少保留最后一条，别把当前轮丢掉
        tail_start = len(items) - 1

    # 尾部起点若是纯工具结果请求，它的 tool call 已被丢弃，结果也一起丢
    while tail_start < len(items):
        candidate = items[tail_start]
        if isinstance(candidate, ModelRequest) and any(
            isinstance(p, (ToolReturnPart, RetryPromptPart)) for p in candidate.parts
        ) and not any(isinstance(p, UserPromptPart) for p in candidate.parts):
            tail_start += 1
            continue
        break

    trimmed = items[:head_end] + items[tail_start:]
    return trimmed


def _ensure_ends_with_request(messages: list[ModelMessage]) -> list[ModelMessage]:
    if messages and isinstance(messages[-1], ModelResponse):
        messages = [*messages, ModelRequest(parts=[UserPromptPart(content="[continue]")])]
    return messages


# --- 压缩 --------------------------------------------------------------------------


def _build_compaction_text(
    messages: Sequence[ModelMessage],
    *,
    goal: str,
    third_title: str,
    third_text: str,
    budget: int,
) -> str:
    user_texts = select_recent_user_texts(messages, budget=budget, goal=goal)
    sections: list[str] = []
    if goal:
        sections.append(f"{GOAL_SECTION}\n{goal}")
    sections.append("## 最近用户原话\n" + "\n".join(f"USER: {text}" for text in user_texts))
    sections.append(f"{third_title}\n{third_text}")
    return SUMMARY_PREFIX + "\n\n".join(sections)


def compact_messages_sync(
    messages: Sequence[ModelMessage],
    *,
    summary: str | None = None,
    goal: str = "",
    budget: int = COMPACT_USER_MESSAGE_BUDGET,
    reason: str = "summary_unavailable",
) -> list[ModelMessage]:
    """同步构造压缩后的单条 user 消息（有摘要走 checkpoint，无摘要走 fresh window）。"""

    if summary:
        content = _build_compaction_text(
            messages, goal=goal, third_title="## 交接摘要", third_text=summary, budget=budget
        )
    else:
        fallback = (
            f"摘要生成失败（{reason}），已开启新的上下文窗口，"
            "仅保留本轮目标与最近用户原话。"
        )
        content = _build_compaction_text(
            messages, goal=goal, third_title="## 交接说明", third_text=fallback, budget=budget
        )
    return [ModelRequest(parts=[UserPromptPart(content=content)])]


async def compact_messages(
    messages: Sequence[ModelMessage],
    *,
    summarizer: Callable[[Sequence[ModelMessage]], str | Awaitable[str]] | None = None,
    goal: str = "",
    budget: int = COMPACT_USER_MESSAGE_BUDGET,
) -> list[ModelMessage]:
    """异步压缩：``summarizer`` 为空或抛错时退回 fresh-window（不丢本轮目标）。"""

    summary: str | None = None
    reason = "summary_unavailable"
    if summarizer is not None:
        try:
            produced = summarizer(messages)
            if hasattr(produced, "__await__"):
                produced = await produced  # type: ignore[misc]
            summary = str(produced or "").strip() or None
            if summary is None:
                reason = "empty_summary"
        except Exception as exc:  # pragma: no cover - 失败路径在测试中覆盖
            reason = f"{type(exc).__name__}: {exc}"
    return compact_messages_sync(
        messages, summary=summary, goal=goal, budget=budget, reason=reason
    )


def make_compaction_processor(
    *,
    summarizer: Callable[[Sequence[ModelMessage]], str | Awaitable[str]] | None = None,
    goal: str = "",
    soft_limit: int = CONTEXT_SOFT_LIMIT,
    hard_limit: int = CONTEXT_LIMIT,
    budget: int = COMPACT_USER_MESSAGE_BUDGET,
    persist_dir: str | Path | None = None,
) -> Callable[[list[ModelMessage]], Awaitable[list[ModelMessage]]]:
    """构造 Pydantic AI ``history_processors`` 回调（软限制裁结果、硬限压缩）。"""

    async def processor(messages: list[ModelMessage]) -> list[ModelMessage]:
        before = estimate_size(messages)
        if before <= soft_limit:
            return list(messages)
        if before <= hard_limit:
            compacted = tool_result_budget(
                messages, max_bytes=soft_limit, persist_dir=persist_dir
            )
        else:
            compacted = await compact_messages(
                messages, summarizer=summarizer, goal=goal, budget=budget
            )
        after = estimate_size(compacted)
        if after > hard_limit:
            compacted = trim_by_size(compacted, max_bytes=soft_limit)
        return _ensure_ends_with_request(compacted)

    return processor


# --- 重复调用守卫 ------------------------------------------------------------------


@dataclass
class RepeatGuard:
    """同一 run 内完全相同的工具调用次数守卫（对齐 legacy ``tool_loop``）。"""

    limit: int = REPEAT_GUARD_LIMIT
    exempt: tuple[str, ...] = REPEAT_GUARD_EXEMPT
    _counts: dict[str, int] = field(default_factory=dict, init=False, repr=False)

    @staticmethod
    def key(name: str, args: Mapping[str, Any] | Any) -> str:
        payload = dict(args) if isinstance(args, Mapping) else {"input": str(args)}
        return f"{name}|{json.dumps(payload, sort_keys=True, default=str)}"

    def check(self, name: str, args: Mapping[str, Any] | Any) -> str | None:
        """返回拦截文案（应作为工具结果原样回给模型），放行返回 ``None``。"""

        if self.limit <= 0 or name in self.exempt:
            return None
        count = self._counts.get(self.key(name, args), 0)
        if count < self.limit - 1:
            return None
        return (
            f"Blocked: this exact `{name}` call already ran {count} time(s) in this run "
            "with the same input. Do not repeat it. Change the approach: use a different "
            "tool, different arguments, or report what is still unknown and why."
        )

    def record(self, name: str, args: Mapping[str, Any] | Any) -> None:
        """记录一次**真正执行过**的调用（策略拒绝/重定向/待审批不要调用）。"""

        if self.limit <= 0 or name in self.exempt:
            return
        key = self.key(name, args)
        self._counts[key] = self._counts.get(key, 0) + 1

    def snapshot(self) -> dict[str, int]:
        return dict(self._counts)


def repeat_guard_hook(guard: RepeatGuard) -> Callable[[str, Any], str | None]:
    """把守卫包装成 ``RunContext.pre_hooks`` 可用的调用前钩子。"""

    def hook(name: str, args: Any) -> str | None:
        return guard.check(name, args)

    return hook
