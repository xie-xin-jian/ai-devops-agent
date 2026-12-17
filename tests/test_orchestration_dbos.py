"""P4 5b/5c/5d：编排四模块（tasks / pending_actions / background / cron）DBOS 适配。

覆盖：任务 DAG 拓扑/阻塞/精确一次、审批动作 exactly-once、后台任务队列去重、
cron 同一触发秒 exactly-once 与调度注册、进程崩溃后恢复演练（kill -9 等价）。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.runtime.dbos_adapter import DbosRuntime, dbos_available  # noqa: E402
from app.runtime.orchestration import (  # noqa: E402
    build_background_workflow,
    build_pending_action_workflow,
    build_task_workflow,
    cron_workflow_id,
    enqueue_background,
    plan_task_dag,
    run_cron_job_once,
    run_pending_action,
    run_task_dag,
    schedule_cron_job,
)
from app.runtime.store import InMemoryCheckpointStore  # noqa: E402


class TaskDagPlanTest(unittest.TestCase):
    def test_topological_order_and_missing_dependency(self) -> None:
        tasks = [
            {"id": "b", "blockedBy": ["a"]},
            {"id": "a", "blockedBy": []},
            {"id": "c", "blockedBy": ["missing"]},
            {"id": "d", "blockedBy": ["done"]},
            {"id": "done", "status": "completed"},
        ]
        order, blocked = plan_task_dag(tasks)
        self.assertEqual(order, ["a", "d", "b"])
        self.assertIn("missing dependencies: missing", blocked["c"])

    def test_cycle_is_blocked(self) -> None:
        tasks = [{"id": "a", "blockedBy": ["b"]}, {"id": "b", "blockedBy": ["a"]}]
        order, blocked = plan_task_dag(tasks)
        self.assertEqual(order, [])
        self.assertEqual(set(blocked), {"a", "b"})

    def test_dependents_of_blocked_task_are_blocked(self) -> None:
        tasks = [
            {"id": "a", "blockedBy": ["missing"]},
            {"id": "b", "blockedBy": ["a"]},
        ]
        order, blocked = plan_task_dag(tasks)
        self.assertEqual(order, [])
        self.assertIn("blocked by: a", blocked["b"])


@unittest.skipUnless(dbos_available(), "dbos not installed")
class OrchestrationDbosTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._dir = tempfile.mkdtemp(prefix="dbos-orch-")
        cls.runtime = DbosRuntime(
            name="dbos-orch-test",
            system_database_url=f"sqlite:///{cls._dir}/dbos.sqlite",
        )
        cls.runtime.launch()
        cls.runtime.register_queue("background", polling_interval_sec=0.05)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.runtime.destroy()
        shutil.rmtree(cls._dir, ignore_errors=True)

    # ------------------------------------------------------------------ tasks

    def test_task_dag_runs_once_and_skips_completed_on_rerun(self) -> None:
        store = InMemoryCheckpointStore()
        executed: list[str] = []

        def claim(task):
            return f"Claimed {task['id']} ({task['subject']})"

        def execute(task):
            executed.append(str(task["id"]))
            return f"result-{task['id']}"

        def complete(task, result):
            return f"Completed {task['id']} ({task['subject']})"

        tasks = [
            {"id": "t1", "subject": "one", "status": "pending", "blockedBy": []},
            {"id": "t2", "subject": "two", "status": "pending", "blockedBy": ["t1"]},
            {"id": "t3", "subject": "three", "status": "pending", "blockedBy": ["t2"]},
        ]
        first = run_task_dag(
            self.runtime,
            tasks,
            store,
            claim_fn=claim,
            execute_fn=execute,
            complete_fn=complete,
        )
        self.assertEqual(first["order"], ["t1", "t2", "t3"])
        self.assertEqual(first["completed"], ["t1", "t2", "t3"])
        self.assertEqual(first["blocked"], {})
        self.assertEqual(executed, ["t1", "t2", "t3"])

        second = run_task_dag(
            self.runtime,
            tasks,
            store,
            claim_fn=claim,
            execute_fn=execute,
            complete_fn=complete,
        )
        self.assertEqual(second["completed"], ["t1", "t2", "t3"])
        self.assertEqual(executed, ["t1", "t2", "t3"])  # DBOS 幂等重放，不重复执行

    def test_task_dag_blocks_dependents_when_dependency_fails(self) -> None:
        store = InMemoryCheckpointStore()

        def claim(task):
            return f"Claimed {task['id']} ({task['subject']})"

        def execute(task):
            if task["id"] == "bad":
                raise RuntimeError("boom")
            return "ok"

        def complete(task, result):
            return f"Completed {task['id']} ({task['subject']})"

        tasks = [
            {"id": "bad", "subject": "bad", "status": "pending", "blockedBy": []},
            {"id": "after", "subject": "after", "status": "pending", "blockedBy": ["bad"]},
            {"id": "free", "subject": "free", "status": "pending", "blockedBy": []},
        ]
        result = run_task_dag(
            self.runtime,
            tasks,
            store,
            claim_fn=claim,
            execute_fn=execute,
            complete_fn=complete,
        )
        self.assertIn("bad", result["failed"])
        self.assertIn("after", result["blocked"])
        self.assertEqual(result["completed"], ["free"])

    def test_task_claim_refusal_stops_workflow(self) -> None:
        store = InMemoryCheckpointStore()
        workflow = build_task_workflow(
            {"id": "t-refused", "subject": "s", "status": "pending", "blockedBy": []},
            claim_fn=lambda task: "Task t-refused is completed, cannot claim",
            execute_fn=lambda task: "should-not-run",
            complete_fn=lambda task, result: "Completed",
        )
        summary = self.runtime.run_workflow(workflow, store, workflow_id=workflow.id)
        self.assertFalse(summary.ok)
        self.assertEqual(summary.failed_step, "claim")
        self.assertIn("cannot claim", summary.error)

    # ---------------------------------------------------------------- approvals

    def test_pending_action_exactly_once(self) -> None:
        store = InMemoryCheckpointStore()
        calls: list[str] = []

        def confirm(action):
            return {"status": "confirmed"}

        def execute(action):
            calls.append(str(action["id"]))
            return {"success": True, "summary": "ran"}

        def finish(action):
            return {"finished": action["id"], "result": action["result"]}

        action = {"id": "act_1"}
        first = run_pending_action(
            self.runtime,
            action,
            store,
            confirm_fn=confirm,
            execute_fn=execute,
            finish_fn=finish,
        )
        second = run_pending_action(
            self.runtime,
            action,
            store,
            confirm_fn=confirm,
            execute_fn=execute,
            finish_fn=finish,
        )
        self.assertTrue(first.ok and second.ok)
        self.assertEqual(calls, ["act_1"])
        self.assertEqual(first.completed_steps, ["confirm", "execute", "finish"])
        self.assertEqual(second.completed_steps, ["confirm", "execute", "finish"])
        # finish 步骤收到了 execute 的结果
        execute_ckpt = next(
            c for c in store.list("approval-act_1") if c.step == "execute"
        )
        self.assertEqual(execute_ckpt.result, {"success": True, "summary": "ran"})

    def test_pending_action_workflow_id(self) -> None:
        wf = build_pending_action_workflow(
            {"id": "act_9"},
            confirm_fn=lambda a: None,
            execute_fn=lambda a: None,
            finish_fn=lambda a: None,
        )
        self.assertEqual(wf.id, "approval-act_9")

    # --------------------------------------------------------------- background

    def test_background_queue_runs_once_with_dedup(self) -> None:
        store = InMemoryCheckpointStore()
        executed: list[str] = []

        def execute(task):
            executed.append(str(task["id"]))
            return {"task": task["id"], "status": "completed"}

        task = {"id": "bg_001", "command": "sleep 1"}
        h1 = enqueue_background(
            self.runtime, task, store, execute_fn=execute, deduplication_id="bg_001"
        )
        h2 = enqueue_background(
            self.runtime, task, store, execute_fn=execute, deduplication_id="bg_001"
        )
        r1 = h1.get_result(polling_interval_sec=0.05)
        r2 = h2.get_result(polling_interval_sec=0.05)
        self.assertEqual(r1["failed_step"], "")
        self.assertEqual(r1, r2)
        self.assertEqual(executed, ["bg_001"])

    def test_background_workflow_builder(self) -> None:
        wf = build_background_workflow(
            {"id": "bg_x"}, execute_fn=lambda t: {"ok": True}
        )
        self.assertEqual(wf.id, "bg-bg_x")
        self.assertEqual([s.name for s in wf.steps], ["run"])

    # --------------------------------------------------------------------- cron

    def test_cron_job_once_exactly_once_per_scheduled_second(self) -> None:
        store = InMemoryCheckpointStore()
        executed: list[str] = []

        def execute(job, run_id):
            executed.append(run_id)
            return {"job": job["id"], "run_id": run_id}

        job = {"id": "job_1", "cron": "*/5 * * * *", "prompt": "hello"}
        t = datetime(2026, 1, 1, 12, 0, 0)
        first = run_cron_job_once(
            self.runtime, job, store, scheduled_time=t, execute_fn=execute
        )
        second = run_cron_job_once(
            self.runtime, job, store, scheduled_time=t, execute_fn=execute
        )
        third = run_cron_job_once(
            self.runtime, job, store, scheduled_time=t.replace(second=5), execute_fn=execute
        )
        self.assertTrue(first.ok and second.ok and third.ok)
        self.assertEqual(len(executed), 2)
        self.assertEqual(cron_workflow_id("job_1", t), "cron-job_1-20260101_120000")
        self.assertEqual(second.completed_steps, ["run"])

    def test_cron_job_schedule_registration(self) -> None:
        store = InMemoryCheckpointStore()
        name = "cronjob-sched-test"
        schedule_cron_job(
            self.runtime,
            {"id": "job_sched", "cron": "*/10 * * * *"},
            store,
            execute_fn=lambda job, run_id: {"ok": True},
            schedule_name=name,
        )
        schedules = self.runtime.list_schedules()
        self.assertTrue(
            any(
                (isinstance(s, dict) and s.get("schedule_name") == name)
                or getattr(s, "schedule_name", None) == name
                for s in schedules
            )
        )


@unittest.skipUnless(dbos_available(), "dbos not installed")
class CrashRecoveryDrillTest(unittest.TestCase):
    """子进程模拟 kill -9：已完成 step 不重跑、未完成 step 恢复执行。"""

    def test_crashed_workflow_recovers_without_rerunning_completed_step(self) -> None:
        tmp = tempfile.mkdtemp(prefix="dbos-crash-")
        try:
            db = str(Path(tmp) / "sys.sqlite")
            log_path = str(Path(tmp) / "effects.log")
            wf_id = "recovery-wf-1"
            worker = str(ROOT / "tests" / "helpers" / "dbos_recovery_worker.py")

            crashed = subprocess.run(
                [sys.executable, worker, "run", db, log_path, wf_id],
                capture_output=True,
                text=True,
                timeout=120,
                cwd=str(ROOT),
            )
            self.assertEqual(crashed.returncode, 137, crashed.stderr[-2000:])
            lines = Path(log_path).read_text(encoding="utf-8").split()
            self.assertEqual(lines, ["first"])

            recovered = subprocess.run(
                [sys.executable, worker, "recover", db, log_path, wf_id],
                capture_output=True,
                text=True,
                timeout=180,
                cwd=str(ROOT),
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
            self.assertEqual(recovered.returncode, 0, recovered.stderr[-3000:])
            lines = Path(log_path).read_text(encoding="utf-8").split()
            self.assertEqual(lines, ["first", "second"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
