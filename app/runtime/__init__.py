"""P4 持久化工作流抽象（Phase 4）。

legacy 的"后台任务/中断恢复"是线程 + 模块级字典 + 手工落库（`agent/orchestration/
background.py`）。本包把其中**可测的语义**抽成框架无关的接口：

- `Workflow`/`Step` 声明式描述；
- `CheckpointStore` 协议（内存 / JSON 文件两种实现，之后 DBOS 的 store 直接实现同一协议）；
- `WorkflowContext.run_step()` 先查检查点再执行，**重放不重复执行**（幂等键）；
- 进程崩溃后 `recover_interrupted()` 把遗留的 running 步骤标成 failed（对齐 legacy 的
  `recover_interrupted_background_tasks`）。

换 DBOS Task/Step 时替换的是 store 与 runner 的接线，`run_step` 的幂等语义与事件名不变。
"""
