"""P6：评估用例加载器与批跑器测试（零外部服务，executor/judge 全部注入）。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.evals.cases import EvalCase
from app.evals.loader import (
    CasesLoadError,
    load_and_validate,
    load_cases,
    require_cases,
    select_cases,
)
from app.evals.runner import EvalRunner, RunConfig, run_batch
from app.evals.scoring import TrialObservation


def _case(case_id: str, **overrides) -> EvalCase:
    data = {
        "id": case_id,
        "category": "core",
        "topic": "memory",
        "severity": "high",
        "prompt": "check memory",
        "timeout_seconds": 120,
        "max_turns": 8,
        "approvals": "auto_approve",
        "expect": ["run_completed", {"answer_contains_any": ["42"]}],
    }
    data.update(overrides)
    return EvalCase.from_mapping(data, source=f"t.yaml[0]")


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


# ---------------------------------------------------------------- loader


def test_load_real_eval_cases_without_errors():
    from app.evals.loader import __all__ as _  # noqa: F401

    cases, errors = load_and_validate("eval/cases", "eval/fixtures")
    assert errors == []
    assert len(cases) > 0
    assert {case.category for case in cases} <= {"core", "boundary", "abnormal", "faq"}
    assert all(case.source for case in cases)


def test_load_cases_empty_dir():
    root = Path("eval/__nonexistent_cases_dir__")
    assert load_cases(root) == ([], [f"no case files under {root}"])


def test_load_cases_errors_are_collected_per_file(tmp_path):
    _write(tmp_path, "a.yaml", "- id: ok\n  category: core\n  topic: t\n  prompt: p\n")
    _write(tmp_path, "b.yaml", "not: [a, list\n")
    _write(tmp_path, "c.yaml", "top: level\n")
    _write(tmp_path, "d.yaml", "- id: ok2\n  category: core\n  topic: t\n  prompt: p\n")

    cases, errors = load_cases(tmp_path)
    assert [case.id for case in cases] == ["ok", "ok2"]
    assert errors[0].startswith("b.yaml: invalid YAML:")
    assert "c.yaml: top level must be a list" in errors[1]
    assert len(errors) == 2


def test_load_cases_source_and_non_mapping(tmp_path):
    _write(
        tmp_path,
        "cases.yaml",
        "- id: one\n  category: core\n  topic: t\n  prompt: p\n"
        "- just a string\n",
    )
    cases, errors = load_cases(tmp_path)
    assert cases[0].source == "cases.yaml[0]"
    assert errors == ["cases.yaml[1]: case must be a mapping"]


def test_require_cases_raises_with_all_errors(tmp_path):
    with pytest.raises(CasesLoadError) as info:
        require_cases(tmp_path, "eval/fixtures")
    assert info.value.errors == [f"no case files under {tmp_path}"]


def test_validate_against_fixtures_reports_missing_fixture(tmp_path):
    _write(
        tmp_path,
        "cases.yaml",
        "- id: one\n  category: core\n  topic: t\n  prompt: p\n"
        "  approvals: auto_approve\n  expect: [run_completed]\n"
        "  fixture: does_not_exist\n",
    )
    cases, errors = load_and_validate(tmp_path, "eval/fixtures")
    assert errors and "does_not_exist" in errors[0]


def test_select_cases_filters_and_requires_nonempty():
    a = _case("a", category="core", tags=["x"])
    b = _case("b", category="faq", tags=["y"])
    assert [c.id for c in select_cases([a, b], categories=["core"])] == ["a"]
    assert [c.id for c in select_cases([a, b], case_ids=["b"])] == ["b"]
    assert [c.id for c in select_cases([a, b], tags=["y"])] == ["b"]
    with pytest.raises(ValueError, match="no evaluation cases selected"):
        select_cases([a, b], tags=["nope"])


# ---------------------------------------------------------------- runner


def test_run_batch_trials_and_report_shape():
    case = _case("t1")

    def executor(case, trial_no):
        return TrialObservation(
            status="completed",
            final_answer="the answer is 42",
            run_id=f"run-{trial_no}",
            tool_calls=[{"tool": "bash"}],
            input_tokens=10,
            output_tokens=5,
            cost_cny=0.01,
            duration_ms=7,
        )

    report = asyncio.run(
        run_batch(
            [case],
            RunConfig(label="L", model_id="m", trials_per_case=3, parallel=2),
            executor,
        )
    )
    assert report["label"] == "L"
    assert report["model_id"] == "m"
    assert len(report["results"]) == 3
    assert [item["trial_no"] for item in report["results"]] == [1, 2, 3]
    assert report["trials"] == 3
    assert report["passed"] == 3
    assert report["failed"] == 0
    assert report["pass_rate"] == 1.0
    first = report["results"][0]
    assert first["case_id"] == "t1"
    assert first["passed"] is True
    assert first["run_id"] == "run-1"
    assert first["target_root"] == ""
    assert {s["rule"] for s in first["scores"]} == {"run_completed", "answer_contains_any"}


def test_run_batch_stop_on_failure_short_circuits():
    cases = [_case("a"), _case("b"), _case("c")]
    calls: list[str] = []

    def executor(case, trial_no):
        calls.append(case.id)
        return TrialObservation(status="completed", final_answer="nope")

    report = asyncio.run(
        run_batch(
            cases,
            RunConfig(stop_on_failure=True, trials_per_case=2, parallel=4),
            executor,
        )
    )
    assert calls == ["a"]
    assert len(report["results"]) == 1
    assert report["results"][0]["passed"] is False


def test_run_batch_executor_exception_becomes_failed_trial():
    cases = [_case("a"), _case("b")]

    def executor(case, trial_no):
        if case.id == "a":
            raise RuntimeError("boom")
        return TrialObservation(status="completed", final_answer="42")

    report = asyncio.run(run_batch(cases, RunConfig(), executor))
    assert report["trials"] == 2
    failed = [item for item in report["results"] if item["case_id"] == "a"][0]
    assert failed["status"] == "failed"
    assert failed["error"] == "boom"
    assert failed["passed"] is False
    ok = [item for item in report["results"] if item["case_id"] == "b"][0]
    assert ok["passed"] is True


def test_run_batch_async_executor_and_dict_observation():
    async def executor(case, trial_no):
        await asyncio.sleep(0)
        return {"status": "completed", "final_answer": "42", "duration_ms": 3}

    report = asyncio.run(run_batch([_case("a")], RunConfig(), executor))
    item = report["results"][0]
    assert item["passed"] is True
    assert item["duration_ms"] == 3
    assert item["final_answer"] == "42"


def test_run_batch_judge_hook_and_cost():
    case = _case("j", judge_rubric="explain why", expect=["run_completed"])

    def executor(case, trial_no):
        return TrialObservation(status="completed", final_answer="because")

    def judge(case, observation):
        assert observation.final_answer == "because"
        return {
            "rule": "judge_rubric",
            "status": "pass",
            "detail": "clear",
            "evidence": {"rubric": case.judge_rubric, "cost_cny": 0.02},
            "score": 0.9,
        }

    report = asyncio.run(
        run_batch(
            [case],
            RunConfig(judge_enabled=True, judge_model_id="jm"),
            executor,
            judge=judge,
        )
    )
    item = report["results"][0]
    assert item["passed"] is True
    assert item["judge_cost_cny"] == 0.02
    assert item["judge_score"] == 0.9
    assert item["judge_reason"] == "clear"
    rules = {s["rule"]: s for s in item["scores"]}
    assert rules["judge_rubric"]["status"] == "pass"
    assert report["judge_cost_cny"] == 0.02


def test_run_batch_judge_disabled_marks_skip():
    case = _case("j2", judge_rubric="rubric", expect=["run_completed"])

    def executor(case, trial_no):
        return TrialObservation(status="completed", final_answer="42")

    report = asyncio.run(run_batch([case], RunConfig(), executor))
    rules = {s["rule"]: s for s in report["results"][0]["scores"]}
    assert rules["judge_rubric"]["status"] == "skip"
    assert report["results"][0]["passed"] is True


def test_run_batch_judge_exception_recorded_as_error():
    case = _case("j3", judge_rubric="rubric", expect=["run_completed"])

    def executor(case, trial_no):
        return TrialObservation(status="completed", final_answer="42")

    def judge(case, observation):
        raise RuntimeError("judge down")

    report = asyncio.run(
        run_batch([case], RunConfig(judge_enabled=True), executor, judge=judge)
    )
    item = report["results"][0]
    rules = {s["rule"]: s for s in item["scores"]}
    assert rules["judge_rubric"]["status"] == "error"
    assert "judge failed" in rules["judge_rubric"]["detail"]
    assert item["passed"] is False


def test_run_batch_on_trial_callback_and_empty_cases():
    seen: list[str] = []
    asyncio.run(
        run_batch(
            [_case("a"), _case("b")],
            RunConfig(trials_per_case=1),
            lambda case, trial_no: TrialObservation(status="completed", final_answer="42"),
            on_trial=lambda item: seen.append(item["case_id"]),
        )
    )
    assert seen == ["a", "b"]
    with pytest.raises(ValueError, match="no evaluation cases selected"):
        asyncio.run(run_batch([], RunConfig(), lambda c, t: None))


def test_eval_runner_entrypoint():
    runner = EvalRunner(
        RunConfig(trials_per_case=2),
        lambda case, trial_no: TrialObservation(status="completed", final_answer="42"),
    )
    report = asyncio.run(runner.run([_case("a")]))
    assert report["trials"] == 2
    assert report["passed"] == 2
