"""Usage 契约：token 累计与成本公式与 legacy ``AgentPipeline`` 一致。"""

import unittest
from types import SimpleNamespace

from app.core import usage as usage_module
from app.core.usage import RunUsageLedger, Usage, UsageTotals


class UsageTest(unittest.TestCase):
    def test_price_constants_match_platform_config(self):
        try:
            from agent.platform.config import (
                PRICE_CACHE_HIT_PER_M,
                PRICE_INPUT_PER_M,
                PRICE_OUTPUT_PER_M,
            )
        except Exception:  # pragma: no cover - legacy 依赖缺失时用已知值
            return
        self.assertEqual(usage_module.PRICE_INPUT_PER_M, PRICE_INPUT_PER_M)
        self.assertEqual(usage_module.PRICE_OUTPUT_PER_M, PRICE_OUTPUT_PER_M)
        self.assertEqual(usage_module.PRICE_CACHE_HIT_PER_M, PRICE_CACHE_HIT_PER_M)

    def test_totals_and_cost_follow_legacy_formula(self):
        totals = UsageTotals()
        totals.add(Usage(input_tokens=1_000_000, output_tokens=500_000, cache_read_input_tokens=2_000_000, cache_creation_input_tokens=100))
        totals.add(Usage(input_tokens=250_000, output_tokens=0))
        expected = (
            1_250_000 / 1_000_000 * 2.0
            + 500_000 / 1_000_000 * 8.0
            + 2_000_000 / 1_000_000 * 0.5
        )
        self.assertAlmostEqual(totals.est_cost_cny(), expected, places=12)
        self.assertEqual(totals.calls, 2)
        self.assertEqual(totals.cache_write, 100)

    def test_summary_matches_legacy_shape_and_rounding(self):
        totals = UsageTotals(calls=2, input=1234, output=567, cache_read=89, cache_write=10)
        summary = totals.summary(compactions=3)
        self.assertEqual(summary["compactions"], 3)
        self.assertEqual(summary["calls"], 2)
        self.assertEqual(summary["est_cost_cny"], round(totals.est_cost_cny(), 4))
        self.assertEqual(
            set(summary),
            {"calls", "input", "output", "cache_read", "cache_write", "est_cost_cny", "compactions"},
        )

    def test_run_ledger_returns_per_call_delta(self):
        ledger = RunUsageLedger()
        first = ledger.record(Usage(input_tokens=1000, output_tokens=1000))
        second = ledger.record(Usage(input_tokens=1000))
        self.assertAlmostEqual(first, (1000 / 1_000_000) * 2.0 + (1000 / 1_000_000) * 8.0)
        self.assertAlmostEqual(second, (1000 / 1_000_000) * 2.0)
        self.assertEqual(ledger.summary()["calls"], 2)

    def test_from_any_reads_framework_like_object(self):
        usage = Usage.from_any(
            SimpleNamespace(
                input_tokens=10,
                output_tokens=20,
                cache_read_input_tokens=30,
                cache_creation_input_tokens=None,
            )
        )
        self.assertEqual((usage.input_tokens, usage.output_tokens, usage.cache_read_input_tokens, usage.cache_creation_input_tokens), (10, 20, 30, 0))
        self.assertIsNone(Usage.from_any(None))


if __name__ == "__main__":
    unittest.main()
