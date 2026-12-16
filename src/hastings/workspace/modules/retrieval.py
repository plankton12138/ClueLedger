"""模块索引与按目标章确定性选择。

只保留写作上下文装配真正使用的两项只读摘要能力：
- ``module_overview``：L0 模块索引，列已装精确版本和全局库摘要，不读取条目正文。
- ``relevant_module_note``：目标章已知时，按条目的计划字段确定性选出本轮相关条目定位行。
"""

from __future__ import annotations

from collections.abc import Mapping

from hastings.library.catalog import CatalogEntry
from hastings.library.modules import ModuleLibrary
from hastings.library.presets import PRESETS
from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.modules.assembly import Assembly

__all__ = [
    "SELECTION_RESULT_LIMIT",
    "SELECTION_SCAN_LIMIT",
    "module_overview",
    "relevant_module_note",
]

#: 按需选择的扫描上限：超出即停下并如实说明没扫完，不静默漏项。
SELECTION_SCAN_LIMIT = 300
#: 「本轮相关」注入的条目上限；更多命中让模型用 read(query=...) 按关键词继续找。
SELECTION_RESULT_LIMIT = 8


def module_overview(assembly: Assembly, library: ModuleLibrary | None, *, limit: int = 20) -> str:
    """L0 模块索引：列已装精确版本和全局库摘要，不读取任何条目正文。"""
    labels: dict[str, str] = {item.kind: item.label for item in PRESETS}
    lines: list[str] = ["当前作品已装模块："]
    if not assembly.bindings:
        lines.append("- 无")
    for binding in assembly.bindings[: max(1, limit)]:
        base = (
            f"- {binding.label or binding.module.module_id}"
            f"｜{binding.module.module_id}@{binding.module.revision_id}"
        )
        if library is None:
            lines.append(f"{base}｜（模块库不可用）")
            continue
        try:
            revision = library.revision(
                module_id=binding.module.module_id,
                revision_id=binding.module.revision_id,
            )
        except WorkspaceError as exc:
            lines.append(f"{base}｜（不可用：{exc.why}）")
            continue
        lines.append(
            f"{base}｜{labels.get(revision.module_kind, revision.module_kind)}"
            f"｜{len(revision.entries)} 条"
        )
    remaining = len(assembly.bindings) - min(len(assembly.bindings), max(1, limit))
    if remaining > 0:
        lines.append(
            f"- （还有 {remaining} 个模块未列出；"
            '可通过 `read(path="模块/ASSEMBLY.md")` 查看精确版本）'
        )
    if library is None:
        lines.extend(["", "全局模块库当前不可用。"])
        return "\n".join(lines)

    page = library.modules(limit=max(1, limit), include_deleted=False, include_preview=False)
    raw_rows = page.get("items")
    rows = (
        [item for item in raw_rows if isinstance(item, dict)] if isinstance(raw_rows, list) else []
    )
    installed = {
        (binding.module.module_id, binding.module.revision_id) for binding in assembly.bindings
    }
    lines.extend(["", "全局模块库（只读索引；可按需读取，未装入不代表不可查看）："])
    if not rows:
        lines.append("- 无可用模块")
    for row in rows:
        module_id = str(row.get("module_id") or "")
        revision_id = str(row.get("head") or "")
        state = "已装入当前版本" if (module_id, revision_id) in installed else "未装入"
        lines.append(
            f"- {row.get('name') or module_id}｜{module_id}@{revision_id or '无版本'}｜{state}"
        )
        summary = str(row.get("summary") or "").strip()
        if summary:
            lines.append(f"  摘要：{summary}")
        raw_titles = row.get("entry_titles")
        titles = (
            [str(item) for item in raw_titles if str(item).strip()]
            if isinstance(raw_titles, list)
            else []
        )
        if titles:
            lines.append("  条目：" + "、".join(titles[:8]))
    total = int(str(page.get("total") or 0))
    if total > len(rows):
        lines.append(
            f'- 另有 {total - len(rows)} 个模块；可用 `read(path="模块/ASSEMBLY.md")` 查看全部。'
        )
    lines.append(
        "- 目录命中不等于读过正文；需要详情时用"
        ' `read(path="模块/<module_id>/<entry_id>.md")` 读取。'
    )
    return "\n".join(lines)


def relevant_module_note(
    assembly: Assembly,
    library: ModuleLibrary | None,
    *,
    target_chapter: int,
    limit: int = SELECTION_RESULT_LIMIT,
) -> tuple[str, tuple[str, ...]]:
    """按目标章确定性选择相关模块条目（按条目的计划字段，不做语义猜测）。"""
    if library is None or not assembly.bindings:
        return "", ()
    labels: dict[str, str] = {item.kind: item.label for item in PRESETS}
    rows: list[str] = []
    module_ids: list[str] = []
    scanned = 0
    limited = False
    for binding in assembly.bindings:
        if limited or len(rows) >= max(1, limit):
            break
        try:
            revision = library.revision(
                module_id=binding.module.module_id,
                revision_id=binding.module.revision_id,
            )
        except WorkspaceError:
            continue
        for entry in revision.entries:
            if scanned >= SELECTION_SCAN_LIMIT:
                limited = True
                break
            scanned += 1
            if not _entry_targets_chapter(entry, target_chapter):
                continue
            rows.append(
                f"- {labels.get(revision.module_kind, revision.module_kind)}"
                f"｜{entry.title}｜{_chapter_span(entry, target_chapter)}"
                f"｜{revision.module_id}:{entry.entry_id}"
            )
            if binding.module.module_id not in module_ids:
                module_ids.append(binding.module.module_id)
    if not rows:
        return "", ()
    trailer = "- （命中不等于读过：写之前用 `read` 读取条目原文。）"
    if limited:
        trailer = (
            "- （条目较多，本轮只扫描了部分；需要更全时用 `read(query=...)` 按关键词查。）\n"
            + trailer
        )
    note = (
        f"### 本轮相关条目（按目标章第 {target_chapter} 章确定性选择）\n"
        + "\n".join(rows)
        + "\n"
        + trailer
    )
    return note, tuple(module_ids)


def _entry_targets_chapter(entry: CatalogEntry, target_chapter: int) -> bool:
    """计划字段是否覆盖目标章；字段缺失或不是数字时不猜。"""
    fields = entry.fields
    plant = _int_field(fields, "planned_plant_chapter")
    if plant is not None:
        resolve = _int_field(fields, "planned_resolve_chapter")
        return plant <= target_chapter and (resolve is None or target_chapter <= resolve)
    planned = _int_field(fields, "planned_chapter")
    return planned is not None and planned == target_chapter


def _int_field(fields: Mapping[str, object], key: str) -> int | None:
    value = fields.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _chapter_span(entry: CatalogEntry, target_chapter: int) -> str:
    plant = _int_field(entry.fields, "planned_plant_chapter")
    if plant is not None:
        resolve = _int_field(entry.fields, "planned_resolve_chapter")
        detail = f"埋设第 {plant} 章"
        if resolve is not None:
            detail += f"、计划第 {resolve} 章回收"
        return detail
    planned = _int_field(entry.fields, "planned_chapter")
    return f"计划第 {planned} 章" if planned is not None else f"关联第 {target_chapter} 章"
