"""统一操作控制：暂停、继续、插话与代次生命周期管理。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from hastings.prompts.tasks import continuation_prompt
from hastings.server.provider_runtime import ModelSnapshot
from hastings.workspace.chat.turn_helpers import (
    _OPERATION_NOTE,
    ActiveTurn,
    TurnInfo,
    _append_event,
    _context_from_snapshot,
    _same_model_snapshot,
)
from hastings.workspace.chat.write_session import RunResult
from hastings.workspace.context.materials import freeze_context
from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.modules.assembly import AssemblyStore
from hastings.workspace.ops.operations import (
    OPERATION_TERMINAL,
    Operation,
    operation_status_for_run,
    utc_now,
)

if TYPE_CHECKING:
    from hastings.workspace.chat.service import TurnService


def append_operation_event(
    service: TurnService, info: TurnInfo, kind: str, payload: dict[str, Any]
) -> None:
    _append_event(
        service.store,
        info.conversation_id,
        info.turn_id,
        kind,
        {"operation_id": info.operation_id, "generation": info.generation, **payload},
    )


def begin_attempt(service: TurnService, info: TurnInfo) -> None:
    """代次开始执行：先落地状态，再让模型请求出去。"""
    if not info.operation_id:
        return
    last_seq = service._last_seq(info.conversation_id)

    def mutate(operation: Operation) -> None:
        if operation.generation != info.generation:
            # 旧代次不能改写操作状态；它的输出也会在发布处被拒收。
            return
        operation.status = "running"
        operation.phase = "running"
        operation.note = ""
        operation.last_seq = last_seq

    service.operations.update(info.operation_id, mutate)
    append_operation_event(service, info, "attempt_started", {})


def finish_attempt(
    service: TurnService,
    info: TurnInfo,
    status: str,
    *,
    result: RunResult | None = None,
    note: str = "",
) -> None:
    """一代结束：写回操作状态；旧代次只补检查点，不改当前状态。

    这里刻意保持同步：它可能在任务被取消的收尾路径上执行，等待异步锁会立刻
    被取消打断，作者就看不到这一代的真实终态。
    """
    if not info.operation_id:
        return
    last_seq = service._last_seq(info.conversation_id)

    def mutate(operation: Operation) -> None:
        operation.checkpoint(status, generation=info.generation, note=note)
        if operation.generation != info.generation:
            operation.last_seq = last_seq
            return
        mapped = operation_status_for_run(status)
        if operation.status == "paused" and mapped != "failed":
            # 暂停先撤销了资格：收尾不能把它改回「完成」。
            mapped = "paused"
        operation.status = mapped
        operation.phase = mapped
        operation.note = note or _OPERATION_NOTE.get(mapped, "")
        if result is not None and result.commit:
            operation.committed_receipts.append(
                {
                    "kind": "git",
                    "commit": result.commit,
                    "paths": list(result.changed_paths),
                    "recording": result.recording,
                    "at": utc_now(),
                }
            )
        operation.last_seq = last_seq

    try:
        service.operations.update(info.operation_id, mutate)
    except WorkspaceError:
        # 操作文件坏了或已被移走：这一轮的终态仍以 run_finished 为准。
        return


def require_control(
    prior: Mapping[str, Any],
    kind: str,
    operation: Operation,
    *,
    request_action: str,
    expected_generation: int | None = None,
    text: str = "",
) -> None:
    """同一个请求键只能对应完全相同的控制请求。"""
    if (
        prior.get("kind") == kind
        and prior.get("request_action") == request_action
        and prior.get("expected_generation") == expected_generation
        and prior.get("text", "") == text.strip()
    ):
        return
    raise WorkspaceError(
        code="OPERATION_REQUEST_CONFLICT",
        where="operations.control",
        why="这个请求标识已经用在另一种控制上",
        fix="换一个请求标识；重试同一动作请保持原来的键",
        details={"operation_id": operation.id, "kind": prior.get("kind")},
    )


def require_generation(operation: Operation, expected: int) -> None:
    if expected == operation.generation:
        return
    raise WorkspaceError(
        code="OPERATION_GENERATION_CONFLICT",
        where="operations.control",
        why=f"这次操作已经是第 {operation.generation} 代，请求里写的是第 {expected} 代",
        fix="刷新任务状态后按当前代次再操作；旧代次的按钮已经失效",
        details={"operation_id": operation.id, "generation": operation.generation},
    )


def revoke(service: TurnService, operation: Operation) -> None:
    """撤销这一代的写入资格，再取消远端请求。

    顺序不能反：先取消的话，取消之前那一小段时间里的工具结果仍会落到文件上。
    """
    service._revoked.add((operation.id, operation.generation))
    service._stopped.add(operation.turn_id)
    harness = service._harnesses.get(operation.turn_id)
    if harness is not None:
        harness.cancel()


def text_guard(service: TurnService, info: TurnInfo) -> Callable[[], bool]:
    """文本发布资格：暂停之后不再接受这一代的增量。"""
    if not info.operation_id:
        return lambda: True
    key = (info.operation_id, info.generation)
    return lambda: key not in service._revoked


def write_guard(service: TurnService, info: TurnInfo) -> Callable[[], None]:
    """写入资格：旧代次不能通过「准备基线」重新拿到写权限。"""

    def require() -> None:
        if not info.operation_id:
            return
        operation = service.operations.read(info.operation_id)
        if (
            info.operation_id,
            info.generation,
        ) not in service._revoked and operation.accepts_output(info.generation):
            return
        raise WorkspaceError(
            code="OPERATION_PAUSED_CONFLICT",
            where="turn.write",
            why="这次操作已经暂停，这一代不再写入文件",
            fix="需要继续时用「继续」开启新的一代；已经写出的内容保留",
            details={"operation_id": info.operation_id, "generation": info.generation},
        )

    return require


async def pause_operation(service: TurnService, operation_id: str, request_key: str) -> Operation:
    """暂停：先持久撤销代次资格，再取消远端请求；重复请求返回同一结果。"""
    async with service._control:
        operation = service.operations.read(operation_id)
        prior = operation.control(request_key)
        if prior is not None:
            require_control(prior, "pause", operation, request_action="pause")
            return operation
        if operation.status in OPERATION_TERMINAL or operation.status == "paused":
            # 已经结束：返回真实终态，不把「完成」改成「暂停」。
            return operation
        operation.status = "paused"
        operation.phase = "paused"
        operation.note = "已暂停；已写出的内容与已记录的改动都保留。"
        operation.record_control(request_key, "pause", generation=operation.generation)
        service.operations.save(operation)
        _append_event(
            service.store,
            operation.conversation_id,
            operation.turn_id,
            "stop_requested",
            {"operation_id": operation.id, "generation": operation.generation},
        )
        if service._active is not None and service._active.turn_id == operation.turn_id:
            service._active.state = "stop_requested"
        revoke(service, operation)
        return operation


def restore_operation_info(service: TurnService, operation: Operation) -> TurnInfo:
    """重新读取并核对冻结身份；不调用模型，也不接受变更后的来源。"""
    raw = operation.recovery_request
    context = raw.get("context")
    if not isinstance(context, dict):
        raise WorkspaceError(
            code="OPERATION_RECOVERED_CONFLICT",
            where="operations.restore",
            why="缺少原请求的材料快照",
            fix="重新发起任务",
        )
    request = _context_from_snapshot(context)
    observed = context.get("observed_digests")
    if isinstance(observed, dict):
        request = replace(
            request, observed_digests={str(k): str(v) for k, v in observed.items()}
        )
    frozen = freeze_context(
        service.workspace, request, state_root=service.store.root, library=service.library
    )
    if frozen.to_dict() != context:
        raise WorkspaceError(
            code="OPERATION_RECOVERED_CONFLICT",
            where="operations.restore",
            why="原请求的材料或构思版本已经变化",
            fix="检查当前材料后重新发起任务",
        )
    if frozen.selected_path and (
        service.workspace.read(frozen.selected_path).digest != raw.get("selected_digest")
    ):
        raise WorkspaceError(
            code="OPERATION_RECOVERED_CONFLICT",
            where="operations.restore",
            why="原请求的当前正文已经变化",
            fix="检查正文后重新发起任务",
        )
    assembly_store = AssemblyStore(service.workspace.root)
    if assembly_store.digest() != raw.get("assembly_digest"):
        raise WorkspaceError(
            code="OPERATION_RECOVERED_CONFLICT",
            where="operations.restore",
            why="原请求的模块装配已经变化",
            fix="检查当前装配后重新发起任务",
        )
    return TurnInfo(
        turn_id=operation.turn_id,
        conversation_id=operation.conversation_id,
        started_at=operation.created_at,
        history_seq=service._last_seq(operation.conversation_id),
        context=frozen,
        purpose=operation.purpose,
        review_paths=tuple(raw.get("review_paths") or ()),
        assembly=assembly_store.read(),
        assembly_digest=str(raw.get("assembly_digest") or ""),
        operation_id=operation.id,
        generation=operation.generation,
    )


async def continue_operation(
    service: TurnService,
    operation_id: str,
    request_key: str,
    *,
    expected_generation: int,
    text: str = "",
) -> Operation:
    """继续或插话：撤销旧代次并登记新代次，两个动作在同一个控制请求里完成。"""
    kind = "interject" if text.strip() else "continue"
    async with service._control:
        operation = service.operations.read(operation_id)
        prior = operation.control(request_key)
        if prior is not None:
            require_control(
                prior,
                kind,
                operation,
                request_action="continue",
                expected_generation=expected_generation,
                text=text,
            )
            return operation
        require_generation(operation, expected_generation)
        if not operation.resumable:
            raise WorkspaceError(
                code="OPERATION_RECOVERED_CONFLICT",
                where="operations.control",
                why="这次操作在服务重启时中断了，没有可以承接的原请求",
                fix="按原来的要求重新发起一轮；已写出的内容仍然保留",
                details={"operation_id": operation.id},
            )
        if operation.status not in ("paused", "awaiting_answer", "needs_attention"):
            raise WorkspaceError(
                code="OPERATION_STATE_CONFLICT",
                where="operations.control",
                why=f"这次操作当前是「{operation.status}」，不能继续",
                fix="先暂停正在执行的任务，或等它结束后再操作",
                details={"operation_id": operation.id, "status": operation.status},
            )
        info = service._infos.get(operation.id)
        if info is None and operation.recovery_request:
            info = restore_operation_info(service, operation)
        if info is None:
            raise WorkspaceError(
                code="OPERATION_RECOVERED_CONFLICT",
                where="operations.control",
                why="没有找到这一轮冻结的请求内容",
                fix="重新发起一轮；这次操作不能接着写",
                details={"operation_id": operation.id},
            )
        if service._active is not None and service._active.turn_id != info.turn_id:
            raise WorkspaceError(
                code="WORKSPACE_BUSY_CONFLICT",
                where="operations.control",
                why="这部作品已经有新的一轮在运行",
                fix="等当前这一轮结束，再回到这次操作",
                details={"turn_id": service._active.turn_id},
            )
        if operation.phase == "interrupted":
            snapshot = service.provider_factory()
            try:
                if not _same_model_snapshot(snapshot, operation.recovery_request):
                    raise WorkspaceError(
                        code="OPERATION_RECOVERED_CONFLICT",
                        where="operations.restore",
                        why="当前模型连接或模型与原请求不同",
                        fix="选择原来的连接和模型，或重新发起任务",
                    )
            finally:
                await snapshot.aclose()
        resumed = register_generation(
            service, operation, info, kind, text, request_key, request_action="continue"
        )
    spawn_attempt(service, operation, resumed, text)
    return operation


async def interject_operation(
    service: TurnService,
    operation_id: str,
    request_key: str,
    *,
    expected_generation: int,
    text: str,
) -> Operation:
    """生成中插话：撤销旧代次、登记作者要求与新代次，一次请求完成。

    不能由前端拼「先暂停再发送」两次请求：两步之间会丢掉作者刚写的要求，
    第二次点击也可能重复受理。
    """
    if not text.strip():
        raise WorkspaceError(
            code="OPERATION_INPUT_INVALID",
            where="operations.interject",
            why="插话是空的",
            fix="写下要补充的要求，或直接暂停这一轮",
            details={"operation_id": operation_id},
        )
    async with service._control:
        operation = service.operations.read(operation_id)
        prior = operation.control(request_key)
        if prior is not None:
            require_control(
                prior,
                "interject",
                operation,
                request_action="interject",
                expected_generation=expected_generation,
                text=text,
            )
            return operation
        require_generation(operation, expected_generation)
        if not operation.resumable:
            raise WorkspaceError(
                code="OPERATION_RECOVERED_CONFLICT",
                where="operations.control",
                why="这次操作在服务重启时中断了，没有可以承接的原请求",
                fix="按原来的要求重新发起一轮；已写出的内容仍然保留",
                details={"operation_id": operation.id},
            )
        if operation.status not in ("accepted", "running"):
            raise WorkspaceError(
                code="OPERATION_STATE_CONFLICT",
                where="operations.control",
                why=f"这次操作当前是「{operation.status}」，不在生成中",
                fix="已经暂停的操作用「继续」补充要求",
                details={"operation_id": operation.id, "status": operation.status},
            )
        info = service._infos.get(operation.id)
        if info is None:
            raise WorkspaceError(
                code="OPERATION_RECOVERED_CONFLICT",
                where="operations.control",
                why="没有找到这一轮冻结的请求内容",
                fix="重新发起一轮；这次操作不能接着写",
                details={"operation_id": operation.id},
            )
        # 新代次、插话和控制收据一次持久化；保留旧代次供取消使用。
        previous = replace(operation)
        resumed = register_generation(
            service, operation, info, "interject", text, request_key, request_action="interject"
        )
        revoke(service, previous)
        _append_event(
            service.store,
            operation.conversation_id,
            operation.turn_id,
            "stop_requested",
            {"operation_id": previous.id, "generation": previous.generation},
        )
    spawn_attempt(service, operation, resumed, text)
    return operation


def register_generation(
    service: TurnService,
    operation: Operation,
    info: TurnInfo,
    kind: str,
    text: str,
    request_key: str,
    *,
    request_action: str,
) -> TurnInfo:
    """在锁内推进代次并登记新尝试；真正的任务在锁外启动。"""
    expected_generation = operation.generation
    operation.generation += 1
    operation.status = "accepted"
    operation.phase = "accepted"
    operation.note = ""
    operation.instruction(text.strip(), kind, request_key=request_key)
    operation.record_control(
        request_key,
        kind,
        generation=operation.generation,
        request_action=request_action,
        expected_generation=expected_generation,
        text=text,
    )
    service.operations.save(operation)
    # 新代次能看到上一代已经写出的内容：历史只止于开始这一代之前。
    # 插话的文本随这次的提示一起进入模型，不在历史里重复一遍，因此稍后再记。
    resumed = replace(info, generation=operation.generation)
    service._infos[operation.id] = resumed
    service._active = ActiveTurn(
        conversation_id=info.conversation_id,
        turn_id=info.turn_id,
        state="accepted",
        model=operation.model,
        connection=operation.connection,
        started_at=utc_now(),
        operation_id=operation.id,
    )
    if service.run_registry is not None:
        service.run_registry.mark(service.workspace.root, info.turn_id)
    return resumed


def spawn_attempt(service: TurnService, operation: Operation, info: TurnInfo, text: str) -> None:
    """等上一代真正收尾，再用新代次请求模型；不承诺恢复原连接。"""
    prompt = continuation_prompt(text)
    previous = service._attempts.get((operation.id, info.generation - 1))
    if text.strip():
        # 受理后立即可回看；本代请求会排除这条事件，避免重复提供。
        record_author_interjection(service, info, text)

    async def run_when_previous_finished() -> None:
        if previous is not None:
            with suppress(asyncio.CancelledError):
                await previous
        current = service.operations.read(operation.id)
        if not current.accepts_output(info.generation):
            # 等待期间可能再次插话或暂停；失效代次不能发出模型请求。
            service._attempts.pop((operation.id, info.generation), None)
            if current.generation == info.generation and current.status == "paused":
                finish_attempt(service, info, "stopped")
                if service.run_registry is not None:
                    service.run_registry.release(service.workspace.root, info.turn_id)
                service._stopped.discard(info.turn_id)
                if service._active is not None and service._active.turn_id == info.turn_id:
                    service._active = None
            return
        # 历史截止在真正启动时才算：上一代刚写下的回复必须进入新代次的上下文。
        cut = service._last_seq(info.conversation_id)
        started = replace(info, history_seq=cut)
        service._infos[operation.id] = started
        snapshot: ModelSnapshot | None = None
        failure: Exception | None = None
        try:
            snapshot = service.provider_factory()
            original = operation.recovery_request
            if original and not _same_model_snapshot(snapshot, original):
                await snapshot.aclose()
                snapshot = None
                raise WorkspaceError(
                    code="OPERATION_RECOVERED_CONFLICT",
                    where="operations.restore",
                    why="当前模型连接或模型与原请求不同",
                    fix="选择原来的连接和模型，或重新发起任务",
                )
        except Exception as exc:  # 与受理时一致：把配置失败留给 _run 落成事件
            failure = exc
        task = asyncio.create_task(
            service._run(started, prompt, snapshot, failure),
        )
        service._tasks[started.turn_id] = task
        await task

    # 保住调度任务的引用：事件循环只持有弱引用，丢了就可能被回收。
    waiter = asyncio.create_task(run_when_previous_finished())
    # 下一代可能在本代真正启动前就受理，必须等待这个调度任务。
    service._attempts[(operation.id, info.generation)] = waiter
    service._resume_tasks.add(waiter)
    waiter.add_done_callback(service._resume_tasks.discard)


def record_author_interjection(service: TurnService, info: TurnInfo, text: str) -> None:
    """插话是作者的话：单独立一条事件，后续历史回放能看到。"""
    _append_event(
        service.store,
        info.conversation_id,
        info.turn_id,
        "author_interjected",
        {
            "text": text.strip(),
            "operation_id": info.operation_id,
            "generation": info.generation,
        },
    )
