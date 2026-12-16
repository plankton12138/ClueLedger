"""对话、轮次、用量统计、上下文压缩、界面草稿与事件流路由。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from typing import Annotated, Any

from fastapi import APIRouter, Header, Query
from fastapi.responses import StreamingResponse

from hastings.workspace.api.models import (
    AcceptedTurnView,
    ActiveTurnView,
    CompactionOperationView,
    CompactionPolicyView,
    CompactRequest,
    ContextView,
    ConversationListView,
    ConversationUiPatch,
    ConversationUiView,
    ConversationUsageView,
    ConversationView,
    CreateConversationRequest,
    EventsView,
    RenameConversationRequest,
    TurnRequest,
    TurnView,
    UsageTotalsView,
    conversation_view,
    hidden_conversations,
    ui_view,
)
from hastings.workspace.chat.service import TurnService
from hastings.workspace.chat.state import ConversationUiStore, DraftContext
from hastings.workspace.context.conversation_usage import context_snapshot, summarize_events
from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.files.workspace import is_managed_path
from hastings.workspace.ops.service_hub import WorkspaceServices


def register_chat_routes(
    router: APIRouter,
    hub: WorkspaceServices,
    ui_for: Callable[[str], ConversationUiStore],
    active_view: Callable[[TurnService, str | None], ActiveTurnView | None],
) -> None:
    """挂载对话、轮次受理、用量、压缩与 SSE 事件流路由。"""
    service_for = hub.service_for
    activity_for = hub.activity_for
    current_limits = hub.current_limits

    @router.get("/{workspace_id}/conversations", response_model=ConversationListView)
    def list_conversations(workspace_id: str) -> ConversationListView:
        service = service_for(workspace_id)
        hidden = hidden_conversations(service.store)
        items = sorted(
            (item for item in service.store.conversations() if item.id not in hidden),
            key=lambda item: item.updated_at,
            reverse=True,
        )
        ui = ui_for(workspace_id).read()
        known = {item.id for item in items}
        return ConversationListView(
            items=[conversation_view(item) for item in items],
            recent_id=ui.recent_id if ui.recent_id in known else None,
            active_turn=active_view(service, None),
            revision=service.store.revision(),
        )

    @router.post("/{workspace_id}/conversations", response_model=AcceptedTurnView, status_code=202)
    async def create_conversation(
        workspace_id: str, body: CreateConversationRequest
    ) -> AcceptedTurnView:
        """首次发送：一次请求同时建会话与受理首轮，不再有「空会话」这一步。"""
        service = service_for(workspace_id)
        info = await service.accept(
            body.text,
            body.request_key,
            context=body.context.to_request(),
            purpose=body.purpose,
            review_paths=tuple(body.review_paths),
        )
        return AcceptedTurnView(
            conversation_id=info.conversation_id,
            turn_id=info.turn_id,
            started_at=info.started_at,
            title=info.title,
            request_key=body.request_key,
            operation_id=info.operation_id,
            generation=info.generation,
        )

    @router.patch(
        "/{workspace_id}/conversations/{conversation_id}", response_model=ConversationView
    )
    def rename_conversation(
        workspace_id: str, conversation_id: str, body: RenameConversationRequest
    ) -> ConversationView:
        service = service_for(workspace_id)
        return conversation_view(service.store.rename(conversation_id, body.title))

    @router.get(
        "/{workspace_id}/conversations/{conversation_id}/messages", response_model=EventsView
    )
    def conversation_messages(
        workspace_id: str,
        conversation_id: str,
        after: int = Query(default=0, ge=0),
    ) -> EventsView:
        service = service_for(workspace_id)
        service.store.get(conversation_id)
        events = service.store.events(conversation_id, after=after)
        last_seq = int(events[-1]["seq"]) if events else after
        return EventsView(
            events=[dict(event) for event in events],
            last_seq=last_seq,
            active_turn=active_view(service, conversation_id),
            revision=service.store.revision(),
        )

    @router.get("/{workspace_id}/conversations/{conversation_id}/turns")
    def list_trace_turns(
        workspace_id: str,
        conversation_id: str,
        before: int = Query(default=0, ge=0),
        limit: int = Query(default=30, ge=1, le=100),
    ) -> dict[str, Any]:
        service_for(workspace_id).store.get(conversation_id)
        return activity_for(workspace_id).trace_turns(conversation_id, before=before, limit=limit)

    @router.get("/{workspace_id}/conversations/{conversation_id}/turns/{turn_id}/trace")
    def read_turn_trace(workspace_id: str, conversation_id: str, turn_id: str) -> dict[str, Any]:
        service_for(workspace_id).store.get(conversation_id)
        return activity_for(workspace_id).turn_trace(conversation_id, turn_id)

    @router.post(
        "/{workspace_id}/conversations/{conversation_id}/compact",
        response_model=CompactionOperationView,
        status_code=202,
    )
    async def compact_conversation(
        workspace_id: str, conversation_id: str, body: CompactRequest
    ) -> CompactionOperationView:
        """受理一次手动整理。"""
        runner = hub.runner_for(workspace_id)
        operation = await runner.submit(conversation_id, body.request_key)
        return CompactionOperationView(**operation.as_dict())

    @router.get(
        "/{workspace_id}/conversations/{conversation_id}/compactions/{operation_id}",
        response_model=CompactionOperationView,
    )
    def read_compaction(
        workspace_id: str, conversation_id: str, operation_id: str
    ) -> CompactionOperationView:
        """整理操作的状态；读取不触发模型，也不改事件。"""
        runner = hub.runner_for(workspace_id)
        return CompactionOperationView(**runner.get(conversation_id, operation_id).as_dict())

    @router.get(
        "/{workspace_id}/conversations/{conversation_id}/usage",
        response_model=ConversationUsageView,
    )
    def conversation_usage(workspace_id: str, conversation_id: str) -> ConversationUsageView:
        """累计用量；只从已持久的事件重建，不产生模型调用与会话事件。"""
        service = service_for(workspace_id)
        service.store.get(conversation_id)
        events = service.store.events(conversation_id)
        summary = summarize_events(events)
        context = context_snapshot(events, current=current_limits())
        totals = summary.totals
        operation = hub.runner_for(workspace_id).latest(conversation_id)
        return ConversationUsageView(
            conversation_id=conversation_id,
            through_seq=summary.through_seq,
            usage=UsageTotalsView.model_validate(totals.as_dict()),
            context=ContextView(
                status=context.status,
                estimated_active_tokens=context.estimated_active_tokens,
                last_request_input_tokens=context.last_request_input_tokens,
                context_window_tokens=context.context_window_tokens,
                input_limit_tokens=context.input_limit_tokens,
                project_input_limit_tokens=context.project_input_limit_tokens,
                model_input_limit_tokens=context.model_input_limit_tokens,
                input_limit_source=context.input_limit_source,  # type: ignore[arg-type]
                model_identity=context.model_identity,
                output_reserve_tokens=context.output_reserve_tokens,
                safety_tokens=context.safety_tokens,
                capacity_source=context.capacity_source,  # type: ignore[arg-type]
                budget=context.budget,
                instructions_tokens=context.instructions_tokens,
                tools_tokens=context.tools_tokens,
                conversation_tokens=context.conversation_tokens,
                method=context.method,
                fingerprint=context.fingerprint,
                limits_revision=context.limits_revision,
                policy_revision=context.policy_revision,
            ),
            policy=CompactionPolicyView(
                auto_compaction=service.auto_compaction,
                threshold_tokens=context.compaction_threshold_tokens,
            ),
            diagnostics=list(summary.diagnostics),
            revision=service.store.revision(),
            compaction=CompactionOperationView(**operation.as_dict()) if operation else None,
        )

    @router.post(
        "/{workspace_id}/conversations/{conversation_id}/turns",
        response_model=TurnView,
        status_code=202,
    )
    async def start_turn(workspace_id: str, conversation_id: str, body: TurnRequest) -> TurnView:
        service = service_for(workspace_id)
        service.store.get(conversation_id)
        info = await service.accept(
            body.text,
            body.request_key,
            conversation_id=conversation_id,
            context=body.context.to_request(),
            purpose=body.purpose,
            review_paths=tuple(body.review_paths),
        )
        return TurnView(
            turn_id=info.turn_id,
            conversation_id=info.conversation_id,
            started_at=info.started_at,
            title=info.title,
            operation_id=info.operation_id,
            generation=info.generation,
        )

    @router.get("/{workspace_id}/conversation-ui", response_model=ConversationUiView)
    def read_conversation_ui(workspace_id: str) -> ConversationUiView:
        return ui_view(ui_for(workspace_id).read())

    @router.patch("/{workspace_id}/conversation-ui", response_model=ConversationUiView)
    def update_conversation_ui(
        workspace_id: str,
        body: ConversationUiPatch,
        if_match: Annotated[str, Header(alias="If-Match")] = "",
    ) -> ConversationUiView:
        """按目标合并界面状态：只动指定的那一条草稿或最近会话。"""
        store = ui_for(workspace_id)
        if (body.set_draft or body.set_draft_context) and not (body.draft_target or "").strip():
            raise WorkspaceError(
                code="CONVERSATION_UI_TARGET_INVALID",
                where="conversation-ui.update",
                why="没有指定草稿属于哪个会话",
                fix="带上会话 ID，或对新对话使用固定槽位 new",
            )
        if body.set_recent and body.recent_id:
            service_for(workspace_id).store.get(body.recent_id)
        draft_context: DraftContext | None = None
        if body.set_draft_context:
            for path in body.draft_reference_paths or []:
                if not is_managed_path(path):
                    raise WorkspaceError(
                        code="CONVERSATION_UI_TARGET_INVALID",
                        where="conversation-ui.update",
                        why=f"草稿参考不是作品受管路径：{path}",
                        fix="只保存作品内的章节、小传或固定设定路径",
                        details={"path": path},
                    )
            draft_context = DraftContext(
                selected_path=body.draft_selected_path,
                reference_paths=tuple(body.draft_reference_paths or ()),
                text_references=tuple(item.model_dump() for item in body.draft_text_references),
            )
        ui = store.update(
            expected_revision=if_match,
            set_recent=body.set_recent,
            recent_id=body.recent_id,
            set_draft=body.set_draft,
            draft_target=body.draft_target,
            draft_text=body.draft_text,
            set_draft_context=body.set_draft_context,
            draft_context=draft_context,
        )
        return ui_view(ui)

    @router.get("/{workspace_id}/events")
    async def event_stream(
        workspace_id: str,
        conversation_id: str = Query(min_length=1),
        after: int = Query(default=0, ge=0),
        follow: bool = Query(default=True, description="false 时只回放已有事件"),
    ) -> StreamingResponse:
        """按游标推送事件；每轮以 ``run_finished`` 结束，客户端带新的 ``after`` 再连。"""
        service = service_for(workspace_id)
        service.store.get(conversation_id)

        async def stream() -> AsyncIterator[str]:
            tail = service.store.tail(conversation_id, after=after)
            while True:
                batch = tail.read()
                for record in batch:
                    payload = json.dumps(record, ensure_ascii=False)
                    yield f"id: {record['seq']}\ndata: {payload}\n\n"
                    if record.get("type") == "run_finished":
                        return
                if not batch and not follow:
                    return
                await asyncio.sleep(0.1)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
