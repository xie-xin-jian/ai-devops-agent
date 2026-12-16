"""P4 5b/5c：DBOS 运行时适配（幂等重放、检查点双写、失败、cron 调度）。"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.runtime.dbos_adapter import DbosRuntime, dbos_available  # noqa: E402
from app.runtime.durable import (  # noqa: E402
    STEP_COMPLETED,
    WORKFLOW_COMPLETED,
    WORKFLOW_FAILED,
    WORKFLOW_STARTED,
)
from app.runtime.store import (  # noqa: E402
    STATUS_DONE,
    STATUS_FAILED,
    Checkpoint,
    InMemoryCheckpointStore,
)
from app.runtime.workflow import Step, Workflow  # noqa: E402


@unittest.skipUnless(dbos_available(), "dbos not installed")
class DbosAdapterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._dir = tempfile.mkdtemp(prefix="dbos-adapter-")
        cls.runtime = DbosRuntime(
            name="dbos-adapter-test",
            system_database_url=f"sqlite:///{cls._dir}/dbos.sqlite",
        )
        cls.runtime.launch()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.runtime.destroy()
        shutil.rmtree(cls._dir, ignore_errors=True)

    def _workflow(self, executions: list[str], *, fail_step: str = "") -> Workflow:
        def first(ctx):
            executions.append("first")
            return {"value": 1}

        def second(ctx):
            executions.append("second")
            if fail_step == "second":
                raise RuntimeError("boom")
            return "done"

        return Workflow(id="wf", steps=(Step("first", first), Step("second", second)))

    def test_runs_all_steps_and_checkpoints(self) -> None:
        store = InMemoryCheckpointStore()
        executions: list[str] = []
        events: list[tuple[str, dict]] = []
        wf_id = f"run-{uuid.uuid4().hex}"
        summary = self.runtime.run_workflow(
            self._workflow(executions), store, workflow_id=wf_id, emit=lambda e, p: events.append((e, p))
        )
        self.assertTrue(summary.ok)
        self.assertEqual(summary.completed_steps, ["first", "second"])
        self.assertEqual(executions, ["first", "second"])
        self.assertEqual([c.result for c in store.list(wf_id)], [{"value": 1}, "done"])
        names = [e for e, _ in events]
        self.assertEqual(names[0], WORKFLOW_STARTED)
        self.assertEqual(names.count(STEP_COMPLETED), 2)
        self.assertEqual(names[-1], WORKFLOW_COMPLETED)

    def test_same_workflow_id_is_exactly_once(self) -> None:
        store = InMemoryCheckpointStore()
        executions: list[str] = []
        wf_id = f"idem-{uuid.uuid4().hex}"
        first = self.runtime.run_workflow(self._workflow(executions), store, workflow_id=wf_id)
        second = self.runtime.run_workflow(self._workflow(executions), store, workflow_id=wf_id)
        self.assertTrue(first.ok and second.ok)
        self.assertEqual(executions, ["first", "second"])
        self.assertEqual(first.completed_steps, ["first", "second"])
        self.assertEqual(second.completed_steps, ["first", "second"])

    def test_failed_step_stops_workflow_and_records_checkpoint(self) -> None:
        store = InMemoryCheckpointStore()
        executions: list[str] = []
        events: list[tuple[str, dict]] = []
        wf_id = f"fail-{uuid.uuid4().hex}"
        summary = self.runtime.run_workflow(
            self._workflow(executions, fail_step="second"),
            store,
            workflow_id=wf_id,
            emit=lambda e, p: events.append((e, p)),
        )
        self.assertFalse(summary.ok)
        self.assertEqual(summary.failed_step, "second")
        self.assertIn("boom", summary.error)
        self.assertEqual(executions, ["first", "second"])
        self.assertEqual(events[-1][0], WORKFLOW_FAILED)
        statuses = {c.step: c.status for c in store.list(wf_id)}
        self.assertEqual(statuses, {"first": STATUS_DONE, "second": STATUS_FAILED})

    def test_store_replay_skips_completed_step(self) -> None:
        store = InMemoryCheckpointStore()
        wf_id = f"replay-{uuid.uuid4().hex}"
        executions: list[str] = []
        workflow = self._workflow(executions)
        # 预先写入 first 的 done 检查点
        store.put(
            Checkpoint(
                key=workflow.steps[0].key_for(wf_id),
                workflow_id=wf_id,
                step="first",
                status=STATUS_DONE,
                attempts=1,
                result={"value": 0},
            )
        )
        summary = self.runtime.run_workflow(workflow, store, workflow_id=wf_id)
        self.assertTrue(summary.ok)
        self.assertEqual(summary.replayed_steps, ["first"])
        self.assertEqual(summary.completed_steps, ["second"])
        self.assertEqual(executions, ["second"])

    def test_step_result_serializable_dict(self) -> None:
        store = InMemoryCheckpointStore()
        wf_id = f"json-{uuid.uuid4().hex}"
        workflow = Workflow(
            id="json-wf",
            steps=(Step("obj", lambda ctx: {"a": [1, 2], "b": "x"}),),
        )
        summary = self.runtime.run_workflow(workflow, store, workflow_id=wf_id)
        self.assertTrue(summary.ok)
        self.assertEqual(store.list(wf_id)[0].result, {"a": [1, 2], "b": "x"})

    def test_schedule_cron_validates_and_registers(self) -> None:
        name = f"sched-{uuid.uuid4().hex[:8]}"
        executions: list[str] = []
        workflow = self._workflow(executions)
        store = InMemoryCheckpointStore()
        with self.assertRaises(ValueError):
            self.runtime.schedule_cron(
                workflow, store, schedule_name=name, expression="not a cron"
            )
        self.runtime.schedule_cron(
            workflow, store, schedule_name=name, expression="*/5 * * * *"
        )
        schedules = self.runtime.list_schedules()
        self.assertTrue(any(getattr(s, "schedule_name", None) == name or (isinstance(s, dict) and s.get("schedule_name") == name) for s in schedules))


if __name__ == "__main__":
    unittest.main()
