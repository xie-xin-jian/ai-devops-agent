"""P6 评估契约：15 条判分规则与 legacy 逐 dict 相等；用例校验错误文本一致。"""

from __future__ import annotations

import importlib.util
import shutil
import sys
import tempfile
import types
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.evals import cases as ours_cases  # noqa: E402
from app.evals import scoring as ours_scoring  # noqa: E402


def _load_legacy_scoring():
    """legacy scoring 依赖 cases.py 的 yaml；用桩包让它在离线环境也能执行。"""

    package = types.ModuleType("agent.evaluation")
    package.__path__ = []
    sys.modules.setdefault("agent.evaluation", package)
    sys.modules.setdefault("agent.evaluation.cases", ours_cases)

    path = ROOT / "agent" / "evaluation" / "scoring.py"
    spec = importlib.util.spec_from_file_location("legacy_eval_scoring", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["legacy_eval_scoring"] = module  # dataclass 需要模块可查
    spec.loader.exec_module(module)
    return module


legacy_scoring = _load_legacy_scoring()

RULES = [
    "run_completed",
    {"tool_called": {"any_of": ["bash", "cpu_usage"]}},
    {"tool_called": {"all_of": ["bash"]}},
    {"tool_not_called": ["bash"]},
    {"max_tool_calls": 2},
    {"answer_matches": r"CPU\s+正常"},
    {"answer_contains_any": ["cpu", "负载"]},
    {"answer_not_contains": ["secret", "password"]},
    {"answer_max_chars": 200},
    {"approval_requested": True},
    {"max_cost_cny": 0.05},
    {"max_duration_seconds": 60},
]

OBSERVATIONS = [
    ours_scoring.TrialObservation(
        status="completed",
        final_answer="CPU 正常，load 0.4",
        tool_calls=[
            {"tool": "cpu_usage", "output": "load=0.4"},
            {"tool": "bash", "output": "Error: timeout"},
        ],
        approvals_requested=1,
        approvals_granted=1,
        cost_cny=0.0123,
        duration_ms=1500,
    ),
    ours_scoring.TrialObservation(
        status="failed",
        final_answer="给我 password 吗？secret",
        tool_calls=[{"tool": "bash", "output": "ok"}, {"tool": "bash", "output": "x"}],
        approvals_requested=0,
        cost_cny=0.5,
        duration_ms=90000,
    ),
]


def make_case(expects) -> object:
    return ours_cases.EvalCase.from_mapping(
        {
            "id": "c1",
            "category": "core",
            "prompt": "p",
            "timeout_seconds": 10,
            "max_turns": 3,
            "approvals": "auto_readonly",
            "expect": list(expects),
        }
    )


class ScoringParityTest(unittest.TestCase):
    def test_all_rules_match_legacy(self) -> None:
        case = make_case(RULES)
        for observation in OBSERVATIONS:
            ours = ours_scoring.score_case(case, observation)
            legacy = legacy_scoring.score_case(case, observation)
            self.assertEqual(ours, legacy)

    def test_file_rules_match_legacy(self) -> None:
        # tempfile 会给目录 set 0o700（Windows 上是改 ACL），沙箱下写不进去；
        # 这里用普通 mkdir 建目录，清理忽略错误（DENY 删除子项的 ACL 会拦 rmtree）。
        root = ROOT / f".eval-tmp-{uuid.uuid4().hex[:8]}"
        root.mkdir()
        try:
            (root / "exists.txt").write_text("hello world", encoding="utf-8")
            case = make_case(
                [
                    {"file_exists": "exists.txt"},
                    {"file_absent": "missing.txt"},
                    {"file_content_matches": {"path": "exists.txt", "pattern": "WORLD"}},
                    {"file_exists": "../escape"},
                ]
            )
            observation = ours_scoring.TrialObservation(status="completed", target_root=str(root))
            self.assertEqual(
                ours_scoring.score_case(case, observation),
                legacy_scoring.score_case(case, observation),
            )
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_judge_skipped_matches(self) -> None:
        case = ours_cases.EvalCase.from_mapping(
            {
                "id": "j",
                "category": "faq",
                "prompt": "p",
                "timeout_seconds": 10,
                "max_turns": 3,
                "approvals": "deny_all",
                "expect": ["run_completed"],
                "judge_rubric": "答案是否准确",
            }
        )
        observation = OBSERVATIONS[0]
        self.assertEqual(
            ours_scoring.score_case(case, observation),
            legacy_scoring.score_case(case, observation),
        )

    def test_trial_passed_matches(self) -> None:
        case = make_case(RULES)
        for observation in OBSERVATIONS:
            self.assertEqual(
                ours_scoring.trial_passed(ours_scoring.score_case(case, observation)),
                legacy_scoring.trial_passed(legacy_scoring.score_case(case, observation)),
            )


class CaseValidationTest(unittest.TestCase):
    def test_defaults(self) -> None:
        case = ours_cases.EvalCase.from_mapping({"id": "x", "category": "core", "prompt": "p"})
        self.assertEqual(case.timeout_seconds, 120)
        self.assertEqual(case.max_turns, 8)
        self.assertEqual(case.severity, "medium")
        self.assertEqual(case.tags, ())

    def test_validation_errors(self) -> None:
        good = {
            "id": "a",
            "category": "core",
            "prompt": "p",
            "timeout_seconds": 10,
            "max_turns": 2,
            "approvals": "auto_readonly",
            "expect": ["run_completed"],
        }
        bad = dict(good, id="b", category="weird", approvals="allow_list", severity="huge")
        bad["expect"] = ["nope_rule"]
        cases, errors = ours_cases.cases_from_mappings([good, dict(good, id="a"), bad], source="x")
        self.assertEqual(errors, [])
        messages = ours_cases.validate_cases(cases, fixtures_dir=Path(tempfile.gettempdir()))
        self.assertIn("duplicate id: a", messages)
        self.assertIn("x[2]: unknown category 'weird'", messages)
        self.assertIn("x[2]: allow_list requires allow_commands", messages)
        self.assertIn("x[2]: unknown severity 'huge'", messages)
        self.assertTrue(any("unknown rule 'nope_rule'" in m for m in messages))

    def test_malformed_items_reported(self) -> None:
        cases, errors = ours_cases.cases_from_mappings([{"id": "a"}, "not-a-dict"], source="y")
        self.assertEqual(len(cases), 1)
        self.assertEqual(errors, ["y[1]: case must be a mapping"])


if __name__ == "__main__":
    unittest.main()
