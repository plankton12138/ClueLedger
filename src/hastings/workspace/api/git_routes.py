"""作品 Git 版本控制路由。"""

from __future__ import annotations

from fastapi import APIRouter, Query

from hastings.workspace.api.models import (
    GitCommitView,
    GitDiffView,
    GitLogView,
    GitStatusView,
    RecordedView,
    RecordRequest,
    RevertRequest,
    git_status_view,
)
from hastings.workspace.files.git import GitRepo
from hastings.workspace.ops.service_hub import WorkspaceServices


def register_git_routes(router: APIRouter, hub: WorkspaceServices) -> None:
    """挂载状态、差异、提交日志、初始化、补记与撤销路由。"""
    workspaces = hub.workspaces
    activity_for = hub.activity_for

    @router.get("/{workspace_id}/git/status", response_model=GitStatusView)
    def git_status(workspace_id: str) -> GitStatusView:
        return git_status_view(GitRepo(workspaces.workspace(workspace_id).root))

    @router.get("/{workspace_id}/git/diff", response_model=GitDiffView)
    def git_diff(workspace_id: str) -> GitDiffView:
        """工作区相对 HEAD 的差异。"""
        repo = GitRepo(workspaces.workspace(workspace_id).root)
        return GitDiffView(diff=repo.diff())

    @router.get("/{workspace_id}/git/log", response_model=GitLogView)
    def git_log(workspace_id: str, limit: int = Query(default=50, ge=1, le=200)) -> GitLogView:
        repo = GitRepo(workspaces.workspace(workspace_id).root)
        return GitLogView(
            commits=[
                GitCommitView(commit=commit.sha, at=commit.committed_at, subject=commit.subject)
                for commit in repo.log(limit)
            ]
        )

    @router.get("/{workspace_id}/git/commits/{commit}/diff", response_model=GitDiffView)
    def git_commit_diff(workspace_id: str, commit: str) -> GitDiffView:
        repo = GitRepo(workspaces.workspace(workspace_id).root)
        return GitDiffView(diff=repo.commit_diff(commit), paths=list(repo.commit_paths(commit)))

    @router.post("/{workspace_id}/git/init", response_model=GitStatusView)
    def git_init(workspace_id: str) -> GitStatusView:
        """对已有目录启用版本记录：初始化并记录当前内容作为基线。"""
        repo = GitRepo(workspaces.workspace(workspace_id).root)
        with activity_for(workspace_id).operation("启用版本记录"):
            repo.init()
        return git_status_view(repo)

    @router.post("/{workspace_id}/git/record", response_model=RecordedView)
    def git_record(workspace_id: str, body: RecordRequest | None = None) -> RecordedView:
        """单独补记未记录的改动：只执行 Git，不调用模型。"""
        message = (body.message.strip() if body else "") or "补记：应用之外的改动"
        with activity_for(workspace_id).operation("补记版本", summary=message) as operation:
            commit = GitRepo(workspaces.workspace(workspace_id).root).record(message)
            operation.result = {"commit": commit}
        return RecordedView(commit=commit)

    @router.post("/{workspace_id}/git/revert", response_model=RecordedView)
    def git_revert(workspace_id: str, body: RevertRequest) -> RecordedView:
        """撤销指定提交（必须是 HEAD）；生成反向提交，不改写历史。"""
        with activity_for(workspace_id).operation(
            "撤销版本", target_commit=body.commit
        ) as operation:
            commit = GitRepo(workspaces.workspace(workspace_id).root).revert_latest(body.commit)
            operation.result = {"commit": commit}
        return RecordedView(commit=commit or None)
