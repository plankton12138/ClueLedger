"""作品目录管理、文件读写、搜索、阅读位置与检查报告路由。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, Query

from hastings.workspace.api.models import (
    CatalogView,
    DefaultLocationView,
    DeleteWorkspaceRequest,
    FileViewResponse,
    OpenWorkspaceRequest,
    PickDirectoryRequest,
    PickedDirectoryView,
    PruneWorkspacesView,
    RemovedWorkspaceView,
    RenamedWorkspaceView,
    RenameWorkspaceRequest,
    ReviewListView,
    SearchHitView,
    SearchResponse,
    WorkspaceView,
    entry_view,
    review_item_view,
    workspace_view,
)
from hastings.workspace.chat.review import ReviewStore
from hastings.workspace.chat.state import (
    ConversationUiStore,
    WorkspaceBinding,
    workspace_state_root,
)
from hastings.workspace.core.deletion import delete_workspace_files
from hastings.workspace.core.directory_dialog import DirectoryPickerError, pick_directory
from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.core.locations import (
    default_data_root,
    default_workspace_root,
    documents_dir,
)
from hastings.workspace.files.git import GitRepo
from hastings.workspace.files.reading_position import ReadingPosition, read_position, save_position
from hastings.workspace.files.workspace import STRUCTURE_PATH, Workspace
from hastings.workspace.ops.service_hub import WorkspaceServices


def _managed_disabled(where: str) -> WorkspaceError:
    return WorkspaceError(
        code="WORKSPACE_SERVER_MANAGED",
        where=where,
        why="server 模式不支持本地目录选择或任意路径打开",
        fix="从作品列表新建或打开作品",
    )


def register_workspace_routes(
    router: APIRouter,
    hub: WorkspaceServices,
    ui_stores: dict[str, ConversationUiStore],
    ensure_idle: Callable[[str, WorkspaceBinding, str], None],
) -> None:
    """挂载作品目录 CRUD、文件读取与搜索路由。"""
    workspaces = hub.workspaces
    activity_lock = hub.lock

    @router.get("", response_model=list[WorkspaceView])
    def list_workspaces() -> list[WorkspaceView]:
        return [workspace_view(binding) for binding in workspaces.recent()]

    @router.delete("/stale", response_model=PruneWorkspacesView)
    def prune_stale_workspaces() -> PruneWorkspacesView:
        """清掉目录已不存在的登记；作品目录本身不受影响。"""
        removed = workspaces.prune_missing()
        return PruneWorkspacesView(
            removed=[workspace_view(binding) for binding in removed],
            workspaces=[workspace_view(binding) for binding in workspaces.recent()],
        )

    @router.delete("/{workspace_id}", response_model=RemovedWorkspaceView)
    async def remove_workspace(
        workspace_id: str, body: DeleteWorkspaceRequest
    ) -> RemovedWorkspaceView:
        """明确确认后删除作品目录和应用记录；与轮次受理在同一事件循环中执行。"""
        binding = workspaces.get(workspace_id)
        ensure_idle(workspace_id, binding, "workspace.remove")
        if workspaces.managed:
            try:
                with activity_lock:
                    removed = workspaces.remove_managed(workspace_id)
            finally:
                hub.forget(workspace_id)
                ui_stores.pop(workspace_id, None)
            return RemovedWorkspaceView(
                removed=workspace_view(removed),
                workspaces=[workspace_view(item) for item in workspaces.recent()],
            )
        protected = [
            Path.home(),
            Path.cwd(),
            documents_dir() or Path.home(),
            default_data_root(),
            default_workspace_root(),
            default_data_root() / "ModuleLibrary",
            workspaces.root,
            *[Path(item.path) for item in workspaces.recent() if item.id != workspace_id],
        ]
        library = hub.library
        if library is not None:
            protected.append(library.root)
        try:
            with activity_lock:
                delete_workspace_files(
                    Path(binding.path),
                    workspace_state_root(workspaces.root, workspace_id),
                    confirmed_path=body.confirmed_path,
                    protected_roots=protected,
                )
                removed = workspaces.unbind(workspace_id)
        finally:
            hub.forget(workspace_id)
            ui_stores.pop(workspace_id, None)
        return RemovedWorkspaceView(
            removed=workspace_view(removed),
            workspaces=[workspace_view(item) for item in workspaces.recent()],
        )

    @router.patch("/{workspace_id}", response_model=RenamedWorkspaceView)
    def rename_workspace(workspace_id: str, body: RenameWorkspaceRequest) -> RenamedWorkspaceView:
        """重命名作品目录，并把应用内状态迁到新路径对应的登记下。"""
        binding = workspaces.get(workspace_id)
        ensure_idle(workspace_id, binding, "workspace.rename")
        with activity_lock:
            renamed = workspaces.rename(workspace_id, body.name)
        with activity_lock:
            for key in {workspace_id, renamed.id}:
                hub.forget(key)
                ui_stores.pop(key, None)
        return RenamedWorkspaceView(
            workspace=workspace_view(renamed),
            workspaces=[workspace_view(item) for item in workspaces.recent()],
        )

    @router.get("/default-location", response_model=DefaultLocationView)
    def default_location() -> DefaultLocationView:
        """新作品默认归入文档 / ClueLedger / 作品；只查询，不创建目录。"""
        if workspaces.managed:
            raise _managed_disabled("workspace.default_location")
        return DefaultLocationView(root=str(default_workspace_root()))

    @router.post("/pick-directory", response_model=PickedDirectoryView)
    async def choose_directory(body: PickDirectoryRequest | None = None) -> PickedDirectoryView:
        """在运行应用的这台机器上弹出系统文件夹选择框；取消返回 null。"""
        if workspaces.managed:
            raise _managed_disabled("workspace.pick_directory")
        initial: Path | None = None
        if body is not None and body.initial.strip():
            candidate = Path(body.initial).expanduser()
            initial = candidate if candidate.is_dir() else None
        try:
            chosen = await asyncio.to_thread(pick_directory, initial=initial)
        except DirectoryPickerError as exc:
            raise WorkspaceError(
                code=exc.code,
                where="workspace.pick_directory",
                why=exc.why,
                fix=exc.fix,
            ) from exc
        return PickedDirectoryView(path=str(chosen) if chosen is not None else None)

    @router.post("", response_model=WorkspaceView)
    def open_workspace(body: OpenWorkspaceRequest) -> WorkspaceView:
        if workspaces.managed:
            return workspace_view(workspaces.open_managed(name=body.name, create=body.create))
        if not body.path:
            raise WorkspaceError(
                code="WORKSPACE_NOT_FOUND",
                where="workspace.open",
                why="没有给出作品目录",
                fix="通过作品位置选择文件夹后重试",
            )
        target = Path(body.path).expanduser()
        if body.create:
            Workspace.create(target, exclusive=True)
            GitRepo(target).init()
        else:
            Workspace.open(target)
        return workspace_view(workspaces.bind(target))

    @router.get("/{workspace_id}/files", response_model=CatalogView)
    def list_files(workspace_id: str) -> CatalogView:
        catalog = workspaces.workspace(workspace_id).catalog()
        return CatalogView(
            chapters=[entry_view(entry) for entry in catalog.chapters],
            documents=[entry_view(entry) for entry in catalog.documents],
        )

    @router.get("/{workspace_id}/reading-position", response_model=ReadingPosition)
    async def get_reading_position(workspace_id: str) -> ReadingPosition:
        with activity_lock:
            return read_position(
                workspaces.workspace(workspace_id),
                workspace_state_root(workspaces.root, workspace_id),
            )

    @router.patch("/{workspace_id}/reading-position", response_model=ReadingPosition)
    async def patch_reading_position(workspace_id: str, body: ReadingPosition) -> ReadingPosition:
        with activity_lock:
            return save_position(
                workspaces.workspace(workspace_id),
                workspace_state_root(workspaces.root, workspace_id),
                body,
            )

    @router.get("/{workspace_id}/file", response_model=FileViewResponse)
    def read_file(workspace_id: str, path: str = Query(min_length=1)) -> FileViewResponse:
        workspace = workspaces.workspace(workspace_id)
        try:
            view_file = workspace.read(path)
        except WorkspaceError as error:
            if path == STRUCTURE_PATH and error.code == "FILE_NOT_FOUND":
                entry = workspace.describe(path)
                return FileViewResponse(
                    path=STRUCTURE_PATH,
                    kind=entry.kind,
                    title=entry.title,
                    display_title=entry.display_title,
                    text="",
                    display_text="",
                    digest="",
                    size=0,
                    metadata_warnings=[],
                )
            raise
        entry = workspace.describe(path)
        return FileViewResponse(
            path=view_file.path,
            kind=entry.kind,
            title=entry.title,
            display_title=entry.display_title,
            text=view_file.text,
            display_text=view_file.display_text,
            digest=view_file.digest,
            size=view_file.size,
            chapter_number=entry.chapter_number,
            chapter_type=entry.chapter_type,
            metadata_warnings=list(entry.metadata_warnings),
        )

    @router.get("/{workspace_id}/search", response_model=SearchResponse)
    def search(
        workspace_id: str,
        q: str = Query(min_length=1),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> SearchResponse:
        result = workspaces.workspace(workspace_id).search(q, limit=limit)
        return SearchResponse(
            hits=[
                SearchHitView(path=hit.path, line=hit.line, text=hit.text) for hit in result.hits
            ],
            unreadable=list(result.unreadable),
            truncated=result.truncated,
        )

    @router.get("/{workspace_id}/reviews", response_model=ReviewListView)
    def list_reviews(
        workspace_id: str, path: str | None = Query(default=None, min_length=1)
    ) -> ReviewListView:
        """历史检查报告；过期或源文件已删除的报告只标记状态，不重跑模型。"""
        workspace = workspaces.workspace(workspace_id)
        store = ReviewStore(workspace_state_root(workspaces.root, workspace_id))
        return ReviewListView(
            items=[review_item_view(report) for report in store.reports(workspace, path=path)]
        )
