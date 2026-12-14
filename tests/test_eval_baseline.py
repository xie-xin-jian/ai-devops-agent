"""基线对比契约：统计函数与 legacy 逐位一致，回归判定语义一致。"""

import importlib.util
import unittest
from pathlib import Path

from app.evals import baseline as ours

LEGACY_PATH = Path(__file__).resolve().parent.parent / "agent" / "evaluation" / "baseline.py"


def _load_legacy():
    spec = importlib.util.spec_from_file_location("legacy_baseline", LEGACY_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LEGACY = _load_legacy()


def _report(batch_id, rows):
    return {"batch_id": batch_id, "results": rows}


def _row(case_id, passed, category="repo", severity="medium", cost=0.1, duration=100, tool_calls=1, rules=()):
    return {
        "case_id": case_id,
        "category": category,
        "severity": severity,
        "status": "completed",
        "passed": passed,
        "cost_cny": cost,
        "judge_cost_cny": 0.0,
        "duration_ms": duration,
        "tool_calls": [{}] * tool_calls,
        "scores": [{"rule": rule, "status": "fail"} for rule in rules],
    }


class BaselineParityTest(unittest.TestCase):
    def test_wilson_ci_matches_legacy(self):
        for passed, trials in [(0, 0), (1, 1), (0, 3), (2, 5), (7, 10), (13, 20), (5, 5)]:
            with self.subTest(passed=passed, trials=trials):
                self.assertEqual(ours.wilson_ci(passed, trials), LEGACY.wilson_ci(passed, trials))

    def test_p_value_matches_legacy(self):
        cases = [(0, 5, 5, 5), (2, 5, 4, 5), (4, 10, 4, 10), (0, 0, 3, 4), (3, 4, 0, 4)]
        for case in cases:
            with self.subTest(case=case):
                self.assertEqual(ours.lower_tail_p_value(*case), LEGACY.lower_tail_p_value(*case))

    def test_compare_matches_legacy_on_synthetic_reports(self):
        baseline = _report("base", [
            _row("sig", True), _row("sig", True), _row("sig", True), _row("sig", True), _row("sig", True),
            _row("noise", False), _row("noise", False), _row("noise", True), _row("noise", True),
            _row("small", True), _row("small", False),
            _row("missing", True),
        ])
        current = _report("cur", [
            _row("sig", False, rules=("new_rule",)), _row("sig", False), _row("sig", False),
            _row("sig", True), _row("sig", True),
            _row("noise", False), _row("noise", False), _row("noise", True), _row("noise", True),
            _row("small", False), _row("small", False),
            _row("new", True),
        ])
        ours_result = ours.compare_reports(baseline, current)
        legacy_result = LEGACY.compare_reports(baseline, current)
        self.assertEqual(ours_result, legacy_result)
        # "small" 两侧各只有 2 个 trial，样本不足时按数值容差判回归。
        self.assertEqual([item["case_id"] for item in ours_result["regressions"]], ["sig", "small"])
        self.assertEqual(ours_result["missing_cases"], ["missing"])
        self.assertEqual(ours_result["new_cases"], ["new"])
        self.assertTrue(ours.has_regressions(ours_result))
        self.assertFalse(ours.has_regressions({"regressions": []}))


if __name__ == "__main__":
    unittest.main()
