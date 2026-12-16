"""P6：评估批跑器（框架版）。

与 legacy ``EvalRunner`` 的差异在"怎么跑一次 trial"：legacy runner 内部创建 agent、
工作区和数据库；这里把 trial 执行抽象成可注入的 ``executor(case, trial_no)``，返回
``TrialObservation``（或同字段 dict），由 runner 负责：

* 用例过滤（category / case_ids / tags）与 trials_per_case 展开；
* 并发（``parallel`` 信号量）与 ``stop_on_failure``（串行遇失败即停，legacy 同义）；
* 判分（``app.evals.scoring``）与可选 LLM judge hook；
* 批次报告（``app.evals.report.BatchReport``，字段与 legacy ``BatchResult`` 一致）。

报告的 ``results`` 条目字段沿用 legacy runner 的 trial 字典，便于 ``compare_reports``。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Sequence

from app.evals.cases import EvalCase
from app.evals.report import BatchReport
from app.evals.scoring import TrialObservation, score_case, trial_passed

__all__ = [
    "EvalRunner",
    "RunConfig",
    "run_batch",
]

TrialExecutor = Callable[[EvalCase, int], Any]
JudgeHook = Callable[[EvalCase, TrialObservation], Any]
TrialCallback = Callable[[dict[str, Any]], None]

_OBSERVATION_FIELDS = (
    "status",
    "final_answer",
    "error",
    "run_id",
    "session_id",
    "target_root",
    "trajectory",
    "tool_calls",
    "approvals_requested",
    "approvals_granted",
    "input_tokens",
    "output_tokens",
    "cost_cny",
    "duration_ms",
    "worker_alive",
)


@dataclass(frozen=True)
class RunConfig:
    cases_dir: Path | str = "eval/cases"
    fixtures_dir: Path | str = "eval/fixtures"
    run_root: Path | str = "eval/runs"
    batch_id: str = ""
    label: str = ""
    model_id: str = ""
    trials_per_case: int = 1
    parallel: int = 1
    categories: tuple[str, ...] = ()
    case_ids: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    stop_on_failure: bool = False
    keep_workspaces: bool = False
    judge_enabled: bool = False
    judge_model_id: str = ""
    judge_threshold: float = 0.7


def _new_batch_id() -> str:
    return f"eval_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"


async def _maybe_await(value: Any) -> Any:
    if hasattr(value, "__await__"):
        return await value
    return value


def _to_observation(value: Any, *, started: float) -> TrialObservation:
    if isinstance(value, TrialObservation):
        return value
    if isinstance(value, dict):
        kwargs = {key: value[key] for key in _OBSERVATION_FIELDS if key in value}
        kwargs.setdefault("status", "completed")
        observation = TrialObservation(**kwargs)
    else:
        observation = TrialObservation(status="completed", final_answer=str(value))
    if not observation.duration_ms:
        observation.duration_ms = int((time.perf_counter() - started) * 1000)
    return observation


def _trial_item(
    case: EvalCase,
    trial_no: int,
    observation: TrialObservation,
    scores: list[dict[str, Any]],
    passed: bool,
    judge_result: dict[str, Any] | None,
) -> dict[str, Any]:
    judge_cost = float(
        (judge_result or {}).get("evidence", {}).get("cost_cny") or 0
    )
    item: dict[str, Any] = {
        "case_id": case.id,
        "category": case.category,
        "topic": case.topic,
        "severity": case.severity,
        "trial_no": trial_no,
        "status": observation.status,
        "passed": bool(passed),
        "run_id": observation.run_id,
        "session_id": observation.session_id,
        "final_answer": observation.final_answer,
        "error": observation.error,
        "target_root": observation.target_root,
        "tool_calls": list(observation.tool_calls),
        "input_tokens": int(observation.input_tokens),
        "output_tokens": int(observation.output_tokens),
        "cost_cny": float(observation.cost_cny),
        "judge_cost_cny": judge_cost,
        "duration_ms": int(observation.duration_ms),
        "approvals_requested": int(observation.approvals_requested),
        "approvals_granted": int(observation.approvals_granted),
        "trajectory": list(observation.trajectory),
        "scores": list(scores),
        "worker_alive": bool(observation.worker_alive),
    }
    if judge_result is not None:
        item["judge_score"] = judge_result.get("score")
        item["judge_reason"] = str(judge_result.get("detail") or judge_result.get("reason") or "")
    return item


async def _run_one(
    case: EvalCase,
    trial_no: int,
    *,
    config: RunConfig,
    executor: TrialExecutor,
    judge: JudgeHook | None,
) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        observation = _to_observation(
            await _maybe_await(executor(case, trial_no)), started=started
        )
    except Exception as exc:  # noqa: BLE001 - 单个 trial 失败不拖垮批次
        observation = TrialObservation(
            status="failed",
            error=str(exc),
            duration_ms=int((time.perf_counter() - started) * 1000),
        )

    judge_result: dict[str, Any] | None = None
    if case.judge_rubric and config.judge_enabled and judge is not None:
        try:
            judge_result = await _maybe_await(judge(case, observation))
        except Exception as exc:  # noqa: BLE001 - judge 故障记为 error 判分项
            judge_result = {
                "rule": "judge_rubric",
                "status": "error",
                "detail": f"judge failed: {exc}",
                "evidence": {"rubric": case.judge_rubric},
            }
    scores = score_case(case, observation, judge_result=judge_result)
    return _trial_item(
        case, trial_no, observation, scores, trial_passed(scores), judge_result
    )


async def run_batch(
    cases: Sequence[EvalCase],
    config: RunConfig,
    executor: TrialExecutor,
    *,
    judge: JudgeHook | None = None,
    on_trial: TrialCallback | None = None,
) -> dict[str, Any]:
    """跑一个评估批次，返回与 legacy ``BatchResult.to_dict()`` 同形的报告。"""

    case_list = list(cases)
    if not case_list:
        raise ValueError("no evaluation cases selected")

    trials_per_case = max(1, int(config.trials_per_case))
    parallel = max(1, int(config.parallel or 1))
    if config.stop_on_failure:
        parallel = 1  # 有序早停必须串行（legacy 同）
    batch_id = config.batch_id or _new_batch_id()

    started_at = time.time()
    trials: list[dict[str, Any]] = []

    def _record(item: dict[str, Any]) -> None:
        trials.append(item)
        if on_trial is not None:
            try:
                on_trial(item)
            except Exception:  # noqa: BLE001 - 回调是旁路
                pass

    if parallel > 1:
        semaphore = asyncio.Semaphore(parallel)

        async def _guarded(case: EvalCase, trial_no: int) -> dict[str, Any]:
            async with semaphore:
                return await _run_one(
                    case,
                    trial_no,
                    config=config,
                    executor=executor,
                    judge=judge,
                )

        tasks = [
            asyncio.create_task(_guarded(case, trial_no))
            for case in case_list
            for trial_no in range(1, trials_per_case + 1)
        ]
        ordered = await asyncio.gather(*tasks)
        for item in ordered:
            _record(item)
    else:
        stopped = False
        for case in case_list:
            for trial_no in range(1, trials_per_case + 1):
                item = await _run_one(
                    case,
                    trial_no,
                    config=config,
                    executor=executor,
                    judge=judge,
                )
                _record(item)
                if config.stop_on_failure and not item.get("passed"):
                    stopped = True
                    break
            if stopped:
                break

    report = BatchReport(
        batch_id=batch_id,
        started_at=started_at,
        finished_at=time.time(),
        trials=trials,
    ).to_dict()
    report["label"] = config.label
    report["model_id"] = config.model_id
    return report


class EvalRunner:
    """一次性批跑入口（持有 config / executor / judge，便于生产注入）。"""

    def __init__(
        self,
        config: RunConfig,
        executor: TrialExecutor,
        *,
        judge: JudgeHook | None = None,
        on_trial: TrialCallback | None = None,
    ) -> None:
        self.config = config
        self.executor = executor
        self.judge = judge
        self.on_trial = on_trial

    async def run(self, cases: Sequence[EvalCase]) -> dict[str, Any]:
        return await run_batch(
            cases,
            self.config,
            self.executor,
            judge=self.judge,
            on_trial=self.on_trial,
        )
