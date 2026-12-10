"""事件词汇表契约（零依赖）。

``contracts/golden/events.json`` 是从 legacy 生产者 AST 抽取的"线上事件清单"；
新 ``app.platform.events`` 把同一份清单冻结成 :class:`EventType` + ``EVENT_FIELDS``。
本测试**双向**比对：改名、丢字段、加字段都会失败。

golden 漂移时用 ``python scripts/contract_surface.py --write`` 刷新（并解释为什么改）。
手工跑：``python tests/test_contract_events.py``。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

GOLDEN = ROOT / "contracts" / "golden" / "events.json"


def _golden() -> dict[str, set[str]]:
    data = json.loads(GOLDEN.read_text(encoding="utf-8"))
    return {item["type"]: set(item["fields"]) for item in data["items"]}


def test_event_names_match_golden() -> None:
    from app.platform import events

    golden = set(_golden())
    live = {kind.value for kind in events.EventType}
    assert live == golden, f"事件类型漂移：多出 {live - golden}，缺少 {golden - live}"


def test_event_payload_fields_match_golden() -> None:
    from app.platform import events

    golden = _golden()
    for kind, allowed in events.EVENT_FIELDS.items():
        assert set(allowed) == golden[kind.value], (
            f"{kind.value} 允许字段 {sorted(allowed)} 与 golden {sorted(golden[kind.value])} 不一致"
        )


def test_every_event_type_builds_a_frame() -> None:
    from app.platform import events

    # 每种事件都能用最小合法负载构造并渲染成 SSE 帧（前端只消费 type/字段）。
    for kind, allowed in events.EVENT_FIELDS.items():
        payload = {name: None for name in allowed}
        event = events.Event.of(kind, **payload)
        frame = event.frame(seq=1)
        assert frame.startswith("id: 1\n"), frame[:40]
        assert frame.endswith("\n\n")


def test_unknown_type_and_undeclared_key_rejected() -> None:
    from app.platform import events

    for bad in (lambda: events.Event.of("nope"), lambda: events.Event.of("text_delta", delta="x", extra=1)):
        try:
            bad()
        except events.UnknownEventError:
            continue
        raise AssertionError("非法事件必须被拒绝")


if __name__ == "__main__":
    test_event_names_match_golden()
    test_event_payload_fields_match_golden()
    test_every_event_type_builds_a_frame()
    test_unknown_type_and_undeclared_key_rejected()
    print("ok   contract-events")
