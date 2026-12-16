"""跨轮上下文整理（压缩）与进程重启后的中断恢复。"""

from __future__ import annotations

import asyncio
from contextlib import aclosing
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from hastings.server.provider_runtime import ModelSnapshot
from hastings.workspace.chat.stream import repair_interrupted_stream
from hastings.workspace.chat.turn_helpers import _append_event, _keep_recent_tokens
from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.ops.model_activity import RecordedProvider
from hastings.workspace.ops.operations import new_operation_id
from tau_agent.messages import UserMessage, message_text
from tau_agent.provider import CancellationToken
from tau_agent.provider_events import (
    AssistantDoneEvent,
    AssistantErrorEvent,
    TextDeltaEvent,
)

if TYPE_CHECKING:
    from hastings.workspace.chat.service import TurnService
    from hastings.workspace.context.compaction import CompactionRecord


async def compact(
    service: TurnService, conversation_id: str, *, reason: str = "manual"
) -> CompactionRecord | None:
    from hastings.workspace.context.compaction import CompactionRecord
    from hastings.workspace.context.compaction_ops import CompactionRunner

    runner = service.compactions or CompactionRunner(service)
    operation = await runner.submit(conversation_id, new_operation_id(), reason=reason)
    task = runner._tasks.get(operation.operation_id)
    if task is not None:
        await task
    stored = runner.get(conversation_id, operation.operation_id)
    if stored.error:
        error = stored.error
        raise WorkspaceError(
            code=error["code"], where=error["where"], why=error["why"], fix=error["fix"]
        )
    return CompactionRecord.from_dict(stored.record)


async def compact_locked(
    service: TurnService,
    conversation_id: str,
    *,
    reason: str,
    snapshot: ModelSnapshot | None,
    events: tuple[dict[str, Any], ...] | None = None,
    signal: CancellationToken | None = None,
    instruction: str = "",
    operation_id: str = "",
) -> CompactionRecord | None:
    """调用方持有作品执行锁；可使用当前轮次冻结的模型与历史。

    ``instruction`` 是作者在压缩过程中补充的要求（继续或插话带来）。它进入摘要
    提示，与实际执行的这次整理一起生效；只记在操作日志里而不传给模型没有意义。

    ``operation_id`` 写进本次整理产生的事件，统一操作接口据此把事件归到这次压缩。
    """
    from hastings.workspace.context.compaction import (
        PROMPT_VERSION,
        active_compaction,
        build_candidate,
        plan_compaction,
        source_digest,
        validate_candidate,
    )
    from hastings.workspace.context.summary import summarize_history

    service.store.get(conversation_id)
    events = events if events is not None else tuple(service.store.events(conversation_id))
    snapshot = snapshot or service.provider_factory()
    limits = snapshot.limits
    input_limit = limits.input_limit() if limits is not None else None
    plan = plan_compaction(events, keep_recent_tokens=_keep_recent_tokens(input_limit))
    if plan is None:
        return None
    previous = active_compaction(events)
    if previous is not None and plan.covered_through_seq <= previous.covered_through_seq:
        # 没有新的可整理内容：再压一次只会写出一条覆盖范围相同的重复记录，
        # 还要白白付一次摘要调用的钱。
        return None

    async def generate(system: str, prompt: str) -> str:
        try:
            return await service._summarize(
                snapshot,
                conversation_id,
                system,
                prompt,
                signal=signal,
                operation_id=operation_id,
            )
        except WorkspaceError:
            raise
        except Exception as exc:
            raise WorkspaceError(
                code="COMPACTION_FAILED",
                where="conversation.compaction",
                why=f"摘要请求失败：{type(exc).__name__}",
                fix="保留当前上下文，稍后重新压缩",
            ) from exc

    parsed = await summarize_history(
        snapshot, events, plan, previous, generate, instruction=instruction
    )
    allowed = frozenset(plan.covered_turns)

    # 串上一条记录：多次整理要能回溯到最早的来源。
    candidate = build_candidate(
        plan=plan,
        parsed=parsed,
        model=f"{snapshot.connection_id}:{snapshot.model}",
        digest=source_digest(events, through_seq=plan.covered_through_seq),
        previous_id=previous.compaction_id if previous is not None else "",
        reason=reason,
        prompt_version=PROMPT_VERSION,
        request_operation_id=operation_id,
        created_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )
    validate_candidate(candidate, allowed_sources=allowed, input_limit=input_limit)
    if signal is not None and signal.is_cancelled():
        raise asyncio.CancelledError
    _append_event(
        service.store,
        conversation_id,
        "",
        "context_compacted",
        {
            "compaction_operation_id": operation_id,
            "compaction_id": candidate.compaction_id,
            "record": candidate.as_dict(),
        },
    )
    return candidate


async def summarize(
    service: TurnService,
    snapshot: ModelSnapshot,
    conversation_id: str,
    system: str,
    prompt: str,
    *,
    signal: CancellationToken | None = None,
    operation_id: str = "",
) -> str:
    """一次无工具的摘要请求；用量照常记录，不挂到任何写作请求下面。"""
    parent = service.operations.read(operation_id) if operation_id else None

    def emit(kind: str, payload: dict[str, Any]) -> None:
        # ``operation_id`` 是这次模型请求的身份；压缩操作另用独立字段，
        # 避免两种标识挤在同一个键上。
        _append_event(
            service.store,
            conversation_id,
            parent.turn_id if parent else "",
            kind,
            (
                {**payload, "compaction_operation_id": operation_id}
                if operation_id
                else dict(payload)
            ),
        )

    recorded = RecordedProvider(
        snapshot.provider,
        service.activity,
        emit,
        stage="compaction",
        identity=f"{snapshot.connection_id}:{snapshot.model}",
        limits=snapshot.limits,
        pricing=snapshot.pricing,
    )
    final = ""
    generation = service.operations.read(operation_id).generation if operation_id else 0
    completed = False
    async with aclosing(
        recorded.stream_response(
            model=snapshot.model,
            system=system,
            messages=[UserMessage(content=prompt)],
            tools=[],
            signal=signal,
        )
    ) as stream:
        async for event in stream:
            if (
                isinstance(event, TextDeltaEvent)
                and operation_id
                and service.operations.read(operation_id).accepts_output(generation)
            ):
                emit("text_delta", {"text": event.delta, "generation": generation})
            if isinstance(event, AssistantErrorEvent):
                raise WorkspaceError(
                    code="COMPACTION_FAILED",
                    where="conversation.compaction",
                    why=event.error.error_message or "摘要请求未完成",
                    fix="保留当前上下文，稍后重新压缩",
                )
            if isinstance(event, AssistantDoneEvent):
                completed = event.reason == "stop"
                final = message_text(event.message) or final
    if signal is not None and signal.is_cancelled():
        raise asyncio.CancelledError
    if not completed:
        raise WorkspaceError(
            code="COMPACTION_FAILED",
            where="conversation.compaction",
            why="摘要没有完整结束，本次没有启用摘要",
            fix="保留当前上下文，稍后重新压缩",
        )
    return final


def mark_interrupted(service: TurnService) -> list[str]:
    """进程重启后把没有正常结束的轮次标为中断；不自动继续。

    按轮次配对，而不是只看最后一条：崩在工具开始、工具结束或助理回复之后的轮次
    同样要被识别。已经有终态的轮次不会再补第二遍。
    """
    interrupted: list[str] = []
    # 先恢复操作状态：重启后未终结的操作转为「需要作者处理」，不再宣称可以继续。
    service.operations.recover(workspace_id=service.workspace_id)
    operations = {
        item.turn_id: item
        for item in service.operations.list()
        if item.turn_id and item.workspace_id == service.workspace_id
    }
    for conversation in service.store.conversations():
        for turn_id in service.store.unfinished_turns(conversation.id):
            if turn_id in service._tasks:
                continue
            # 先按已保存的增量补齐没有结束的内容块与响应，再补本轮中断结果：
            # 这样界面看到的是「写到一半的回复 + 中断」，不是一条断在空中的记录。
            repair_interrupted_stream(service.store, conversation.id, turn_id)
            pending: dict[str, dict[str, Any]] = {}
            for event in service.store.events(conversation.id):
                if event.get("turn_id") != turn_id:
                    continue
                op = str(event.get("operation_id", ""))
                if event.get("type") == "model_request_started":
                    pending[op] = event
                elif event.get("type") == "model_request_finished":
                    pending.pop(op, None)
            for op, event in pending.items():
                service.store.append(
                    conversation.id,
                    {
                        "type": "model_request_finished",
                        "turn_id": turn_id,
                        "operation_id": op,
                        "stage": event.get("stage"),
                        "model": event.get("model"),
                        "status": "interrupted",
                        "duration_ms": None,
                        "usage": None,
                    },
                )
            service.store.append(
                conversation.id,
                {
                    "type": "run_finished",
                    "turn_id": turn_id,
                    "operation_id": operations[turn_id].id if turn_id in operations else "",
                    "generation": (
                        operations[turn_id].generation if turn_id in operations else 0
                    ),
                    "status": "interrupted",
                    "recording": "unrecorded",
                    "changed_paths": [],
                    "commit": None,
                    "note": (
                        "进程重启时这一轮没有正常结束；文件以磁盘为准，可查看差异后单独补记"
                    ),
                },
            )
            interrupted.append(conversation.id)
    return interrupted
