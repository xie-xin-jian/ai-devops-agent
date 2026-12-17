"""P2 收尾：错误恢复（429/529 重试、fallback 切换、溢出压缩、输出升级）。

全部用 ``FunctionModel`` 注入，不访问网络、不真实 sleep。
"""

import asyncio
from types import SimpleNamespace

from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

from app.core.agent import build_agent
from app.core.history import SUMMARY_PREFIX, estimate_size, message_text
from app.core.recovery import (
    ESCALATED_MAX_TOKENS,
    MAX_CONSECUTIVE_529,
    RecoveryState,
    escalate_tokens,
    is_output_limit_error,
    is_overloaded_error,
    is_prompt_too_long_error,
    is_rate_limit_error,
    make_agent_summarizer,
    model_settings_for,
    recover_context_overflow,
    recover_context_overflow_sync,
    retry_delay,
    run_agent_with_recovery,
    with_retry,
    with_retry_async,
)
from app.core.usage import RunUsageLedger


class PromptTooLongError(Exception):
    pass


class OutputLimitError(Exception):
    pass


class RateLimitError(Exception):
    pass


class OverloadedError(Exception):
    pass


class FixedRng:
    def uniform(self, a, b):
        return b


def _sync_sleep_recorder():
    delays = []

    def sleep(delay):
        delays.append(delay)

    return delays, sleep


class AsyncSleepRecorder:
    def __init__(self):
        self.delays = []

    async def __call__(self, delay):
        self.delays.append(delay)


def _text_model(text):
    def fn(messages, info):
        return ModelResponse(parts=[TextPart(text)])

    return FunctionModel(fn)


def _big_history():
    tool_output = "x" * 20000
    return [
        ModelRequest(parts=[UserPromptPart(content="find the bug in parser")]),
        ModelResponse(parts=[ToolCallPart("bash", {"command": "cat big.log"}, tool_call_id="c1")]),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="bash", content=tool_output, tool_call_id="c1")]
        ),
        ModelResponse(parts=[TextPart(content="done")]),
    ]


# --- 重试 ---------------------------------------------------------------------------


def test_retry_delay_backoff_and_cap():
    rng = FixedRng()
    assert retry_delay(0, rng=rng) == 0.5 * 1.25
    assert retry_delay(1, rng=rng) == 1.0 * 1.25
    assert retry_delay(6, rng=rng) == 32.0 * 1.25  # min(500*64, 32000) = 32000
    assert retry_delay(20, rng=rng) == 32.0 * 1.25


def test_with_retry_rate_limit_then_success():
    state = RecoveryState()
    delays, sleep = _sync_sleep_recorder()
    attempts = []

    def fn():
        attempts.append(1)
        if len(attempts) == 1:
            raise RateLimitError("429 too many requests")
        return "ok"

    assert with_retry(fn, state, sleep=sleep, rng=FixedRng()) == "ok"
    assert len(attempts) == 2
    assert delays == [0.5 * 1.25]


def test_with_retry_non_retryable_raises_immediately():
    state = RecoveryState()
    delays, sleep = _sync_sleep_recorder()
    calls = []

    def fn():
        calls.append(1)
        raise ValueError("boom")

    try:
        with_retry(fn, state, sleep=sleep)
    except ValueError as exc:
        assert "boom" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")
    assert len(calls) == 1 and delays == []


def test_with_retry_exhausted_raises_last_error():
    state = RecoveryState()
    delays, sleep = _sync_sleep_recorder()
    calls = []

    def fn():
        calls.append(1)
        raise RateLimitError("429 slow down")

    try:
        with_retry(fn, state, sleep=sleep)
    except RateLimitError:
        pass
    else:  # pragma: no cover
        raise AssertionError("expected RateLimitError")
    assert len(calls) == 3
    assert len(delays) == 2


def test_overloaded_switches_to_fallback_after_threshold():
    state = RecoveryState(
        current_model="primary",
        primary_model="primary",
        fallback_model_id="fallback-model",
    )
    delays, sleep = _sync_sleep_recorder()
    calls = []

    def fn():
        calls.append(1)
        raise OverloadedError("529 overloaded")

    try:
        with_retry(fn, state, sleep=sleep, rng=FixedRng())
    except OverloadedError:
        pass
    else:  # pragma: no cover
        raise AssertionError("expected OverloadedError")
    # MAX_CONSECUTIVE_529=2：第二次 529 时切换，之后计数清零，下一次 529 又计 1
    assert state.current_model == "fallback-model"
    assert state.consecutive_529 == 1
    assert len(calls) == 3
    assert len(delays) == 2


def test_with_retry_async_retries_and_resets_counter():
    state = RecoveryState(consecutive_529=5)
    delay = AsyncSleepRecorder()
    attempts = []

    async def fn():
        attempts.append(1)
        if len(attempts) == 1:
            raise RateLimitError("429")
        return "ok"

    result = asyncio.run(with_retry_async(fn, state, sleep=delay, rng=FixedRng()))
    assert result == "ok"
    assert len(attempts) == 2
    assert state.consecutive_529 == 0
    assert delay.delays == [0.5 * 1.25]


# --- 错误分类 -----------------------------------------------------------------------


def test_error_classifiers():
    assert is_prompt_too_long_error(Exception("Prompt is too long: 200000 tokens"))
    assert is_prompt_too_long_error(Exception("context_length_exceeded"))
    assert is_prompt_too_long_error(Exception("max_context_window exceeded"))
    assert not is_prompt_too_long_error(Exception("connection refused"))

    for marker in ("max_tokens", "max output", "maximum output", "output token", "output length", "completion token"):
        assert is_output_limit_error(Exception(marker)), marker
    assert not is_output_limit_error(Exception("rate limit"))

    assert is_rate_limit_error(RateLimitError("slow down"))
    assert is_rate_limit_error(Exception("HTTP 429"))
    assert is_overloaded_error(OverloadedError("busy"))
    assert is_overloaded_error(Exception("HTTP 529"))


# --- 溢出恢复 -----------------------------------------------------------------------


def test_recover_context_overflow_sync_fresh_window_without_summary():
    messages = _big_history()
    before = estimate_size(messages)
    recovered, stats = recover_context_overflow_sync(messages, goal="fix parser bug")
    assert len(recovered) == 1
    assert isinstance(recovered[0], ModelRequest)
    text = message_text(recovered[0])
    assert text.startswith(SUMMARY_PREFIX)
    assert "交接说明" in text
    assert "fix parser bug" in text
    assert stats["before"] == before
    assert stats["after"] == estimate_size(recovered)
    assert stats["reduced"] is True
    assert stats["within_limit"] is True
    assert stats["limit"] == 50000


def test_recover_context_overflow_sync_with_summary():
    messages = _big_history()
    recovered, stats = recover_context_overflow_sync(
        messages, summary="用户要修 parser 的 bug", goal="fix parser bug"
    )
    text = message_text(recovered[0])
    assert "交接摘要" in text
    assert "用户要修 parser 的 bug" in text
    assert "fix parser bug" in text
    assert stats["reduced"] is True


def test_recover_context_overflow_async_summarizer_and_fallback():
    messages = _big_history()

    async def good_summarizer(msgs):
        return "async summary"

    recovered, stats = asyncio.run(
        recover_context_overflow(messages, summarizer=good_summarizer, goal="g")
    )
    assert "async summary" in message_text(recovered[0])
    assert stats["reduced"] is True

    def bad_summarizer(msgs):
        raise RuntimeError("summarizer down")

    recovered2, _ = asyncio.run(
        recover_context_overflow(messages, summarizer=bad_summarizer, goal="g")
    )
    assert "交接说明" in message_text(recovered2[0])


def test_recover_context_overflow_trims_when_checkpoint_not_smaller():
    # 一条很短的请求：fresh window（固定摘要前缀 + 说明，约 311 字节）反而比
    # 原文（约 184 字节）大，触发 0.9 阈值后的字节硬裁剪路径。
    messages = [ModelRequest(parts=[UserPromptPart(content="hi")])]
    before = estimate_size(messages)
    recovered, stats = recover_context_overflow_sync(
        messages, context_limit=5000, goal=""
    )
    assert stats["after_checkpoint"] >= before * 0.9
    assert recovered == messages
    assert stats["after"] == before
    assert stats["within_limit"] is True


def test_escalate_tokens_only_once():
    state = RecoveryState()
    assert escalate_tokens(state) is True
    assert state.current_max_tokens == ESCALATED_MAX_TOKENS == 16000
    assert state.has_escalated is True
    assert escalate_tokens(state) is False


def test_model_settings_for_merges_max_tokens():
    state = RecoveryState(current_max_tokens=16000)
    settings = model_settings_for(state)
    assert settings == {"max_tokens": 16000}

    merged = model_settings_for(state, {"temperature": 0.2, "max_tokens": 10})
    assert merged == {"temperature": 0.2, "max_tokens": 16000}

    base = {"temperature": 0.3, "max_tokens": 5}
    replaced = model_settings_for(state, base)
    assert replaced["temperature"] == 0.3 and replaced["max_tokens"] == 16000
    assert base["max_tokens"] == 5  # 不修改调用方传入的对象


def test_recovery_state_from_settings():
    settings = SimpleNamespace(
        model_id="deepseek-chat",
        fallback_model_id="claude-x",
        default_max_tokens=4096,
    )
    state = RecoveryState.from_settings(settings)
    assert state.current_model == "deepseek-chat"
    assert state.primary_model == "deepseek-chat"
    assert state.fallback_model_id == "claude-x"
    assert state.current_max_tokens == 4096


# --- 带恢复的 Agent 调用 -------------------------------------------------------------


def test_run_agent_with_recovery_prompt_too_long_compresses_and_retries():
    calls = []

    def fn(messages, info):
        calls.append(1)
        if len(calls) == 1:
            raise PromptTooLongError("prompt is too long: 200000 tokens")
        return ModelResponse(parts=[TextPart(content="ok")])

    agent = build_agent(FunctionModel(fn), output_type=str)
    history = _big_history()
    state = RecoveryState()
    result = asyncio.run(
        run_agent_with_recovery(
            agent,
            "continue",
            message_history=history,
            state=state,
            goal="fix parser bug",
            max_recoveries=1,
        )
    )
    assert result.output == "ok"
    assert len(calls) == 2
    assert state.recovery_count == 1
    first = result.all_messages()[0]
    assert isinstance(first, ModelRequest)
    text = message_text(first)
    assert "交接说明" in text and "fix parser bug" in text


def test_run_agent_with_recovery_output_limit_escalates():
    calls = []

    def fn(messages, info):
        calls.append(1)
        if len(calls) == 1:
            raise OutputLimitError("max_tokens exceeded, output truncated")
        return ModelResponse(parts=[TextPart(content="ok")])

    agent = build_agent(FunctionModel(fn), output_type=str)
    state = RecoveryState()
    result = asyncio.run(run_agent_with_recovery(agent, "hi", state=state))
    assert result.output == "ok"
    assert len(calls) == 2
    assert state.has_escalated is True
    assert state.current_max_tokens == 16000
    assert state.recovery_count == 1


def test_run_agent_with_recovery_rate_limit_retries():
    calls = []
    delay = AsyncSleepRecorder()

    def fn(messages, info):
        calls.append(1)
        if len(calls) == 1:
            raise RateLimitError("429 too many requests")
        return ModelResponse(parts=[TextPart(content="ok")])

    agent = build_agent(FunctionModel(fn), output_type=str)
    state = RecoveryState(consecutive_529=4)
    result = asyncio.run(
        run_agent_with_recovery(agent, "hi", state=state, sleep=delay, rng=FixedRng())
    )
    assert result.output == "ok"
    assert len(calls) == 2
    assert state.consecutive_529 == 0
    assert delay.delays == [0.5 * 1.25]


def test_run_agent_with_recovery_switches_to_fallback_model():
    primary_calls = []
    fallback_calls = []

    def primary_fn(messages, info):
        primary_calls.append(1)
        raise OverloadedError("529 overloaded")

    def fallback_fn(messages, info):
        fallback_calls.append(1)
        return ModelResponse(parts=[TextPart(content="from-fallback")])

    primary = FunctionModel(primary_fn, model_name="primary")
    fallback = FunctionModel(fallback_fn, model_name="fallback-model")
    agent = build_agent(primary, output_type=str)
    state = RecoveryState(
        current_model="primary",
        primary_model="primary",
        fallback_model_id="fallback-model",
    )
    delay = AsyncSleepRecorder()
    result = asyncio.run(
        run_agent_with_recovery(
            agent,
            "hi",
            state=state,
            fallback_model=fallback,
            sleep=delay,
            rng=FixedRng(),
        )
    )
    assert result.output == "from-fallback"
    assert len(primary_calls) == MAX_CONSECUTIVE_529
    assert len(fallback_calls) == 1
    assert state.current_model == "fallback-model"
    assert len(delay.delays) == 2


def test_run_agent_with_recovery_prompt_too_long_without_history_raises():
    def fn(messages, info):
        raise PromptTooLongError("prompt is too long")

    agent = build_agent(FunctionModel(fn), output_type=str)
    try:
        asyncio.run(run_agent_with_recovery(agent, "hi"))
    except PromptTooLongError:
        pass
    else:  # pragma: no cover
        raise AssertionError("expected PromptTooLongError")


def test_run_agent_with_recovery_records_usage():
    def fn(messages, info):
        return ModelResponse(
            parts=[TextPart(content="ok")],
            usage=RequestUsage(input_tokens=10, output_tokens=5),
        )

    agent = build_agent(FunctionModel(fn), output_type=str)
    ledger = RunUsageLedger()
    result = asyncio.run(run_agent_with_recovery(agent, "hi", ledger=ledger))
    assert result.output == "ok"
    summary = ledger.summary()
    assert summary["calls"] == 1
    assert summary["input"] == 10
    assert summary["output"] == 5


def test_make_agent_summarizer_uses_agent():
    captured = []

    def fn(messages, info):
        last = messages[-1]
        captured.append("\n".join(str(getattr(p, "content", "")) for p in last.parts))
        return ModelResponse(parts=[TextPart(content="  summary text  ")])

    agent = build_agent(FunctionModel(fn), output_type=str)
    summarizer = make_agent_summarizer(agent)
    summary = asyncio.run(
        summarizer([ModelRequest(parts=[UserPromptPart(content="user said hello")])])
    )
    assert summary == "summary text"
    assert "user said hello" in captured[0]

def test_run_agent_with_recovery_state_retries_rate_limit():
    from app.core.agent import run_agent

    calls = []

    def fn(messages, info):
        calls.append(len(messages))
        if len(calls) == 1:
            raise RateLimitError("429 too many requests")
        return ModelResponse(parts=[TextPart("ok")])

    agent = build_agent(FunctionModel(fn))
    result = asyncio.run(
        run_agent(agent, "hi", recovery_state=RecoveryState())
    )
    assert result.output == "ok"
    assert len(calls) == 2
