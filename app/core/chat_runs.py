"""P2 3b：后台运行 + 断线续传（历史先发后流）。

SSE 的一个连接可能在中途断开，而 Agent 的 run 不应该因此重跑（模型调用和工具
副作用都不能重复）。本模块把一次 run 与 HTTP 连接解耦：

* ``ChatRun`` 持有 ``StreamFramer``（id 从 0 递增）和帧日志；producer 协程持续把
  事件 publish 进帧日志并唤醒订阅者；
* ``ChatRun.subscribe(last_event_id)`` 先补发 ``id > last_event_id`` 的历史帧，再
  等待后续新帧直到 run 结束 —— 这就是“历史先发后流”；
* ``ChatRunManager`` 保证同一 session 同时只有一次活动 run（冲突抛 ``RunConflict``），
  并保留最近若干次 run 供重连重放。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable

from app.core.stream import StreamFramer, format_frame

__all__ = [
    "ChatRun",
    "ChatRunManager",
    "ChatTurnResult",
    "RunConflict",
    "new_run_id",
]


def new_run_id() -> str:
    return uuid.uuid4().hex


@dataclass
class ChatTurnResult:
    """一次 run 的最终产物（历史写回 + 待审批请求）。"""

    messages: list[Any] = field(default_factory=list)
    deferred: Any = None
    output_text: str = ""
    usage: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    cancelled: bool = False


class ChatRun:
    def __init__(
        self,
        run_id: str,
        session_id: str,
        *,
        kind: str = "chat",
        start_id: int = 0,
        maxlen: int = 256,
    ) -> None:
        self.run_id = run_id
        self.session_id = session_id
        self.kind = kind
        self.framer = StreamFramer(start_id=start_id, maxlen=maxlen)
        self.maxlen = maxlen
        self._frames: deque[tuple[int, str]] = deque()
        self._cond = asyncio.Condition()
        self.done = False
        self.final: ChatTurnResult | None = None
        self.task: asyncio.Task | None = None
        self.created_at = time.time()
        self._finished = asyncio.Event()

    # ---- producer 侧 ---------------------------------------------------
    async def publish(self, event: dict) -> int:
        event_type = str(event.get("type", "message"))
        stream_event = self.framer.emit(event_type, event)
        frame = format_frame(stream_event)
        async with self._cond:
            self._frames.append((stream_event.id, frame))
            while len(self._frames) > self.maxlen:
                self._frames.popleft()
            self._cond.notify_all()
        return int(stream_event.id)

    async def finish(self, result: ChatTurnResult) -> None:
        async with self._cond:
            self.done = True
            self.final = result
            self._cond.notify_all()
            self._finished.set()

    async def wait_done(self) -> None:
        await self._finished.wait()

    @property
    def last_event_id(self) -> int | None:
        return self._frames[-1][0] if self._frames else None

    @property
    def oldest_event_id(self) -> int | None:
        return self._frames[0][0] if self._frames else None

    def events_since(self, last_event_id: int | None) -> list[str]:
        if last_event_id is None:
            return [frame for _, frame in self._frames]
        return [frame for eid, frame in self._frames if eid > last_event_id]

    # ---- consumer 侧 ---------------------------------------------------
    async def subscribe(
        self,
        last_event_id: int | None = None,
        *,
        keepalive: float | None = None,
    ) -> AsyncIterator[str]:
        """先补发历史帧，再流式等待新帧，直到 run 结束。

        ``keepalive`` 为秒数时，空闲期间会 yield SSE 注释行 ``": ping\\n\\n"``
        （不分配事件 id，不影响 Last-Event-ID）。
        """
        cursor = -1 if last_event_id is None else int(last_event_id)
        while True:
            async with self._cond:
                while not self.done and not any(
                    eid > cursor for eid, _ in self._frames
                ):
                    if keepalive is None:
                        await self._cond.wait()
                    else:
                        try:
                            await asyncio.wait_for(self._cond.wait(), timeout=keepalive)
                        except asyncio.TimeoutError:
                            break
                batch = [(eid, f) for eid, f in self._frames if eid > cursor]
                done = self.done
            if batch:
                cursor = batch[-1][0]
                for _, frame in batch:
                    yield frame
                continue
            if done:
                return
            if keepalive is not None:
                yield ": ping\n\n"


class RunConflict(RuntimeError):
    """同一 session 已有活动 run。"""

    def __init__(self, session_id: str, run_id: str) -> None:
        self.session_id = session_id
        self.run_id = run_id
        super().__init__(f"session {session_id} already has an active run {run_id}")


Producer = Callable[[ChatRun], Awaitable[ChatTurnResult]]
FinishHook = Callable[[ChatRun, ChatTurnResult], Awaitable[None]]


class ChatRunManager:
    def __init__(
        self,
        *,
        maxlen: int = 256,
        history_limit: int = 8,
        start_id: int = 0,
    ) -> None:
        self.maxlen = int(maxlen)
        self.history_limit = int(history_limit)
        self.start_id = int(start_id)
        self._runs: dict[str, ChatRun] = {}
        self._latest: dict[str, deque[ChatRun]] = {}
        self._active: dict[str, str] = {}
        self._lock = asyncio.Lock()

    def get(self, run_id: str) -> ChatRun | None:
        return self._runs.get(run_id)

    def latest_for(self, session_id: str, *, kind: str | None = None) -> ChatRun | None:
        runs = self._latest.get(session_id)
        if not runs:
            return None
        for run in reversed(runs):
            if kind is None or run.kind == kind:
                return run
        return None

    def active_run(self, session_id: str) -> ChatRun | None:
        run_id = self._active.get(session_id)
        return self._runs.get(run_id) if run_id else None

    async def start(
        self,
        session_id: str,
        producer: Producer,
        *,
        on_finish: FinishHook | None = None,
        kind: str = "chat",
        run_id: str | None = None,
    ) -> ChatRun:
        async with self._lock:
            active = self._active.get(session_id)
            if active and active in self._runs and not self._runs[active].done:
                raise RunConflict(session_id, active)
            run = ChatRun(
                run_id or new_run_id(),
                session_id,
                kind=kind,
                start_id=self.start_id,
                maxlen=self.maxlen,
            )
            self._active[session_id] = run.run_id
            self._runs[run.run_id] = run
            history = self._latest.setdefault(session_id, deque())
            history.append(run)
            while len(history) > self.history_limit:
                evicted = history.popleft()
                self._runs.pop(evicted.run_id, None)
        run.task = asyncio.create_task(
            self._drive(run, producer, on_finish), name=f"chat-run-{run.run_id}"
        )
        # 兜底：task 在进入 _drive 之前就被取消（例如 create_task 后立刻 cancel）
        # 时，协程体不会执行，_drive 的 except 分支也跑不到，这里补上收口。
        run.task.add_done_callback(lambda task: self._on_task_done(run, task))
        return run

    def _on_task_done(self, run: ChatRun, task: asyncio.Task) -> None:
        if run.done:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # pragma: no cover - 事件循环已关闭
            return
        loop.create_task(self._finalize_interrupted(run, task))

    async def _finalize_interrupted(self, run: ChatRun, task: asyncio.Task) -> None:
        if run.done:
            return
        if task.cancelled():
            result = ChatTurnResult(error="cancelled", cancelled=True)
            await run.publish({"type": "cancelled", "text": "已取消"})
        else:
            exc = task.exception()
            message = str(exc) if exc is not None else "run aborted"
            result = ChatTurnResult(error=message)
            await run.publish({"type": "error", "message": message})
        await run.finish(result)
        async with self._lock:
            if self._active.get(run.session_id) == run.run_id:
                self._active.pop(run.session_id, None)

    async def _drive(
        self,
        run: ChatRun,
        producer: Producer,
        on_finish: FinishHook | None,
    ) -> None:
        result: ChatTurnResult
        try:
            result = await producer(run)
        except asyncio.CancelledError:
            result = ChatTurnResult(error="cancelled", cancelled=True)
            await run.publish({"type": "cancelled", "text": "已取消"})
        except Exception as exc:  # noqa: BLE001 - 运行异常必须以 error 事件收口
            result = ChatTurnResult(error=str(exc))
            await run.publish({"type": "error", "message": str(exc)})
        try:
            if on_finish is not None:
                await on_finish(run, result)
        except Exception as exc:  # noqa: BLE001 - 收尾失败不能卡死订阅者
            result = ChatTurnResult(error=f"finish failed: {exc}", messages=result.messages)
            await run.publish({"type": "error", "message": str(exc)})
        finally:
            await run.finish(result)
            async with self._lock:
                if self._active.get(run.session_id) == run.run_id:
                    self._active.pop(run.session_id, None)

    async def cancel(self, session_id: str) -> bool:
        run = self.active_run(session_id)
        if run is None or run.task is None or run.done:
            return False
        run.task.cancel()
        try:
            await run.task
        except asyncio.CancelledError:
            pass
        # 启动前被取消的任务由 _on_task_done 兜底收口；等它完成或 run 自行结束。
        if not run.done:
            await run.wait_done()
        return True

    async def forget(self, session_id: str) -> None:
        """取消活动 run 并丢弃该 session 的帧日志（会话重置时用）。"""
        await self.cancel(session_id)
        async with self._lock:
            self._active.pop(session_id, None)
            for run in self._latest.pop(session_id, ()):
                self._runs.pop(run.run_id, None)
