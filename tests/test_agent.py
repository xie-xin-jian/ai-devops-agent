"""P2 Step 1：Pydantic AI Agent 装配（模型构建 / 工具循环 / 用量记账 / 审批续跑）。

全部用 ``FunctionModel`` 注入，不访问网络；模型构建只校验类型与配置，不发请求。
"""

import asyncio
from types import SimpleNamespace

import pytest
from pydantic_ai import DeferredToolRequests, DeferredToolResults
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

from app.core.agent import AgentSpec, agent_spec, build_agent, build_model, record_run_usage, run_agent
from app.core.usage import RunUsageLedger
from app.tools.registry import ToolRegistry
from app.tools.run_context import RunContext


def test_agent_spec_reads_settings_shape():
    settings = SimpleNamespace(
        model_id="deepseek-chat",
        fallback_model_id="claude-x",
        api_key="k",
        anthropic_base_url="https://api.deepseek.com/anthropic",
        default_max_tokens=4096,
        max_retries=5,
    )
    spec = agent_spec(settings)
    assert spec == AgentSpec(
        model_id="deepseek-chat",
        fallback_model_id="claude-x",
        api_key="k",
        base_url="https://api.deepseek.com/anthropic",
        max_tokens=4096,
        max_retries=5,
    )


def test_build_model_anthropic_and_fallback():
    model = build_model("claude-x", api_key="k", base_url="https://api.deepseek.com/anthropic")
    assert isinstance(model, AnthropicModel)
    assert model.model_name == "claude-x"
    fallback = build_model("claude-x", api_key="k", fallback_model_id="deepseek-chat")
    assert isinstance(fallback, FallbackModel)
    assert len(fallback.models) == 2
    assert getattr(fallback.models[1], "model_name", "") == "deepseek-chat"


def _text_model(text, usage=None):
    def fn(messages, info):
        return ModelResponse(parts=[TextPart(text)], usage=usage or RequestUsage())

    return FunctionModel(fn)


def test_build_agent_plain_text_path():
    agent = build_agent(_text_model("hello"))
    result = asyncio.run(run_agent(agent, "hi", deps=RunContext()))
    assert result.output == "hello"


def test_tool_loop_and_usage_ledger():
    calls = []

    def fn(messages, info):
        last = messages[-1]
        parts = list(getattr(last, "parts", ()))
        if any(p.part_kind == "tool-return" for p in parts):
            return ModelResponse(parts=[TextPart("done")], usage=RequestUsage(input_tokens=5, output_tokens=1))
        return ModelResponse(
            parts=[ToolCallPart("read_file", {"path": "README.md"})],
            usage=RequestUsage(input_tokens=100, output_tokens=20, cache_read_tokens=50),
        )

    registry = ToolRegistry.from_catalog()
    agent = build_agent(
        FunctionModel(fn),
        registry=registry,
        executor=lambda name, args: calls.append((name, args)) or "file-content",
        instructions="be helpful",
        max_tokens=1024,
    )
    ledger = RunUsageLedger()
    result = asyncio.run(run_agent(agent, "read README", deps=RunContext(), usage=ledger))
    assert result.output == "done"
    assert calls == [("read_file", {"path": "README.md"})]
    summary = ledger.summary()
    assert summary["calls"] == 2
    assert summary["input"] == 105
    assert summary["output"] == 21
    assert summary["cache_read"] == 50
    expected_cost = (
        105 / 1_000_000 * 2.0
        + 21 / 1_000_000 * 8.0
        + 50 / 1_000_000 * 0.5
    )
    assert abs(summary["est_cost_cny"] - round(expected_cost, 4)) < 1e-9


def test_record_run_usage_converts_cache_fields():
    ledger = RunUsageLedger()

    class FakeUsage:
        requests = 3
        input_tokens = 10
        output_tokens = 5
        cache_read_tokens = 7
        cache_write_tokens = 2

    converted = record_run_usage(ledger, FakeUsage())
    assert converted is not None
    assert converted.cache_read_input_tokens == 7
    assert converted.cache_creation_input_tokens == 2
    assert ledger.summary()["calls"] == 3
    assert record_run_usage(ledger, None) is None


def test_agent_deferred_approval_resume():
    calls = []

    def fn(messages, info):
        last = messages[-1]
        parts = list(getattr(last, "parts", ()))
        if any(p.part_kind == "tool-return" for p in parts):
            return ModelResponse(parts=[TextPart("done")])
        return ModelResponse(parts=[ToolCallPart("bash", {"command": "echo hi"})])

    registry = ToolRegistry.from_catalog()
    agent = build_agent(
        FunctionModel(fn),
        registry=registry,
        executor=lambda name, args: calls.append((name, args)) or "ran",
    )
    first = asyncio.run(run_agent(agent, "run bash", deps=RunContext()))
    assert isinstance(first.output, DeferredToolRequests)
    assert calls == []
    call_id = first.output.approvals[0].tool_call_id
    second = asyncio.run(
        run_agent(
            agent,
            deps=RunContext(approval_handler=lambda request: True),
            message_history=first.all_messages(),
            deferred_tool_results=DeferredToolResults(approvals={call_id: True}),
        )
    )
    assert second.output == "done"
    assert calls == [("bash", {"command": "echo hi"})]


def test_output_type_can_be_overridden():
    agent = build_agent(_text_model("ok"), output_type=str)
    assert asyncio.run(run_agent(agent, "hi", deps=RunContext())).output == "ok"
