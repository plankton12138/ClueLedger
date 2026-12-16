"""只读修订目录，检索与读取使用相同的 Markdown 行号。"""

import re
from collections.abc import Callable
from functools import cache
from typing import Any

from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.files.workspace import Workspace, digest_bytes
from hastings.workspace.revisions.diff import active_hunk_ids
from hastings.workspace.revisions.store import RevisionRecord, RevisionStore

REVISION_VFS_PREFIX = "修订/"
REVISION_INDEX_VFS_PATH = "修订/INDEX.md"


def _normalize(path: str) -> str:
    value = path.strip().replace("\\", "/").lstrip("/")
    while value.startswith("./"):
        value = value[2:].lstrip("/")
    return value


def is_revision_vfs_path(path: str) -> bool:
    value = _normalize(path)
    return value == "修订" or value.startswith(REVISION_VFS_PREFIX)


def _checked(path: str) -> str:
    value = _normalize(path)
    if not re.fullmatch(r"修订/[\w-]+\.md", value):
        raise WorkspaceError(
            code="PATH_NOT_MANAGED",
            where=f"修订目录:{path}",
            why="修订路径无效",
            fix="请从 修订/INDEX.md 选择单条修订路径",
            details={"path": path},
        )
    return value


def _current_text_loader(workspace: Workspace) -> Callable[[str], str]:
    @cache
    def load(path: str) -> str:
        try:
            return workspace.read(path).text
        except WorkspaceError:
            return ""

    return load


def render_revision_index_markdown(
    revisions: RevisionStore, *, current_text_loader: Callable[[str], str] | None = None
) -> str:
    lines = ["# 修订索引", ""]
    for rev in revisions.list(limit=None):
        hunks = rev.hunks
        count = f"{len(hunks)} 个片段"
        if current_text_loader:
            current = current_text_loader(rev.path)
            live = active_hunk_ids(hunks, current) if current else set()
            count += f"（有效 {len(live)}）"
        note = " ".join(rev.author_note.split())
        if len(note) > 100:
            note = note[:99] + "…"
        lines.append(
            f"- 修订/{rev.id}.md | {rev.path} | {rev.source} | {rev.confirmed_at} | "
            f"{rev.memory_status} | {count} | 标签：{'、'.join(rev.tags)} | 批注：{note}"
        )
    return "\n".join(lines)


def _detail(rev: RevisionRecord) -> str:
    lines = [
        f"# {rev.id}",
        f"章节：{rev.path}",
        f"来源：{rev.source} · {rev.confirmed_at}",
        f"状态：{rev.memory_status}",
        "标签：" + "、".join(rev.tags),
        "作者批注：" + rev.author_note,
        "示范片段：" + ("、".join(rev.selected_hunk_ids) or "全部候选"),
    ]
    for h in rev.hunks:
        lines.extend(["", f"## {h.id}", "改前：", h.before, "改后：", h.after])
    return "\n".join(lines)


def read_revision_vfs(
    workspace: Workspace, revisions: RevisionStore, path: str
) -> tuple[str, str, dict[str, Any]]:
    value = _checked(path)
    meta: dict[str, Any] = {"path": value, "readonly": True}
    if value == REVISION_INDEX_VFS_PATH:
        text = render_revision_index_markdown(
            revisions, current_text_loader=_current_text_loader(workspace)
        )
        meta["kind"] = "revision_index"
    else:
        rev = revisions.require(value.removeprefix(REVISION_VFS_PREFIX).removesuffix(".md"))
        text = _detail(rev)
        meta.update(kind="revision_detail", revision_id=rev.id)
    return text, digest_bytes(text.encode()), meta


def search_revision_vfs(
    revisions: RevisionStore,
    *,
    query: str,
    path_filter: str | None = None,
    workspace: Workspace | None = None,
) -> list[tuple[str, int, str]]:
    path = _normalize(path_filter or "")
    docs: list[tuple[str, str]] = []
    if path in ("", ".", "修订", "修订/"):
        docs = [(f"修订/{rev.id}.md", _detail(rev)) for rev in revisions.list(limit=None)]
    elif _checked(path) == REVISION_INDEX_VFS_PATH:
        loader = _current_text_loader(workspace) if workspace is not None else None
        docs = [(path, render_revision_index_markdown(revisions, current_text_loader=loader))]
    else:
        rev = revisions.get(path.removeprefix(REVISION_VFS_PREFIX).removesuffix(".md"))
        if rev:
            docs = [(path, _detail(rev))]
    needle = query.casefold()
    return [
        (name, number, line)
        for name, text in docs
        for number, line in enumerate(text.splitlines(), 1)
        if needle in line.casefold()
    ]


def list_revision_vfs_entries(revisions: RevisionStore) -> list[dict[str, Any]]:
    if not revisions.root.is_dir() or not any(revisions.root.glob("revision_*.json")):
        return []
    return [
        {
            "path": REVISION_INDEX_VFS_PATH,
            "kind": "revision_index",
            "readonly": True,
            "title": "修订索引",
        }
    ]
