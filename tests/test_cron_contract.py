"""Cron 契约：与 legacy ``agent/orchestration/cron.py`` 的 golden 向量逐位对拍。"""

import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from app.runtime import cron

GOLDEN = json.loads(
    (Path(__file__).resolve().parent.parent / "contracts" / "golden" / "cron_vectors.json").read_text(
        encoding="utf-8"
    )
)


class CronParityTest(unittest.TestCase):
    def test_matches_parity_with_legacy(self):
        for expression in GOLDEN["expressions"]:
            for moment, expected in zip(GOLDEN["moments"], GOLDEN["matches"][expression]):
                with self.subTest(expression=expression, moment=moment):
                    self.assertIs(cron.matches(expression, datetime.fromisoformat(moment)), expected)

    def test_validate_parity_with_legacy(self):
        for expression, expected in GOLDEN["valid"].items():
            with self.subTest(expression=expression):
                self.assertIs(cron.validate(expression), expected)

    def test_next_fire_is_first_match_after_moment(self):
        after = datetime(2026, 3, 13, 10, 3, 30)
        fired = cron.next_fire("*/5 * * * *", after)
        self.assertEqual(fired, datetime(2026, 3, 13, 10, 5))
        cursor = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
        while cursor < fired:
            self.assertFalse(cron.matches("*/5 * * * *", cursor))
            cursor += timedelta(minutes=1)

    def test_next_fire_returns_none_for_impossible_expression(self):
        self.assertIsNone(cron.next_fire("0 0 31 2 *", datetime(2026, 1, 1)))
        self.assertIsNone(cron.next_fire("bad expr", datetime(2026, 1, 1)))


if __name__ == "__main__":
    unittest.main()
