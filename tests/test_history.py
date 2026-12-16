"""P2 3c：Pydantic AI 原生历史管理 —— 消息修复 / 压缩 / 大输出持久化 / 重复守卫。

对齐 legacy ``tool_loop.py`` + ``context_compact.py`` + ``context_manager.py`` 的行为，
并验证它能直接作为 ``Agent(history_processors=[...])`` 接入框架。
"""

from __future__ import annotations

import asyncio
import json

from pydantic_ai import Agent
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import FunctionModel

from app.core.history import (
    CONTEXT_LIMIT,
    CONTEXT_SOFT_LIMIT,
    COMPACT_USER_MESSAGE_BUDGET,
    GOAL_SECTION,
    INTERRUPTED_TOOL_RESULT_TEXT,
    PERSIST_THRESHOLD,
    SUMMARY_PREFIX,
    RepeatGuard,
    collect_user_texts,
    compact_messages,
    estimate_size,
    make_compaction_processor,
    message_text,
    persist_large_output,
    repair_tool_calls,
    repeat_guard_hook,
    select_recent_user_texts,
    tool_result_budget,
    trim_by_size,
)
from app.tools.run_context import RunContext


def _req(*parts):
    return ModelRequest(parts=list(parts))


def _resp(*parts):
    return ModelResponse(parts=list(parts))


def _user(text):
    return UserPromptPart(content=text)


# --- 基础工具 ----------------------------------------------------------------------


def test_estimate_size_and_message_text():
    messages = [_req(_user("hello")), _resp(TextPart("world"))]
    assert estimate_size(messages) == len(json.dumps(messages, default=str)) or estimate_size(messages) > 0
    assert "hello" in message_text(messages[0])
    assert message_text(messages[1]) == "world"
    assert estimate_size([]) == 2


def test_collect_user_texts_skips_internal_and_tool_parts():
    messages = [
        _req(_user("first")),
        _resp(ToolCallPart("read_file", {"path": "x"}, tool_call_id="c1")),
        _req(ToolReturnPart("read_file", "ok", tool_call_id="c1")),
        _req(_user(SUMMARY_PREFIX + "summary body")),
        _req(_user(GOAL_SECTION + "\ngoal")),
        _req(_user("[snipped old]")),
        _req(_user("[12 earlier messages dropped]")),
        _resp(TextPart("assistant")),
        _req(_user("second")),
    ]
    assert collect_user_texts(messages) == ["first", "second"]


def test_select_recent_user_texts_respects_budget_and_goal():
    long_text = "x" * 200
    messages = [_req(_user("old")), _req(_user("中年" * 10)), _req(_user("goal"))]
    selected = select_recent_user_texts(messages, budget=22, goal="goal")
    assert selected == ["中年" * 10]
    assert "goal" not in selected
    big = select_recent_user_texts([_req(_user(long_text))], budget=150)
    assert big and big[0].endswith("...(truncated)")
    assert select_recent_user_texts([_req(_user("ok"))], budget=COMPACT_USER_MESSAGE_BUDGET) == ["ok"]


# --- 消息修复 ----------------------------------------------------------------------


def test_repair_inserts_missing_tool_result_after_call():
    messages = [
        _req(_user("hi")),
        _resp(ToolCallPart("read_file", {"path": "a"}, tool_call_id="c1")),
        _req(_user("next")),
    ]
    repaired = repair_tool_calls(messages)
    assert repaired is not messages
    assert len(repaired) == 3
    parts = repaired[2].parts
    assert isinstance(parts[-1], ToolReturnPart)
    assert parts[-1].tool_call_id == "c1"
    assert parts[-1].tool_name == "read_file"
    assert parts[-1].content == INTERRUPTED_TOOL_RESULT_TEXT


def test_repair_appends_request_when_call_is_last_message():
    messages = [
        _req(_user("hi")),
        _resp(ToolCallPart("read_file", {"path": "a"}, tool_call_id="c1")),
    ]
    repaired = repair_tool_calls(messages)
    assert len(repaired) == 3
    assert isinstance(repaired[-1], ModelRequest)
    assert isinstance(repaired[-1].parts[0], ToolReturnPart)


def test_repair_handles_multiple_calls_and_answered_retry():
    messages = [
        _resp(
            ToolCallPart("a", {}, tool_call_id="1"),
            ToolCallPart("b", {}, tool_call_id="2"),
            ToolCallPart("c", {}, tool_call_id="3"),
        ),
        _req(
            ToolReturnPart("a", "done", tool_call_id="1"),
            RetryPromptPart("bad", tool_call_id="2", tool_name="b"),
        ),
        _resp(TextPart("ok")),
    ]
    repaired = repair_tool_calls(messages)
    extra = [
        p for p in repaired[1].parts
        if isinstance(p, ToolReturnPart) and p.content == INTERRUPTED_TOOL_RESULT_TEXT
    ]
    assert [p.tool_call_id for p in extra] == ["3"]
    assert repaired[1].parts[0].content == "done"


def test_repair_returns_same_content_when_nothing_to_fix():
    messages = [
        _req(_user("hi")),
        _resp(ToolCallPart("a", {}, tool_call_id="1")),
        _req(ToolReturnPart("a", "done", tool_call_id="1")),
    ]
    repaired = repair_tool_calls(messages)
    assert repaired == messages
    assert estimate_size(repaired) == estimate_size(messages)
    # 原消息对象不被修改
    assert isinstance(messages[2].parts[0], ToolReturnPart)


# --- 大输出持久化 ------------------------------------------------------------------


def test_persist_large_output_threshold_and_preview(tmp_path):
    small = "x" * (PERSIST_THRESHOLD - 1)
    assert persist_large_output(small, "c1", tmp_path) == small
    large = "y" * (PERSIST_THRESHOLD + 10)
    preview = persist_large_output(large, "c 1/2", tmp_path)
    files = list(tmp_path.iterdir())
    assert len(files) == 1
    assert files[0].read_text(encoding="utf-8") == large
    assert preview.startswith("[Large tool output persisted to ")
    assert f"Size: {len(large)} bytes" in preview
    assert preview.endswith("...")
    omitted = persist_large_output(large, "c2", None)
    assert omitted.startswith("[Large tool output omitted]")


def test_tool_result_budget_replaces_only_large_results(tmp_path):
    big_a = "a" * 20000
    big_b = "b" * 16000
    messages = [
        _req(_user("go")),
        _resp(ToolCallPart("a", {}, tool_call_id="ca"), ToolCallPart("b", {}, tool_call_id="cb")),
        _req(
            ToolReturnPart("a", big_a, tool_call_id="ca"),
            ToolReturnPart("b", big_b, tool_call_id="cb"),
            ToolReturnPart("c", "small", tool_call_id="cc"),
        ),
    ]
    compacted = tool_result_budget(messages, max_bytes=10000, persist_dir=tmp_path)
    returns = [p for p in compacted[2].parts if isinstance(p, ToolReturnPart)]
    assert returns[0].content.startswith("[Large tool output persisted to ")
    assert returns[1].content.startswith("[Large tool output persisted to ")
    assert returns[2].content == "small"
    assert len(list(tmp_path.iterdir())) == 2
    # 预算足够时原样返回内容
    assert tool_result_budget(messages[:2], max_bytes=100000, persist_dir=tmp_path) == messages[:2]


# --- 压缩 --------------------------------------------------------------------------


def test_compact_without_summarizer_uses_fresh_window():
    messages = [
        _req(_user("first question")),
        _resp(TextPart("answer")),
        _req(_user("latest question")),
    ]
    compacted = asyncio.run(compact_messages(messages, goal="fix bug"))
    assert len(compacted) == 1
    assert isinstance(compacted[0], ModelRequest)
    text = compacted[0].parts[0].content
    assert text.startswith(SUMMARY_PREFIX)
    assert f"{GOAL_SECTION}\nfix bug" in text
    assert "USER: first question" in text
    assert "USER: latest question" in text
    assert "摘要生成失败（summary_unavailable）" in text
    assert "## 交接说明" in text


def test_compact_with_summary_and_failure_fallback():
    messages = [_req(_user("question"))]
    ok = asyncio.run(compact_messages(messages, summarizer=lambda _m: "handoff"))
    text = ok[0].parts[0].content
    assert "## 交接摘要\nhandoff" in text
    assert SUMMARY_PREFIX in text

    def boom(_m):
        raise RuntimeError("model down")

    failed = asyncio.run(compact_messages(messages, summarizer=boom))
    assert "摘要生成失败（RuntimeError: model down）" in failed[0].parts[0].content


def test_trim_keeps_head_tail_and_avoids_orphan_results():
    messages = [_req(_user(f"message {i} " + "z" * 500)) for i in range(10)]
    trimmed = trim_by_size(messages, max_bytes=1600, keep_head=1)
    assert trimmed[0] is messages[0]
    assert trimmed[-1] is messages[-1]
    assert len(trimmed) < len(messages)


def test_trim_extends_head_over_dangling_tool_call():
    messages = [
        _resp(ToolCallPart("a", {}, tool_call_id="1")),
        _req(ToolReturnPart("a", "result", tool_call_id="1")),
        _req(_user("x" * 2000)),
    ]
    trimmed = trim_by_size(messages, max_bytes=100, keep_head=1)
    assert any(isinstance(p, ToolReturnPart) for p in trimmed[1].parts)


def test_compaction_processor_soft_path_trims_tool_results(tmp_path):
    messages = [
        _req(_user("start")),
        _resp(ToolCallPart("bash", {}, tool_call_id="c1")),
        _req(ToolReturnPart("bash", "o" * (CONTEXT_SOFT_LIMIT + 1000), tool_call_id="c1")),
    ]
    processor = make_compaction_processor(persist_dir=tmp_path)
    processed = asyncio.run(processor(messages))
    assert len(processed) == 3
    text = processed[2].parts[0].content
    assert text.startswith("[Large tool output persisted to ")
    assert estimate_size(processed) <= CONTEXT_SOFT_LIMIT


def test_compaction_processor_hard_path_and_agent_integration(tmp_path):
    messages = [
        _req(_user("old goal")),
        _resp(TextPart("w" * (CONTEXT_LIMIT + 2000))),
        _req(_user("latest question")),
    ]
    processor = make_compaction_processor(goal="refactor", persist_dir=tmp_path)
    processed = asyncio.run(processor(messages))
    assert len(processed) == 1
    assert isinstance(processed[0], ModelRequest)
    assert processed[0].parts[0].content.startswith(SUMMARY_PREFIX)

    def model_fn(messages, info):
        user_texts = [message_text(m) for m in messages if isinstance(m, ModelRequest)]
        assert any(SUMMARY_PREFIX in t for t in user_texts)
        return ModelResponse(parts=[TextPart("ok")])

    agent = Agent(
        FunctionModel(model_fn),
        deps_type=RunContext,
        history_processors=[processor],
    )
    history = [
        _req(_user("old goal")),
        _resp(TextPart("w" * (CONTEXT_LIMIT + 2000))),
        _req(_user("previous question")),
    ]
    result = asyncio.run(
        agent.run("latest question", deps=RunContext(), message_history=history)
    )
    assert result.output == "ok"


# --- 重复调用守卫 ------------------------------------------------------------------


def test_repeat_guard_blocks_on_third_identical_call():
    guard = RepeatGuard()
    assert guard.check("read_file", {"path": "a"}) is None
    guard.record("read_file", {"path": "a"})
    assert guard.check("read_file", {"path": "a"}) is None
    guard.record("read_file", {"path": "a"})
    blocked = guard.check("read_file", {"path": "a"})
    assert blocked is not None
    assert blocked.startswith("Blocked: this exact `read_file` call already ran 2 time(s)")
    assert guard.check("read_file", {"path": "b"}) is None
    assert guard.check("list_tasks", {}) is None
    assert guard.snapshot() == {'read_file|{"path": "a"}': 2}


def test_repeat_guard_hook_is_usable_as_pre_hook():
    guard = RepeatGuard()
    hook = repeat_guard_hook(guard)
    guard.record("bash", {"command": "ls"})
    guard.record("bash", {"command": "ls"})
    assert hook("bash", {"command": "ls"}).startswith("Blocked:")
    assert hook("bash", {"command": "pwd"}) is None
