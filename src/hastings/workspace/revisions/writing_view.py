"""写作工作台只读投影，直接从正文目录与全书结构构建。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field

from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.files.structure_io import read_structure_state
from hastings.workspace.files.workspace import FileEntry, Workspace
from hastings.workspace.revisions.store import chapter_id_for_path

__all__ = [
    "ChapterPlanView",
    "ChapterSummary",
    "ChapterView",
    "ModelSupportView",
    "WritingBookView",
    "WritingProseView",
    "WritingWorkbenchView",
    "build_workbench",
    "catalog_chapters",
    "plan_revision_for",
    "resolve_chapter",
]


class ChapterPlanView(BaseModel):
    id: str
    order: int
    title: str | None
    prose_path: str | None
    moves: list[dict[str, object]] = Field(default_factory=list)


class ChapterSummary(BaseModel):
    id: str
    order: int
    title: str | None
    summary: str = ""
    prose_path: str | None


class WritingBookView(BaseModel):
    structure_exists: bool
    chapters: list[ChapterSummary]
    information_threads: list[dict[str, object]] = Field(default_factory=list)
    unplanned_prose: list[dict[str, object]] = Field(default_factory=list)


class WritingProseView(BaseModel):
    path: str
    digest: str
    text: str
    editable: Literal[False] = False


class ChapterView(BaseModel):
    plan: ChapterPlanView | None
    prose: WritingProseView | None
    index: None = None


class ModelSupportView(BaseModel):
    available: bool = False
    disabled_reason: str | None = "模型辅助尚未接入"
    supported_assists: list[str] = Field(default_factory=list)


class WritingWorkbenchView(BaseModel):
    workspace_id: str
    selection: dict[str, str]
    plan_revision: str | None
    book: WritingBookView
    chapter: ChapterView | None
    model_support: ModelSupportView
    view_revision: str


def catalog_chapters(workspace: Workspace) -> list[tuple[FileEntry, ChapterSummary]]:
    """把 `正文/*.md` 映射为按章序排列的章节条目。"""
    entries = [entry for entry in workspace.catalog().chapters if entry.exists]
    rows: list[tuple[FileEntry, ChapterSummary]] = []
    for idx, entry in enumerate(entries):
        order = (
            entry.chapter_number - 1
            if entry.chapter_number is not None and entry.chapter_number > 0
            else idx
        )
        summary = ChapterSummary(
            id=chapter_id_for_path(entry.path),
            order=order,
            title=entry.title or entry.display_title,
            summary="",
            prose_path=entry.path,
        )
        rows.append((entry, summary))
    rows.sort(key=lambda item: (item[1].order, item[1].prose_path or ""))
    return rows


def plan_revision_for(chapters: Sequence[ChapterSummary]) -> str | None:
    """按当前章节列表生成乐观并发版本；空书返回 None。"""
    if not chapters:
        return None
    payload = [
        {"id": item.id, "path": item.prose_path, "title": item.title}
        for item in chapters
    ]
    return f"plan_{_digest(payload)[:24]}"


def resolve_chapter(workspace: Workspace, chapter_id: str) -> tuple[FileEntry, ChapterSummary]:
    """按章节标识解析对应的正文文件条目，找不到时抛出 CHAPTER_NOT_FOUND。"""
    for entry, summary in catalog_chapters(workspace):
        if summary.id == chapter_id:
            return entry, summary
    raise WorkspaceError(
        code="CHAPTER_NOT_FOUND",
        where=f"章节/{chapter_id}",
        why="章节不存在",
        fix="刷新工作台后重新选择章节",
        details={"chapter_id": chapter_id},
    )


def build_workbench(
    workspace: Workspace,
    *,
    workspace_id: str,
    chapter_id: str | None = None,
    prose_path: str | None = None,
    model_support: ModelSupportView | None = None,
) -> WritingWorkbenchView:
    """生成全书或章节投影；选择不改变任何正式内容。"""
    if chapter_id is not None and prose_path is not None:
        raise WorkspaceError(
            code="STORY_QUERY_CONFLICT",
            where="story.workbench",
            why="一次只能选择章节或正文路径",
            fix="去掉其中一个查询参数后重试",
        )
    chapter_rows = catalog_chapters(workspace)
    summaries = [summary for _, summary in chapter_rows]
    plan_revision = plan_revision_for(summaries)
    book = WritingBookView(
        structure_exists=read_structure_state(workspace).exists,
        chapters=summaries,
    )
    chapter: ChapterView | None = None
    selection: dict[str, str] = {"kind": "book"}
    prose_digest: str | None = None

    if prose_path is not None:
        matched = next(
            (row for row in chapter_rows if row[0].path == prose_path),
            None,
        )
        if matched is not None:
            entry, summary = matched
            selection = {"kind": "chapter", "chapter_id": summary.id}
            chapter = _chapter_view(workspace, entry, summary)
            prose_digest = chapter.prose.digest if chapter.prose is not None else None
        else:
            selection = {"kind": "prose", "prose_path": prose_path}
            chapter = _prose_only_view(workspace, prose_path)
            if chapter.prose is not None:
                prose_digest = chapter.prose.digest
    elif chapter_id is not None:
        entry, summary = resolve_chapter(workspace, chapter_id)
        selection = {"kind": "chapter", "chapter_id": chapter_id}
        chapter = _chapter_view(workspace, entry, summary)
        prose_digest = chapter.prose.digest if chapter.prose is not None else None

    return WritingWorkbenchView(
        workspace_id=workspace_id,
        selection=selection,
        plan_revision=plan_revision,
        book=book,
        chapter=chapter,
        model_support=model_support or ModelSupportView(),
        view_revision=_digest(
            {
                "selection": selection,
                "plan_revision": plan_revision,
                "prose_digest": prose_digest,
            }
        ),
    )


def _chapter_view(
    workspace: Workspace,
    entry: FileEntry,
    summary: ChapterSummary,
) -> ChapterView:
    prose: WritingProseView | None = None
    try:
        view = workspace.read(entry.path)
    except WorkspaceError:
        view = None
    if view is not None:
        prose = WritingProseView(
            path=view.path,
            digest=view.digest,
            text=view.text,
        )
    return ChapterView(
        plan=ChapterPlanView(
            id=summary.id,
            order=summary.order,
            title=summary.title,
            prose_path=summary.prose_path,
        ),
        prose=prose,
        index=None,
    )


def _prose_only_view(workspace: Workspace, prose_path: str) -> ChapterView:
    view = workspace.read(prose_path)
    return ChapterView(
        plan=None,
        prose=WritingProseView(
            path=view.path,
            digest=view.digest,
            text=view.text,
        ),
        index=None,
    )


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
