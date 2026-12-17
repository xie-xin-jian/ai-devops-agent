"""崩溃恢复演练子进程：run 模式在第二个 step 中 os._exit，recover 模式恢复。

用法：
    python tests/helpers/dbos_recovery_worker.py run   <db> <log> <wf_id>
    python tests/helpers/dbos_recovery_worker.py recover <db> <log> <wf_id>

两个进程共用同一 SQLite 系统库与 workflow_id；recover 进程恢复 PENDING 工作流，
已完成的 first 步骤从系统库重放（不再写日志），未完成的 second 步骤重新执行。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.runtime.dbos_adapter import DbosRuntime  # noqa: E402
from app.runtime.store import InMemoryCheckpointStore  # noqa: E402
from app.runtime.workflow import Step, Workflow  # noqa: E402


def make_workflow(wf_id: str, log_path: str, crash: bool) -> Workflow:
    def first(ctx):
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write("first\n")
        return {"value": 1}

    def second(ctx):
        if crash:
            # 模拟进程被误杀：DBOS 系统库里 first 已完成、second 未完成
            os._exit(137)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write("second\n")
        return "done"

    return Workflow(
        id=wf_id,
        steps=(Step("first", first), Step("second", second)),
    )


def main(argv: list[str]) -> int:
    mode, db, log_path, wf_id = argv[1], argv[2], argv[3], argv[4]
    runtime = DbosRuntime(
        name="recovery-worker",
        system_database_url=f"sqlite:///{db}",
    )
    store = InMemoryCheckpointStore()
    if mode == "recover":
        # 必须在 launch 前登记 workflow 定义：launch() 会自动恢复遗留 PENDING 工作流
        workflow = make_workflow(wf_id, log_path, crash=False)
        runtime.register_workflow(workflow, store, token=wf_id)
    runtime.launch()
    if mode == "run":
        workflow = make_workflow(wf_id, log_path, crash=True)
        runtime.run_workflow(workflow, store, workflow_id=wf_id)
        # 不应到达：second step 已 os._exit
        return 2
    if mode == "recover":
        runtime.wait_workflow(wf_id, timeout=120.0)
        runtime.destroy()
        return 0
    return 4


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
