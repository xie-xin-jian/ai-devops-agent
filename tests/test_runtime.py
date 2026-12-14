"""P4 持久化工作流：重放不重复执行、失败检查点、中断恢复、后台文本逐字。"""

from __future__ import annotations

import shutil
import sys
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.runtime import background as bg  # noqa: E402
from app.runtime.durable import STEP_COMPLETED, WORKFLOW_INTERRUPTED  # noqa: E402
from app.runtime.runner import recover_interrupted, run_workflow  # noqa: E402
from app.runtime.store import (  # noqa: E402
    STATUS_FAILED,
    STATUS_RUNNING,
    Checkpoint,
    InMemoryCheckpointStore,
    JsonFileCheckpointStore,
)
from app.runtime.workflow import Step, Workflow, idempotency_key  # noqa: E402


class ReplayTest(unittest.TestCase):
    def test_completed_step_not_executed_twice(self) -> None:
        store = InMemoryCheckpointStore()
        executions: list[str] = []
        events: list[tuple[str, dict]] = []

        def build() -> Workflow:
            def first(ctx):
                executions.append("first")
                return {"ok": 1}

            def second(ctx):
                executions.append("second")
                return "done"

            return Workflow(
                id="wf-1",
                steps=(Step("first", first), Step("second", second)),
            )

        first_run = run_workflow(build(), store, emit=lambda e, p: events.append((e, p)))
        second_run = run_workflow(build(), store, emit=lambda e, p: events.append((e, p)))

        self.assertEqual(executions, ["first", "second"])
        self.assertEqual(first_run.completed_steps, ["first", "second"])
        self.assertEqual(second_run.replayed_steps, ["first", "second"])
        self.assertEqual(second_run.completed_steps, [])
        replay_events = [p for e, p in events if e == STEP_COMPLETED and p["replayed"]]
        self.assertEqual(len(replay_events), 2)
        self.assertEqual(store.get(idempotency_key("wf-1", "first")).result, {"ok": 1})

    def test_partial_resume_only_reruns_missing(self) -> None:
        store = InMemoryCheckpointStore()
        calls: list[str] = []
        b_attempts = 0

        def make_workflow(fail: bool) -> Workflow:
            def a(ctx):
                calls.append("a")
                return 1

            def b(ctx):
                nonlocal b_attempts
                calls.append("b")
                b_attempts += 1
                if fail and b_attempts == 1:
                    raise RuntimeError("boom")
                return 2

            return Workflow(id="wf-2", steps=(Step("a", a), Step("b", b)))

        failed = run_workflow(make_workflow(fail=True), store)
        self.assertFalse(failed.ok)
        self.assertEqual(failed.failed_step, "b")
        self.assertEqual(calls, ["a", "b"])

        resumed = run_workflow(make_workflow(fail=False), store)
        self.assertTrue(resumed.ok)
        self.assertEqual(calls, ["a", "b", "b"])  # a 不重跑，b 重试
        checkpoint = store.get(idempotency_key("wf-2", "b"))
        self.assertEqual(checkpoint.attempts, 2)
        self.assertEqual(checkpoint.result, 2)

    def test_duplicate_step_names_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Workflow(id="bad", steps=(Step("x", lambda ctx: 1), Step("x", lambda ctx: 2)))

    def test_explicit_idempotency_key(self) -> None:
        store = InMemoryCheckpointStore()
        runs: list[str] = []

        def make(key: str) -> Workflow:
            def step(ctx):
                runs.append(key)
                return key

            return Workflow(id="wf-3", steps=(Step("s", step, idempotency_key=key),))

        run_workflow(make("k1"), store)
        run_workflow(make("k1"), store)
        run_workflow(make("k2"), store)
        self.assertEqual(runs, ["k1", "k2"])

    def test_step_failed_message(self) -> None:
        store = InMemoryCheckpointStore()

        def boom(ctx):
            raise ValueError("nope")

        summary = run_workflow(
            Workflow(id="wf-4", steps=(Step("s", boom),)),
            store,
        )
        self.assertFalse(summary.ok)
        self.assertIn("ValueError: nope", summary.error)
        self.assertEqual(store.get(idempotency_key("wf-4", "s")).status, STATUS_FAILED)


class RecoveryTest(unittest.TestCase):
    def test_running_checkpoint_marked_failed(self) -> None:
        store = InMemoryCheckpointStore()
        store.put(
            Checkpoint(
                key="k",
                workflow_id="wf-r",
                step="s",
                status=STATUS_RUNNING,
                attempts=1,
                started_at=1.0,
            )
        )
        events: list[tuple[str, dict]] = []
        recovered = recover_interrupted(store, emit=lambda e, p: events.append((e, p)))
        self.assertEqual([item.key for item in recovered], ["k"])
        self.assertEqual(store.get("k").status, STATUS_FAILED)
        self.assertIn("interrupted", store.get("k").error)
        self.assertEqual(events[0][0], WORKFLOW_INTERRUPTED)

    def test_done_checkpoints_untouched(self) -> None:
        store = InMemoryCheckpointStore()
        done = Checkpoint(key="d", workflow_id="wf", step="s", status="done", result=1)
        store.put(done)
        self.assertEqual(recover_interrupted(store), [])
        self.assertEqual(store.get("d").status, "done")


class JsonStoreTest(unittest.TestCase):
    def test_round_trip_and_atomic_replace(self) -> None:
        root = ROOT / f".runtime-tmp-{uuid.uuid4().hex[:8]}"
        root.mkdir()
        try:
            path = root / "checkpoints.json"
            store = JsonFileCheckpointStore(path)
            store.put(Checkpoint(key="a:b", workflow_id="wf", step="s", status="done", result={"x": 1}))
            reopened = JsonFileCheckpointStore(path)
            self.assertEqual(reopened.get("a:b").result, {"x": 1})
            self.assertEqual(len(reopened.list("wf")), 1)
            reopened.delete("a:b")
            self.assertIsNone(JsonFileCheckpointStore(path).get("a:b"))
            self.assertEqual(list(root.glob("*.tmp")), [])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_missing_file_and_corrupt_json(self) -> None:
        root = ROOT / f".runtime-tmp-{uuid.uuid4().hex[:8]}"
        root.mkdir()
        try:
            store = JsonFileCheckpointStore(root / "none.json")
            self.assertEqual(store.list(), [])
            (root / "bad.json").write_text("{not json", encoding="utf-8")
            self.assertIsNone(JsonFileCheckpointStore(root / "bad.json").get("x"))
        finally:
            shutil.rmtree(root, ignore_errors=True)


class BackgroundTextTest(unittest.TestCase):
    def test_truncate_output(self) -> None:
        self.assertEqual(bg.truncate_output(""), "")
        self.assertEqual(bg.truncate_output("a\r\nb\n\nc"), "a\nb\nc")
        short = "\n".join(str(i) for i in range(30))
        self.assertEqual(bg.truncate_output(short), short)
        long = "\n".join(f"l{i}" for i in range(31))
        result = bg.truncate_output(long).split("\n")
        self.assertEqual(result[:10], [f"l{i}" for i in range(10)])
        self.assertEqual(result[10], "... (中间省略) ...")
        self.assertEqual(result[-20], "l11")
        self.assertEqual(result[-1], "l30")

    def test_task_notification_is_byte_exact(self) -> None:
        output = "\n".join(f"line{i}" for i in range(20))
        text = bg.task_notification("bg_1_0001", "run_9", "make all", output)
        expected = (
            "<task_notification>\n"
            "  <task_id>bg_1_0001</task_id>\n"
            "  <run_id>run_9</run_id>\n"
            "  <status>completed</status>\n"
            "  <command>make all</command>\n"
            "  <summary>line0\nline1\nline2\n... (中间省略) ...\nline10\nline11\nline12\n"
            "line13\nline14\nline15\nline16\nline17\nline18\nline19</summary>\n"
            "</task_notification>"
        )
        self.assertEqual(text, expected)

    def test_slow_operation_table(self) -> None:
        self.assertFalse(bg.is_slow_operation("read_file", {"command": "make"}))
        self.assertFalse(bg.is_slow_operation("bash", {"command": "ls -la"}))
        for command in ("pip install x", "make test", "docker build .", "pytest -q", "curl http://x"):
            self.assertTrue(bg.is_slow_operation("bash", {"command": command}), command)
        self.assertTrue(bg.should_run_background("bash", {"command": "ls", "run_in_background": True}))
        self.assertFalse(bg.should_run_background("bash", {"command": "ls"}))

    def test_list_lines(self) -> None:
        task = {
            "background_id": "bg_1_0001",
            "status": "failed",
            "run_id": "run_1",
            "command": "c" * 200,
            "error": "boom",
        }
        lines = bg.format_task_lines(task, output="")
        self.assertEqual(lines[0], "[bg_1_0001] status=failed run_id=run_1")
        self.assertEqual(lines[1], "  command: " + "c" * 120)
        self.assertEqual(lines[2], "  error: boom")
        self.assertEqual(lines[3], "  output: (none yet)")
        self.assertEqual(bg.new_task_id(7, timestamp=100.9), "bg_100_0007")


if __name__ == "__main__":
    unittest.main()
