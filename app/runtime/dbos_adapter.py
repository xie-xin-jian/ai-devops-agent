"""P4 5b/5c：DBOS 运行时适配（持久化 workflow/step、固定工作流 ID 幂等、cron 调度）。

把 ``app.runtime`` 的声明式 ``Workflow`` 挂到 DBOS 之上：

* 每个 ``Step`` 通过 ``DBOS.run_step`` 注册为持久化步骤，结果保存在 DBOS 系统库
  （开发/测试用 SQLite，生产用 Postgres）；
* 传入 ``workflow_id`` 时用 ``SetWorkflowID`` 固定 ID，同一 ID 的重复调用由 DBOS
  直接返回首次结果（exactly-once，不重复执行步骤）；
* ``schedule_cron`` 把 ``app.runtime.cron`` 的 5 字段表达式注册为 DBOS 定时调度；
* 本地 ``CheckpointStore`` 与事件流仍按 ``run_workflow`` 的语义写入（双写），
  保证 legacy 快照/恢复行为不变。

DBOS 是可选依赖：导入本模块不要求安装 DBOS；缺少时入口抛 ``DbosUnavailable``。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from app.runtime.cron import validate as validate_cron
from app.runtime.durable import (
    WORKFLOW_COMPLETED,
    WORKFLOW_FAILED,
    WORKFLOW_STARTED,
    EmitFn,
    StepFailed,
    WorkflowContext,
)
from app.runtime.store import CheckpointStore
from app.runtime.workflow import Workflow


class DbosUnavailable(RuntimeError):
    """未安装 DBOS 时调用适配入口。"""


def dbos_available() -> bool:
    try:
        import dbos  # noqa: F401
    except Exception:  # noqa: BLE001 - 任何导入失败都视为不可用
        return False
    return True


@dataclass
class DbosRunSummary:
    workflow_id: str
    completed_steps: list[str] = field(default_factory=list)
    replayed_steps: list[str] = field(default_factory=list)
    failed_step: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.failed_step

    def to_dict(self) -> dict:
        return {
            "workflow_id": self.workflow_id,
            "completed": list(self.completed_steps),
            "replayed": list(self.replayed_steps),
            "failed_step": self.failed_step,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict | None) -> "DbosRunSummary":
        data = data or {}
        return cls(
            workflow_id=str(data.get("workflow_id") or ""),
            completed_steps=list(data.get("completed") or []),
            replayed_steps=list(data.get("replayed") or []),
            failed_step=str(data.get("failed_step") or ""),
            error=str(data.get("error") or ""),
        )


class DbosRuntime:
    """进程内 DBOS 单例的生命周期管理 + Workflow 适配。

    一个进程里只应有一个 ``DbosRuntime`` 持有 DBOS 初始化（DBOS 自身也是进程级
    单例）；重复 ``launch`` 是幂等的。
    """

    def __init__(
        self,
        *,
        name: str = "ai-devops-agent",
        system_database_url: str | None = None,
        application_version: str | None = None,
    ) -> None:
        self.name = name
        self.system_database_url = system_database_url
        self.application_version = application_version
        self._dbos: Any = None
        self._workflow_fn: Any = None
        self._queued_fn: Any = None
        self._step_options: Any = None
        self._set_workflow_id: Any = None
        self._set_enqueue_options: Any = None
        self._workflows: dict[str, tuple[Workflow, CheckpointStore, EmitFn | None]] = {}
        self._queues: set[str] = set()
        self._launched = False
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ 生命周期

    @property
    def launched(self) -> bool:
        return self._launched

    def launch(self) -> None:
        with self._lock:
            if self._launched:
                return
            try:
                from dbos import DBOS, DBOSConfig, SetEnqueueOptions, SetWorkflowID, StepOptions
            except ImportError as exc:  # pragma: no cover - 取决于环境
                raise DbosUnavailable("dbos is not installed; install 'dbos' to use DbosRuntime") from exc

            config: dict[str, Any] = {"name": self.name}
            if self.system_database_url:
                config["system_database_url"] = self.system_database_url
            if self.application_version:
                config["application_version"] = self.application_version
            DBOS(config=DBOSConfig(**config))
            DBOS.launch()
            self._dbos = DBOS
            self._step_options = StepOptions
            self._set_workflow_id = SetWorkflowID
            self._set_enqueue_options = SetEnqueueOptions
            self._launched = True
            self._workflow_fn = self._make_workflow_fn()
            self._queued_fn = self._make_queued_fn()

    def destroy(self) -> None:
        with self._lock:
            if not self._launched:
                return
            try:
                self._dbos.destroy()
            finally:
                self._launched = False
                self._workflow_fn = None
                self._queued_fn = None
                self._workflows.clear()
                self._queues.clear()

    # ------------------------------------------------------------------ workflow

    def _make_workflow_fn(self) -> Any:
        runtime = self
        DBOS = self._dbos

        @DBOS.workflow()
        def _app_devops_workflow(token: str, workflow_id: str) -> dict:
            return runtime._run_body(token, workflow_id)

        return _app_devops_workflow

    def _make_queued_fn(self) -> Any:
        runtime = self
        DBOS = self._dbos

        @DBOS.workflow()
        def _app_devops_queued_workflow(token: str, workflow_id: str) -> dict:
            return runtime._run_body(token, workflow_id)

        return _app_devops_queued_workflow

    def register_workflow(
        self,
        workflow: Workflow,
        store: CheckpointStore,
        *,
        emit: EmitFn | None = None,
        token: str | None = None,
    ) -> str:
        """登记 Workflow 定义供后续（重放/恢复）调用，不立即启动。"""

        token = token or workflow.id
        self._workflows[token] = (workflow, store, emit)
        return token

    def _run_body(self, token: str, workflow_id: str) -> dict:
        DBOS = self._dbos
        workflow, _store, emit = self._workflows[token]

        def _emit(event: str, payload: dict) -> None:
            if emit is not None:
                emit(event, payload)

        summary = DbosRunSummary(workflow_id=workflow_id)
        _emit(WORKFLOW_STARTED, {"workflow_id": workflow_id, "steps": [s.name for s in workflow.steps]})

        for step in workflow.steps:
            try:
                outcome = DBOS.run_step(
                    self._step_options(name=step.name),
                    self._execute_step,
                    token,
                    workflow_id,
                    step.name,
                )
            except Exception as exc:  # noqa: BLE001 - 与 run_workflow 一致：失败落 summary
                error = exc.error if isinstance(exc, StepFailed) else f"{type(exc).__name__}: {exc}"
                summary.failed_step = step.name
                summary.error = error
                _emit(WORKFLOW_FAILED, {"workflow_id": workflow_id, "step": step.name, "error": error})
                return summary.to_dict()
            if outcome.get("replayed"):
                summary.replayed_steps.append(step.name)
            else:
                summary.completed_steps.append(step.name)

        _emit(
            WORKFLOW_COMPLETED,
            {
                "workflow_id": workflow_id,
                "completed": list(summary.completed_steps),
                "replayed": list(summary.replayed_steps),
            },
        )
        return summary.to_dict()

    def _execute_step(self, token: str, workflow_id: str, step_name: str) -> dict:
        workflow, store, emit = self._workflows[token]
        step = next(s for s in workflow.steps if s.name == step_name)
        context = WorkflowContext(workflow_id, store, emit=emit)
        outcome = context.run_step(step)
        return {"result": outcome.checkpoint.result, "replayed": outcome.replayed}

    def run_workflow(
        self,
        workflow: Workflow,
        store: CheckpointStore,
        *,
        workflow_id: str | None = None,
        emit: EmitFn | None = None,
    ) -> DbosRunSummary:
        """在 DBOS 上执行工作流；固定 ``workflow_id`` 时重复调用返回首次结果。"""

        self.launch()
        token = workflow.id
        self._workflows[token] = (workflow, store, emit)
        wf_id = workflow_id or workflow.id
        with self._set_workflow_id(wf_id):
            data = self._workflow_fn(token, wf_id)
        return DbosRunSummary.from_dict(data)

    # ------------------------------------------------------------------ 队列

    def register_queue(self, queue_name: str, **options: Any) -> Any:
        """注册 DBOS 队列（重复注册幂等）；返回底层队列描述。"""

        self.launch()
        if queue_name not in self._queues:
            self._dbos.register_queue(queue_name, **options)
            self._queues.add(queue_name)
        return queue_name

    def enqueue_workflow(
        self,
        workflow: Workflow,
        store: CheckpointStore,
        *,
        workflow_id: str | None = None,
        queue_name: str = "background",
        deduplication_id: str | None = None,
        priority: int | None = None,
        emit: EmitFn | None = None,
    ) -> Any:
        """把工作流放入 DBOS 队列（后台任务）；相同 workflow_id/dedup 只入队一次。

        返回 DBOS ``WorkflowHandle``，调用方可用 ``handle.get_result()`` 等待。
        """

        self.launch()
        token = workflow.id
        self._workflows[token] = (workflow, store, emit)
        self.register_queue(queue_name)
        wf_id = workflow_id or workflow.id
        with self._set_workflow_id(wf_id):
            with self._set_enqueue_options(
                deduplication_id=deduplication_id or wf_id, priority=priority
            ):
                return self._dbos.enqueue_workflow(queue_name, self._queued_fn, token, wf_id)

    # ------------------------------------------------------------------ 恢复

    def pending_workflows(self, *, limit: int = 100) -> list[Any]:
        """列出系统库中 PENDING 状态的工作流。"""

        self.launch()
        return list(self._dbos.list_workflows(status=["PENDING"], limit=limit))

    def recover_pending(self, executor_ids: list[str] | None = None) -> list[Any]:
        """恢复指定执行器遗留的 PENDING 工作流（默认当前执行器）。

        恢复会重新执行未完成的步骤；已完成步骤从系统库重放结果，不重复执行。
        """

        self.launch()
        ids = list(executor_ids) if executor_ids is not None else [self._dbos.executor_id]
        return list(self._dbos.recover_workflows(ids))

    @property
    def executor_id(self) -> str:
        self.launch()
        return str(self._dbos.executor_id)

    def wait_workflow(
        self,
        workflow_id: str,
        *,
        timeout: float = 60.0,
        poll_interval: float = 0.05,
    ) -> Any:
        """轮询等待指定工作流完成并返回其输出（用于崩溃恢复后取回结果）。"""

        import time

        deadline = time.time() + timeout
        while time.time() < deadline:
            rows = list(self._dbos.list_workflows(workflow_ids=[workflow_id]))
            if rows:
                status = str(getattr(rows[0], "status", "") or "")
                if status == "SUCCESS":
                    return getattr(rows[0], "output", None)
                if status == "ERROR":
                    raise RuntimeError(
                        getattr(rows[0], "error", None) or f"workflow {workflow_id} failed"
                    )
            time.sleep(poll_interval)
        raise TimeoutError(f"workflow {workflow_id} did not complete within {timeout}s")

    # ------------------------------------------------------------------ cron

    def schedule_cron(
        self,
        workflow: Workflow,
        store: CheckpointStore,
        *,
        schedule_name: str,
        expression: str,
        workflow_id: str | None = None,
        timezone: str | None = None,
        automatic_backfill: bool = False,
        emit: EmitFn | None = None,
    ) -> None:
        """把 5 字段 cron 表达式注册为 DBOS 调度；每次触发执行一个 workflow。"""

        if not validate_cron(expression):
            raise ValueError(f"invalid cron expression: {expression!r}")
        self.launch()
        DBOS = self._dbos
        token = f"cron:{schedule_name}"
        self._workflows[token] = (workflow, store, emit)

        @DBOS.workflow(name=f"cron_{schedule_name}")
        def _scheduled(scheduled_time: datetime, context: Any = None) -> dict:
            wf_id = workflow_id or f"{schedule_name}-{scheduled_time.isoformat()}"
            return self._run_body(token, wf_id)

        DBOS.create_schedule(
            schedule_name=schedule_name,
            workflow_fn=_scheduled,
            schedule=expression,
            cron_timezone=timezone,
            automatic_backfill=automatic_backfill,
        )

    def list_schedules(self) -> list[Any]:
        self.launch()
        return list(self._dbos.list_schedules())


__all__ = ["DbosRunSummary", "DbosRuntime", "DbosUnavailable", "dbos_available"]
