"""P6 评估回归基线闸门（CI gate）。

把 legacy ``scripts/compare_eval.py`` 的核心逻辑收进 ``app.evals``：
读两份报告 → ``compare_reports`` → 摘要 + 是否阻断（exit code）。
统计判定继续复用 ``app.evals.baseline``，与 legacy 口径逐字节一致（另有对拍测试）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .baseline import (
    DEFAULT_ALPHA,
    SIGNIFICANCE_MIN_SAMPLES,
    compare_reports,
    has_regressions,
)
from .report import load_report

__all__ = ["evaluate_gate", "main", "summary"]


def summary(comparison: dict[str, Any]) -> dict[str, Any]:
    """与 legacy ``scripts/compare_eval.py`` 打印的摘要字段一致。"""
    return {
        "baseline_batch_id": comparison["baseline_batch_id"],
        "current_batch_id": comparison["current_batch_id"],
        "overall": comparison["overall"],
        "regressions": len(comparison["regressions"]),
        "improvements": len(comparison["improvements"]),
        "rule_regressions": len(comparison["rule_regressions"]),
        "drops_within_noise": len(comparison["drops_within_noise"]),
        "missing_cases": comparison["missing_cases"],
        "new_cases": comparison["new_cases"],
        "high_severity_regressions": len(
            comparison["high_severity_regressions"]
        ),
    }


def evaluate_gate(
    baseline: dict[str, Any],
    current: dict[str, Any],
    *,
    tolerance: float = 0.0,
    alpha: float = DEFAULT_ALPHA,
    min_samples: int = SIGNIFICANCE_MIN_SAMPLES,
    fail_on_regression: bool = True,
    fail_on_missing: bool = False,
) -> dict[str, Any]:
    """比较两份已加载的报告，返回 ``{"comparison","summary","passed",...}``。"""
    comparison = compare_reports(
        baseline,
        current,
        tolerance=tolerance,
        alpha=alpha,
        min_samples=min_samples,
    )
    regressed = has_regressions(comparison, fail_on_missing=fail_on_missing)
    return {
        "comparison": comparison,
        "summary": summary(comparison),
        "fail_on_regression": fail_on_regression,
        "fail_on_missing": fail_on_missing,
        "passed": not (fail_on_regression and regressed),
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compare two Agent evaluation reports (app.evals gate)",
    )
    parser.add_argument("baseline", help="baseline report JSON")
    parser.add_argument("current", help="current report JSON")
    parser.add_argument("--output", default="")
    parser.add_argument("--tolerance", type=float, default=0.0)
    parser.add_argument(
        "--regression-alpha",
        type=float,
        default=DEFAULT_ALPHA,
        help=(
            "significance level for pass-rate regressions; drops within "
            "noise do not fail the gate when both sides have >= 5 trials"
        ),
    )
    parser.add_argument("--fail-on-regression", action="store_true")
    parser.add_argument("--fail-on-missing", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        baseline = load_report(args.baseline)
        current = load_report(args.current)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2))
        return 1

    result = evaluate_gate(
        baseline,
        current,
        tolerance=args.tolerance,
        alpha=args.regression_alpha,
        fail_on_regression=args.fail_on_regression,
        fail_on_missing=args.fail_on_missing,
    )
    comparison = result["comparison"]
    if args.output:
        destination = Path(args.output).expanduser()
        if not destination.is_absolute():
            destination = Path.cwd() / destination
        destination = destination.resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            json.dumps(comparison, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
