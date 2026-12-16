"""整章正文保存与标题更新，直接读写正文文件与台账。"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from hastings.workspace.core.atomic_io import RequestReceiptStore
from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.files.prose_ledger import (
    LEDGER_FILENAME,
    load_ledger,
    record_chapter,
    remove_chapter,
    save_ledger,
)
from hastings.workspace.files.workspace import (
    Workspace,
    digest_bytes,
    has_chapter_content,
    normalize_newlines,
)
from hastings.workspace.revisions.store import (
    RevisionSource,
    RevisionStore,
    normalize_memory,
    record_prose_revision,
)
from hastings.workspace.revisions.writing_view import (
    catalog_chapters,
    plan_revision_for,
    resolve_chapter,
)

__all__ = [
    "ChapterRenameResult",
    "ProseRenameResult",
    "ProseSaveResult",
    "rename_chapter_file",
    "rename_prose_file",
    "save_chapter_prose",
]

_HEADING_RE = re.compile(r"^#\s+.+$")


@dataclass(frozen=True)
class ProseSaveResult:
    path: str
    prose_digest: str
    plan_revision: str | None
    committed_change_id: str
    revision_id: str = ""


@dataclass(frozen=True)
class ChapterRenameResult:
    chapter_id: str
    title: str | None
    path: str
    plan_revision: str
    digest: str


@dataclass(frozen=True)
class ProseRenameResult:
    path: str
    title: str
    digest: str


def save_chapter_prose(
    workspace: Workspace,
    state_root: Path,
    *,
    chapter_id: str,
    text: str,
    expected_digest: str,
    request_key: str,
    draft_revision: str = "",
    edit_session_id: str = "",
    source: RevisionSource = "author",
    author_message: str = "",
    author_note: str = "",
    tags: Sequence[str] = (),
) -> ProseSaveResult:
    """整章保存：校验正文摘要，原子写入文件，并同步台账与修订记录。"""
    del draft_revision
    note, labels = normalize_memory(author_note, tags)
    entry, _ = resolve_chapter(workspace, chapter_id)
    if edit_session_id and not re.fullmatch(r"[A-Za-z0-9_:-]{1,128}", edit_session_id):
        raise WorkspaceError(
            code="PROSE_SAVE_INVALID",
            where=entry.path,
            why="编辑会话标识格式无效",
            fix="请刷新页面后重试保存",
        )
    normalized = normalize_newlines(text)
    text_digest = digest_bytes(normalized.encode("utf-8"))
    receipts = RequestReceiptStore(
        Path(state_root) / "story" / "prose-save-requests.json",
        prefix=".prose-requests-",
    )

    with receipts.lock():
        prior = receipts.get(request_key)
        if prior is not None:
            if (
                prior.get("chapter_id") == chapter_id
                and prior.get("edit_session_id", "") == edit_session_id
                and prior.get("text_digest") == text_digest
                and prior.get("author_note", "") == note
                and prior.get("tags", []) == list(labels)
            ):
                plan_rev = plan_revision_for([s for _, s in catalog_chapters(workspace)])
                return ProseSaveResult(
                    path=str(prior.get("path") or entry.path),
                    prose_digest=str(prior.get("prose_digest") or text_digest),
                    plan_revision=plan_rev,
                    committed_change_id=str(prior.get("committed_change_id") or ""),
                    revision_id=str(prior.get("revision_id") or ""),
                )
            raise WorkspaceError(
                code="PROSE_SAVE_REQUEST_CONFLICT",
                where=entry.path,
                why="同一个请求键已经用于不同的编辑会话、正文、批注或标签",
                fix="换一个新的请求键再保存，避免覆盖前一次提交",
                details={"request_key": request_key},
            )

        view = workspace.read(entry.path)
        if view.digest != expected_digest:
            raise WorkspaceError(
                code="PROSE_DIGEST_MISMATCH",
                where=entry.path,
                why="正文在本次写入之前已被修改",
                fix="比较当前版本与本地草稿后再保存，不要用旧内容覆盖",
                details={
                    "path": entry.path,
                    "current_digest": view.digest,
                    "current_text": view.text,
                },
            )

        plan_rev = plan_revision_for([s for _, s in catalog_chapters(workspace)])
        if view.text == normalized:
            return ProseSaveResult(
                path=entry.path,
                prose_digest=view.digest,
                plan_revision=plan_rev,
                committed_change_id="",
                revision_id="",
            )

        updated = workspace.write(entry.path, normalized, expected_digest=view.digest)
        if entry.chapter_number is not None:
            ledger_path = workspace.root / LEDGER_FILENAME
            ledger = load_ledger(ledger_path)
            next_ledger = (
                record_chapter(ledger, entry.chapter_number, updated.digest)
                if has_chapter_content(normalized)
                else remove_chapter(ledger, entry.chapter_number)
            )
            save_ledger(ledger_path, next_ledger)

        change_id = f"change_{uuid4().hex[:16]}"
        revision = record_prose_revision(
            RevisionStore(state_root),
            chapter_id=chapter_id,
            path=entry.path,
            before_text=view.text,
            after_text=normalized,
            before_digest=view.digest,
            after_digest=updated.digest,
            change_id=change_id,
            edit_session_id=edit_session_id,
            source=source,
            author_message=author_message,
            author_note=note,
            tags=labels,
        )
        revision_id = revision.id if revision is not None else ""
        if request_key:
            receipts.put(
                request_key,
                {
                    "chapter_id": chapter_id,
                    "edit_session_id": edit_session_id,
                    "path": entry.path,
                    "text_digest": text_digest,
                    "author_note": note,
                    "tags": list(labels),
                    "prose_digest": updated.digest,
                    "committed_change_id": change_id,
                    "revision_id": revision_id,
                },
            )

        next_plan_rev = plan_revision_for([s for _, s in catalog_chapters(workspace)])
        return ProseSaveResult(
            path=entry.path,
            prose_digest=updated.digest,
            plan_revision=next_plan_rev,
            committed_change_id=change_id,
            revision_id=revision_id,
        )


def rename_chapter_file(
    workspace: Workspace,
    *,
    chapter_id: str,
    title: str | None,
    expected_plan_revision: str | None = None,
) -> ChapterRenameResult:
    """更新章节文件首行一级标题，保持文件名不变。"""
    entry, summary = resolve_chapter(workspace, chapter_id)
    current_plan_rev = plan_revision_for([s for _, s in catalog_chapters(workspace)])
    if expected_plan_revision and current_plan_rev != expected_plan_revision:
        raise WorkspaceError(
            code="STORY_REVISION_CONFLICT",
            where=f"章节/{chapter_id}",
            why=f"章节目录版本已更新：{expected_plan_revision} → {current_plan_rev}",
            fix="刷新目录后重新修改章节名",
            details={"expected": expected_plan_revision, "current": current_plan_rev},
        )
    clean_title = (title or "").strip()
    heading = clean_title or f"第{summary.order + 1}章"
    view = workspace.read(entry.path)
    updated_text = _replace_heading(view.text, heading)
    updated = (
        workspace.write(entry.path, updated_text, expected_digest=view.digest)
        if updated_text != view.text
        else view
    )
    next_plan_rev = plan_revision_for([s for _, s in catalog_chapters(workspace)]) or ""
    return ChapterRenameResult(
        chapter_id=chapter_id,
        title=clean_title or None,
        path=entry.path,
        plan_revision=next_plan_rev,
        digest=updated.digest,
    )


def rename_prose_file(
    workspace: Workspace,
    *,
    path: str,
    title: str,
    expected_digest: str,
) -> ProseRenameResult:
    """按路径与摘要前提更新正文首行一级标题。"""
    clean_title = title.strip()
    if not clean_title:
        raise WorkspaceError(
            code="PROSE_TITLE_INVALID",
            where=path,
            why="章节名不能为空",
            fix="填写新的章节名后再保存",
            details={"path": path},
        )
    view = workspace.read(path)
    updated_text = _replace_heading(view.text, clean_title)
    updated = (
        workspace.write(path, updated_text, expected_digest=expected_digest)
        if updated_text != view.text
        else view
    )
    if updated_text == view.text and view.digest != expected_digest:
        workspace.check_write_intent(path, expected_digest=expected_digest)
    return ProseRenameResult(
        path=path,
        title=clean_title,
        digest=updated.digest,
    )


def _replace_heading(text: str, heading: str) -> str:
    lines = normalize_newlines(text).splitlines()
    for idx, line in enumerate(lines):
        if _HEADING_RE.match(line):
            lines[idx] = f"# {heading}"
            break
        if line.strip():
            lines.insert(idx, f"# {heading}")
            break
    else:
        lines = [f"# {heading}", ""]
    return "\n".join(lines).rstrip("\n") + "\n"
