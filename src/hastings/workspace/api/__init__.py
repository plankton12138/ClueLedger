"""文件工作区路由装配与统一错误处理器。"""

from __future__ import annotations

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse

from hastings.workspace.api.activity_routes import register_activity_routes
from hastings.workspace.api.chat_routes import register_chat_routes
from hastings.workspace.api.git_routes import register_git_routes
from hastings.workspace.api.models import (
    ActiveTurnView,
    ContextInput,
)
from hastings.workspace.api.workspaces import register_workspace_routes
from hastings.workspace.chat.service import TurnService
from hastings.workspace.chat.state import (
    ConversationUiStore,
    WorkspaceBinding,
    workspace_state_root,
)
from hastings.workspace.core.errors import WorkspaceError, status_for_code
from hastings.workspace.ops.service_hub import WorkspaceServices

__all__ = [
    "ContextInput",
    "PREFIX",
    "create_file_workspace_router",
    "register_workspace_error_handlers",
]

PREFIX = "/api/file-workspaces"


def create_file_workspace_router(hub: WorkspaceServices) -> APIRouter:
    """装配文件工作区路由，按作品、Git、活动与对话四个子模块分别注册。"""
    router = APIRouter(prefix=PREFIX, tags=["file-workspaces"])
    workspaces = hub.workspaces
    run_registry = hub.run_registry
    ui_stores: dict[str, ConversationUiStore] = {}

    def ensure_idle(workspace_id: str, binding: WorkspaceBinding, where: str) -> None:
        """作品还有一轮在写时，不允许删除或改名，避免运行中的轮次失去落脚点。"""
        del binding
        service = hub.cached_service(workspace_id)
        running = service is not None and service.active_turn() is not None
        root = workspaces.disk_root(workspace_id)
        if running or (run_registry is not None and run_registry.is_busy(root)):
            raise WorkspaceError(
                code="WORKSPACE_BUSY_CONFLICT",
                where=where,
                why="这部作品还有一轮正在运行",
                fix="先停止或等待这一轮结束，再整理作品",
                details={"id": workspace_id},
            )

    def ui_for(workspace_id: str) -> ConversationUiStore:
        workspaces.get(workspace_id)
        cached = ui_stores.get(workspace_id)
        if cached is not None:
            return cached
        store = ConversationUiStore(workspace_state_root(workspaces.root, workspace_id))
        ui_stores[workspace_id] = store
        return store

    def active_view(
        service: TurnService, conversation_id: str | None = None
    ) -> ActiveTurnView | None:
        active = service.active_turn()
        if active is None:
            return None
        if conversation_id is not None and active.conversation_id != conversation_id:
            return None
        return ActiveTurnView(
            conversation_id=active.conversation_id,
            turn_id=active.turn_id,
            state=active.state,
            model=active.model,
            connection=active.connection,
            started_at=active.started_at,
            operation_id=active.operation_id,
        )

    register_workspace_routes(router, hub, ui_stores, ensure_idle)
    register_git_routes(router, hub)
    register_activity_routes(router, hub)
    register_chat_routes(router, hub, ui_for, active_view)
    return router


def register_workspace_error_handlers(app: FastAPI) -> None:
    """把文件工作区错误映射为统一信封。"""

    async def handler(request: Request, exc: Exception) -> JSONResponse:
        del request
        assert isinstance(exc, WorkspaceError)
        return JSONResponse(status_code=status_for_code(exc.code), content=_error_body(exc))

    app.add_exception_handler(WorkspaceError, handler)


def _error_body(exc: WorkspaceError) -> dict[str, object]:
    return {
        "error": {
            "code": exc.code,
            "where": exc.where,
            "why": exc.why,
            "fix": exc.fix,
            "details": dict(exc.details),
        }
    }
