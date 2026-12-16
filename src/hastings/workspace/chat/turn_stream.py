"""模型事件流消费：按间隔合批落盘增量与翻译工具执行事件。"""

from __future__ import annotations

import asyncio
import time
import uuid
from contextlib import suppress
from datetime import datetime
from typing import TYPE_CHECKING, Any

from hastings.workspace.chat.stream import ChatStreamBridge
from hastings.workspace.chat.tool_feedback import author_summary
from hastings.workspace.chat.turn_helpers import (
    TurnInfo,
    _excerpt,
    _short_args,
    _trace_loop,
)
from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.ops.activity import redact
from tau_agent.events import (
    MessageEndEvent,
    MessageStartEvent,
    MessageUpdateEvent,
    ToolExecutionEndEvent,
    ToolExecutionStartEvent,
    TurnEndEvent,
    TurnStartEvent,
)
from tau_agent.harness import AgentHarness
from tau_agent.messages import AssistantMessage
from tau_agent.provider_events import (
    TextDeltaEvent,
    TextEndEvent,
    ThinkingDeltaEvent,
    ThinkingEndEvent,
)

if TYPE_CHECKING:
    from hastings.workspace.chat.service import TurnService


async def consume(
    service: TurnService,
    harness: AgentHarness,
    info: TurnInfo,
    text: str,
    *,
    turns_used: list[int] | None = None,
) -> bool:
    """把模型事件翻译成会话事件：增量合批落盘，工具按调用 ID 配对。

    模型侧失败必须变成这一轮的失败：厂商报错时消息里没有正文、也没有工具调用，
    如果只是「记了个空回复」，作者看到的是「已完成、文件没改」，而真正的原因是
    端点或 key 不对。这里直接抛出，由 ``_run`` 落成 ``error`` 事件与失败状态。

    读到的是搬运任务放进队列的事件，而不是直接迭代模型输出：这样在事件之间
    可以按间隔提交缓冲，空闲时也把已收到的文字写下来，不必等下一个 token。

    返回本轮的回复是否被输出上限截断。``turns_used`` 累计本次消费用掉的模型回合，
    供同一轮的后续阶段接着算剩余预算。
    """
    bridge = ChatStreamBridge(
        service.store,
        info.conversation_id,
        info.turn_id,
        guard=service._text_guard(info),
    )
    queue: asyncio.Queue[tuple[Any, str | None, str | None, float, str] | None] = (
        asyncio.Queue()
    )
    failure: list[Exception] = []

    async def pump() -> None:
        token = _trace_loop.set(None)
        loop_id: str | None = None
        loop_started = 0.0

        def finish_loop(status: str, observed_at: float, at: str) -> None:
            service._record_activity(
                info,
                "loop_finished",
                {
                    "loop_id": loop_id,
                    "at": at,
                    "duration_ms": int((observed_at - loop_started) * 1000),
                    "status": status,
                },
            )

        try:
            async for item in harness.prompt(text):
                observed_at = time.monotonic()
                at = datetime.now().astimezone().isoformat(timespec="milliseconds")
                if isinstance(item, TurnStartEvent):
                    loop_id = uuid.uuid4().hex
                    loop_started = observed_at
                    _trace_loop.set((info.turn_id, loop_id))
                    service._record_activity(info, "loop_started", {"at": at})
                elif isinstance(item, TurnEndEvent) and loop_id:
                    reason = getattr(item.message, "stop_reason", None)
                    status = {"aborted": "stopped", "error": "failed", "length": "truncated"}
                    finish_loop(status.get(reason or "", "completed"), observed_at, at)
                    loop_id = None
                    _trace_loop.set(None)
                await queue.put(
                    (
                        item,
                        service._request_ids.get(info.turn_id),
                        loop_id,
                        observed_at,
                        at,
                    )
                )
        except Exception as exc:  # provider 自己抛错：由读循环统一落成失败
            failure.append(exc)
        finally:
            try:
                if loop_id:
                    finish_loop(
                        "stopped"
                        if info.turn_id in service._stopped
                        else "failed"
                        if failure
                        else "interrupted",
                        time.monotonic(),
                        datetime.now().astimezone().isoformat(timespec="milliseconds"),
                    )
            except Exception as exc:
                failure.append(exc)
            finally:
                _trace_loop.reset(token)
                await queue.put(None)

    reader = asyncio.create_task(pump())
    tools: dict[str, tuple[dict[str, Any], float]] = {}
    scope_failures: dict[str, int] = {}
    truncated = False
    try:
        while True:
            try:
                observed = await asyncio.wait_for(queue.get(), timeout=bridge.pending_delay())
            except TimeoutError:
                bridge.flush_due()
                continue
            if observed is None:
                break
            event, request_id, loop_id, observed_at, occurred_at = observed
            bridge.parent_operation_id = request_id
            truncated = (
                handle_agent_event(
                    service,
                    event,
                    info,
                    bridge,
                    tools,
                    turns_used=turns_used,
                    request_id=request_id,
                    loop_id=loop_id,
                    observed_at=observed_at,
                    occurred_at=occurred_at,
                )
                or truncated
            )
            bridge.flush_due()
            if (
                isinstance(event, ToolExecutionEndEvent)
                and event.tool_name == "save_review_report"
            ):
                if event.is_error and "[REVIEW_SCOPE_INVALID]" in event.result.text:
                    key = event.result.text
                    scope_failures[key] = scope_failures.get(key, 0) + 1
                    if scope_failures[key] >= 3:
                        raise WorkspaceError(
                            code="REVIEW_SCOPE_INVALID",
                            where="review.save",
                            why="同一检查范围错误已重复出现 3 次，检查未完成",
                            fix="核对本轮目标后单独重新发起检查；已保存的修改可以保留",
                        )
                else:
                    scope_failures.clear()
        # 模型循环自己抛错时，先封口已收到的内容再向上抛，由 _run 记为失败。
        if failure:
            raise failure[0]
    finally:
        if not reader.done():
            reader.cancel()
            with suppress(asyncio.CancelledError):
                await reader
        # 停止或失败：已保存的文字继续显示，块与响应标明未完整生成。
        bridge.close_open("stopped" if info.turn_id in service._stopped else "failed")
    return truncated


def handle_agent_event(
    service: TurnService,
    event: Any,
    info: TurnInfo,
    bridge: ChatStreamBridge,
    tools: dict[str, tuple[dict[str, Any], float]],
    *,
    request_id: str | None,
    observed_at: float,
    occurred_at: str,
    loop_id: str | None = None,
    turns_used: list[int] | None = None,
) -> bool:
    """翻译单条模型事件；返回这一条是否让回复被截断。"""
    if isinstance(event, TurnStartEvent):
        # 每个模型回合开始一次；这是「本轮用掉了几个回合」的唯一依据。
        if turns_used is not None:
            turns_used[0] += 1
        return False
    if isinstance(event, MessageStartEvent):
        if isinstance(event.message, AssistantMessage):
            bridge.start_response()
        return False
    if isinstance(event, MessageUpdateEvent):
        delta = event.assistant_message_event
        if isinstance(delta, TextDeltaEvent):
            bridge.append("text", delta.content_index, delta.delta)
        elif isinstance(delta, ThinkingDeltaEvent):
            bridge.append("thinking", delta.content_index, delta.delta)
        elif isinstance(delta, TextEndEvent):
            bridge.finish_block("text", delta.content_index, delta.content)
        elif isinstance(delta, ThinkingEndEvent):
            bridge.finish_block("thinking", delta.content_index, delta.content)
        return False
    if isinstance(event, MessageEndEvent) and isinstance(event.message, AssistantMessage):
        message = event.message
        if message.stop_reason == "aborted":
            bridge.close_open("stopped")
            return False
        if message.stop_reason == "error" or message.error_message:
            # 作者停止时，harness 会补一条「没有可用回复」的收尾消息：
            # 那是停止，不是厂商失败，不能把已写出的内容标成失败。
            if info.turn_id in service._stopped:
                bridge.close_open("stopped")
                return False
            # 先封口已收到的内容，再让这一轮落成失败。
            bridge.close_open("failed")
            if (message.error_message or "").startswith("Agent stopped after max_turns="):
                raise WorkspaceError(
                    code="TURN_LIMIT_REACHED",
                    where="turn.agent",
                    why="已达到当前阶段可用的模型回合上限，任务未完成",
                    fix="缩小任务范围后重试；若修改已保存，可单独发起检查",
                    details={"reason": message.error_message},
                )
            raise WorkspaceError(
                code="MODEL_CALL_FAILED",
                where="turn.model",
                why=f"模型调用失败：{message.error_message or '厂商没有返回可用回复'}",
                fix="检查 config.yaml 里该档案的 base_url、api_key 与模型名，"
                "或换成可用的模型后重试这一轮",
                details={"model": message.model},
            )
        return bridge.finish_response(message) == "truncated"
    if isinstance(event, ToolExecutionStartEvent):
        # 工具开始前提交缓冲：界面上的文字顺序与工具位置一致。
        bridge.flush()
        bridge.phase("tool")
        args = redact(event.args)
        detail = service.activity.attachment(args)
        tools[event.tool_call_id] = (_short_args(args), observed_at)
        service.store.append_batch(
            info.conversation_id,
            [
                {
                    "type": "tool_started",
                    "turn_id": info.turn_id,
                    "tool_call_id": event.tool_call_id,
                    "tool": event.tool_name,
                    "args": _short_args(args),
                    "input_detail": detail,
                    "parent_operation_id": request_id,
                    "loop_id": loop_id,
                    "at": occurred_at,
                }
            ],
        )
        return False
    if isinstance(event, ToolExecutionEndEvent):
        started = tools.pop(event.tool_call_id, None)
        payload: dict[str, Any] = {
            "type": "tool_finished",
            "turn_id": info.turn_id,
            "tool_call_id": event.tool_call_id,
            "tool": event.tool_name,
            # 结束事件带同一份定位参数：界面据此显示「写入 正文/…」而不是解析 JSON。
            "args": started[0] if started is not None else {},
            "ok": not event.is_error,
            "summary": _excerpt(author_summary(event.result)),
            "result_detail": service.activity.attachment(event.result.text),
            "result_chars": len(event.result.text),
            "parent_operation_id": request_id,
            "loop_id": loop_id,
            "at": occurred_at,
        }
        if started is not None:
            payload["duration_ms"] = int(max(0.0, observed_at - started[1]) * 1000)
        if event.is_error and isinstance(event.result.details, dict):
            code = event.result.details.get("code")
            if isinstance(code, str) and code:
                payload["code"] = code
        service.store.append_batch(info.conversation_id, [payload])
        return False
    return False
