"""P4 5b/5c/5d：legacy 编排四模块（tasks / pending_actions / background / cron）的 DBOS 适配。

legacy 的 ``agent/orchestration`` 用内存队列、线程、``safe_to_resume`` 分支实现
任务 DAG、审批后执行、后台任务与定时任务。本模块把它们迁到 DBOS 的持久化原语：

* **任务 DAG**：每个任务是一个以任务 ID 为工作流 ID 的 DBOS 工作流（claim →
  execute → complete 三步），按依赖拓扑序启动；依赖失败或被阻塞的下游不启动，
  已完成的任务在重跑 DAG 时直接返回首次结果（exactly-once）。
* **审批后执行**：确认/执行/收尾三步工作流，工作流 ID 固定为 ``approval-{action_id}``，
  同一 action 重复触发不会再执行一次工具。
* **后台任务**：工作流经 DBOS 队列（默认 ``background``）入队，去重 ID 保证重复
  入队只执行一次（替代内存 ``background_tasks`` 字典与线程）。
* **定时任务**：每个 job 一个工作流，工作流 ID 编码触发时刻
  ``cron-{job_id}-{YYYYMMDD_HHMMSS}``，同一时刻重复触发只执行一次；调度注册复用
  ``DbosRuntime.schedule_cron``（``@DBOS.scheduled``）。

本模块只依赖 ``app.runtime`` 与 DBOS；legacy 的持久化/工具执行通过注入的函数
（``claim_fn`` / ``execute_fn`` / ``complete_fn`` 等）接入，保持 legacy 文案与语义。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Iterable, Mapping, Sequence

from app.runtime.dbos_adapter import DbosRunSummary, DbosRuntime
from app.runtime.durable import EmitFn
from app.runtime.store import STATUS_DONE, CheckpointStore
from app.runtime.workflow import Step, Workflow

BACKGROUND_QUEUE = "background"

TaskFn = Callable[[Mapping[str, Any]], str]
TaskCompleteFn = Callable[[Mapping[str, Any], str], str]
PendingFn = Callable[[Mapping[str, Any]], Any]
CronFn = Callable[[Mapping[str, Any], str], Any]


# ---------------------------------------------------------------------- 任务 DAG


def task_workflow_id(task_id: str) -> str:
    return f"task-{task_id}"


def plan_task_dag(
    tasks: Sequence[Mapping[str, Any]],
) -> tuple[list[str], dict[str, str]]:
    """按 legacy 任务语义给出可执行任务顺序与阻塞原因。

    返回 ``(order, blocked)``：``order`` 为待执行（非 completed）任务的拓扑序，
    依赖已 completed 的任务可直接进入；缺失依赖、未完成依赖、环都记入
    ``blocked``（[task_id] -> 原因，文案对齐 legacy ``can_start``）。
    """

    by_id: dict[str, Mapping[str, Any]] = {str(t["id"]): t for t in tasks}
    completed = {tid for tid, t in by_id.items() if t.get("status") == "completed"}
    order: list[str] = []
    placed: set[str] = set(completed)
    blocked: dict[str, str] = {}

    pending = [str(t["id"]) for t in tasks if str(t["id"]) not in completed]
    progress = True
    while pending and progress:
        progress = False
        for tid in list(pending):
            task = by_id[tid]
            deps = [str(d) for d in (task.get("blockedBy") or [])]
            missing = [d for d in deps if d not in by_id]
            unfinished = [d for d in deps if d in by_id and d not in placed]
            if missing:
                blocked[tid] = f"missing dependencies: {', '.join(missing)}"
                pending.remove(tid)
                continue
            if unfinished:
                continue
            order.append(tid)
            placed.add(tid)
            pending.remove(tid)
            progress = True

    # 依赖已阻塞/成环：未放置且有缺失外依赖的算阻塞，其余是环
    for tid in pending:
        task = by_id[tid]
        deps = [str(d) for d in (task.get("blockedBy") or [])]
        bad = [d for d in deps if d in blocked or d not in placed]
        if bad:
            blocked[tid] = f"blocked by: {', '.join(bad)}"
        else:
            blocked[tid] = "dependency cycle"
    return order, blocked


def build_task_workflow(
    task: Mapping[str, Any],
    *,
    claim_fn: TaskFn,
    execute_fn: TaskFn,
    complete_fn: TaskCompleteFn,
) -> Workflow:
    """claim → execute → complete；拒绝时抛错让工作流停在对应步骤。"""

    task = dict(task)

    def _claim(ctx) -> str:
        message = str(claim_fn(task))
        if not message.startswith("Claimed "):
            raise RuntimeError(message)
        return message

    def _execute(ctx) -> str:
        return str(execute_fn(task))

    def _complete(ctx) -> str:
        result = ""
        for checkpoint in ctx.store.list(ctx.workflow_id):
            if checkpoint.step == "execute" and checkpoint.status == STATUS_DONE:
                result = str(checkpoint.result or "")
        message = str(complete_fn(task, result))
        if not message.startswith("Completed "):
            raise RuntimeError(message)
        return message

    return Workflow(
        id=task_workflow_id(str(task["id"])),
        steps=(
            Step("claim", _claim),
            Step("execute", _execute),
            Step("complete", _complete),
        ),
    )


def run_task_dag(
    runtime: DbosRuntime,
    tasks: Sequence[Mapping[str, Any]],
    store: CheckpointStore,
    *,
    claim_fn: TaskFn,
    execute_fn: TaskFn,
    complete_fn: TaskCompleteFn,
    emit: EmitFn | None = None,
) -> dict[str, Any]:
    """按拓扑序把每个任务作为独立 DBOS 工作流执行；下游依赖失败则阻塞。"""

    by_id = {str(t["id"]): t for t in tasks}
    order, blocked = plan_task_dag(tasks)
    runs: dict[str, DbosRunSummary] = {}
    failed: set[str] = set()

    for tid in order:
        task = by_id[tid]
        deps = [str(d) for d in (task.get("blockedBy") or [])]
        bad = [d for d in deps if d in failed or d in blocked]
        if bad:
            blocked[tid] = f"blocked by failed: {', '.join(bad)}"
            continue
        if task.get("status") == "completed":
            continue
        workflow = build_task_workflow(
            task, claim_fn=claim_fn, execute_fn=execute_fn, complete_fn=complete_fn
        )
        summary = runtime.run_workflow(
            workflow,
            store,
            workflow_id=task_workflow_id(tid),
            emit=emit,
        )
        runs[tid] = summary
        if not summary.ok:
            failed.add(tid)

    return {
        "order": order,
        "blocked": blocked,
        "runs": runs,
        "failed": failed,
        "completed": [tid for tid, run in runs.items() if run.ok],
    }


# ---------------------------------------------------------------------- 审批动作


def pending_action_workflow_id(action_id: str) -> str:
    return f"approval-{action_id}"


def build_pending_action_workflow(
    action: Mapping[str, Any],
    *,
    confirm_fn: PendingFn,
    execute_fn: PendingFn,
    finish_fn: PendingFn,
) -> Workflow:
    """confirm → execute → finish；固定 workflow_id 保证同一 action 只执行一次。"""

    action = dict(action)

    def _confirm(ctx) -> Any:
        return confirm_fn(action)

    def _execute(ctx) -> Any:
        return execute_fn(action)

    def _finish(ctx) -> Any:
        executed: Any = None
        for checkpoint in ctx.store.list(ctx.workflow_id):
            if checkpoint.step == "execute" and checkpoint.status == STATUS_DONE:
                executed = checkpoint.result
        return finish_fn({**action, "result": executed})

    return Workflow(
        id=pending_action_workflow_id(str(action.get("id") or action.get("action_id"))),
        steps=(
            Step("confirm", _confirm),
            Step("execute", _execute),
            Step("finish", _finish),
        ),
    )


def run_pending_action(
    runtime: DbosRuntime,
    action: Mapping[str, Any],
    store: CheckpointStore,
    *,
    confirm_fn: PendingFn,
    execute_fn: PendingFn,
    finish_fn: PendingFn,
    emit: EmitFn | None = None,
):
    """执行审批动作工作流；重复调用直接返回首次结果（DBOS 幂等）。"""

    workflow = build_pending_action_workflow(
        action, confirm_fn=confirm_fn, execute_fn=execute_fn, finish_fn=finish_fn
    )
    return runtime.run_workflow(
        workflow,
        store,
        workflow_id=workflow.id,
        emit=emit,
    )


# ---------------------------------------------------------------------- 后台任务


def build_background_workflow(
    task: Mapping[str, Any],
    *,
    execute_fn: PendingFn,
) -> Workflow:
    task = dict(task)
    return Workflow(
        id=f"bg-{task.get('id')}",
        steps=(Step("run", lambda ctx: execute_fn(task)),),
    )


def enqueue_background(
    runtime: DbosRuntime,
    task: Mapping[str, Any],
    store: CheckpointStore,
    *,
    execute_fn: PendingFn,
    queue_name: str = BACKGROUND_QUEUE,
    deduplication_id: str | None = None,
    priority: int | None = None,
    emit: EmitFn | None = None,
):
    """把后台任务放入 DBOS 队列；返回 WorkflowHandle（``get_result()`` 等待结果）。"""

    workflow = build_background_workflow(task, execute_fn=execute_fn)
    return runtime.enqueue_workflow(
        workflow,
        store,
        workflow_id=workflow.id,
        queue_name=queue_name,
        deduplication_id=deduplication_id or workflow.id,
        priority=priority,
        emit=emit,
    )


# ---------------------------------------------------------------------- 定时任务


def cron_workflow_id(job_id: str, scheduled_time: datetime) -> str:
    return f"cron-{job_id}-{scheduled_time.strftime('%Y%m%d_%H%M%S')}"


def build_cron_workflow(
    job: Mapping[str, Any],
    *,
    execute_fn: CronFn,
) -> Workflow:
    job = dict(job)

    def _run(ctx) -> Any:
        return execute_fn(job, ctx.workflow_id)

    return Workflow(id=f"cronjob-{job.get('id')}", steps=(Step("run", _run),))


def run_cron_job_once(
    runtime: DbosRuntime,
    job: Mapping[str, Any],
    store: CheckpointStore,
    *,
    scheduled_time: datetime,
    execute_fn: CronFn,
    emit: EmitFn | None = None,
) -> DbosRunSummary:
    """执行一次定时任务；同一 job 同一触发秒重复调用不会重复执行。"""

    workflow = build_cron_workflow(job, execute_fn=execute_fn)
    return runtime.run_workflow(
        workflow,
        store,
        workflow_id=cron_workflow_id(str(job.get("id")), scheduled_time),
        emit=emit,
    )


def schedule_cron_job(
    runtime: DbosRuntime,
    job: Mapping[str, Any],
    store: CheckpointStore,
    *,
    execute_fn: CronFn,
    schedule_name: str | None = None,
    timezone: str | None = None,
    automatic_backfill: bool = False,
    emit: EmitFn | None = None,
) -> None:
    """把 legacy CronJob 的 ``cron`` 表达式注册为 DBOS 定时调度。"""

    workflow = build_cron_workflow(job, execute_fn=execute_fn)
    name = schedule_name or f"cron_{job.get('id')}"
    runtime.schedule_cron(
        workflow,
        store,
        schedule_name=name,
        expression=str(job.get("cron") or ""),
        workflow_id=None,
        timezone=timezone,
        automatic_backfill=automatic_backfill,
        emit=emit,
    )


__all__ = [
    "BACKGROUND_QUEUE",
    "build_background_workflow",
    "build_cron_workflow",
    "build_pending_action_workflow",
    "build_task_workflow",
    "cron_workflow_id",
    "enqueue_background",
    "pending_action_workflow_id",
    "plan_task_dag",
    "run_cron_job_once",
    "run_pending_action",
    "run_task_dag",
    "schedule_cron_job",
    "task_workflow_id",
]
