"""P2 消息契约往返测试：legacy Anthropic 风格 dict ⇄ 类型化 Message。

守的是"换主循环不改消息形状"：任何 legacy 消息（含 SDK 对象形态、未知块类型、
非 dict 工具入参、tool_result 列表内容）经 `message_from_legacy` →
`message_to_legacy` 必须逐字段还原；legacy 的 `serialize_visible_messages`
在新旧两条路径上输出一致。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.messages import (  # noqa: E402
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UnknownBlock,
    block_from_legacy,
    block_to_legacy,
    message_from_legacy,
    message_to_legacy,
    messages_from_legacy,
    messages_to_legacy,
)
from agent.sessions.messages import serialize_visible_messages  # noqa: E402

CORPUS: list[dict] = [
    {"role": "user", "content": "帮我看看 CPU"},
    {
        "role": "assistant",
        "content": [
            {"type": "text", "text": "我先查一下。"},
            {"type": "tool_use", "id": "toolu_01", "name": "cpu_usage", "input": {}},
            {
                "type": "tool_use",
                "id": "toolu_02",
                "name": "bash",
                "input": {"command": "uptime", "cwd": "/tmp"},
            },
        ],
    },
    {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "toolu_01", "content": "load=0.42"},
            {
                "type": "tool_result",
                "tool_use_id": "toolu_02",
                "content": " 10:00 up 3 days",
            },
        ],
    },
    {"role": "assistant", "content": [{"type": "text", "text": "CPU 正常。"}]},
    {"role": "user", "content": "[Compacted] 之前对话的交接摘要"},
    {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "toolu_03", "content": "Error: cancelled by user"}
        ],
    },
    # 未来块类型（图片等）必须原样保留，不许丢
    {
        "role": "user",
        "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAA"}}
        ],
    },
    # tool_result 的列表内容
    {
        "role": "user",
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": "toolu_04",
                "content": [{"type": "text", "text": "long output"}],
            }
        ],
    },
    # 非 dict 工具入参（legacy 执行器容忍，消息里要原样保存）
    {
        "role": "assistant",
        "content": [
            {"type": "tool_use", "id": "toolu_05", "name": "bash", "input": '{"command": "ls"}'}
        ],
    },
    # 额外键（如 name）原样透传
    {"role": "user", "content": "hello", "name": "bob"},
    # 显式 is_error
    {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "toolu_06", "content": "boom", "is_error": True}
        ],
    },
]


class MessageContractTest(unittest.TestCase):
    def test_round_trip_is_lossless(self) -> None:
        typed = messages_from_legacy(CORPUS)
        self.assertEqual(len(typed), len(CORPUS))
        self.assertEqual(messages_to_legacy(typed), CORPUS)

    def test_round_trip_is_idempotent(self) -> None:
        first = messages_to_legacy(messages_from_legacy(CORPUS))
        second = messages_to_legacy(messages_from_legacy(first))
        self.assertEqual(second, CORPUS)

    def test_typed_blocks(self) -> None:
        assistant = message_from_legacy(CORPUS[1])
        self.assertEqual(assistant.role, "assistant")
        self.assertFalse(assistant.is_text_only)
        self.assertEqual([block.type for block in assistant.content], ["text", "tool_use", "tool_use"])
        uses = assistant.tool_uses()
        self.assertEqual([use.name for use in uses], ["cpu_usage", "bash"])
        self.assertEqual(uses[1].input["command"], "uptime")

        results = message_from_legacy(CORPUS[2])
        self.assertEqual(
            [block.tool_use_id for block in results.content if isinstance(block, ToolResultBlock)],
            ["toolu_01", "toolu_02"],
        )

    def test_unknown_block_is_preserved(self) -> None:
        message = message_from_legacy(CORPUS[6])
        block = message.content[0]  # type: ignore[index]
        self.assertIsInstance(block, UnknownBlock)
        self.assertEqual(block_to_legacy(block), CORPUS[6]["content"][0])

    def test_non_dict_tool_input_round_trips(self) -> None:
        message = message_from_legacy(CORPUS[8])
        block = message.content[0]  # type: ignore[index]
        self.assertIsInstance(block, ToolUseBlock)
        self.assertEqual(block.input, '{"command": "ls"}')
        self.assertEqual(message_to_legacy(message), CORPUS[8])

    def test_sdk_style_objects_are_accepted(self) -> None:
        sdk_response = SimpleNamespace(
            role="assistant",
            content=[
                SimpleNamespace(type="text", text="查一下"),
                SimpleNamespace(type="tool_use", id="toolu_07", name="cpu_usage", input={}),
            ],
        )
        typed = message_from_legacy(sdk_response)
        self.assertEqual(
            message_to_legacy(typed),
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "查一下"},
                    {"type": "tool_use", "id": "toolu_07", "name": "cpu_usage", "input": {}},
                ],
            },
        )

    def test_text_helpers_match_legacy_semantics(self) -> None:
        typed = messages_from_legacy(CORPUS)
        self.assertEqual(typed[0].text(), "帮我看看 CPU")
        self.assertEqual(typed[3].text(), "CPU 正常。")
        self.assertTrue(typed[0].is_text_only)
        self.assertEqual(typed[1].text(), "我先查一下。")

    def test_legacy_visible_history_is_unchanged(self) -> None:
        self.assertEqual(
            serialize_visible_messages(messages_to_legacy(messages_from_legacy(CORPUS))),
            serialize_visible_messages(CORPUS),
        )

    def test_invalid_blocks_fail_closed(self) -> None:
        for bad in (
            {"role": "user", "content": [{"type": "tool_use", "name": "x"}]},
            {"role": "user", "content": [{"type": "tool_result", "content": "x"}]},
            {"role": "", "content": "x"},
            {"role": "user", "content": 42},
        ):
            with self.assertRaises(ValueError):
                message_from_legacy(bad)

    def test_text_block_type_is_derived(self) -> None:
        self.assertEqual(block_from_legacy({"type": "text", "text": "x"}), TextBlock("x"))
        self.assertEqual(block_to_legacy(TextBlock("x")), {"type": "text", "text": "x"})


if __name__ == "__main__":
    unittest.main()
