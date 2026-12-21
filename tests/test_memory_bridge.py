"""P5 6b：记忆后端桥（本地 / Mem0 / MCP memory server / 动态指令注入）。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from pydantic_ai import Agent
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from app.memory.bridge import (
    LocalMemoryBackend,
    McpMemoryBackend,
    Mem0Backend,
    MemoryBridge,
)


def _principal(pid="u1", roles=(), authenticated=True):
    return SimpleNamespace(id=pid, roles=roles, authenticated=authenticated)


def _memory(mid, content, *, scope="global", status="active", **extra):
    base = {
        "id": mid,
        "content": content,
        "memory_type": "semantic",
        "category": "general",
        "scope": scope,
        "owner_id": "",
        "status": status,
        "importance": 4,
        "confidence": 0.9,
        "access_count": 0,
        "last_accessed_at": 0.0,
        "created_at": 0.0,
        "updated_at": 0.0,
    }
    base.update(extra)
    return base


def _run(coro):
    return asyncio.run(coro)


def test_local_backend_formats_legacy_style_context():
    memories = [
        _memory("m1", "kubectl rollout restart deployment for deploy procedure"),
        _memory("m2", "kubectl rollout undo procedure", scope="session:s1"),
        _memory("m3", "kubectl rollout status", scope="session:other"),
    ]
    backend = LocalMemoryBackend(memories)
    bridge = MemoryBridge(backend)
    text = _run(
        bridge.format_context(
            "kubectl rollout", principal=_principal(), session_id="s1"
        )
    )
    assert text.startswith("Relevant memories:\n")
    assert "(id=m1, semantic, general, importance=4)" in text
    assert "(id=m2," in text
    assert "m3" not in text
    assert _run(bridge.format_context("zzzz")) == ""


def test_viewer_and_unauthenticated_scope_boundary():
    backend = LocalMemoryBackend(
        [
            _memory("m1", "deploy kubectl rollout guide", scope="global"),
            _memory("m2", "deploy kubectl rollout secret", scope="user:u2"),
            _memory("m3", "deploy kubectl rollout session", scope="session:s1"),
        ]
    )
    bridge = MemoryBridge(backend)
    viewer = _principal(roles=["viewer"])
    found = _run(bridge.search("kubectl rollout", principal=viewer, session_id="s1"))
    assert {item["id"] for item in found} == {"m1", "m3"}

    anon = _principal(authenticated=False)
    assert _run(bridge.search("kubectl rollout", principal=anon, session_id="s1")) == []

    # legacy 约定：admin 的下推作用域是 default_scope；显式 scopes 可放宽，且 can_read_scope 放行全部
    admin = _principal(pid="admin", roles=["admin"])
    default_found = _run(
        bridge.search("kubectl rollout", principal=admin, session_id="s1")
    )
    assert {item["id"] for item in default_found} == {"m3"}
    all_found = _run(
        bridge.search(
            "kubectl rollout",
            principal=admin,
            session_id="s1",
            scopes=["global", "user:u2", "session:s1"],
        )
    )
    assert {item["id"] for item in all_found} == {"m1", "m2", "m3"}


class RawBackend:
    """故意返回越权/非 active/重复记录，验证桥层边界。"""

    def __init__(self, items):
        self.items = items
        self.kwargs = None

    async def search(self, query, *, limit=5, scopes=None, memory_type=None):
        self.kwargs = {"limit": limit, "scopes": scopes, "memory_type": memory_type}
        return list(self.items)

    async def add(self, content, **kwargs):
        return {"content": content, **kwargs}


def test_bridge_filters_external_results_even_if_backend_ignores_scope():
    backend = RawBackend(
        [
            _memory("ok", "deploy kubectl rollout"),
            _memory("other", "deploy kubectl rollout", scope="session:other"),
            _memory("inactive", "deploy kubectl rollout", status="archived"),
            _memory("ok", "deploy kubectl rollout"),
            {"id": "empty", "content": ""},
        ]
    )
    bridge = MemoryBridge(backend, limit=3)
    found = _run(
        bridge.search(
            "kubectl rollout",
            principal=_principal(),
            session_id="s1",
            limit=2,
        )
    )
    assert [item["id"] for item in found] == ["ok"]
    assert backend.kwargs["limit"] == 2
    assert backend.kwargs["scopes"] == ["global", "session:s1", "user:u1"]


class FakeMem0:
    def __init__(self):
        self.calls = []

    async def search(self, query, **kwargs):
        self.calls.append(("search", query, kwargs))
        return {
            "results": [
                {
                    "id": "a1",
                    "memory": "deploy uses kubectl rollout",
                    "metadata": {"scope": "user:u1", "memory_type": "procedural"},
                    "score": 0.7,
                },
                {
                    "id": "a2",
                    "content": "deploy uses helm",
                    "metadata": {"scope": "global", "memory_type": "semantic"},
                },
            ]
        }

    async def add(self, content, **kwargs):
        self.calls.append(("add", content, kwargs))
        return {"id": "new1", "content": content}


def test_mem0_backend_normalizes_and_adds_metadata():
    client = FakeMem0()
    backend = Mem0Backend(client, user_id="u1", infer=False)
    bridge = MemoryBridge(backend)
    found = _run(bridge.search("kubectl rollout", principal=_principal()))
    assert [item["id"] for item in found] == ["a1", "a2"]
    assert found[0]["content"] == "deploy uses kubectl rollout"
    assert found[0]["memory_type"] == "procedural"
    assert found[0]["scope"] == "user:u1"
    assert found[0]["score"] == 0.7
    call = client.calls[0]
    assert call[0] == "search" and call[1] == "kubectl rollout"
    assert call[2]["limit"] == 5 and call[2]["user_id"] == "u1"

    added = _run(
        bridge.add(
            "remember this",
            scope="user:u1",
            memory_type="episodic",
            metadata={"source": "chat"},
        )
    )
    assert added == {"id": "new1", "content": "remember this"}
    add_call = client.calls[-1]
    assert add_call[0] == "add"
    assert add_call[2]["infer"] is False
    assert add_call[2]["metadata"]["scope"] == "user:u1"
    assert add_call[2]["metadata"]["memory_type"] == "episodic"
    assert add_call[2]["metadata"]["source"] == "chat"


class FakeMcpManager:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    async def call_tool(self, server, tool, arguments=None):
        self.calls.append((server, tool, dict(arguments or {})))
        if callable(self.reply):
            return self.reply(server, tool, arguments)
        return self.reply


def test_mcp_memory_backend_parses_json_and_errors():
    import json

    reply = json.dumps(
        {
            "memories": [
                {
                    "id": "x1",
                    "content": "deploy uses kubectl rollout",
                    "scope": "global",
                    "memory_type": "semantic",
                },
                {
                    "id": "x2",
                    "content": "deploy uses kubectl rollout",
                    "scope": "session:other",
                },
            ]
        }
    )
    manager = FakeMcpManager(reply)
    backend = McpMemoryBackend(manager, "memory-srv")
    found = _run(
        backend.search(
            "kubectl rollout",
            limit=3,
            scopes=["global", "session:s1"],
            memory_type="semantic",
        )
    )
    assert [item["id"] for item in found] == ["x1"]
    call = manager.calls[0]
    assert call == (
        "memory-srv",
        "search_memories",
        {
            "query": "kubectl rollout",
            "limit": 3,
            "scopes": ["global", "session:s1"],
            "memory_type": "semantic",
        },
    )

    err_manager = FakeMcpManager("MCP error: unknown tool 'search_memories'")
    assert _run(McpMemoryBackend(err_manager, "memory-srv").search("q")) == []

    text_manager = FakeMcpManager("line one\nline two")
    plain = _run(McpMemoryBackend(text_manager, "memory-srv").search("q"))
    assert [item["content"] for item in plain] == ["line one", "line two"]

    added = _run(
        McpMemoryBackend(FakeMcpManager('{"id": "n1"}'), "memory-srv").add(
            "remember", scope="user:u1"
        )
    )
    assert added == {"id": "n1"}


def test_instruction_provider_injects_relevant_memories():
    bridge = MemoryBridge(
        LocalMemoryBackend(
            [_memory("m1", "kubectl rollout restart is the deploy procedure")]
        )
    )
    provider = bridge.instruction_provider("kubectl rollout")
    ctx = SimpleNamespace(
        deps=SimpleNamespace(principal=_principal(), session_id="s1")
    )
    text = _run(provider(ctx))
    assert text.startswith("Relevant memories:\n[1] (id=m1,")

    called = []

    def query_fn(ctx):
        called.append(ctx)
        return "kubectl rollout"

    provider = bridge.instruction_provider(query_fn)
    assert _run(provider(ctx)).startswith("Relevant memories:")
    assert called == [ctx]


def test_dynamic_instructions_reach_pydantic_ai_agent():
    bridge = MemoryBridge(
        LocalMemoryBackend(
            [_memory("m1", "kubectl rollout restart is the deploy procedure")]
        )
    )
    seen_system = []

    def model_fn(messages, info):
        for message in messages:
            instructions = getattr(message, "instructions", "")
            if isinstance(instructions, str) and "Relevant memories:" in instructions:
                seen_system.append(instructions)
        return ModelResponse(parts=[TextPart("ok")])

    agent = Agent(
        FunctionModel(model_fn),
        instructions=bridge.instruction_provider(
            lambda ctx: "kubectl rollout",
            principal=_principal(),
            session_id="s1",
        ),
        output_type=str,
    )
    result = agent.run_sync("how do I deploy?")
    assert result.output == "ok"
    assert seen_system and "(id=m1," in seen_system[0]
