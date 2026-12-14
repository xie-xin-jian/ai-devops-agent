"""工作流/步骤声明与幂等键。

幂等键是"重放不重复执行"的唯一依据：同一 workflow + 同名 step 默认同一个键；
需要按输入区分时（例如同一 workflow 对多个对象执行）显式传 `idempotency_key`。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable


def idempotency_key(workflow_id: str, step_name: str, salt: str = "") -> str:
    """确定性幂等键；salt 非空时参与摘要（用于同一 workflow 的多实例）。"""

    raw = f"{workflow_id}\x00{step_name}\x00{salt}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def fingerprint(payload: Any) -> str:
    """输入指纹：给"同键不同输入"的检测与日志用（不参与键计算）。"""

    try:
        text = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=repr)
    except (TypeError, ValueError):
        text = repr(payload)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class Step:
    """一个可检查点的步骤。`fn` 接收 WorkflowContext，返回值需可 JSON 序列化。"""

    name: str
    fn: Callable[["WorkflowContext"], Any] = field(compare=False, repr=False)
    idempotency_key: str = ""
    retries: int = 0
    metadata: dict = field(default_factory=dict, compare=False)

    def key_for(self, workflow_id: str) -> str:
        return self.idempotency_key or idempotency_key(workflow_id, self.name)


@dataclass(frozen=True)
class Workflow:
    id: str
    steps: tuple[Step, ...]
    version: str = "1"

    def __post_init__(self) -> None:
        names = [step.name for step in self.steps]
        if len(names) != len(set(names)):
            raise ValueError(f"workflow {self.id!r} has duplicate step names")
        if not self.id:
            raise ValueError("workflow id must not be empty")


__all__ = ["Step", "Workflow", "fingerprint", "idempotency_key"]
