"""按任务用途装配作品目录、已装模块、参考材料与写作要求。

模块只注入精确版本的短目录，原文通过模块工具读取。分区按渲染后的字符数计预算。
作者设定、未来计划和正文已经披露的事实分别处理，不互相推断。
"""

from __future__ import annotations

from hastings.prompts.minimal import MINIMAL_WRITING_INSTRUCTIONS
from hastings.prompts.sections import (
    CATALOG_CHAPTERS_HEAD,
    CATALOG_MISSING,
    CATALOG_NO_CHAPTERS,
    IDEAS_HEAD,
    IDEAS_TRUNCATED_NOTE,
    MATERIALS_EMPTY,
    MATERIALS_LIST_HEAD,
    MATERIALS_UNREAD,
    MATERIALS_UNREAD_TRAILER,
    PARTITION_TITLES,
    catalog_truncated_note,
    catalog_warning_note,
    history_facts_text,
    materials_focus_chapter_note,
    materials_focus_object_note,
    materials_focus_selection_note,
    materials_full_note,
    materials_partial_note,
    materials_selected_note,
    selected_path_note,
)
from hastings.workspace.assembly import (
    CATALOG_BUDGET,
    CLUES_BUDGET,
    GLOSSARY_BUDGET,
    HISTORY_BUDGET,
    IDEAS_BUDGET,
    INSTRUCTIONS_BUDGET,
    LEDGER_INJECT_BUDGET,
    MATERIALS_BUDGET,
    MODULES_BUDGET,
    STORY_BUDGET,
    STRUCTURE_INJECT_BUDGET,
    TIMELINE_BUDGET,
    AssembledContext,
    Exclusion,
    Partition,
    Profile,
    assemble,
    body_budget,
)
from hastings.workspace.clues import ClueStore, build_clues, clues_section
from hastings.workspace.files import Workspace
from hastings.workspace.glossary import GlossaryStore, build_glossary, glossary_section
from hastings.workspace.materials import (
    IDEA_PREREAD_CHARS,
    LIST_PREVIEW_CHARS,
    ContextSnapshot,
    MaterialSummary,
)
from hastings.workspace.state_store import state_chapter
from hastings.workspace.style_io import style_partition
from hastings.workspace.timeline import TimelineStore, build_timeline, timeline_section

__all__ = [
    "IDEAS_BUDGET",
    "build_assembled_context",
    "build_system_prompt",
    "catalog_section",
    "ideas_section",
    "materials_section",
]


def catalog_section(workspace: Workspace) -> str:
    """章节按文件名列出。

    条目过多时按行截断并说明还剩多少：目录只是定位材料，模型可以用 ``list_files``
    分页看其余条目，不必把整本书的文件名一次塞进提示词。
    """
    catalog = workspace.catalog()
    lines = [CATALOG_CHAPTERS_HEAD]
    if catalog.chapters:
        for entry in catalog.chapters:
            state = "" if entry.exists else CATALOG_MISSING
            lines.append(f"- {entry.path}｜{entry.display_title}{state}")
            for warning in entry.metadata_warnings:
                lines.append(catalog_warning_note(warning))
    else:
        lines.append(CATALOG_NO_CHAPTERS)
    text = "\n".join(lines)
    if len(text) <= LIST_PREVIEW_CHARS:
        return text
    kept: list[str] = []
    used = 0
    for line in lines:
        if used + len(line) + 1 > LIST_PREVIEW_CHARS:
            break
        kept.append(line)
        used += len(line) + 1
    total_entries = len(catalog.chapters)
    kept_entries = sum(1 for line in kept if line.startswith("- ") and line.count("｜") >= 1)
    kept.append(catalog_truncated_note(total_entries, kept_entries))
    return "\n".join(kept)


def ideas_section(snapshot: ContextSnapshot | None) -> str:
    """作者本轮选中的灵感：按修订冻结，只用于讨论与参考，不是正文事实。"""
    if snapshot is None or not snapshot.ideas:
        return ""
    lines = [IDEAS_HEAD]
    used = 0
    for item in snapshot.ideas:
        header = f"- 「{item.title or item.preview}」（{item.idea_id}@{item.revision_id}）"
        body = item.body.strip()
        remaining = min(IDEA_PREREAD_CHARS, IDEAS_BUDGET - used - len(header))
        if remaining <= 0:
            break
        if len(body) > remaining:
            body = body[: max(0, remaining - 20)].rstrip() + "\n" + IDEAS_TRUNCATED_NOTE
        lines.append(header)
        lines.append(body)
        used += len(header) + len(body)
    return "\n".join(lines)


def materials_section(
    snapshot: ContextSnapshot | None,
    summaries: tuple[MaterialSummary, ...],
) -> str:
    """本轮材料：当前阅读只用于定位，参考按实际提供的范围说明，不宣称模型已理解。

    这里不复制作者原话——原始要求已经在消息序列里；系统块只给定位与状态。
    """
    if snapshot is None and not summaries:
        return MATERIALS_EMPTY
    lines: list[str] = []
    if snapshot is not None and snapshot.selected_path:
        lines.append(materials_selected_note(snapshot.selected_path))
    focus = snapshot.discussion_focus if snapshot is not None else None
    if focus is not None:
        if focus.kind == "object" and focus.object_kind:
            lines.append(materials_focus_object_note(focus.object_kind, focus.object_id))
        elif focus.kind == "chapter":
            lines.append(materials_focus_chapter_note(focus.path))
        elif focus.kind == "selection" and focus.start is not None and focus.end is not None:
            lines.append(
                materials_focus_selection_note(focus.path, focus.start, focus.end, focus.quote)
            )
    if summaries:
        lines.append(MATERIALS_LIST_HEAD)
        for item in summaries:
            if item.status == "已提供全文":
                detail = materials_full_note(item.length)
            elif item.status == "已提供部分原文":
                detail = materials_partial_note(item.read_chars, item.length)
            else:
                detail = MATERIALS_UNREAD
            lines.append(f"  - `{item.path}`｜{detail}")
        if any(item.status != "已提供全文" for item in summaries):
            lines.append(MATERIALS_UNREAD_TRAILER)
    if snapshot is not None and snapshot.clues:
        from hastings.workspace.clue_context import clue_references_section

        block = clue_references_section(snapshot.clues)
        if block:
            lines.append(block)
    return "\n".join(lines)


def _default_instructions(profile: Profile) -> str:
    """每种用途的默认任务要求；调用方显式传入时以调用方为准。

    检查要求定义在 ``review`` 模块（与报告结构放在一起），这里延迟导入，避免模块
    加载顺序变成隐式契约。
    """
    if profile == "review":
        from hastings.prompts.reviewing import REVIEW_INSTRUCTIONS

        return REVIEW_INSTRUCTIONS
    return MINIMAL_WRITING_INSTRUCTIONS


def build_assembled_context(
    workspace: Workspace,
    *,
    profile: Profile = "writer",
    selected_path: str | None = None,
    history_facts: str = "",
    materials: str = "",
    story: str = "",
    ideas: str = "",
    modules: str = "",
    structure: str = "",
    style: str = "",
    ledger: str = "",
    instructions: str = "",
    glossary_store: GlossaryStore | None = None,
    timeline_store: TimelineStore | None = None,
    clue_store: ClueStore | None = None,
    as_of_chapter: int | None = None,
) -> AssembledContext:
    """按用途装配系统提示：分区、预算与跳过原因一起返回。

    各用途装的分区不同：检查给设定与证据相关分区；写正文全部装。
    """
    cutoff = state_chapter(workspace, selected_path=selected_path, explicit=as_of_chapter)
    task_instructions = instructions.strip() or _default_instructions(profile)
    parts: list[Partition] = [
        Partition(
            key="instructions",
            title=PARTITION_TITLES[
                "instructions_writer" if profile == "writer" else "instructions_review"
            ],
            text=task_instructions,
            budget=INSTRUCTIONS_BUDGET,
            required=True,
        )
    ]
    catalog = catalog_section(workspace)
    if selected_path:
        catalog = f"{catalog}\n\n{selected_path_note(selected_path)}"
    parts.append(
        Partition(
            key="catalog",
            title=PARTITION_TITLES["catalog"],
            text=catalog,
            budget=CATALOG_BUDGET,
            required=True,
        )
    )
    if profile in ("writer", "review") and structure.strip():
        # STRUCTURE.md 是唯一全局语义分区，常驻且不被预算裁掉。文件本身限制
        # 6000 字符，分区预算包含渲染标题；真装不下是
        # 装配故障，按必需分区报缺口，不静默截断。
        parts.append(
            Partition(
                key="structure",
                title=PARTITION_TITLES["structure"],
                text=structure,
                budget=STRUCTURE_INJECT_BUDGET,
                required=True,
            )
        )
    if profile == "writer" and style.strip():
        # 作者的写作约定紧跟全书结构，整份装入：规则不截断，装不下时在发送前报错。
        parts.append(style_partition(style))
    if profile in ("writer", "review") and modules.strip():
        # 只列已装实例与精确版本；条目正文仍要按需读取。索引任务不装这一块。
        parts.append(
            Partition(
                key="modules",
                title=PARTITION_TITLES["modules"],
                text=modules,
                budget=MODULES_BUDGET,
            )
        )
    if profile in ("writer", "review") and materials.strip():
        parts.append(
            Partition(
                key="materials",
                title=PARTITION_TITLES["materials"],
                text=materials,
                budget=MATERIALS_BUDGET,
            )
        )
    if profile in ("writer", "review") and story.strip():
        # 必需结构不因预算被丢掉：装不下由装配层报缺口，界面据此让作者缩小范围。
        parts.append(
            Partition(
                key="story",
                title=PARTITION_TITLES["story"],
                text=story,
                budget=STORY_BUDGET,
                required=True,
            )
        )
    if profile in ("writer", "review") and ledger.strip():
        # 装配顺序契约第 5 层：正文台账（只读事实）。空台账（起步前）按空跳过；
        # 台账只记事实，「该写哪章」由确定性对账决定，改派说明由调用方并进来。
        parts.append(
            Partition(
                key="ledger",
                title=PARTITION_TITLES["ledger"],
                text=ledger,
                budget=LEDGER_INJECT_BUDGET,
            )
        )
    if ideas.strip():
        parts.append(
            Partition(
                key="ideas",
                title=PARTITION_TITLES["ideas"],
                text=ideas,
                budget=IDEAS_BUDGET,
            )
        )
    if profile in ("writer", "review"):
        timeline_excluded: list[Exclusion] = []
        time_notes = timeline_section(
            build_timeline(workspace, timeline_store, as_of_chapter=cutoff),
            budget=body_budget(PARTITION_TITLES["timeline"], TIMELINE_BUDGET),
            excluded=timeline_excluded,
        )
        if time_notes.strip():
            parts.append(
                Partition(
                    key="timeline",
                    title=PARTITION_TITLES["timeline"],
                    text=time_notes,
                    budget=TIMELINE_BUDGET,
                    excluded=tuple(timeline_excluded),
                )
            )
        clue_excluded: list[Exclusion] = []
        clue_notes = clues_section(
            build_clues(workspace, clue_store, as_of_chapter=cutoff),
            budget=body_budget(PARTITION_TITLES["clues"], CLUES_BUDGET),
            excluded=clue_excluded,
        )
        if clue_notes.strip():
            parts.append(
                Partition(
                    key="clues",
                    title=PARTITION_TITLES["clues"],
                    text=clue_notes,
                    budget=CLUES_BUDGET,
                    excluded=tuple(clue_excluded),
                )
            )
    if profile == "writer":
        glossary_excluded: list[Exclusion] = []
        names = glossary_section(
            build_glossary(workspace, glossary_store, as_of_chapter=cutoff),
            excluded=glossary_excluded,
        )
        if names.strip():
            parts.append(
                Partition(
                    key="glossary",
                    title=PARTITION_TITLES["glossary"],
                    text=names,
                    budget=GLOSSARY_BUDGET,
                    excluded=tuple(glossary_excluded),
                )
            )
    if history_facts.strip():
        # 应用记录的执行事实，不是作者的要求：让模型知道上一轮到底成了没有。
        parts.append(
            Partition(
                key="history",
                title=PARTITION_TITLES["history"],
                text=history_facts_text(history_facts),
                budget=HISTORY_BUDGET,
            )
        )
    return assemble(profile, parts)


def build_system_prompt(
    workspace: Workspace,
    *,
    selected_path: str | None = None,
    history_facts: str = "",
    materials: str = "",
    story: str = "",
    modules: str = "",
    instructions: str = "",
) -> str:
    """系统提示文本：装配结果里的正文部分，保留给只关心文本的调用方。"""
    return build_assembled_context(
        workspace,
        profile="writer",
        selected_path=selected_path,
        history_facts=history_facts,
        materials=materials,
        story=story,
        modules=modules,
        instructions=instructions,
    ).text
