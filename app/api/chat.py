"""P2 3b：框架版聊天路由 —— SSE 帧 + 模型历史 + 审批续跑。

与 legacy ``POST /api/chat/stream`` 对齐的对外契约：

* 帧格式：``id: N`` / ``retry: 3000`` / ``data: {legacy 事件 json}``（见 ``app/api/sse``）。
  事件类型沿用 legacy：``text_delta`` / ``thinking`` / ``tool_use`` / ``tool_result`` /
  ``pending_action`` / ``done`` / ``error`` / ``cancelled``。
* 响应头：``Cache-Control: no-cache``、``Connection: keep-alive``、
  ``X-Accel-Buffering: no``、``session-id: <id>``（另有 ``run-id`` 便于排查）。
* 断线续传：同一 session 的活动/最近 run 在后台继续跑，重连时带
  ``Last-Event-ID: N``（或 ``?last_event_id=N``）且不带新消息，服务端补发
  ``id > N`` 的历史帧，再等待后续帧。
* 审批：带 ``approvals: {tool_call_id: true|false}`` 时，用上一轮保存的
  ``DeferredToolRequests`` + 历史恢复 run；``DeferredToolResults`` 由
  ``ToolApproved`` / ``ToolDenied`` 组成（与 P3 ``ApprovalBridge`` 同口径）。
* 历史先发后流：每个 run 完成后把 ``result.all_messages()`` 写入会话存储，下一轮
  作为 ``message_history`` 传给 Agent；带 ``Last-Event-ID`` 重连时先补发再续流。

这一层不依赖 legacy 的 ``api/main.py``，可以独立挂到 ``create_app()``；模型/执行器
通过 ``agent_provider`` 注入（测试用 ``FunctionModel``）。
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Sequence

from fastapi import APIRouter, Header, Query
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.core.agent_stream import iter_agent_events
from app.core.chat_runs import (
    ChatRun,
    ChatRunManager,
    ChatTurnResult,
    RunConflict,
)
from app.core.conversation import (
    ConversationState,
    ConversationStore,
    InMemoryConversationStore,
    new_session_id,
)
from app.core.usage import RunUsageLedger
from app.core.stream import parse_last_event_id as parse_stream_last_event_id

__all__ = [
    "ChatRequest",
    "create_chat_router",
]

STREAM_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


class ChatRequest(BaseModel):
    message: str | None = None
    session_id: str | None = None
    approvals: dict[str, bool] | None = None
    deny_message: str | None = None
    target_id: str | None = None


def _error(status: int, message: str, **extra: Any) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": message, **extra})


def _header_last_event_id(raw: str | None) -> int | None:
    if raw is None:
        return None
    return parse_stream_last_event_id({"Last-Event-ID": raw})


def create_chat_router(
    agent_provider: Any,
    *,
    store: ConversationStore | None = None,
    runs: ChatRunManager | None = None,
    deps_factory: Callable[[ConversationState, str], Any] | None = None,
    executor_factory: Callable[[str], Any] | None = None,
    usage_ledger_factory: Callable[[], RunUsageLedger] | None = None,
    tool_backend: str | None = None,
    new_backend_factory: Callable[[str], Any] | None = None,
    recovery_state_factory: Callable[[], Any] | None = None,
    fallback_model: Any = None,
) -> APIRouter:
    """构造聊天路由。

    ``agent_provider`` 可以是 ``Agent`` 实例，或每次 run 调用一次并返回 Agent 的
    工厂（便于按配置重建）。审批续跑时 Agent 必须已用 ``registry.pydantic_toolset``
    装配（工具层负责把未批准的调用转成 ``ApprovalRequired``）。
    """

    conversation_store: ConversationStore = store or InMemoryConversationStore()
    run_manager: ChatRunManager = runs or ChatRunManager()
    ledger_factory = usage_ledger_factory or RunUsageLedger
    router = APIRouter()

    def _resolve_agent() -> Any:
        return agent_provider() if callable(agent_provider) else agent_provider

    def _executor_for(session_id: str) -> Any:
        """按 ``TOOL_BACKEND`` 选择执行器（docs/15 §5 灰度开关）。

        ``legacy``：沿用 ``executor_factory``（行为与 2b 前完全一致）；
        ``new``：``new_backend_factory(session_id)`` 返回的新执行壳；
        ``both``：主路径 new + 对照 legacy，只读工具双跑、写工具只跑 new。
        """
        legacy = executor_factory(session_id) if executor_factory is not None else None
        if tool_backend is not None:
            backend = str(tool_backend).strip().lower()
        else:
            from app.tools.legacy_backend import tool_backend_from_env

            backend = tool_backend_from_env()
        if backend == "legacy":
            return legacy
        if new_backend_factory is None:
            raise RuntimeError(
                f"TOOL_BACKEND={backend} requires new_backend_factory"
            )
        new = new_backend_factory(session_id)
        if backend == "new":
            return new
        if backend != "both":
            raise ValueError(f"invalid TOOL_BACKEND={backend!r}")
        if legacy is None:
            raise RuntimeError(
                "TOOL_BACKEND=both requires executor_factory (legacy path)"
            )
        from app.tools.bindings import load as load_bindings
        from app.tools.legacy_backend import DualToolBackend

        bindings = load_bindings()

        def _skip_secondary(tool_name: str, _payload: Any) -> bool:
            binding = bindings.get(tool_name)
            return binding is None or not binding.read_only

        return DualToolBackend(
            new, legacy, mutating=_skip_secondary
        )

    async def _producer(
        run: ChatRun,
        *,
        prompt: str | None,
        history: list[Any],
        deferred: Any,
        target_id: str,
    ) -> ChatTurnResult:
        agent = _resolve_agent()
        state = await conversation_store.get(run.session_id)
        deps = (
            deps_factory(state, run.session_id)
            if deps_factory is not None
            else _default_deps(
                state,
                run.session_id,
                executor=_executor_for(run.session_id),
            )
        )
        ledger = ledger_factory()
        sink: list[Any] = []
        last_error: str | None = None
        last_text = ""
        kwargs: dict[str, Any] = {
            "deps": deps,
            "usage": ledger,
            "message_history": list(history) if history else None,
            "result_sink": sink,
        }
        if deferred is not None:
            kwargs["deferred_tool_results"] = deferred
        if recovery_state_factory is not None:
            kwargs["recovery_state"] = recovery_state_factory()
        if fallback_model is not None:
            kwargs["fallback_model"] = fallback_model
        async for event in iter_agent_events(agent, prompt, **kwargs):
            await run.publish(event)
            event_type = event.get("type")
            if event_type == "done":
                last_text = str(event.get("text", ""))
            elif event_type == "error":
                last_error = str(event.get("message", ""))
        if sink:
            result = sink[-1]
            messages = list(result.all_messages())
            output = result.output
            if isinstance(output, str):
                last_text = output
            deferred_out = None
            if hasattr(output, "approvals") or hasattr(output, "calls"):
                deferred_out = output
            return ChatTurnResult(
                messages=messages,
                deferred=deferred_out,
                output_text=last_text,
                usage=ledger.summary(),
                error=last_error,
            )
        return ChatTurnResult(
            messages=list(history),
            output_text=last_text,
            usage=ledger.summary(),
            error=last_error,
        )

    async def _on_finish(run: ChatRun, result: ChatTurnResult) -> None:
        if result.error and not result.messages:
            return
        state = await conversation_store.get(run.session_id)
        if result.messages:
            state.messages = list(result.messages)
        state.pending = result.deferred
        if result.usage:
            state.usage = dict(result.usage)
        await conversation_store.save(state)

    def _stream(run: ChatRun, session_id: str, last_event_id: int | None) -> StreamingResponse:
        headers = dict(STREAM_HEADERS)
        headers["session-id"] = session_id
        headers["run-id"] = run.run_id
        return StreamingResponse(
            run.subscribe(last_event_id),
            media_type="text/event-stream",
            headers=headers,
        )

    @router.post("/api/chat/stream")
    async def chat_stream(
        request: ChatRequest,
        last_event_id_header: str | None = Header(default=None, alias="Last-Event-ID"),
        last_event_id_query: int | None = Query(default=None, alias="last_event_id"),
    ) -> Any:
        header_id = _header_last_event_id(last_event_id_header)
        last_event_id = header_id if header_id is not None else last_event_id_query
        session_id = request.session_id or new_session_id()
        state = await conversation_store.get(session_id)

        # 重连：不带新消息/审批，只带 Last-Event-ID -> 订阅已存在（可能仍在跑）的 run。
        if request.message is None and request.approvals is None:
            if last_event_id is None:
                return _error(400, "message or approvals or Last-Event-ID is required")
            run = run_manager.latest_for(session_id)
            if run is None:
                return _error(404, "no run to resume", session_id=session_id)
            return _stream(run, session_id, last_event_id)

        if request.approvals is not None:
            if state.pending is None:
                return _error(400, "no pending approvals for this session")
            pending_ids = [str(c.tool_call_id) for c in getattr(state.pending, "approvals", ())]
            missing = [cid for cid in pending_ids if cid not in request.approvals]
            unknown = [cid for cid in request.approvals if cid not in pending_ids]
            if missing or unknown:
                return _error(
                    400,
                    "approvals do not match pending tool calls",
                    missing=missing,
                    unknown=unknown,
                )
            from pydantic_ai import DeferredToolResults
            from pydantic_ai.tools import ToolDenied

            denied_text = request.deny_message or "The tool call was denied."
            approvals: dict[str, Any] = {}
            for cid in pending_ids:
                if request.approvals[cid]:
                    approvals[cid] = True
                else:
                    approvals[cid] = ToolDenied(message=denied_text)
            deferred_input: Any = DeferredToolResults(approvals=approvals)
            prompt: str | None = None
        else:
            prompt = (request.message or "").strip()
            if not prompt:
                return _error(400, "message is empty")
            deferred_input = None

        if request.target_id is not None:
            state.target_id = request.target_id
            await conversation_store.save(state)
        history = list(state.messages)

        try:
            run = await run_manager.start(
                session_id,
                lambda run: _producer(
                    run,
                    prompt=prompt,
                    history=history,
                    deferred=deferred_input,
                    target_id=state.target_id,
                ),
                on_finish=_on_finish,
            )
        except RunConflict as exc:
            return _error(
                409,
                str(exc),
                session_id=session_id,
                active_run_id=exc.run_id,
            )
        return _stream(run, session_id, last_event_id)

    @router.post("/api/chat/reset")
    async def chat_reset(request: ChatRequest) -> Any:
        session_id = request.session_id
        if not session_id:
            return _error(400, "session_id is required")
        await run_manager.forget(session_id)
        state = await conversation_store.reset(session_id)
        return {"session_id": state.session_id, "reset": True}

    @router.get("/api/chat/state")
    async def chat_state(session_id: str = Query(...)) -> Any:
        state = await conversation_store.get(session_id)
        run = run_manager.latest_for(session_id)
        return {
            "session_id": session_id,
            "messages": len(state.messages),
            "pending": state.pending is not None,
            "target_id": state.target_id,
            "version": state.version,
            "latest_run_id": run.run_id if run else None,
            "run_done": run.done if run else None,
            "last_event_id": run.last_event_id if run else None,
        }

    return router


def _default_deps(
    state: ConversationState, session_id: str, *, executor: Any = None
) -> Any:
    from app.tools.run_context import RunContext

    return RunContext(
        run_id=session_id,
        executor=executor,
        metadata={"target_id": state.target_id},
    )
