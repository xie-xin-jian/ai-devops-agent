"""P4 后台任务语义：纯函数移植（不含线程/数据库接线）。

legacy `agent/orchestration/background.py` 里真正决定"用户体验"的是这几段文本与判定：
慢命令判定、输出截断、完成通知 XML、任务列表格式。逐字移植它们，线程与落库部分
留给 DBOS 适配层（Step 1）。
"""

from __future__ import annotations

import time

SLOW_KEYWORDS = (
    "install",
    "build",
    "test",
    "deploy",
    "compile",
    "docker build",
    "pip install",
    "npm install",
    "cargo build",
    "pytest",
    "make",
    "curl",
    "wget",
    "download",
    "scp",
    "rsync",
)


def new_task_id(counter: int, *, timestamp: float | None = None) -> str:
    """legacy 的编号格式：`bg_{int(time.time())}_{counter:04d}`。"""

    return f"bg_{int(timestamp if timestamp is not None else time.time())}_{counter:04d}"


def truncate_output(output: str, head: int = 10, tail: int = 20) -> str:
    if not output:
        return ""
    output = output.replace("\r", "\n")
    lines = [line for line in output.split("\n") if line.strip()]
    if len(lines) <= head + tail:
        return "\n".join(lines)
    return "\n".join(lines[:head] + ["... (中间省略) ..."] + lines[-tail:])


def is_slow_operation(tool_name: str, tool_input: dict) -> bool:
    if tool_name != "bash":
        return False
    command = str(tool_input.get("command", "")).lower()
    return any(keyword in command for keyword in SLOW_KEYWORDS)


def should_run_background(tool_name: str, tool_input: dict) -> bool:
    if tool_name != "bash":
        return False
    return bool(tool_input.get("run_in_background")) or is_slow_operation(tool_name, tool_input)


def task_notification(
    task_id: str,
    run_id: str,
    command: str,
    output: str,
    *,
    status: str = "completed",
) -> str:
    summary = truncate_output(output, head=3, tail=10)
    return (
        f"<task_notification>\n"
        f"  <task_id>{task_id}</task_id>\n"
        f"  <run_id>{run_id}</run_id>\n"
        f"  <status>{status}</status>\n"
        f"  <command>{command}</command>\n"
        f"  <summary>{summary}</summary>\n"
        f"</task_notification>"
    )


def format_task_lines(
    task: dict,
    *,
    output: str = "",
    full: bool = False,
) -> list[str]:
    """单条任务在 `list_background_tasks()` 里的行块（legacy 逐字）。"""

    status = task.get("status", "unknown")
    value = output or task.get("output", "")
    if not full:
        value = truncate_output(value, head=10, tail=20)
    command = str(task.get("command", ""))[:120]
    lines = [f"[{task.get('background_id', '')}] status={status} run_id={task.get('run_id', '')}"]
    lines.append(f"  command: {command}")
    if task.get("error") or task.get("interruption_reason"):
        lines.append("  error: " + str(task.get("error") or task.get("interruption_reason")))
    if value:
        lines.append(f"  output:\n{value}")
    else:
        lines.append("  output: (none yet)")
    return lines


__all__ = [
    "SLOW_KEYWORDS",
    "format_task_lines",
    "is_slow_operation",
    "new_task_id",
    "should_run_background",
    "task_notification",
    "truncate_output",
]
