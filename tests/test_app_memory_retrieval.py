"""P5 6b：记忆检索纯函数版测试（对照 legacy MemoryRetrievalMixin 语义）。"""

from __future__ import annotations

from types import SimpleNamespace

from app.memory.retrieval import (
    best_near_duplicate,
    extract_memories,
    format_relevant,
    readable_memories,
    select_memories,
)


def _memory(mid: str, content: str, **overrides):
    data = {
        "id": mid,
        "content": content,
        "memory_type": "semantic",
        "scope": "global",
        "status": "active",
        "category": "general",
        "importance": 3,
        "confidence": 0.9,
        "access_count": 0,
        "created_at": 1000.0,
        "updated_at": 1000.0,
        "tags": [],
        "entity_type": "",
        "entity_key": "",
        "owner_id": "",
    }
    data.update(overrides)
    return data


def _principal(roles=(), authenticated=True, uid="u1"):
    return SimpleNamespace(roles=tuple(roles), authenticated=authenticated, id=uid)


def test_select_memories_scores_filters_and_updates_access():
    a = _memory("a", "nginx reload failed with 502")
    b = _memory("b", "docker compose restart")
    c = _memory("c", "nginx reload notes", status="archived")
    d = _memory("d", "nginx reload in session scope", scope="session:s1")

    accessed: list[tuple[str, float]] = []
    picked = select_memories(
        [a, b, c, d],
        "nginx reload",
        now=2000.0,
        on_access=lambda mid, ts: accessed.append((mid, ts)),
    )
    assert [m["id"] for m in picked] == ["a", "d"]
    assert a["access_count"] == 1
    assert a["last_accessed_at"] == 2000.0
    assert b["access_count"] == 0
    assert c["access_count"] == 0
    assert accessed == [("a", 2000.0), ("d", 2000.0)]

    # scope / memory_type / limit 过滤
    assert [m["id"] for m in select_memories([a, b, c, d], "nginx reload", scope="global", now=2000.0)] == ["a"]
    assert select_memories([a, b], "nginx", now=2000.0, top_k=1)[0]["id"] == "a"
    assert [m["id"] for m in select_memories([a, b], "nginx", now=2000.0, memory_type="episodic")] == []
    assert select_memories([a], "nginx", now=2000.0, min_score=0.99) == []
    assert select_memories([a], "completely unrelated zzz", now=2000.0) == []


def test_select_memories_top_k_and_stable_order():
    a = _memory("a", "nginx reload")
    b = _memory("b", "nginx reload")
    picked = select_memories([a, b], "nginx reload", top_k=1, now=2000.0)
    assert [m["id"] for m in picked] == ["a"]


def test_extract_and_format_relevant_text_parity():
    assert extract_memories([]) == "(no relevant memories)"
    m = _memory("a", "hello", memory_type="episodic", category="ops", importance=4)
    text = extract_memories([m])
    assert text == "[1] (id=a, episodic, ops, importance=4) hello"

    m2 = _memory("b", "nginx note")
    rendered = format_relevant([m2], "nginx", now=2000.0)
    assert rendered.startswith("[1] (id=b, semantic, general, importance=3) nginx")
    assert m2["access_count"] == 1


def test_best_near_duplicate_rules():
    same = _memory("a", "restart nginx on host db1")
    other_entity = _memory("b", "restart nginx on host db1", entity_type="host", entity_key="db2")
    archived = _memory("c", "restart nginx on host db1", status="archived")
    memories = [archived, other_entity, same]
    best, score = best_near_duplicate(
        memories,
        "restart nginx on host db1",
        scope="global",
        memory_type="semantic",
        entity_type="host",
        entity_key="db1",
    )
    assert best is same
    assert score == 1.0
    none, zero = best_near_duplicate(
        memories,
        "restart nginx on host db1",
        scope="other",
        memory_type="semantic",
        entity_type="",
        entity_key="",
    )
    assert none is None and zero == 0.0


def test_readable_memories_respects_governance():
    admin = _principal(roles=("admin",))
    user = _principal(uid="u1")
    viewer = _principal(roles=("viewer",), uid="u1")
    anonymous = _principal(authenticated=False)
    memories = [
        _memory("g", "global note"),
        _memory("u", "user note", scope="user:u1"),
        _memory("o", "other user note", scope="user:u2"),
        _memory("s", "session note", scope="session:s1"),
        _memory("arch", "archived", status="archived"),
    ]
    assert {m["id"] for m in readable_memories(admin, memories, session_id="s1")} == {"g", "u", "o", "s"}
    assert {m["id"] for m in readable_memories(user, memories, session_id="s1")} == {"g", "u", "s"}
    assert {m["id"] for m in readable_memories(viewer, memories, session_id="s1")} == {"g", "u", "s"}
    assert readable_memories(anonymous, memories, session_id="s1") == []
