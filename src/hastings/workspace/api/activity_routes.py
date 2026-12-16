"""作品活动查询、配置、附件、导出与流式订阅路由。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from hastings.workspace.api.models import ActivityExport, ActivityQuery, ActivitySettings
from hastings.workspace.ops.service_hub import WorkspaceServices


def register_activity_routes(router: APIRouter, hub: WorkspaceServices) -> None:
    """挂载作品活动事件流与索引维护路由。"""
    activity_for = hub.activity_for

    @router.get("/{workspace_id}/activity")
    def list_activity(
        workspace_id: str, query: Annotated[ActivityQuery, Query()]
    ) -> dict[str, Any]:
        return activity_for(workspace_id).query(**query.model_dump())

    @router.get("/{workspace_id}/activity/settings")
    def activity_settings(workspace_id: str) -> dict[str, Any]:
        return activity_for(workspace_id).settings()

    @router.put("/{workspace_id}/activity/settings")
    def set_activity_settings(workspace_id: str, body: ActivitySettings) -> dict[str, Any]:
        store = activity_for(workspace_id)
        with store.operation("设置活动详情保留", **body.model_dump()):
            return store.configure(**body.model_dump())

    @router.delete("/{workspace_id}/activity/details")
    def clear_activity_details(workspace_id: str) -> dict[str, Any]:
        store = activity_for(workspace_id)
        with store.operation("清理活动详情") as operation:
            removed = store.clear_details()
            operation.result = {"removed": removed}
        return {"removed": removed}

    @router.post("/{workspace_id}/activity/rebuild")
    def rebuild_activity(workspace_id: str) -> dict[str, bool]:
        store = activity_for(workspace_id)
        with store.operation("重建活动索引"):
            store.rebuild()
        return {"rebuilt": True}

    @router.get("/{workspace_id}/activity/attachments/{key}")
    def activity_attachment(workspace_id: str, key: str) -> object:
        return activity_for(workspace_id).detail_attachment(key)

    @router.get("/{workspace_id}/activity/export")
    def export_activity(
        workspace_id: str, query: Annotated[ActivityExport, Query()]
    ) -> StreamingResponse:
        return StreamingResponse(
            activity_for(workspace_id).export(**query.model_dump()),
            media_type="application/x-ndjson",
            headers={"Content-Disposition": 'attachment; filename="activity.jsonl"'},
        )

    @router.get("/{workspace_id}/activity/stream")
    async def stream_activity(
        workspace_id: str, request: Request, query: Annotated[ActivityQuery, Query()]
    ) -> StreamingResponse:
        store = activity_for(workspace_id)

        async def stream() -> AsyncIterator[str]:
            filters = query.model_dump()
            while not await request.is_disconnected():
                page = await asyncio.to_thread(store.query, **filters)
                yield f"id: {page['cursor']}\ndata: {json.dumps(page, ensure_ascii=False)}\n\n"
                filters["after"] = page["cursor"]
                filters["before"] = 0
                if not page["has_more"]:
                    await asyncio.sleep(1)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.get("/{workspace_id}/activity/{event_id}")
    def activity_detail(workspace_id: str, event_id: str) -> dict[str, Any]:
        return activity_for(workspace_id).detail(event_id)
