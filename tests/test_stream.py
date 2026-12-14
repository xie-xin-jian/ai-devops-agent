"""P2 流事件契约：13 类 golden 事件帧与 legacy 编码逐字一致；断线重放。"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.api.sse import format_sse  # noqa: E402
from app.core.stream import (  # noqa: E402
    ReplayBuffer,
    StreamEvent,
    StreamFramer,
    format_frame,
    parse_last_event_id,
)

GOLDEN_DOC = json.loads((ROOT / "contracts" / "golden" / "events.json").read_text(encoding="utf-8"))
# golden 记录的是"事件类型 + 字段"，这里给每个字段填样例值来比对编码。
GOLDEN = [
    {"type": item["type"], **{name: f"v_{name}" for name in item["fields"]}}
    for item in GOLDEN_DOC["items"]
]


class FrameParityTest(unittest.TestCase):
    def test_all_golden_events_match_legacy_encoding(self) -> None:
        self.assertEqual(len(GOLDEN), 13)
        for index, payload in enumerate(GOLDEN):
            legacy = format_sse(payload, event_id=index)
            ours = format_frame(StreamEvent(type=str(payload.get("type") or ""), data=payload, id=index))
            self.assertEqual(ours, legacy, payload.get("type"))

    def test_named_event_line(self) -> None:
        frame = format_frame(StreamEvent("token", {"text": "hi"}, id=3), event_type="token_delta")
        self.assertEqual(
            frame,
            'id: 3\nevent: token_delta\nretry: 3000\ndata: {"text":"hi","type":"token"}\n\n',
        )

    def test_type_injected_when_missing(self) -> None:
        frame = format_frame(StreamEvent("run.started", {"run_id": "r"}, id=None))
        self.assertIn('"type":"run.started"', frame)
        self.assertTrue(frame.endswith("\n\n"))


class ResumeTest(unittest.TestCase):
    def test_parse_last_event_id(self) -> None:
        self.assertEqual(parse_last_event_id({"Last-Event-ID": "12"}), 12)
        self.assertEqual(parse_last_event_id([("last-event-id", "0")]), 0)
        self.assertIsNone(parse_last_event_id({"Last-Event-ID": "-1"}))
        self.assertIsNone(parse_last_event_id({"Last-Event-ID": "abc"}))
        self.assertIsNone(parse_last_event_id({}))

    def test_replay_buffer_window(self) -> None:
        buffer = ReplayBuffer(maxlen=3)
        for index in range(5):
            buffer.append(StreamEvent("token", {"i": index}, id=index))
        self.assertEqual([item.id for item in buffer.since(None)], [2, 3, 4])
        self.assertEqual([item.id for item in buffer.since(3)], [4])
        self.assertEqual(buffer.since(4), [])
        with self.assertRaises(ValueError):
            buffer.append(StreamEvent("x", {}, id=None))

    def test_framer_monotonic_and_replay(self) -> None:
        framer = StreamFramer()
        frames = [framer.frame("token", {"text": str(i)}) for i in range(4)]
        self.assertEqual([frame.split("\n")[0] for frame in frames], [f"id: {i}" for i in range(4)])
        self.assertEqual(framer.replay(1), frames[2:])
        self.assertEqual(framer.replay(None), frames)

    def test_framer_start_id(self) -> None:
        framer = StreamFramer(start_id=41)
        self.assertTrue(framer.frame("x", {}).startswith("id: 41\n"))


if __name__ == "__main__":
    unittest.main()
