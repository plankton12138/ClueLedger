"""设定分区与装配尺寸（0.8 A）。

契约：

- 分区预算按**实际渲染出的字符数**计算：分区标题、截断提示与正文都占位；
- 固定设定超出预算时截短正文并写明还剩多少，读取入口不能整块消失；
- ``PROFILE_BUDGETS`` 是分区字符预算之和，不是整轮 token 上限，实际 token 另行记录。

三种长度的设定用同一个临时作品生成，不依赖本机样例目录。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hastings.workspace import assembly
from hastings.workspace.assembly import Partition, assemble
from hastings.workspace.context import build_assembled_context
from hastings.workspace.errors import WorkspaceError
from hastings.workspace.files import Workspace

_CHAPTER = "正文/0001 雨夜.md"


def _workspace(tmp_path: Path) -> Workspace:
    workspace = Workspace.create(tmp_path / "雪山旅馆")
    workspace.write(_CHAPTER, "第一章 雨夜\n\n雪压住了山路。", expected_digest=None)
    return workspace












def test_partition_budget_counts_the_rendered_title() -> None:
    """预算比较的是实际渲染文本；``## 段落`` 这些字符也占位。"""
    header = len("## 段落\n\n")
    over = Partition(key="p", title="段落", text="字" * (100 - header + 1), budget=100)
    exact = Partition(key="q", title="段落", text="字" * (100 - header), budget=100)

    result = assemble("writer", [Partition("i", "要求", "要求", 100, required=True), over, exact])

    assert [(skip.key, skip.reason, skip.chars) for skip in result.skipped] == [
        ("p", "budget", 101)
    ]
    assert [part.key for part in result.parts] == ["i", "q"]
    assert result.used == len("## 要求\n\n要求") + 100


def test_summary_reports_rendered_sizes(tmp_path: Path) -> None:
    assembled = build_assembled_context(_workspace(tmp_path))
    summary = assembled.summary()

    parts = {item["key"]: item["chars"] for item in summary["parts"]}  # type: ignore[index]
    assert parts["catalog"] == len(
        next(part for part in assembled.parts if part.key == "catalog").render()
    )
    assert summary["budget"] == {
        "limit": assembly.PROFILE_BUDGETS["writer"],
        "used": assembled.used,
    }  # type: ignore[index]


def test_writer_limit_is_a_partition_character_budget() -> None:
    """分区字符预算之和；它不是整轮 token 上限，也不参与 token 统计。

    v1.1 起含结构层（STRUCTURE_INJECT_BUDGET）与台账（LEDGER_INJECT_BUDGET），
    v1.2 起含作者写作约定（STYLE_INJECT_BUDGET），总预算随之扩大。
    """
    writer = assembly.PROFILE_BUDGETS["writer"]
    assert writer == (
        assembly.INSTRUCTIONS_BUDGET
        + assembly.CATALOG_BUDGET
        + assembly.STRUCTURE_INJECT_BUDGET
        + assembly.STYLE_INJECT_BUDGET
        + assembly.MODULES_BUDGET
        + assembly.MATERIALS_BUDGET
        + assembly.STORY_BUDGET
        + assembly.IDEAS_BUDGET
        + assembly.INDEX_BUDGET
        + assembly.GLOSSARY_BUDGET
        + assembly.TIMELINE_BUDGET
        + assembly.CLUES_BUDGET
        + assembly.LEDGER_INJECT_BUDGET
        + assembly.HISTORY_BUDGET
    )
    assert writer == 75_100


def test_modules_partition_is_optional_and_reports_why_it_was_skipped(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    assembled = build_assembled_context(workspace, modules="模块" * (assembly.MODULES_BUDGET + 1))

    assert "modules" not in {item.key for item in assembled.parts}
    skipped = next(item for item in assembled.skipped if item.key == "modules")
    assert skipped.reason == "budget"
    assert skipped.chars > assembly.MODULES_BUDGET
