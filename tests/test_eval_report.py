"""评估报告契约：``BatchReport.to_dict`` 的字段与聚合口径。"""

import json
import shutil
import unittest
from pathlib import Path

from app.evals.report import BatchReport, TrialRecord, load_report, write_report


def _trial(case_id, passed, status="completed", category="repo", severity="medium", cost=0.0, judge=0.0, duration=100, error=""):
    return TrialRecord(
        case_id=case_id,
        category=category,
        severity=severity,
        status=status,
        passed=passed,
        cost_cny=cost,
        error=error,
        judge_cost_cny=judge,
        duration_ms=duration,
    ).to_dict()


class BatchReportTest(unittest.TestCase):
    def test_aggregates_like_legacy_batch_result(self):
        report = BatchReport(
            batch_id="b-1",
            started_at=100.0,
            finished_at=102.5,
            trials=[
                _trial("a", True, cost=0.1, judge=0.01, duration=500),
                _trial("a", False, cost=0.2, duration=700),
                _trial("b", True, status="failed", error="boom", cost=0.3, category="incident"),
            ],
        )
        payload = report.to_dict()
        self.assertEqual(payload["trials"], 3)
        self.assertEqual(payload["completed"], 2)
        self.assertEqual(payload["passed"], 1)
        self.assertEqual(payload["failed"], 1)
        self.assertAlmostEqual(payload["pass_rate"], 0.5)
        self.assertAlmostEqual(payload["agent_cost_cny"], 0.6)
        self.assertAlmostEqual(payload["judge_cost_cny"], 0.01)
        self.assertAlmostEqual(payload["total_cost_cny"], 0.61)
        self.assertEqual(payload["duration_ms"], 2500)
        self.assertEqual(payload["by_category"]["repo"]["trials"], 2)
        self.assertEqual(payload["by_category"]["repo"]["passed"], 1)
        self.assertEqual(payload["by_category"]["repo"]["failed"], 1)
        self.assertEqual(payload["by_category"]["incident"]["completed"], 0)
        self.assertEqual(len(payload["results"]), 3)

    def test_empty_batch_reports_zeroes(self):
        payload = BatchReport(batch_id="empty", started_at=0.0, finished_at=0.0).to_dict()
        self.assertEqual(payload["trials"], 0)
        self.assertEqual(payload["pass_rate"], 0.0)
        self.assertEqual(payload["by_category"], {})

    def test_write_and_load_roundtrip(self):
        tmp = Path(__file__).resolve().parent / ".tmp_report"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        try:
            target = Path(tmp) / "nested" / "report.json"
            report = BatchReport(batch_id="b-2", started_at=0.0, finished_at=1.0, trials=[_trial("x", True)])
            write_report(target, report)
            loaded = load_report(target)
            self.assertEqual(loaded["batch_id"], "b-2")
            self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["results"], report.to_dict()["results"])
            (tmp / "bad.json").write_text('{"results": 1}', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_report(tmp / "bad.json")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_trial_record_roundtrip_defaults(self):
        record = TrialRecord(case_id="c1")
        payload = record.to_dict()
        self.assertEqual(payload["severity"], "medium")
        self.assertEqual(payload["status"], "completed")
        self.assertEqual(payload["scores"], [])


if __name__ == "__main__":
    unittest.main()
