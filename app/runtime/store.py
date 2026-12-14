"""检查点存储：协议 + 内存实现 + JSON 文件实现。

`CheckpointStore` 是给 DBOS（Postgres 表）预留的缝：换存储只实现这 4 个方法，
`durable.run_step()` 的语义不变。
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUSES = {STATUS_RUNNING, STATUS_DONE, STATUS_FAILED}


@dataclass
class Checkpoint:
    key: str
    workflow_id: str
    step: str
    status: str
    attempts: int = 0
    result: Any = None
    error: str = ""
    started_at: float = 0.0
    updated_at: float = 0.0
    metadata: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise ValueError(f"unknown checkpoint status: {self.status!r}")

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "workflow_id": self.workflow_id,
            "step": self.step,
            "status": self.status,
            "attempts": self.attempts,
            "result": self.result,
            "error": self.error,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Checkpoint":
        return cls(
            key=str(data.get("key") or ""),
            workflow_id=str(data.get("workflow_id") or ""),
            step=str(data.get("step") or ""),
            status=str(data.get("status") or STATUS_RUNNING),
            attempts=int(data.get("attempts") or 0),
            result=data.get("result"),
            error=str(data.get("error") or ""),
            started_at=float(data.get("started_at") or 0.0),
            updated_at=float(data.get("updated_at") or 0.0),
            metadata=dict(data.get("metadata") or {}),
        )


class CheckpointStore(Protocol):
    def get(self, key: str) -> Checkpoint | None: ...

    def put(self, checkpoint: Checkpoint) -> None: ...

    def list(self, workflow_id: str = "") -> list[Checkpoint]: ...

    def delete(self, key: str) -> None: ...


class InMemoryCheckpointStore:
    def __init__(self) -> None:
        self._items: dict[str, Checkpoint] = {}

    def get(self, key: str) -> Checkpoint | None:
        return self._items.get(key)

    def put(self, checkpoint: Checkpoint) -> None:
        checkpoint.updated_at = checkpoint.updated_at or checkpoint.started_at
        self._items[checkpoint.key] = checkpoint

    def list(self, workflow_id: str = "") -> list[Checkpoint]:
        items = [
            item
            for item in self._items.values()
            if not workflow_id or item.workflow_id == workflow_id
        ]
        return sorted(items, key=lambda item: (item.workflow_id, item.step))

    def delete(self, key: str) -> None:
        self._items.pop(key, None)


class JsonFileCheckpointStore:
    """单文件 JSON 存储：Windows 文件名不能带 ':'，所以不以键做文件名。

    每次写入 tmp + `os.replace` 原子替换，崩溃时要么旧内容、要么新内容。
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> dict[str, dict]:
        if not self.path.is_file():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def _save(self, data: dict[str, dict]) -> None:
        fd, tmp_name = tempfile.mkstemp(
            prefix=self.path.name + ".",
            suffix=".tmp",
            dir=str(self.path.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2, default=repr)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    def get(self, key: str) -> Checkpoint | None:
        raw = self._load().get(key)
        return Checkpoint.from_dict(raw) if isinstance(raw, dict) else None

    def put(self, checkpoint: Checkpoint) -> None:
        data = self._load()
        data[checkpoint.key] = checkpoint.to_dict()
        self._save(data)

    def list(self, workflow_id: str = "") -> list[Checkpoint]:
        items = [
            Checkpoint.from_dict(raw)
            for raw in self._load().values()
            if isinstance(raw, dict)
        ]
        if workflow_id:
            items = [item for item in items if item.workflow_id == workflow_id]
        return sorted(items, key=lambda item: (item.workflow_id, item.step))

    def delete(self, key: str) -> None:
        data = self._load()
        if key in data:
            del data[key]
            self._save(data)


__all__ = [
    "STATUS_DONE",
    "STATUS_FAILED",
    "STATUS_RUNNING",
    "Checkpoint",
    "CheckpointStore",
    "InMemoryCheckpointStore",
    "JsonFileCheckpointStore",
]
