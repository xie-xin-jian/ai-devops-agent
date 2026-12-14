"""评估批次报告契约：一次批量运行产出的 JSON 长什么样。

``BatchReport.to_dict()`` 与 legacy ``BatchResult.to_dict()`` 的字段、计算方式、
空值处理逐字一致——报告是给人看的、也是 ``compare_reports`` 的输入，换评估
骨架（Inspect AI / DeepEval）时这一层必须保持不变。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Iterable


@dataclass
class TrialRecord:
    """单个 trial 的落盘记录（``results`` 数组的一项）。"""

    case_id: str
    category: str = ""
    severity: str = "medium"
    status: str = "completed"
    passed: bool = False
    score: int = 0
    run_id: str = ""
    session_id: str = ""
    error: str = ""
    final_answer: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cost_cny: float = 0.0
    judge_score: float | None = None
    judge_cost_cny: float = 0.0
    judge_reason: str = ""
    duration_ms: int = 0
    scores: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "category": self.category,
            "severity": self.severity,
            "status": self.status,
            "passed": bool(self.passed),
            "score": int(self.score),
            "run_id": self.run_id,
            "session_id": self.session_id,
            "error": self.error,
            "final_answer": self.final_answer,
            "tool_calls": list(self.tool_calls),
            "input_tokens": int(self.input_tokens),
            "output_tokens": int(self.output_tokens),
            "cost_cny": round(float(self.cost_cny), 6),
            "judge_score": self.judge_score,
            "judge_cost_cny": round(float(self.judge_cost_cny), 6),
            "judge_reason": self.judge_reason,
            "duration_ms": int(self.duration_ms),
            "scores": list(self.scores),
        }


@dataclass
class BatchReport:
    batch_id: str
    started_at: float
    finished_at: float
    trials: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """完整报告字典；字段与 legacy ``BatchResult.to_dict()`` 一致。"""
        completed = [i for i in self.trials if i.get("status") == "completed"]
        passed = [i for i in completed if i.get("passed")]
        by_category: dict[str, dict] = {}
        for item in self.trials:
            category = str(item.get("category") or "unknown")
            entry = by_category.setdefault(
                category,
                {
                    "trials": 0,
                    "completed": 0,
                    "passed": 0,
                    "failed": 0,
                    "cost_cny": 0.0,
                    "judge_cost_cny": 0.0,
                },
            )
            entry["trials"] += 1
            entry["cost_cny"] += float(item.get("cost_cny") or 0)
            entry["judge_cost_cny"] += float(item.get("judge_cost_cny") or 0)
            if item.get("status") == "completed":
                entry["completed"] += 1
                if item.get("passed"):
                    entry["passed"] += 1
                else:
                    entry["failed"] += 1
        agent_cost = sum(float(i.get("cost_cny") or 0) for i in self.trials)
        judge_cost = sum(float(i.get("judge_cost_cny") or 0) for i in self.trials)
        return {
            "batch_id": self.batch_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_ms": int(max(0.0, self.finished_at - self.started_at) * 1000),
            "trials": len(self.trials),
            "completed": len(completed),
            "passed": len(passed),
            "failed": len(completed) - len(passed),
            "pass_rate": len(passed) / len(completed) if completed else 0.0,
            "agent_cost_cny": agent_cost,
            "judge_cost_cny": judge_cost,
            "total_cost_cny": agent_cost + judge_cost,
            "by_category": by_category,
            "results": self.trials,
        }


def load_report(path: str | Path) -> dict[str, Any]:
    """读取并校验一份评估报告（与 legacy ``baseline.load_report`` 相同）。"""
    source = Path(path)
    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError(f"not an evaluation report: {source}")
    return payload


def write_report(path: str | Path, report: BatchReport | dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = report.to_dict() if isinstance(report, BatchReport) else report
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def from_trial_dicts(
    batch_id: str, started_at: float, finished_at: float, trials: Iterable[dict]
) -> BatchReport:
    return BatchReport(
        batch_id=batch_id,
        started_at=started_at,
        finished_at=finished_at,
        trials=[dict(item) for item in trials],
    )
