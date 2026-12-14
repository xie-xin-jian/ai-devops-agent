"""P5 记忆契约 parity：归一化/分词/相似度/打分/记录读写/作用域规则与 legacy 逐位一致。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import importlib.util  # noqa: E402
import types  # noqa: E402


def _load(name: str, relative: str):
    """按文件路径加载 legacy 模块。

    用唯一模块名而不是 `agent.memory.models`：全量 discover 时其他 legacy
    测试会先 import 失败、把半初始化的 `agent.*` 留在 sys.modules，走点号
    导入会拿到不确定的模块对象（本次曾偶发 RecordParity 失败）。
    """
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclass 需要模块在 sys.modules 里
    spec.loader.exec_module(module)
    return module


legacy = _load("_legacy_memory_models", "agent/memory/models.py")

# legacy policy 只用到 principal.roles/.authenticated/.id；它 import 的
# agent.platform.identity 需要 dotenv（离线环境缺失），这里用桩模块隔离，
# 保证本测试只验证"作用域规则本身"的 parity；结束后恢复现场。
_previous_identity = sys.modules.get("agent.platform.identity")
_stub_identity = types.ModuleType("agent.platform.identity")
_stub_identity.Principal = SimpleNamespace
sys.modules["agent.platform.identity"] = _stub_identity
try:
    legacy_policy = _load("_legacy_memory_policy", "agent/memory/policy.py")
finally:
    if _previous_identity is None:
        sys.modules.pop("agent.platform.identity", None)
    else:
        sys.modules["agent.platform.identity"] = _previous_identity
from app.memory import record as ours  # noqa: E402
from app.memory import scoring as ours_scoring  # noqa: E402

NOW = 1_800_000_000.0

TEXTS = [
    "  Nginx   upstream timeout  ",
    "数据库连接池耗尽：max_connections=100",
    "CPU usage 92% on web-01",
    "",
    "ＡＢＣ　全角空格",
]

RECORDS = [
    {
        "id": "mem_1",
        "content": "Nginx upstream timeout 的排查步骤",
        "memory_type": "procedural",
        "entity_type": "service",
        "entity_key": "nginx",
        "category": "ops",
        "tags": "nginx, timeout",
        "scope": "global",
        "importance": 4,
        "confidence": 0.9,
        "created_at": NOW - 86400 * 3,
        "updated_at": NOW - 86400 * 2,
        "access_count": 7,
    },
    {
        "id": "mem_2",
        "content": "数据库连接池参数建议 max_connections=200",
        "memory_type": "semantic",
        "tags": ["db", "tuning"],
        "importance": 9,  # 越界 → 夹到 5
        "confidence": 1.7,  # 越界 → 夹到 1.0
        "created_at": NOW - 86400 * 40,
        "access_count": 0,
    },
    {
        "id": "mem_3",
        "content": "CPU 飙高时先看 top -H",
        "memory_type": "unknown",  # 非法 → semantic
        "status": "weird",  # 非法 → active
        "version": 0,  # → 1
        "tags": ["cpu", "cpu", " "],
    },
    {"content": "无 id 的旧记录"},
    {"content": "   "},  # 空内容应报错
]

QUERIES = [
    ("nginx upstream timeout 怎么排查", RECORDS[0]),
    ("数据库连接池 max_connections", RECORDS[1]),
    ("cpu 高怎么办", RECORDS[2]),
    ("completely unrelated query", RECORDS[0]),
    ("nginx", RECORDS[1]),
]


class ScoringParityTest(unittest.TestCase):
    def test_normalize_and_hash(self) -> None:
        for text in TEXTS:
            self.assertEqual(ours_scoring.normalize_content(text), legacy.normalize_content(text))
            self.assertEqual(ours_scoring.content_hash(text), legacy.content_hash(text))

    def test_tokenize(self) -> None:
        for text in TEXTS:
            self.assertEqual(ours_scoring.tokenize_text(text), legacy.tokenize_text(text))

    def test_similarity(self) -> None:
        for left in TEXTS:
            for right in TEXTS:
                self.assertEqual(
                    ours_scoring.similarity_score(left, right),
                    legacy.similarity_score(left, right),
                )

    def test_memory_score(self) -> None:
        with mock.patch.object(legacy.time, "time", return_value=NOW):
            for query, record in QUERIES:
                self.assertEqual(
                    ours_scoring.memory_score(query, record, now=NOW),
                    legacy._memory_score(query, legacy.tokenize_text(query), record),
                )


class RecordParityTest(unittest.TestCase):
    def test_from_dict_matches_legacy(self) -> None:
        for data in RECORDS:
            try:
                expected = legacy.MemoryRecord.from_dict(dict(data))
            except ValueError:
                with self.assertRaises(ValueError):
                    ours.MemoryRecord.from_dict(dict(data))
                continue
            actual = ours.MemoryRecord.from_dict(dict(data))
            self.assertEqual(
                {k: v for k, v in actual.to_dict().items() if k != "id"},
                {k: v for k, v in expected.to_dict().items() if k != "id"},
            )

    def test_to_dict_normalizes(self) -> None:
        record = ours.MemoryRecord(id="m", content="  a   b  ", tags=["x", " x", ""])
        data = record.to_dict()
        self.assertEqual(data["content"], "a b")
        self.assertEqual(data["tags"], ["x"])
        self.assertEqual(data["content_hash"], ours_scoring.content_hash("a b"))

    def test_empty_content_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ours.MemoryRecord.from_dict({"content": "  "})


class ScopeParityTest(unittest.TestCase):
    def principal(self, *, pid="u1", roles=(), authenticated=True):
        return SimpleNamespace(id=pid, roles=list(roles), authenticated=authenticated)

    def test_scope_rules_match_legacy(self) -> None:
        principals = [
            self.principal(),
            self.principal(roles=["viewer"]),
            self.principal(pid="admin", roles=["admin"]),
            self.principal(authenticated=False),
        ]
        scopes = ["global", "user:u1", "user:u2", "session:s1", "team:x"]
        for principal in principals:
            for scope in scopes:
                for owner_id in ("", "u1", "u2"):
                    for session_id in ("", "s1"):
                        self.assertEqual(
                            ours.can_read_scope(
                                principal, scope, owner_id=owner_id, session_id=session_id
                            ),
                            legacy_policy.can_read_scope(
                                principal, scope, owner_id=owner_id, session_id=session_id
                            ),
                            (principal.roles, scope, owner_id, session_id),
                        )
                        self.assertEqual(
                            ours.can_write_scope(
                                principal, scope, owner_id=owner_id, session_id=session_id
                            ),
                            legacy_policy.can_write_scope(
                                principal, scope, owner_id=owner_id, session_id=session_id
                            ),
                        )
            for default_scope in ("global", "user:u1"):
                self.assertEqual(
                    ours.readable_scopes(principal, default_scope=default_scope, session_id="s1"),
                    legacy_policy.readable_scopes(
                        principal, default_scope=default_scope, session_id="s1"
                    ),
                )

    def test_manage_record(self) -> None:
        principal = self.principal()
        record = {"owner_id": "u1", "scope": "user:u1"}
        self.assertEqual(
            ours.can_manage_record(principal, record, session_id=""),
            legacy_policy.can_manage_record(principal, record, session_id=""),
        )
        self.assertEqual(
            ours.can_manage_record(principal, {"scope": "global"}, session_id=""),
            legacy_policy.can_manage_record(principal, {"scope": "global"}, session_id=""),
        )


if __name__ == "__main__":
    unittest.main()
