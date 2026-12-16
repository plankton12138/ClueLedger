"""写作工作台、全书结构、写作约定与修订学习接口。"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import replace
from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from hastings.workspace.chat.state import RecentWorkspaces, workspace_state_root
from hastings.workspace.core.atomic_io import RequestReceiptStore
from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.files.structure_document import BUDGET_LIMIT, check_budget
from hastings.workspace.files.structure_io import read_structure_state
from hastings.workspace.files.style_io import read_style_state, write_style_document
from hastings.workspace.files.workspace import Workspace
from hastings.workspace.ops.service_hub import WorkspaceServices
from hastings.workspace.revisions.analysis import RevisionAnalysisService, RevisionAnalysisStore
from hastings.workspace.revisions.apply import (
    apply_module_decisions,
    apply_structure_decisions,
)
from hastings.workspace.revisions.chapter_writing import (
    rename_chapter_file,
    rename_prose_file,
    save_chapter_prose,
)
from hastings.workspace.revisions.diff import active_hunk_ids
from hastings.workspace.revisions.memory import select_revision_memory
from hastings.workspace.revisions.models import (
    ChapterRenameRequest,
    ProseRenameRequest,
    ProseSaveRequest,
)
from hastings.workspace.revisions.store import MemoryStatus, RevisionRecord, RevisionStore
from hastings.workspace.revisions.vfs import _current_text_loader, render_revision_index_markdown
from hastings.workspace.revisions.writing_view import (
    ModelSupportView,
    WritingWorkbenchView,
    build_workbench,
    resolve_chapter,
)

__all__ = ["create_story_router"]


class RevisionMemoryUpdateRequest(BaseModel):
    model_config = {"extra": "forbid"}

    author_note: str | None = None
    memory_status: MemoryStatus | None = None
    selected_hunk_ids: list[str] | None = None
    tags: list[str] | None = None


def _revision_items(workspace: Workspace, records: list[RevisionRecord]) -> list[dict[str, Any]]:
    load = _current_text_loader(workspace)
    items = []
    for record in records:
        current = load(record.path)
        hunks = record.hunks
        active = active_hunk_ids(hunks, current) if current else set()
        items.append(
            {
                **record.summary(hunks=hunks),
                "active_hunk_count": len(active),
                "analyzable": bool(active),
            }
        )
    return items


def _revision_view(workspace: Workspace, record: RevisionRecord) -> dict[str, Any]:
    current = _current_text_loader(workspace)(record.path)
    hunks = record.hunks
    active = active_hunk_ids(hunks, current) if current else set()
    return {
        "revision": record.summary(hunks=hunks),
        "hunks": [{**h.to_dict(), "active": h.id in active} for h in hunks],
        "active_hunk_ids": sorted(active),
        "analyzable": bool(active),
        "current_text_available": bool(current),
    }


class StyleSaveRequest(BaseModel):
    model_config = {"extra": "forbid"}

    text: str
    expected_digest: str | None = Field(default=None, max_length=128)
    request_key: str = Field(default="", max_length=200)


class AnalysisStartRequest(BaseModel):
    model_config = {"extra": "forbid"}

    hunk_ids: list[str] = Field(default_factory=list, max_length=50)
    conversation_id: str = Field(default="", max_length=64)
    operation_id: str = Field(default="", max_length=64)
    request_key: str = Field(min_length=1, max_length=200)


class AnalysisApplyRequest(BaseModel):
    model_config = {"extra": "forbid"}

    text: str
    expected_digest: str | None = Field(default=None, max_length=128)
    decision_indexes: list[int] = Field(default_factory=list, max_length=50)
    request_key: str = Field(default="", max_length=200)


class SuggestionApplyRequest(BaseModel):
    model_config = {"extra": "forbid"}

    decision_indexes: list[int] = Field(default_factory=list, max_length=50)
    expected_digest: str | None = Field(default=None, max_length=128)
    request_key: str = Field(default="", max_length=200)


def create_story_router(
    workspaces: RecentWorkspaces, hub: WorkspaceServices | None = None
) -> APIRouter:
    router = APIRouter(prefix="/api/file-workspaces", tags=["story"])

    @router.get("/{workspace_id}/story/workbench", response_model=WritingWorkbenchView)
    async def read_workbench(
        workspace_id: str,
        chapter_id: str | None = Query(default=None, max_length=64),
        prose_path: str | None = Query(default=None, max_length=512),
    ) -> WritingWorkbenchView:
        workspace = workspaces.workspace(workspace_id)
        support = ModelSupportView(
            available=False, disabled_reason="当前没有可用模型", supported_assists=[]
        )
        if hub is not None:
            try:
                snapshot = hub.provider_factory()
            except Exception:
                snapshot = None
            else:
                assert snapshot is not None
                await snapshot.aclose()
                support = ModelSupportView(
                    available=True,
                    disabled_reason=None,
                    supported_assists=[
                        "chapter_direction",
                        "title",
                        "prose_draft",
                        "prose_continue",
                        "alignment_resolution",
                        "idea",
                        "module_content",
                        "next_action",
                    ],
                )
        return build_workbench(
            workspace,
            workspace_id=workspace_id,
            chapter_id=chapter_id,
            prose_path=prose_path,
            model_support=support,
        )

    @router.get("/{workspace_id}/story/structure")
    def get_structure(workspace_id: str) -> dict[str, Any]:
        """结构文档现状：全文、体量与预算占用。"""
        workspace = workspaces.workspace(workspace_id)
        state = read_structure_state(workspace)
        budget = check_budget(state.text)
        return {
            "exists": state.exists,
            "text": state.text,
            "digest": state.digest,
            "size": state.size,
            "within_budget": budget.ok,
            "budget_limit": BUDGET_LIMIT,
        }

    @router.put("/{workspace_id}/story/chapters/{chapter_id}")
    def put_chapter(
        workspace_id: str, chapter_id: str, body: ChapterRenameRequest
    ) -> dict[str, Any]:
        workspace = workspaces.workspace(workspace_id)
        result = rename_chapter_file(
            workspace,
            chapter_id=chapter_id,
            title=body.title,
            expected_plan_revision=body.expected_plan_revision,
        )
        return {
            "chapter_id": result.chapter_id,
            "title": result.title,
            "plan_revision": result.plan_revision,
            "change_id": "",
        }

    @router.put("/{workspace_id}/story/prose-title")
    def put_prose_title(workspace_id: str, body: ProseRenameRequest) -> dict[str, Any]:
        result = rename_prose_file(
            workspaces.workspace(workspace_id),
            path=body.path,
            title=body.title,
            expected_digest=body.expected_digest,
        )
        return {"path": result.path, "title": result.title, "digest": result.digest}

    @router.put("/{workspace_id}/story/chapters/{chapter_id}/prose")
    async def put_chapter_prose(
        workspace_id: str, chapter_id: str, body: ProseSaveRequest
    ) -> dict[str, Any]:
        workspace = workspaces.workspace(workspace_id)
        state_root = workspace_state_root(workspaces.root, workspace_id)
        result = await asyncio.to_thread(
            lambda: save_chapter_prose(
                workspace,
                state_root,
                chapter_id=chapter_id,
                text=body.text,
                expected_digest=body.expected_digest,
                request_key=body.request_key,
                draft_revision=body.draft_revision,
                edit_session_id=body.edit_session_id,
                author_note=body.author_note,
                tags=body.tags,
                source="author",
            )
        )
        return {
            "path": result.path,
            "prose_digest": result.prose_digest,
            "plan_revision": result.plan_revision,
            "committed_change_id": result.committed_change_id,
            "revision_id": result.revision_id or None,
            "index": None,
        }

    @router.get("/{workspace_id}/story/chapters/{chapter_id}/revisions")
    def list_chapter_revisions(workspace_id: str, chapter_id: str) -> dict[str, Any]:
        """按章列出修订；只有正文修改才在列表里。"""
        workspace = workspaces.workspace(workspace_id)
        entry, _ = resolve_chapter(workspace, chapter_id)
        state_root = workspace_state_root(workspaces.root, workspace_id)
        records = [
            record
            for record in RevisionStore(state_root).list(limit=None)
            if record.chapter_id == chapter_id or record.path == entry.path
        ][:50]
        items = _revision_items(workspace, records)
        return {"chapter_id": chapter_id, "path": entry.path, "items": items}

    @router.get("/{workspace_id}/story/revisions")
    def list_revisions(
        workspace_id: str,
        chapter_id: str | None = None,
        status: MemoryStatus | None = None,
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        workspace = workspaces.workspace(workspace_id)
        revisions = RevisionStore(workspace_state_root(workspaces.root, workspace_id))
        records = revisions.list(limit=None)
        if chapter_id is not None:
            try:
                entry, _ = resolve_chapter(workspace, chapter_id)
                resolved_path = entry.path
            except WorkspaceError:
                resolved_path = None
            records = [
                record
                for record in records
                if record.chapter_id == chapter_id
                or (resolved_path is not None and record.path == resolved_path)
            ]
        if status is not None:
            records = [rev for rev in records if rev.memory_status == status]
        items = _revision_items(workspace, records[:limit])
        return {"items": items, "total": len(records)}

    @router.get("/{workspace_id}/story/revisions/memory-preview")
    def memory_preview(workspace_id: str) -> dict[str, Any]:
        workspace = workspaces.workspace(workspace_id)
        revisions = RevisionStore(workspace_state_root(workspaces.root, workspace_id))
        selection = select_revision_memory(workspace, revisions)
        index = render_revision_index_markdown(
            revisions, current_text_loader=_current_text_loader(workspace)
        )
        return {**selection.to_dict(), "vfs_index_text": index}

    @router.patch("/{workspace_id}/story/revisions/{revision_id}/memory")
    def update_revision_memory(
        workspace_id: str, revision_id: str, body: RevisionMemoryUpdateRequest
    ) -> dict[str, Any]:
        workspace = workspaces.workspace(workspace_id)
        revisions = RevisionStore(workspace_state_root(workspaces.root, workspace_id))
        record = revisions.update_memory(revision_id, **body.model_dump())
        return _revision_view(workspace, record)

    @router.get("/{workspace_id}/story/revisions/{revision_id}")
    def read_revision(
        workspace_id: str, revision_id: str, conversation_id: str | None = None
    ) -> dict[str, Any]:
        """一次修订的完整差异；每个片段标明现在是否仍能在稿内确认。"""
        workspace = workspaces.workspace(workspace_id)
        state_root = workspace_state_root(workspaces.root, workspace_id)
        revisions = RevisionStore(state_root)
        record = revisions.require(revision_id)
        analyses = RevisionAnalysisStore(state_root).list_for_revision(
            revision_id, limit=1, conversation_id=conversation_id
        )
        return {
            **_revision_view(workspace, record),
            "latest_analysis": analyses[0].to_dict() if analyses else None,
        }

    @router.get("/{workspace_id}/story/style")
    def read_style(workspace_id: str) -> dict[str, Any]:
        workspace = workspaces.workspace(workspace_id)
        state = read_style_state(workspace)
        return {
            "path": "STYLE.md",
            "exists": state.exists,
            "text": state.text,
            "digest": state.digest,
            "size": state.size,
        }

    @router.put("/{workspace_id}/story/style")
    def put_style(workspace_id: str, body: StyleSaveRequest) -> dict[str, Any]:
        """作者直接保存整份写作约定；同键同内容返回原回执。"""
        workspace = workspaces.workspace(workspace_id)
        state_root = workspace_state_root(workspaces.root, workspace_id)
        receipts = RequestReceiptStore(
            state_root / "story" / "style-requests.json",
            prefix=".style-requests-",
        )
        text_digest = hashlib.sha256(body.text.encode("utf-8")).hexdigest()
        if body.request_key:
            with receipts.lock():
                prior = receipts.get(body.request_key)
                if prior is not None:
                    if prior.get("text_digest") == text_digest:
                        return {
                            "path": "STYLE.md",
                            "text": body.text,
                            "digest": prior.get("digest", ""),
                            "replayed": True,
                        }
                    raise WorkspaceError(
                        code="STYLE_REQUEST_CONFLICT",
                        where="STYLE.md",
                        why="同一个请求键已经保存过另一份内容",
                        fix="换一个请求键重新保存，避免把两次编辑合成一次",
                        details={"request_key": body.request_key},
                    )
        view = write_style_document(workspace, text=body.text, expected_digest=body.expected_digest)
        if body.request_key:
            with receipts.lock():
                receipts.put(
                    body.request_key,
                    {"text_digest": text_digest, "digest": view.digest},
                )
        return {
            "path": view.path,
            "text": view.text,
            "digest": view.digest,
            "replayed": False,
        }

    @router.post("/{workspace_id}/story/revisions/{revision_id}/analyses")
    async def start_revision_analysis(
        workspace_id: str, revision_id: str, body: AnalysisStartRequest
    ) -> dict[str, Any]:
        """从对话发起一次影响分析；同一请求键返回同一条分析。"""
        if hub is None:
            raise WorkspaceError(
                code="MODEL_UNAVAILABLE",
                where="修订分析",
                why="没有可用模型",
                fix="先在设置中完成模型连接与选择",
            )
        workspace = workspaces.workspace(workspace_id)
        service = RevisionAnalysisService(
            state_root=workspace_state_root(workspaces.root, workspace_id),
            workspace=workspace,
            provider_factory=hub.provider_factory,
            library=hub.library,
        )
        analysis = await service.start(
            revision_id=revision_id,
            conversation_id=body.conversation_id,
            operation_id=body.operation_id,
            hunk_ids=body.hunk_ids,
            request_key=body.request_key,
        )
        return analysis.to_dict()

    @router.get("/{workspace_id}/story/revision-analyses/{analysis_id}")
    def read_revision_analysis(workspace_id: str, analysis_id: str) -> dict[str, Any]:
        """分析状态与判断；作者刷新后从原回执继续查看。"""
        workspace = workspaces.workspace(workspace_id)
        service = RevisionAnalysisService(
            state_root=workspace_state_root(workspaces.root, workspace_id),
            workspace=workspace,
            library=hub.library if hub is not None else None,
        )
        return service.read(analysis_id).to_dict()

    @router.post("/{workspace_id}/story/revision-analyses/{analysis_id}/applications")
    def apply_revision_analysis(
        workspace_id: str, analysis_id: str, body: AnalysisApplyRequest
    ) -> dict[str, Any]:
        """把作者确认的写作约定建议写回 `STYLE.md`。"""
        workspace = workspaces.workspace(workspace_id)
        state_root = workspace_state_root(workspaces.root, workspace_id)
        service = RevisionAnalysisService(
            state_root=state_root,
            workspace=workspace,
            library=hub.library if hub is not None else None,
        )
        analysis = service.read(analysis_id)
        if analysis.status != "ready":
            raise WorkspaceError(
                code="REVISION_ANALYSIS_NOT_READY",
                where=f"修订分析/{analysis_id}",
                why="这次分析还没有完成",
                fix="等待分析结束，或从原对话重新发起",
                details={"status": analysis.status},
            )
        chosen: set[int] = set()
        for index in body.decision_indexes:
            if 0 <= index < len(analysis.decisions):
                chosen.add(index)
        style_indexes = [index for index in chosen if analysis.decisions[index].target == "style"]
        receipts: list[dict[str, Any]] = []
        if not style_indexes:
            return {
                "analysis_id": analysis_id,
                "style": None,
                "decision_indexes": [],
                "message": "没有选择写入写作约定的建议",
            }
        previous = read_style_state(workspace)
        expected = body.expected_digest if body.expected_digest is not None else previous.digest
        view = write_style_document(workspace, text=body.text, expected_digest=expected)
        updated = replace(
            analysis,
            decisions=[
                replace(decision, applied=True) if index in style_indexes else decision
                for index, decision in enumerate(analysis.decisions)
            ],
        )
        RevisionAnalysisStore(state_root).save(updated)
        receipts.append(
            {
                "target": "style",
                "path": view.path,
                "digest_before": previous.digest,
                "digest_after": view.digest,
                "decision_indexes": style_indexes,
            }
        )
        return {
            "analysis_id": analysis_id,
            "style": {"path": view.path, "digest": view.digest, "text": view.text},
            "receipts": receipts,
            "decision_indexes": style_indexes,
        }

    @router.post("/{workspace_id}/story/revision-analyses/{analysis_id}/structure-applications")
    def apply_structure_analysis(
        workspace_id: str, analysis_id: str, body: SuggestionApplyRequest
    ) -> dict[str, Any]:
        """把作者勾选的结构建议写入 `STRUCTURE.md`；应用前再核对一次结构指纹。"""
        workspace = workspaces.workspace(workspace_id)
        state_root = workspace_state_root(workspaces.root, workspace_id)
        result = apply_structure_decisions(
            RevisionAnalysisStore(state_root),
            workspace,
            analysis_id=analysis_id,
            decision_indexes=body.decision_indexes,
            expected_digest=body.expected_digest,
        )
        return {
            "analysis": result.analysis.to_dict(),
            "structure": {
                "path": result.view.path,
                "digest": result.view.digest,
                "text": result.view.text,
            },
            "decision_indexes": result.applied_indexes,
        }

    @router.post("/{workspace_id}/story/revision-analyses/{analysis_id}/module-applications")
    def apply_module_analysis(
        workspace_id: str, analysis_id: str, body: SuggestionApplyRequest
    ) -> dict[str, Any]:
        """把作者勾选的模块条目建议写成作品专用版本；不改模块库头版本。"""
        if hub is None or hub.library is None:
            raise WorkspaceError(
                code="MODULE_CHANGE_TARGET_INVALID",
                where="修订分析",
                why="当前会话没有可用的模块库",
                fix="在设置中检查模块库位置后重试",
            )
        workspace = workspaces.workspace(workspace_id)
        state_root = workspace_state_root(workspaces.root, workspace_id)
        result = apply_module_decisions(
            RevisionAnalysisStore(state_root),
            workspace,
            hub.library,
            analysis_id=analysis_id,
            decision_indexes=body.decision_indexes,
            expected_digest=body.expected_digest,
        )
        return {
            "analysis": result.analysis.to_dict(),
            "change_set_id": result.change_set_id,
            "assembly": result.assembly,
            "decision_indexes": result.applied_indexes,
        }

    return router
