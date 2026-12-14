"""可检查点的步骤执行上下文（DBOS `run_step` 语义的框架无关近似）。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from app.runtime.store import (
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_RUNNING,
    Checkpoint,
    CheckpointStore,
)
from app.runtime.workflow import Step, fingerprint

WORKFLOW_STARTED = "workflow.started"
STEP_STARTED = "workflow.step.started"
STEP_COMPLETED = "workflow.step.completed"
STEP_FAILED = "workflow.step.failed"
WORKFLOW_COMPLETED = "workflow.completed"
WORKFLOW_FAILED = "workflow.failed"
WORKFLOW_INTERRUPTED = "workflow.interrupted"

EmitFn = Callable[[str, dict], None]


class StepFailed(RuntimeError):
    def __init__(self, step: str, error: str, attempts: int) -> None:
        super().__init__(f"step {step!r} failed after {attempts} attempt(s): {error}")
        self.step = step
        self.error = error
        self.attempts = attempts


@dataclass
class StepOutcome:
    checkpoint: Checkpoint
    replayed: bool = False
    attempts: int = 0


@dataclass
class WorkflowContext:
    workflow_id: str
    store: CheckpointStore
    emit: EmitFn | None = None
    clock: Callable[[], float] = time.time
    replayed: int = 0

    def _emit(self, event: str, payload: dict) -> None:
        if self.emit is not None:
            self.emit(event, payload)

    def run_step(self, step: Step) -> StepOutcome:
        key = step.key_for(self.workflow_id)
        existing = self.store.get(key)

        if existing is not None and existing.status == STATUS_DONE:
            self.replayed += 1
            self._emit(
                STEP_COMPLETED,
                {
                    "workflow_id": self.workflow_id,
                    "step": step.name,
                    "key": key,
                    "replayed": True,
                },
            )
            return StepOutcome(existing, replayed=True, attempts=existing.attempts)

        previous_attempts = existing.attempts if existing is not None else 0
        attempts = previous_attempts + 1
        started = self.clock()
        running = Checkpoint(
            key=key,
            workflow_id=self.workflow_id,
            step=step.name,
            status=STATUS_RUNNING,
            attempts=attempts,
            started_at=started,
            updated_at=started,
            metadata=dict(step.metadata),
        )
        self.store.put(running)
        self._emit(
            STEP_STARTED,
            {
                "workflow_id": self.workflow_id,
                "step": step.name,
                "key": key,
                "attempt": attempts,
                "input_fingerprint": fingerprint(step.metadata),
            },
        )

        try:
            result = step.fn(self)
        except Exception as exc:  # noqa: BLE001 - 步骤失败必须落到检查点
            failed = Checkpoint(
                key=key,
                workflow_id=self.workflow_id,
                step=step.name,
                status=STATUS_FAILED,
                attempts=attempts,
                error=f"{type(exc).__name__}: {exc}",
                started_at=started,
                updated_at=self.clock(),
                metadata=dict(step.metadata),
            )
            self.store.put(failed)
            self._emit(
                STEP_FAILED,
                {
                    "workflow_id": self.workflow_id,
                    "step": step.name,
                    "key": key,
                    "attempt": attempts,
                    "error": failed.error,
                },
            )
            raise StepFailed(step.name, failed.error, attempts) from exc

        done = Checkpoint(
            key=key,
            workflow_id=self.workflow_id,
            step=step.name,
            status=STATUS_DONE,
            attempts=attempts,
            result=result,
            started_at=started,
            updated_at=self.clock(),
            metadata=dict(step.metadata),
        )
        self.store.put(done)
        self._emit(
            STEP_COMPLETED,
            {
                "workflow_id": self.workflow_id,
                "step": step.name,
                "key": key,
                "replayed": False,
            },
        )
        return StepOutcome(done, replayed=False, attempts=attempts)


__all__ = [
    "STEP_COMPLETED",
    "STEP_FAILED",
    "STEP_STARTED",
    "WORKFLOW_COMPLETED",
    "WORKFLOW_FAILED",
    "WORKFLOW_INTERRUPTED",
    "WORKFLOW_STARTED",
    "EmitFn",
    "StepFailed",
    "StepOutcome",
    "WorkflowContext",
]
