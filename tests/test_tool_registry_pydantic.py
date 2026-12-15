"""P1 迁移接缝：catalog → Pydantic AI Tool 的定义对齐与调用语义。

覆盖：49 个工具定义与 catalog JSON Schema 逐字段一致；参数校验失败转
``ModelRetry``；策略拒绝返回 legacy 文案；审批转 ``DeferredToolRequests``
并在带 ``message_history`` 的续跑中放行；pre-hooks 短路；executor 注入。
"""

import asyncio

import pytest
from pydantic import ValidationError
from pydantic_ai import DeferredToolRequests, DeferredToolResults
from pydantic_ai.messages import ModelRequest, ModelResponse, RetryPromptPart, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from app.tools.policy import PolicyContext
from app.tools.registry import ToolRegistry, schema_to_model
from app.tools.run_context import RunContext


@pytest.fixture(scope="module")
def registry():
    return ToolRegistry.from_catalog()


def _agent_tools(registry, executor=None):
    return registry.pydantic_toolset(executor=executor, max_retries=2)


def test_catalog_definitions_match_pydantic_tools(registry):
    bindings = registry.list_tools()
    tools = registry.pydantic_tools()
    assert len(bindings) == 49
    assert [b.name for b in bindings] == [t.tool_def.name for t in tools]
    for binding, tool in zip(bindings, tools):
        assert tool.tool_def.description == binding.description
        assert tool.tool_def.parameters_json_schema == binding.input_schema()


def test_schema_to_model_validates_required_and_extra(registry):
    model = schema_to_model("read_file", registry.get("read_file").input_schema())
    with pytest.raises(ValidationError) as missing:
        model()
    assert "path" in str(missing.value)
    with pytest.raises(ValidationError) as extra:
        model(path="README.md", bogus=1)
    assert "bogus" in str(extra.value)
    obj = model(path="README.md")
    assert obj.path == "README.md"


def _scripted_model(responses):
    def fn(messages, info):
        return responses.pop(0)

    return FunctionModel(fn)


def test_invalid_arguments_trigger_model_retry_then_succeed(registry):
    calls = []
    responses = [
        ModelResponse(parts=[ToolCallPart("read_file", {})]),
        ModelResponse(parts=[ToolCallPart("read_file", {"path": "README.md"})]),
        ModelResponse(parts=[TextPart("done")]),
    ]
    agent = _make_agent(registry, _scripted_model(responses), executor=lambda name, args: calls.append((name, args)) or "content")
    result = asyncio.run(agent.run("hi", deps=RunContext()))
    assert result.output == "done"
    assert calls == [("read_file", {"path": "README.md"})]
    retries = [p for m in result.all_messages() for p in getattr(m, "parts", ()) if isinstance(p, RetryPromptPart)]
    assert retries and "Invalid arguments" in retries[0].content


def test_policy_denied_returns_legacy_message(registry):
    calls = []
    responses = [
        ModelResponse(parts=[ToolCallPart("write_file", {"path": "a.txt", "content": "x"})]),
        ModelResponse(parts=[TextPart("done")]),
    ]
    agent = _make_agent(registry, _scripted_model(responses), executor=lambda name, args: calls.append((name, args)) or "ok")
    result = asyncio.run(agent.run("hi", deps=RunContext(policy=PolicyContext(write_enabled=False))))
    assert result.output == "done"
    assert calls == []
    returns = [p for m in result.all_messages() for p in getattr(m, "parts", ()) if isinstance(p, ToolReturnPart)]
    assert returns and returns[0].content.startswith("Policy denied: ")


def test_pre_hook_short_circuits_executor(registry):
    calls = []
    responses = [
        ModelResponse(parts=[ToolCallPart("bash", {"command": "echo hi"})]),
        ModelResponse(parts=[TextPart("done")]),
    ]
    agent = _make_agent(registry, _scripted_model(responses), executor=lambda name, args: calls.append((name, args)) or "ran")
    result = asyncio.run(
        agent.run(
            "hi",
            deps=RunContext(pre_hooks=(lambda name, args: f"redirected:{name}",)),
        )
    )
    assert result.output == "done"
    assert calls == []
    returns = [p for m in result.all_messages() for p in getattr(m, "parts", ()) if isinstance(p, ToolReturnPart)]
    assert returns and returns[0].content == "redirected:bash"


def test_missing_executor_retries_with_message(registry):
    responses = [
        ModelResponse(parts=[ToolCallPart("read_file", {"path": "README.md"})]),
        ModelResponse(parts=[TextPart("done")]),
    ]
    agent = _make_agent(registry, _scripted_model(responses), executor=None)
    result = asyncio.run(agent.run("hi", deps=RunContext()))
    assert result.output == "done"
    retries = [p for m in result.all_messages() for p in getattr(m, "parts", ()) if isinstance(p, RetryPromptPart)]
    assert any("No executor configured" in str(p.content) for p in retries)


def test_approval_required_returns_deferred_then_resumes(registry):
    calls = []
    responses = [
        ModelResponse(parts=[ToolCallPart("bash", {"command": "rm -rf /tmp/x"})]),
        ModelResponse(parts=[TextPart("done")]),
    ]
    agent = _make_agent(registry, _scripted_model(responses), executor=lambda name, args: calls.append((name, args)) or "ran")
    first = asyncio.run(agent.run("hi", deps=RunContext()))
    assert isinstance(first.output, DeferredToolRequests)
    assert calls == []
    assert len(first.output.approvals) == 1
    assert first.output.approvals[0].tool_name == "bash"
    call_id = first.output.approvals[0].tool_call_id
    second = asyncio.run(
        agent.run(
            message_history=first.all_messages(),
            deps=RunContext(approval_handler=lambda request: True),
            deferred_tool_results=DeferredToolResults(approvals={call_id: True}),
        )
    )
    assert second.output == "done"
    assert calls == [("bash", {"command": "rm -rf /tmp/x"})]


def test_approval_handler_approves_without_deferral(registry):
    calls = []
    responses = [
        ModelResponse(parts=[ToolCallPart("bash", {"command": "echo ok"})]),
        ModelResponse(parts=[TextPart("done")]),
    ]
    agent = _make_agent(registry, _scripted_model(responses), executor=lambda name, args: calls.append((name, args)) or "ran")
    result = asyncio.run(agent.run("hi", deps=RunContext(approval_handler=lambda request: True)))
    assert result.output == "done"
    assert calls == [("bash", {"command": "echo ok"})]


def _make_agent(registry, model, *, executor):
    from pydantic_ai import Agent

    return Agent(
        model,
        deps_type=RunContext,
        toolsets=[_agent_tools(registry, executor=executor)],
        output_type=[str, DeferredToolRequests],
        retries=2,
    )
