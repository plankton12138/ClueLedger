"""虚拟模块文件系统（VFS）：将模块库与作品装配映射为 ``模块/`` 虚拟路径。

让 4 工具极简架构（read / write / edit / version）在不增加工具数量的前提下，
直接查阅、装卸、创建与更新全局模块库和当前作品绑定。
"""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hastings.library.bindings import AssemblyService
from hastings.library.ids import normalize_entry_id, source_path
from hastings.library.modules import ModuleInfo, ModuleLibrary
from hastings.library.presets import spec
from hastings.library.records import (
    EntryDraft,
    entry_markdown,
    parse_entry,
    validate_entries,
)
from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.files.workspace import Workspace
from hastings.workspace.modules.assembly import Assembly, AssemblyStore, Binding

__all__ = [
    "MODULE_ASSEMBLY_VFS_PATH",
    "MODULE_VFS_PREFIX",
    "apply_assembly_markdown",
    "edit_module_vfs",
    "is_module_vfs_path",
    "list_module_vfs_entries",
    "read_module_vfs",
    "render_assembly_markdown",
    "search_module_vfs",
    "write_module_vfs",
]

MODULE_VFS_PREFIX = "模块/"
MODULE_ASSEMBLY_VFS_PATH = "模块/ASSEMBLY.md"

_MODULE_ID_RE = re.compile(r"mod_[0-9a-f]{16}")
_REV_RE = re.compile(r"(?:^|\|\s*)rev=([A-Za-z0-9_]+)\b")


@dataclass(frozen=True, slots=True)
class _TargetSpec:
    kind: str | None
    module_name: str | None
    module_id: str | None
    entry_id: str


def _new_request_key(prefix: str = "vfs") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:20]}"


def _normalize_vfs_path(path: str) -> str:
    normalized = path.replace("\\", "/").strip().lstrip("./")
    if normalized.startswith("/"):
        normalized = normalized.lstrip("/")
    return normalized


def is_module_vfs_path(path: str) -> bool:
    """判断路径是否落在 ``模块/`` 虚拟路径空间内。"""
    normalized = _normalize_vfs_path(path)
    return normalized == "模块" or normalized.startswith(MODULE_VFS_PREFIX)


def _validate_segments(normalized: str, *, where: str) -> list[str]:
    parts = [part for part in normalized.split("/") if part]
    if not parts or parts[0] != "模块" or any(part in (".", "..") for part in parts):
        raise WorkspaceError(
            code="PATH_NOT_MANAGED",
            where=f"{where}:{normalized}",
            why=f"非法的模块虚拟路径：{normalized}",
            fix=(
                "请使用 模块/ASSEMBLY.md、模块/<module_id>/<entry_id>.md "
                "或 模块/<类型>/<模块名>/<条目ID>.md"
            ),
            details={"path": normalized},
        )
    return parts


def _parse_entry_target(path: str, *, where: str) -> _TargetSpec:
    normalized = _normalize_vfs_path(path)
    parts = _validate_segments(normalized, where=where)
    if len(parts) == 3 and parts[2].endswith(".md") and len(parts[2]) > 3:
        entry_id = normalize_entry_id(parts[2][:-3], where=where)
        return _TargetSpec(kind=None, module_name=None, module_id=parts[1], entry_id=entry_id)
    if len(parts) == 4 and parts[3].endswith(".md") and len(parts[3]) > 3:
        spec(parts[1])
        module_name = parts[2].strip()
        if not module_name:
            raise WorkspaceError(
                code="PATH_NOT_MANAGED",
                where=f"{where}:{normalized}",
                why="模块名不能为空",
                fix="请使用 模块/<类型>/<模块名>/<条目ID>.md",
                details={"path": normalized},
            )
        entry_id = normalize_entry_id(parts[3][:-3], where=where)
        return _TargetSpec(
            kind=parts[1], module_name=module_name, module_id=None, entry_id=entry_id
        )
    raise WorkspaceError(
        code="PATH_NOT_MANAGED",
        where=f"{where}:{normalized}",
        why=f"不支持的模块路径格式：{normalized}",
        fix=(
            "请使用 模块/ASSEMBLY.md、模块/<module_id>/<entry_id>.md "
            "或 模块/<类型>/<模块名>/<条目ID>.md"
        ),
        details={"path": normalized},
    )


def _all_active_modules(library: ModuleLibrary, *, kind: str | None = None) -> list[dict[str, Any]]:
    if library.library_id is None:
        return []
    collected: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        page = library.modules(kind=kind, cursor=cursor, limit=50)
        items = page.get("items")
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    collected.append(item)
        next_cursor = page.get("next_cursor")
        if not isinstance(next_cursor, str) or not next_cursor:
            break
        cursor = next_cursor
    return collected


def _find_binding(assembly: Assembly, module_id: str) -> Binding | None:
    return next((b for b in assembly.bindings if b.module.module_id == module_id), None)


def _resolve_module(
    library: ModuleLibrary,
    assembly: Assembly,
    target: _TargetSpec,
) -> tuple[ModuleInfo | None, str | None]:
    """解析已有模块与读取用版本；找不到时返回 ``(None, None)``。"""
    if target.module_id is not None:
        info = library.module(target.module_id)
        if info.deleted:
            raise WorkspaceError(
                code="MODULE_TRASHED_CONFLICT",
                where=f"module_vfs:{target.module_id}",
                why=f"模块 {target.module_id} 已删除",
                fix="先在模块库中恢复该模块，或创建新模块",
                details={"module_id": target.module_id},
            )
        binding = _find_binding(assembly, info.module_id)
        rev = binding.module.revision_id if binding is not None else info.head
        return info, rev

    assert target.kind is not None and target.module_name is not None
    for binding in assembly.bindings:
        try:
            info = library.module(binding.module.module_id)
        except WorkspaceError:
            continue
        if not info.deleted and info.kind == target.kind and info.name == target.module_name:
            return info, binding.module.revision_id

    for row in _all_active_modules(library, kind=target.kind):
        if str(row.get("name") or "") == target.module_name:
            mid = str(row["module_id"])
            info = library.module(mid)
            return info, info.head

    return None, None


def _read_entry_full(
    library: ModuleLibrary,
    *,
    module_id: str,
    revision_id: str,
    entry_id: str,
) -> tuple[str, str]:
    manifest = library.storage.read_manifest(module_id, revision_id)
    row = next(
        (
            item
            for item in manifest.get("entries") or []
            if isinstance(item, dict) and item.get("entry_id") == entry_id
        ),
        None,
    )
    if row is None:
        raise WorkspaceError(
            code="MODULE_RECORD_NOT_FOUND",
            where=f"module_vfs:{module_id}/{revision_id}",
            why=f"版本 {revision_id} 中不存在条目 {entry_id}",
            fix="检查条目 ID 或新建该条目",
            details={"module_id": module_id, "revision_id": revision_id, "entry_id": entry_id},
        )
    text, digest = library.storage.read_entry(module_id, revision_id, entry_id)
    if digest != str(row.get("digest") or ""):
        raise WorkspaceError(
            code="MODULE_CONTENT_INVALID",
            where=f"module_vfs:{module_id}/{revision_id}/{entry_id}",
            why="条目内容与版本清单不符",
            fix="从备份恢复该模块版本",
            details={"module_id": module_id, "revision_id": revision_id, "entry_id": entry_id},
        )
    return text, digest


def _load_revision_drafts(
    library: ModuleLibrary,
    *,
    module: ModuleInfo,
    revision_id: str | None,
) -> list[EntryDraft]:
    if not revision_id:
        return []
    rev = library.revision(module_id=module.module_id, revision_id=revision_id)
    drafts: list[EntryDraft] = []
    for entry in rev.entries:
        raw_text, _ = _read_entry_full(
            library,
            module_id=module.module_id,
            revision_id=revision_id,
            entry_id=entry.entry_id,
        )
        drafts.append(parse_entry(raw_text, module_kind=module.kind))
    return drafts


def _build_entry_draft(text: str, *, module_kind: str, entry_id: str, where: str) -> EntryDraft:
    stripped = text.lstrip()
    if stripped.startswith("---"):
        draft = parse_entry(text, module_kind=module_kind)
        if draft.entry_id != entry_id:
            raise WorkspaceError(
                code="TOOL_INPUT_INVALID",
                where=where,
                why=f"YAML 头部的 id（{draft.entry_id}）与路径条目 ID（{entry_id}）不一致",
                fix=f"将头部 id 改为 {entry_id} 或保持路径一致",
                details={"header_id": draft.entry_id, "path_entry_id": entry_id},
            )
        return draft

    preset = spec(module_kind)
    default_kind = preset.source_kinds[0]
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    title = entry_id
    if lines:
        candidate = lines[0].lstrip("#").strip()
        if candidate:
            title = candidate[:200]
    draft = EntryDraft(
        entry_id=entry_id,
        kind=default_kind,
        title=title,
        body=text.strip(),
    )
    validate_entries([draft], module_kind=module_kind)
    return draft


def _apply_edits(text: str, ops: Sequence[tuple[str, str]], *, path: str) -> str:
    working = text
    for index, (old_text, new_text) in enumerate(ops):
        occurrences = working.count(old_text)
        if occurrences == 0:
            raise WorkspaceError(
                code="EDIT_MATCH_NOT_FOUND",
                where=f"tools.edit:{path}",
                why=f"第 {index + 1} 处 old_text 在当前内容中未找到",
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
        working = f"{working[:start]}{new_text}{working[end:]}"
    return working


def render_assembly_markdown(
    workspace: Workspace,
    library: ModuleLibrary,
    assembly: Assembly,
) -> str:
    """渲染声明式作品模块装配清单 ``模块/ASSEMBLY.md``。"""
    del workspace
    mounted_lines: list[str] = []
    bound_ids: set[str] = set()
    for binding in assembly.bindings:
        mod_id = binding.module.module_id
        rev_id = binding.module.revision_id
        bound_ids.add(mod_id)
        try:
            info = library.module(mod_id)
            kind = info.kind
            name = info.name
            tag = "（已删除）" if info.deleted else ""
        except WorkspaceError:
            kind = "unknown"
            name = binding.label or mod_id
            tag = "（缺失）"
        mounted_lines.append(f"- `{mod_id}` | {kind} | {name}{tag} | rev={rev_id}")

    available_lines: list[str] = []
    for row in _all_active_modules(library):
        mod_id = str(row.get("module_id") or "")
        if not mod_id or mod_id in bound_ids:
            continue
        kind = str(row.get("kind") or "")
        name = str(row.get("name") or "")
        head = str(row.get("head") or "")
        summary = str(row.get("summary") or "").strip()
        summary_part = f" | {summary}" if summary else ""
        available_lines.append(f"- `{mod_id}` | {kind} | {name} | head={head}{summary_part}")

    mounted_block = "\n".join(mounted_lines) if mounted_lines else "（空）"
    available_block = "\n".join(available_lines) if available_lines else "（空）"
    return (
        "# 作品模块装配清单（ASSEMBLY）\n\n"
        "编辑「## 已装入」列表后通过 `write` 或 `edit` 保存即可装卸模块；"
        "每行格式为 ``- `module_id` | 类型 | 名称 | rev=版本ID``"
        "（可省略 rev 默认取最新 head）。\n\n"
        f"## 已装入\n{mounted_block}\n\n"
        f"## 全局库可装入\n{available_block}\n"
    )


def _parse_mounted_section(text: str) -> list[tuple[str, str | None]]:
    lines = text.splitlines()
    in_section = False
    found_section = False
    desired: list[tuple[str, str | None]] = []
    seen: set[str] = set()
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("## "):
            heading = stripped[3:].strip()
            if heading == "已装入":
                in_section = True
                found_section = True
                continue
            if in_section:
                break
            continue
        if not in_section or not stripped:
            continue
        if not (stripped.startswith("- ") or stripped.startswith("* ")):
            if stripped in ("（空）", "(空)", "无", "None"):
                continue
            continue
        item = stripped[2:].strip()
        if item in ("（空）", "(空)", "无", "None"):
            continue
        match = _MODULE_ID_RE.search(item)
        if match is None:
            raise WorkspaceError(
                code="TOOL_INPUT_INVALID",
                where="module_vfs:ASSEMBLY.md",
                why=f"「已装入」条目缺少有效 module_id：{stripped}",
                fix="请使用格式 `- `mod_xxxxxxxxxxxxxxxx` | 类型 | 名称 | rev=rev_...`",
                details={"line": stripped},
            )
        mod_id = match.group(0)
        if mod_id in seen:
            raise WorkspaceError(
                code="TOOL_INPUT_INVALID",
                where="module_vfs:ASSEMBLY.md",
                why=f"「已装入」中重复出现模块：{mod_id}",
                fix="同一模块在作品中只能绑定一个版本，请去重后重试",
                details={"module_id": mod_id},
            )
        seen.add(mod_id)
        rev_match = _REV_RE.search(item)
        rev_id = rev_match.group(1) if rev_match is not None else None
        desired.append((mod_id, rev_id))

    if not found_section:
        raise WorkspaceError(
            code="TOOL_INPUT_INVALID",
            where="module_vfs:ASSEMBLY.md",
            why="缺少「## 已装入」小节",
            fix="保留「## 已装入」标题并在其下列出要装入的模块",
        )
    return desired


def apply_assembly_markdown(
    workspace: Workspace,
    library: ModuleLibrary,
    text: str,
) -> dict[str, Any]:
    """解析 ``模块/ASSEMBLY.md`` 并通过 ``AssemblyService`` CAS 原子更新作品绑定。"""
    desired = _parse_mounted_section(text)
    store = AssemblyStore(Path(workspace.root))
    current = store.read()
    current_by_mod = {binding.module.module_id: binding for binding in current.bindings}
    desired_ids = {mod_id for mod_id, _ in desired}

    if not desired and not current.bindings:
        return {
            "path": MODULE_ASSEMBLY_VFS_PATH,
            "action": "update",
            "bound": [],
            "unbound": [],
            "upgraded": [],
            "total_bindings": 0,
        }

    service = AssemblyService(library, workspace)
    bound_ids: list[str] = []
    unbound_ids: list[str] = []
    upgraded_ids: list[str] = []

    for binding in current.bindings:
        mod_id = binding.module.module_id
        if mod_id not in desired_ids:
            service.unbind(
                binding_id=binding.id,
                expected_digest=store.digest(),
                request_key=_new_request_key("vfs-unbind"),
            )
            unbound_ids.append(mod_id)

    for mod_id, requested_rev in desired:
        info = library.module(mod_id)
        if info.deleted:
            raise WorkspaceError(
                code="MODULE_TRASHED_CONFLICT",
                where=f"module_vfs:ASSEMBLY.md:{mod_id}",
                why=f"模块 {mod_id}（{info.name}）已删除，不能装入作品",
                fix="请选择未删除的模块，或在模块库恢复后再装入",
                details={"module_id": mod_id},
            )
        target_rev = requested_rev or info.head
        if not target_rev:
            raise WorkspaceError(
                code="MODULE_REVISION_NOT_FOUND",
                where=f"module_vfs:ASSEMBLY.md:{mod_id}",
                why=f"模块 {mod_id} 还没有已发布版本",
                fix="先为该模块写入条目并发布版本",
                details={"module_id": mod_id},
            )
        existing = current_by_mod.get(mod_id)
        if existing is None:
            service.bind(
                module_id=mod_id,
                revision_id=target_rev,
                label=info.name,
                expected_digest=store.digest(),
                request_key=_new_request_key("vfs-bind"),
            )
            bound_ids.append(mod_id)
        elif existing.module.revision_id != target_rev:
            service.upgrade(
                binding_id=existing.id,
                revision_id=target_rev,
                expected_digest=store.digest(),
                request_key=_new_request_key("vfs-upgrade"),
            )
            upgraded_ids.append(mod_id)

    updated = store.read()
    return {
        "path": MODULE_ASSEMBLY_VFS_PATH,
        "action": "update",
        "bound": bound_ids,
        "unbound": unbound_ids,
        "upgraded": upgraded_ids,
        "total_bindings": len(updated.bindings),
    }


def list_module_vfs_entries(
    workspace: Workspace,
    library: ModuleLibrary,
    assembly: Assembly,
) -> list[dict[str, Any]]:
    """列出 ``模块/ASSEMBLY.md`` 与当前已装入模块的条目清单。"""
    assembly_text = render_assembly_markdown(workspace, library, assembly)
    rows: list[dict[str, Any]] = [
        {
            "path": MODULE_ASSEMBLY_VFS_PATH,
            "kind": "module_assembly",
            "title": "作品模块装配清单",
            "size": len(assembly_text.encode("utf-8")),
            "readonly": False,
        }
    ]
    for binding in assembly.bindings:
        mod_id = binding.module.module_id
        rev_id = binding.module.revision_id
        try:
            module = library.module(mod_id)
            revision = library.revision(module_id=mod_id, revision_id=rev_id)
        except WorkspaceError:
            continue
        for entry in revision.entries:
            rows.append(
                {
                    "path": f"模块/{module.module_id}/{entry.entry_id}.md",
                    "kind": "module_entry",
                    "module_id": module.module_id,
                    "module_kind": module.kind,
                    "module_name": module.name,
                    "revision_id": revision.revision_id,
                    "title": entry.title,
                    "size": entry.chars,
                    "readonly": False,
                }
            )
    return rows


def search_module_vfs(
    library: ModuleLibrary,
    assembly: Assembly,
    *,
    query: str,
    path_filter: str | None = None,
) -> list[tuple[str, int, str]]:
    """在已装入模块条目正文中按关键字检索。"""
    needle = query.casefold()
    norm_filter = _normalize_vfs_path(path_filter) if path_filter else None
    hits: list[tuple[str, int, str]] = []
    for binding in assembly.bindings:
        mod_id = binding.module.module_id
        rev_id = binding.module.revision_id
        try:
            module = library.module(mod_id)
            revision = library.revision(module_id=mod_id, revision_id=rev_id)
        except WorkspaceError:
            continue
        for entry in revision.entries:
            vfs_path = f"模块/{module.module_id}/{entry.entry_id}.md"
            named_path = f"模块/{module.kind}/{module.name}/{entry.entry_id}.md"
            if norm_filter and norm_filter not in (vfs_path, named_path):
                continue
            try:
                raw_text, _ = _read_entry_full(
                    library,
                    module_id=mod_id,
                    revision_id=rev_id,
                    entry_id=entry.entry_id,
                )
            except WorkspaceError:
                continue
            for lineno, line in enumerate(raw_text.splitlines(), start=1):
                if needle in line.casefold():
                    hits.append((vfs_path, lineno, line))
    return hits


def read_module_vfs(
    workspace: Workspace,
    library: ModuleLibrary,
    assembly: Assembly,
    path: str,
) -> tuple[str, str, dict[str, Any]]:
    """读取 ``模块/ASSEMBLY.md`` 或指定模块条目原文。"""
    normalized = _normalize_vfs_path(path)
    if normalized == MODULE_ASSEMBLY_VFS_PATH:
        text = render_assembly_markdown(workspace, library, assembly)
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        return (
            text,
            digest,
            {
                "path": MODULE_ASSEMBLY_VFS_PATH,
                "kind": "module_assembly",
                "readonly": False,
                "record_material": False,
            },
        )

    target = _parse_entry_target(normalized, where="tools.read")
    module, revision_id = _resolve_module(library, assembly, target)
    if module is None or not revision_id:
        raise WorkspaceError(
            code="FILE_NOT_FOUND",
            where=f"tools.read:{normalized}",
            why=f"找不到模块或版本：{normalized}",
            fix="先用 read(path='模块/ASSEMBLY.md') 查看现有模块，或用 write 新建",
            details={"path": normalized},
        )
    text, digest = _read_entry_full(
        library,
        module_id=module.module_id,
        revision_id=revision_id,
        entry_id=target.entry_id,
    )
    lib_id = library.library_id or ""
    return (
        text,
        digest,
        {
            "path": f"模块/{module.module_id}/{target.entry_id}.md",
            "kind": "module_entry",
            "module_id": module.module_id,
            "module_kind": module.kind,
            "module_name": module.name,
            "revision_id": revision_id,
            "entry_id": target.entry_id,
            "source_path": source_path(lib_id, module.module_id, revision_id, target.entry_id),
            "readonly": False,
            "record_material": True,
        },
    )


def _commit_entry_write(
    workspace: Workspace,
    library: ModuleLibrary,
    assembly: Assembly,
    target: _TargetSpec,
    text: str,
    *,
    where: str,
) -> dict[str, Any]:
    module, read_rev = _resolve_module(library, assembly, target)
    if module is None:
        if target.kind is None or target.module_name is None:
            raise WorkspaceError(
                code="MODULE_NOT_FOUND",
                where=where,
                why=f"模块 {target.module_id} 不存在，且 3 段路径无法新建模块",
                fix="新建模块请使用 4 段路径：模块/<类型>/<模块名>/<条目ID>.md",
                details={"module_id": target.module_id},
            )
        draft = _build_entry_draft(
            text, module_kind=target.kind, entry_id=target.entry_id, where=where
        )
        created = library.create_module(
            kind=target.kind,
            name=target.module_name,
            entries=[draft],
            request_key=_new_request_key("vfs-create"),
        )
        mod_view = created.get("module")
        rev_view = created.get("revision")
        assert isinstance(mod_view, Mapping) and isinstance(rev_view, Mapping)
        module_id = str(mod_view["module_id"])
        revision_id = str(rev_view["revision_id"])
        store = AssemblyStore(Path(workspace.root))
        AssemblyService(library, workspace).bind(
            module_id=module_id,
            revision_id=revision_id,
            label=target.module_name,
            expected_digest=store.digest(),
            request_key=_new_request_key("vfs-bind"),
        )
        rendered = entry_markdown(draft)
        return {
            "path": f"模块/{module_id}/{draft.entry_id}.md",
            "action": "create",
            "module_id": module_id,
            "module_kind": target.kind,
            "module_name": target.module_name,
            "revision_id": revision_id,
            "entry_id": draft.entry_id,
            "chars": len(rendered),
            "size": len(rendered.encode("utf-8")),
            "bound": True,
        }

    draft = _build_entry_draft(
        text, module_kind=module.kind, entry_id=target.entry_id, where=where
    )
    binding = _find_binding(assembly, module.module_id)
    store = AssemblyStore(Path(workspace.root))
    service = AssemblyService(library, workspace)

    if (
        binding is not None
        and module.head is not None
        and binding.module.revision_id != module.head
    ):
        existing_drafts = _load_revision_drafts(
            library, module=module, revision_id=binding.module.revision_id
        )
        updated_drafts, entry_action = _upsert_draft(existing_drafts, draft)
        new_rev = library.save_workspace_revision(
            module_id=module.module_id,
            base_revision=binding.module.revision_id,
            entries=updated_drafts,
            request_key=_new_request_key("vfs-ws-rev"),
        )
        service.upgrade(
            binding_id=binding.id,
            revision_id=new_rev.revision_id,
            expected_digest=store.digest(),
            request_key=_new_request_key("vfs-upgrade"),
        )
    else:
        base_rev = module.head or read_rev
        existing_drafts = _load_revision_drafts(library, module=module, revision_id=base_rev)
        updated_drafts, entry_action = _upsert_draft(existing_drafts, draft)
        new_rev = library.publish(
            module_id=module.module_id,
            base_revision=module.head,
            expected_head=module.head,
            entries=updated_drafts,
            request_key=_new_request_key("vfs-publish"),
        )
        if binding is None:
            service.bind(
                module_id=module.module_id,
                revision_id=new_rev.revision_id,
                label=module.name,
                expected_digest=store.digest(),
                request_key=_new_request_key("vfs-bind"),
            )
        elif binding.module.revision_id != new_rev.revision_id:
            service.upgrade(
                binding_id=binding.id,
                revision_id=new_rev.revision_id,
                expected_digest=store.digest(),
                request_key=_new_request_key("vfs-upgrade"),
            )

    rendered = entry_markdown(draft)
    return {
        "path": f"模块/{module.module_id}/{draft.entry_id}.md",
        "action": entry_action,
        "module_id": module.module_id,
        "module_kind": module.kind,
        "module_name": module.name,
        "revision_id": new_rev.revision_id,
        "entry_id": draft.entry_id,
        "chars": len(rendered),
        "size": len(rendered.encode("utf-8")),
        "bound": True,
    }


def _upsert_draft(
    existing: Sequence[EntryDraft], new_draft: EntryDraft
) -> tuple[list[EntryDraft], str]:
    replaced = False
    out: list[EntryDraft] = []
    for item in existing:
        if item.entry_id == new_draft.entry_id:
            out.append(new_draft)
            replaced = True
        else:
            out.append(item)
    if not replaced:
        out.append(new_draft)
    return out, ("update" if replaced else "create")


def write_module_vfs(
    workspace: Workspace,
    library: ModuleLibrary,
    assembly: Assembly,
    path: str,
    text: str,
) -> dict[str, Any]:
    """通过 ``write`` 写入 ``模块/ASSEMBLY.md`` 或创建/更新模块条目。"""
    normalized = _normalize_vfs_path(path)
    if normalized == MODULE_ASSEMBLY_VFS_PATH:
        return apply_assembly_markdown(workspace, library, text)
    target = _parse_entry_target(normalized, where="tools.write")
    return _commit_entry_write(
        workspace, library, assembly, target, text, where=f"tools.write:{normalized}"
    )


def edit_module_vfs(
    workspace: Workspace,
    library: ModuleLibrary,
    assembly: Assembly,
    path: str,
    ops: Sequence[tuple[str, str]],
) -> dict[str, Any]:
    """通过 ``edit`` 局部替换 ``模块/ASSEMBLY.md`` 或模块条目并发布/装入。"""
    normalized = _normalize_vfs_path(path)
    if normalized == MODULE_ASSEMBLY_VFS_PATH:
        before_text = render_assembly_markdown(workspace, library, assembly)
        updated_text = _apply_edits(before_text, ops, path=normalized)
        result = apply_assembly_markdown(workspace, library, updated_text)
        result["edits"] = len(ops)
        return result

    target = _parse_entry_target(normalized, where="tools.edit")
    module, revision_id = _resolve_module(library, assembly, target)
    if module is None or not revision_id:
        raise WorkspaceError(
            code="FILE_NOT_FOUND",
            where=f"tools.edit:{normalized}",
            why=f"找不到要修改的模块：{normalized}",
            fix="新建模块或条目请使用 write",
            details={"path": normalized},
        )
    before_text, _ = _read_entry_full(
        library,
        module_id=module.module_id,
        revision_id=revision_id,
        entry_id=target.entry_id,
    )
    updated_text = _apply_edits(before_text, ops, path=normalized)
    result = _commit_entry_write(
        workspace, library, assembly, target, updated_text, where=f"tools.edit:{normalized}"
    )
    result["edits"] = len(ops)
    return result
