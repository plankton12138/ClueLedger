"""Pi 风格的极简 4 工具集：read / write / edit / version。

设计原则：
- 去掉前置审批与仪式性门控工具（set_task_scope / register_references 等），
  用目录沙箱、STYLE.md 只读保护与每次写入自动 Git 提交提供隐形安全护栏。
- 统一文本读写入口：STRUCTURE.md、STYLE.md（只读）与 正文/*.md 全部通过 read 查阅，
  写入与局部修改统一走 write / edit，版本查询与回滚统一走 version。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hastings.library.modules import ModuleLibrary
from hastings.workspace.context.materials import (
    LIST_RESULT_CHARS,
    READ_MAX_CHARS,
    READ_RESULT_CHARS,
    SEARCH_MAX_HITS,
    SourceRef,
    bounded_search_hits,
    read_slice,
)
from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.files.git import GitRepo
from hastings.workspace.files.structure_io import read_structure_state, write_structure_document
from hastings.workspace.files.style_io import STYLE_PATH, read_style_state
from hastings.workspace.files.workspace import (
    STRUCTURE_PATH,
    Workspace,
    is_managed_path,
)
from hastings.workspace.modules.assembly import AssemblyStore
from hastings.workspace.modules.vfs import (
    edit_module_vfs,
    is_module_vfs_path,
    list_module_vfs_entries,
    read_module_vfs,
    search_module_vfs,
    write_module_vfs,
)
from hastings.workspace.revisions.store import RevisionStore
from hastings.workspace.revisions.vfs import (
    is_revision_vfs_path,
    list_revision_vfs_entries,
    read_revision_vfs,
    search_revision_vfs,
)
from tau_agent.messages import TextContent
from tau_agent.tools import AgentTool, AgentToolResult, ToolCancellationToken, ToolUpdateCallback
from tau_agent.types import JSONValue

if TYPE_CHECKING:
    from hastings.workspace.chat.agent import RunContext

__all__ = ["MINIMAL_TOOL_NAMES", "build_minimal_tools"]

MINIMAL_TOOL_NAMES = frozenset({"read", "write", "edit", "version"})
_READ_DEFAULT_LINES = 200
_MAX_DIFF_CHARS = 16_000


def _json(payload: dict[str, Any]) -> AgentToolResult:
    return AgentToolResult(
        content=[TextContent(text=json.dumps(payload, ensure_ascii=False))],
        details=payload,
    )


def _input_error(field: str, why: str) -> WorkspaceError:
    return WorkspaceError(
        code="TOOL_INPUT_INVALID",
        where=f"tools.input:{field}",
        why=why,
        fix="按工具参数说明重新提供该字段",
        details={"field": field},
    )


def _opt_str(arguments: Mapping[str, JSONValue], field: str) -> str | None:
    value = arguments.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise _input_error(field, f"{field} 必须是字符串")
    return value


def _req_str(arguments: Mapping[str, JSONValue], field: str, *, allow_empty: bool = False) -> str:
    value = arguments.get(field)
    if not isinstance(value, str):
        raise _input_error(field, f"{field} 必须是字符串")
    if not allow_empty and not value.strip():
        raise _input_error(field, f"{field} 不能为空")
    return value


def _opt_int(
    arguments: Mapping[str, JSONValue], field: str, *, default: int | None, minimum: int
) -> int | None:
    value = arguments.get(field)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise _input_error(field, f"{field} 必须是不少于 {minimum} 的整数")
    return value


def _ensure_git_baseline(run: RunContext) -> None:
    if not run.session.prepared:
        run.session.prepare()
        run.record(
            "version_baseline",
            {
                "baseline_commit": run.session.baseline_head,
                "external_commit": run.session.external_commit,
            },
        )
    if run.session.guard is not None:
        run.session.guard()


def _record_prose_revision(
    run: RunContext,
    *,
    workspace: Workspace,
    path: str,
    before: str,
    after: str,
    before_digest: str,
    after_digest: str,
) -> None:
    from hastings.workspace.chat.agent import _record_prose_revision as record_revision

    record_revision(
        run,
        workspace=workspace,
        path=path,
        before=before,
        after=after,
        before_digest=before_digest,
        after_digest=after_digest,
    )


def _require_library(run: RunContext, *, where: str) -> ModuleLibrary:
    if run.library is None:
        raise WorkspaceError(
            code="LIBRARY_UNAVAILABLE",
            where=where,
            why="当前运行环境未连接模块库，无法访问 模块/ 虚拟路径",
            fix="请先打开或配置模块库后再操作模块",
        )
    return run.library


def _reject_revision_write(path: str, where: str) -> None:
    if is_revision_vfs_path(path):
        raise WorkspaceError(
            code="REVISION_VFS_READONLY",
            where=f"{where}:{path}",
            why="修订/ 是系统派生的只读修订记忆目录，不能写入或修改",
            fix="如需调整修订示范批注或状态，请在工作区修订记忆管理面板操作；写稿请修改 正文/*.md",
            details={"path": path},
        )


def _reject_readonly_or_unmanaged(path: str, *, where: str) -> None:
    if path == STYLE_PATH:
        raise WorkspaceError(
            code="STYLE_READONLY",
            where=f"{where}:{path}",
            why="STYLE.md 是作者维护的写作约定，模型只读不可直接改写",
            fix="如需调整写作约定，请在对话中向作者提出具体建议",
            details={"path": path},
        )
    if not is_managed_path(path):
        raise WorkspaceError(
            code="PATH_NOT_MANAGED",
            where=f"{where}:{path}",
            why=f"不是允许写入的作品路径：{path}",
            fix="只允许写入 STRUCTURE.md 或 正文/四位序号 标题.md",
            details={"path": path},
        )


def _parse_edits(arguments: Mapping[str, JSONValue]) -> list[tuple[str, str]]:
    raw_edits = arguments.get("edits")
    if raw_edits is not None:
        if not isinstance(raw_edits, list) or not raw_edits:
            raise _input_error("edits", "edits 必须是非空数组")
        parsed: list[tuple[str, str]] = []
        for index, item in enumerate(raw_edits):
            if not isinstance(item, Mapping):
                raise _input_error(f"edits[{index}]", "每条替换必须是对象")
            old_text = item.get("old_text")
            new_text = item.get("new_text")
            if not isinstance(old_text, str) or not old_text:
                raise _input_error(f"edits[{index}].old_text", "old_text 必须是非空字符串")
            if not isinstance(new_text, str):
                raise _input_error(f"edits[{index}].new_text", "new_text 必须是字符串")
            parsed.append((old_text, new_text))
        return parsed

    old_text = arguments.get("old_text")
    new_text = arguments.get("new_text")
    if isinstance(old_text, str) and old_text and isinstance(new_text, str):
        return [(old_text, new_text)]
    raise _input_error("old_text", "请提供 old_text 与 new_text，或非空的 edits 数组")


def build_minimal_tools(workspace: Workspace, run: RunContext) -> list[AgentTool]:
    """构建 Pi 风格的 4 个核心写作与版本管理工具。"""
    repo = GitRepo(workspace.root)

    async def read_tool(
        tool_call_id: str,
        arguments: Mapping[str, JSONValue],
        signal: ToolCancellationToken | None = None,
        on_update: ToolUpdateCallback | None = None,
    ) -> AgentToolResult:
        del tool_call_id, signal, on_update
        raw_path = _opt_str(arguments, "path")
        path = raw_path.strip() if raw_path is not None else ""
        raw_query = _opt_str(arguments, "query")
        query = raw_query.strip() if raw_query is not None else ""
        offset = _opt_int(arguments, "offset", default=1, minimum=1) or 1
        limit = _opt_int(arguments, "limit", default=_READ_DEFAULT_LINES, minimum=1) or 200
        cursor = _opt_int(arguments, "cursor", default=None, minimum=0)

        revision_path = is_revision_vfs_path(path)
        revisions = RevisionStore(run.state_root) if run.state_root is not None else None
        if revision_path and revisions is None:
            raise WorkspaceError(
                code="REVISION_NOT_FOUND",
                where=f"tools.read:{path}",
                why="当前工作区没有可用的修订目录",
                fix="请打开作品工作区后重试",
                details={"path": path},
            )

        # 1. 全文搜索模式
        if query:
            max_hits = min(limit, SEARCH_MAX_HITS)
            raw_hits: list[tuple[str, int, str]] = []
            truncated_source = False
            if not revision_path and not is_module_vfs_path(path):
                result = workspace.search(query, limit=max_hits)
                truncated_source = result.truncated
                raw_hits.extend((hit.path, hit.line, hit.text) for hit in result.hits)
                style = read_style_state(workspace)
                if style.exists and style.text:
                    needle = query.casefold()
                    for lineno, line in enumerate(style.text.splitlines(), start=1):
                        if needle in line.casefold():
                            raw_hits.append((STYLE_PATH, lineno, line))
                if path and path not in (".", "/"):
                    raw_hits = [row for row in raw_hits if row[0] == path]
            if run.library is not None and (
                not path or path in (".", "/") or is_module_vfs_path(path)
            ):
                raw_hits.extend(
                    search_module_vfs(
                        run.library,
                        run.assembly,
                        query=query,
                        path_filter=path if is_module_vfs_path(path) else None,
                    )
                )
            if revisions and (revision_path or path in ("", ".", "/")):
                raw_hits.extend(
                    search_revision_vfs(
                        revisions,
                        query=query,
                        path_filter=path if revision_path else None,
                        workspace=workspace,
                    )
                )
            hits, truncated = bounded_search_hits(raw_hits[:max_hits])
            return _json(
                {
                    "query": query,
                    "hits": hits,
                    "truncated": truncated or truncated_source or len(raw_hits) > max_hits,
                }
            )

        # 2. 目录列表模式
        if not path or path in (".", "/"):
            catalog = workspace.catalog()
            rows: list[dict[str, Any]] = []
            structure = read_structure_state(workspace)
            if structure.exists:
                rows.append(
                    {
                        "path": STRUCTURE_PATH,
                        "kind": "structure",
                        "title": "全书结构",
                        "size": structure.size,
                        "readonly": False,
                    }
                )
            style = read_style_state(workspace)
            if style.exists:
                rows.append(
                    {
                        "path": STYLE_PATH,
                        "kind": "style",
                        "title": "写作约定",
                        "size": style.size,
                        "readonly": True,
                    }
                )
            for entry in catalog.chapters:
                rows.append(
                    {
                        "path": entry.path,
                        "kind": "chapter",
                        "title": entry.display_title,
                        "chapter_number": entry.chapter_number,
                        "size": entry.size,
                        "readonly": False,
                    }
                )
            if run.library is not None:
                rows.extend(list_module_vfs_entries(workspace, run.library, run.assembly))
            if revisions:
                rows.extend(list_revision_vfs_entries(revisions))
            files: list[dict[str, Any]] = []
            used = 0
            for row in rows[offset - 1 : offset - 1 + limit]:
                size = len(json.dumps(row, ensure_ascii=False))
                if files and used + size > LIST_RESULT_CHARS:
                    break
                files.append(row)
                used += size
            return _json(
                {
                    "files": files,
                    "total": len(rows),
                    "truncated": len(files) < len(rows[offset - 1 :]),
                }
            )

        # 虚拟目录共用分页和结果大小限制。
        if revision_path or is_module_vfs_path(path):
            if revision_path:
                assert revisions is not None
                text, digest, meta = read_revision_vfs(workspace, revisions, path)
            else:
                library = _require_library(run, where=f"tools.read:{path}")
                text, digest, meta = read_module_vfs(workspace, library, run.assembly, path)
            chunk = read_slice(
                text,
                cursor=cursor,
                offset=offset,
                limit=limit,
                budget=READ_MAX_CHARS,
            )
            if meta.get("record_material"):
                run.materials.record_read(
                    SourceRef(str(meta["source_path"]), digest),
                    length=len(text),
                    start=chunk.start_char,
                    end=chunk.end_char,
                )
                run.record(
                    "material_read",
                    {
                        "path": meta["path"],
                        "digest": digest,
                        "start_char": chunk.start_char,
                        "end_char": chunk.end_char,
                        "start_line": chunk.start_line,
                        "end_line": chunk.end_line,
                        "total_chars": len(text),
                    },
                )
            vfs_payload: dict[str, Any] = {
                "path": meta["path"],
                "kind": meta["kind"],
                "digest": digest,
                "readonly": bool(meta.get("readonly", False)),
                "total_lines": text.count("\n") + 1,
                "total_chars": len(text),
                "start_line": chunk.start_line,
                "end_line": chunk.end_line,
                "truncated": chunk.truncated,
                "next_cursor": chunk.next_cursor,
                "text": chunk.text,
            }
            if "module_id" in meta:
                vfs_payload["module_id"] = meta["module_id"]
            if "revision_id" in meta:
                vfs_payload["revision_id"] = meta["revision_id"]
            if len(json.dumps(vfs_payload, ensure_ascii=False)) > READ_RESULT_CHARS:
                raise WorkspaceError(
                    code="TOOL_RESULT_TOO_LARGE",
                    where=f"tools.read:{path}",
                    why="单次读取内容超过上限",
                    fix="调小 limit 或改用 cursor 分段读取",
                    details={"path": path},
                )
            return _json(vfs_payload)

        # 4. 读只读 STYLE.md
        if path == STYLE_PATH:
            style = read_style_state(workspace)
            if not style.exists:
                raise WorkspaceError(
                    code="FILE_NOT_FOUND",
                    where="tools.read:STYLE.md",
                    why="当前作品尚未建立 STYLE.md",
                    fix="用 read() 查看当前存在的文件列表",
                    details={"path": STYLE_PATH},
                )
            chunk = read_slice(
                style.text,
                cursor=cursor,
                offset=offset,
                limit=limit,
                budget=READ_MAX_CHARS,
            )
            return _json(
                {
                    "path": STYLE_PATH,
                    "readonly": True,
                    "total_lines": style.text.count("\n") + 1,
                    "total_chars": len(style.text),
                    "start_line": chunk.start_line,
                    "end_line": chunk.end_line,
                    "truncated": chunk.truncated,
                    "next_cursor": chunk.next_cursor,
                    "text": chunk.text,
                }
            )

        # 4. 读受管文件（STRUCTURE.md 或 正文/*.md）
        view = workspace.read(path)
        chunk = read_slice(
            view.text,
            cursor=cursor,
            offset=offset,
            limit=limit,
            budget=READ_MAX_CHARS,
        )
        run.materials.record_read(
            SourceRef(view.path, view.digest),
            length=len(view.text),
            start=chunk.start_char,
            end=chunk.end_char,
        )
        run.record(
            "material_read",
            {
                "path": view.path,
                "digest": view.digest,
                "start_char": chunk.start_char,
                "end_char": chunk.end_char,
                "start_line": chunk.start_line,
                "end_line": chunk.end_line,
                "total_chars": len(view.text),
            },
        )
        payload: dict[str, Any] = {
            "path": view.path,
            "digest": view.digest,
            "total_lines": view.text.count("\n") + 1,
            "total_chars": len(view.text),
            "start_line": chunk.start_line,
            "end_line": chunk.end_line,
            "truncated": chunk.truncated,
            "next_cursor": chunk.next_cursor,
            "text": chunk.text,
        }
        if len(json.dumps(payload, ensure_ascii=False)) > READ_RESULT_CHARS:
            raise WorkspaceError(
                code="TOOL_RESULT_TOO_LARGE",
                where=f"tools.read:{path}",
                why="单次读取内容超过上限",
                fix="调小 limit 或改用 cursor 分段读取",
                details={"path": path},
            )
        return _json(payload)

    async def write_tool(
        tool_call_id: str,
        arguments: Mapping[str, JSONValue],
        signal: ToolCancellationToken | None = None,
        on_update: ToolUpdateCallback | None = None,
    ) -> AgentToolResult:
        del signal, on_update
        path = _req_str(arguments, "path").strip()
        _reject_revision_write(path, "tools.write")
        text = _req_str(arguments, "text", allow_empty=True)
        run.require_writable(f"tools.write:{path}")
        if is_module_vfs_path(path):
            library = _require_library(run, where=f"tools.write:{path}")
            result = write_module_vfs(workspace, library, run.assembly, path, text)
            run.assembly = AssemblyStore(Path(workspace.root)).read()
            run.record(
                "file_changed",
                {
                    "tool_call_id": tool_call_id,
                    "action": result.get("action", "update"),
                    "path": result["path"],
                    "changed": True,
                    "size": result.get("size", len(text.encode("utf-8"))),
                },
            )
            return _json(result)
        _reject_readonly_or_unmanaged(path, where="tools.write")

        before_digest: str | None = None
        before_text = ""
        if (workspace.root / path).is_file():
            existing = workspace.read(path)
            before_digest = existing.digest
            before_text = existing.text
        action = "update" if before_digest is not None else "create"

        _ensure_git_baseline(run)
        if path == STRUCTURE_PATH:
            view = write_structure_document(
                workspace,
                text=text,
                expected_digest=before_digest,
                creating=(action == "create"),
            )
        else:
            view = workspace.write(path, text, expected_digest=before_digest)

        run.record(
            "file_changed",
            {
                "tool_call_id": tool_call_id,
                "action": action,
                "path": view.path,
                "before_digest": before_digest,
                "after_digest": view.digest,
                "changed": before_digest != view.digest,
                "size": view.size,
            },
        )
        run.materials.after_full_write(view)
        _record_prose_revision(
            run,
            workspace=workspace,
            path=view.path,
            before=before_text,
            after=view.text,
            before_digest=before_digest or "",
            after_digest=view.digest,
        )
        return _json(
            {
                "path": view.path,
                "action": action,
                "chars": len(view.text),
                "size": view.size,
            }
        )

    async def edit_tool(
        tool_call_id: str,
        arguments: Mapping[str, JSONValue],
        signal: ToolCancellationToken | None = None,
        on_update: ToolUpdateCallback | None = None,
    ) -> AgentToolResult:
        del signal, on_update
        path = _req_str(arguments, "path").strip()
        _reject_revision_write(path, "tools.edit")
        ops = _parse_edits(arguments)
        run.require_writable(f"tools.edit:{path}")
        if is_module_vfs_path(path):
            library = _require_library(run, where=f"tools.edit:{path}")
            result = edit_module_vfs(workspace, library, run.assembly, path, ops)
            run.assembly = AssemblyStore(Path(workspace.root)).read()
            run.record(
                "file_changed",
                {
                    "tool_call_id": tool_call_id,
                    "action": result.get("action", "update"),
                    "path": result["path"],
                    "changed": True,
                    "edits": len(ops),
                    "size": result.get("size", 0),
                },
            )
            return _json(result)
        _reject_readonly_or_unmanaged(path, where="tools.edit")

        view = workspace.read(path)
        working = view.text
        spans: list[tuple[int, int]] = []
        for index, (old_text, new_text) in enumerate(ops):
            occurrences = working.count(old_text)
            if occurrences == 0:
                raise WorkspaceError(
                    code="EDIT_MATCH_NOT_FOUND",
                    where=f"tools.edit:{path}",
                    why=f"第 {index + 1} 处 old_text 在当前文件中未找到",
                    fix="先用 read(path=...) 核对精确原文再替换",
                    details={"path": path, "edit_index": index},
                )
            if occurrences > 1:
                raise WorkspaceError(
                    code="EDIT_MATCH_AMBIGUOUS",
                    where=f"tools.edit:{path}",
                    why=f"第 {index + 1} 处 old_text 出现了 {occurrences} 次，无法唯一确定位置",
                    fix="多带前后几句上下文使 old_text 唯一，或改用 write 整篇重写",
                    details={"path": path, "edit_index": index, "occurrences": occurrences},
                )
            start = working.find(old_text)
            end = start + len(old_text)
            spans.append((start, end))
            working = f"{working[:start]}{new_text}{working[end:]}"

        span_start = min(start for start, _ in spans)
        span_end = max(end for _, end in spans)
        _ensure_git_baseline(run)
        if path == STRUCTURE_PATH:
            written = write_structure_document(
                workspace,
                text=working,
                expected_digest=view.digest,
                creating=False,
            )
        else:
            written = workspace.write(path, working, expected_digest=view.digest)

        run.record(
            "file_changed",
            {
                "tool_call_id": tool_call_id,
                "action": "update",
                "path": written.path,
                "before_digest": view.digest,
                "after_digest": written.digest,
                "changed": view.digest != written.digest,
                "start": span_start,
                "end": span_end,
                "edits": len(ops),
                "size": written.size,
            },
        )
        run.materials.after_edit(
            before=SourceRef(view.path, view.digest),
            view=written,
            start=span_start,
            end=span_end,
        )
        _record_prose_revision(
            run,
            workspace=workspace,
            path=written.path,
            before=view.text,
            after=written.text,
            before_digest=view.digest,
            after_digest=written.digest,
        )
        return _json(
            {
                "path": written.path,
                "edits": len(ops),
                "chars": len(written.text),
                "size": written.size,
            }
        )

    async def version_tool(
        tool_call_id: str,
        arguments: Mapping[str, JSONValue],
        signal: ToolCancellationToken | None = None,
        on_update: ToolUpdateCallback | None = None,
    ) -> AgentToolResult:
        del signal, on_update
        action = _req_str(arguments, "action").strip()
        commit = _opt_str(arguments, "commit")
        path = _opt_str(arguments, "path")
        clean_path = path.strip() if path and path.strip() else None
        limit = min(_opt_int(arguments, "limit", default=10, minimum=1) or 10, 50)

        if action == "log":
            status = repo.status()
            entries = repo.log(limit=limit)
            commits: list[dict[str, Any]] = []
            used = 0
            for entry in entries:
                row = {
                    "commit": entry.sha,
                    "short": entry.sha[:8],
                    "at": entry.committed_at,
                    "subject": entry.subject,
                }
                size = len(json.dumps(row, ensure_ascii=False))
                if commits and used + size > LIST_RESULT_CHARS:
                    break
                commits.append(row)
                used += size
            return _json(
                {
                    "branch": status.branch,
                    "head": status.head,
                    "dirty": [change.path for change in status.changes],
                    "commits": commits,
                    "truncated": len(commits) < len(entries),
                }
            )

        if action == "diff":
            sha: str | None
            if commit and commit.strip():
                sha = repo.resolve_commit(commit)
                diff = repo.commit_diff(sha)
            else:
                sha = repo.head()
                diff = repo.diff()
            truncated = len(diff) > _MAX_DIFF_CHARS
            if truncated:
                diff = diff[:_MAX_DIFF_CHARS] + "\n…（差异过长，已截断）"
            return _json({"commit": sha, "diff": diff, "truncated": truncated})

        if action == "show":
            if not commit or not commit.strip():
                raise _input_error("commit", "show 需要提供 commit（SHA 或 HEAD~N）")
            if not clean_path:
                raise _input_error("path", "show 需要提供要查看的文件路径")
            sha = repo.resolve_commit(commit)
            text = repo.show_file(sha, clean_path)
            chunk = read_slice(text, cursor=None, offset=1, limit=500, budget=READ_MAX_CHARS)
            return _json(
                {
                    "commit": sha,
                    "path": clean_path,
                    "total_chars": len(text),
                    "truncated": chunk.truncated,
                    "text": chunk.text,
                }
            )

        if action == "restore":
            if not commit or not commit.strip():
                raise _input_error("commit", "restore 需要提供目标 commit（SHA 或 HEAD~N）")
            run.require_writable("tools.version:restore")
            if clean_path is not None:
                _reject_readonly_or_unmanaged(clean_path, where="tools.version.restore")
            _ensure_git_baseline(run)
            sha, restored = repo.restore_managed(commit, path=clean_path)
            for item in restored:
                run.record(
                    "file_changed",
                    {
                        "tool_call_id": tool_call_id,
                        "action": item["action"],
                        "path": item["path"],
                        "before_digest": item["before_digest"],
                        "after_digest": item["after_digest"],
                        "changed": item["before_digest"] != item["after_digest"],
                        "size": item["size"],
                    },
                )
                if item["action"] != "delete":
                    _record_prose_revision(
                        run,
                        workspace=workspace,
                        path=item["path"],
                        before=item["before_text"],
                        after=item["after_text"],
                        before_digest=item["before_digest"] or "",
                        after_digest=item["after_digest"] or "",
                    )
            return _json(
                {
                    "restored_commit": sha,
                    "paths": [item["path"] for item in restored],
                    "changed_count": len(restored),
                    "note": "已恢复到目标提交内容，本轮结束时会作为新版本提交保留，随时可再回退。",
                }
            )

        raise _input_error("action", "action 必须是 log、diff、show 或 restore")

    return [
        AgentTool(
            name="read",
            label="读取与搜索",
            description=(
                "列出作品文件、全文搜索，或读取指定文件"
                "（支持 STRUCTURE.md、STYLE.md、正文/*.md、模块/ASSEMBLY.md 与 模块/...）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "文件路径；省略或传 '.' 时列出作品文件清单。",
                    },
                    "query": {
                        "type": "string",
                        "description": "可选：在作品文本中按关键字检索；可配合 path 限定单个文件。",
                    },
                    "offset": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "起始行号（1 起），默认 1。",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "最多返回行数或条数，默认 200。",
                    },
                    "cursor": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "上次返回 truncated=true 时的续读字符游标。",
                    },
                },
                "additionalProperties": False,
            },
            execute_fn=read_tool,
            execution_mode="parallel",
        ),
        AgentTool(
            name="write",
            label="写入文件",
            description=(
                "新建或整篇写入 STRUCTURE.md、正文/四位序号 标题.md，"
                "或通过 模块/ASSEMBLY.md、模块/<类型>/<模块名>/<条目ID>.md 装卸/创建/更新模块"
                "（STYLE.md 只读）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "目标路径，如 STRUCTURE.md 或 正文/0001 雪见峠.md。",
                    },
                    "text": {
                        "type": "string",
                        "description": "完整的 Markdown 文件内容。",
                    },
                },
                "required": ["path", "text"],
                "additionalProperties": False,
            },
            execute_fn=write_tool,
            execution_mode="sequential",
        ),
        AgentTool(
            name="edit",
            label="局部修改",
            description=(
                "对已有作品文件或 模块/ 虚拟文件（模块/ASSEMBLY.md、模块/...）做局部精确替换；"
                "支持单处 old_text/new_text 或 edits 批量数组，所有替换原子生效。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "要修改的已有文件路径。",
                    },
                    "old_text": {
                        "type": "string",
                        "description": "单处替换时要匹配的精确原文（必须在文件中唯一出现）。",
                    },
                    "new_text": {
                        "type": "string",
                        "description": "单处替换后的新文本。",
                    },
                    "edits": {
                        "type": "array",
                        "description": "批量替换列表，按顺序应用。",
                        "items": {
                            "type": "object",
                            "properties": {
                                "old_text": {"type": "string"},
                                "new_text": {"type": "string"},
                            },
                            "required": ["old_text", "new_text"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            execute_fn=edit_tool,
            execution_mode="sequential",
        ),
        AgentTool(
            name="version",
            label="版本管理",
            description=(
                "查看 Git 修订历史（log）、差异（diff）、旧版内容（show），"
                "或将文件非破坏性地回滚到历史提交（restore）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["log", "diff", "show", "restore"],
                        "description": "操作类型：log / diff / show / restore。",
                    },
                    "commit": {
                        "type": "string",
                        "description": (
                            "提交 SHA（至少 4 位）或 HEAD~N；show 与 restore 必填，diff 可选。"
                        ),
                    },
                    "path": {
                        "type": "string",
                        "description": "show 必填；restore 可选（省略时回滚全部受管作品文件）。",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 50,
                        "description": "log 返回的最大提交数，默认 10。",
                    },
                },
                "required": ["action"],
                "additionalProperties": False,
            },
            execute_fn=version_tool,
            execution_mode="sequential",
        ),
    ]
