"""工作流执行与中断恢复。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from app.runtime.durable import (
    WORKFLOW_COMPLETED,
    WORKFLOW_FAILED,
    WORKFLOW_INTERRUPTED,
    WORKFLOW_STARTED,
    EmitFn,
    StepFailed,
    WorkflowContext,
)
from app.runtime.store import STATUS_RUNNING, Checkpoint, CheckpointStore
from app.runtime.workflow import Workflow


@dataclass
class RunSummary:
    workflow_id: str
    completed_steps: list[str] = field(default_factory=list)
    replayed_steps: list[str] = field(default_factory=list)
    failed_step: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.failed_step


def run_workflow(
    workflow: Workflow,
    store: CheckpointStore,
    *,
    emit: EmitFn | None = None,
) -> RunSummary:
    """顺序执行所有步骤；已完成步骤直接重放，失败的步骤写 failed 检查点并中断。"""

    summary = RunSummary(workflow_id=workflow.id)
    context = WorkflowContext(workflow.id, store, emit=emit)

    def _emit(event: str, payload: dict) -> None:
        if emit is not None:
            emit(event, payload)

    _emit(WORKFLOW_STARTED, {"workflow_id": workflow.id, "steps": [s.name for s in workflow.steps]})

    for step in workflow.steps:
        try:
            outcome = context.run_step(step)
        except StepFailed as exc:
            summary.failed_step = step.name
            summary.error = exc.error
            _emit(
                WORKFLOW_FAILED,
                {
                    "workflow_id": workflow.id,
                    "step": step.name,
                    "error": exc.error,
                },
            )
            return summary
        if outcome.replayed:
            summary.replayed_steps.append(step.name)
        else:
            summary.completed_steps.append(step.name)

    _emit(
        WORKFLOW_COMPLETED,
        {
            "workflow_id": workflow.id,
            "completed": list(summary.completed_steps),
            "replayed": list(summary.replayed_steps),
        },
    )
    return summary


def recover_interrupted(
    store: CheckpointStore,
    *,
    emit: EmitFn | None = None,
    reason: str = "process interrupted before step completed",
) -> list[Checkpoint]:
    """把遗留的 running 检查点标成 failed（对齐 legacy 的后台任务恢复语义）。

    返回被标记的检查点，调用方据此决定是否重跑；重跑时同键步骤会重新执行
    （因为 failed 不是 done），attempts 继续累加。
    """

    recovered: list[Checkpoint] = []
    now = time.time()
    for checkpoint in store.list():
        if checkpoint.status != STATUS_RUNNING:
            continue
        checkpoint.status = "failed"
        checkpoint.error = reason
        checkpoint.updated_at = now
        store.put(checkpoint)
        recovered.append(checkpoint)
        if emit is not None:
            emit(
                WORKFLOW_INTERRUPTED,
                {
                    "workflow_id": checkpoint.workflow_id,
                    "step": checkpoint.step,
                    "key": checkpoint.key,
                    "reason": reason,
                },
            )
    return recovered


__all__ = ["RunSummary", "recover_interrupted", "run_workflow"]
