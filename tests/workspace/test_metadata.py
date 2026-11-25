"""作品元信息（0.5 V05-3A）。

契约：章序来自文件的四位编号，不按列表位置重新编号；显示名称由服务端统一生成，
目录、稿纸、模型目录与材料选择器使用同一份结果。人物标签只来自小传开头的结构化
元信息，格式损坏或未知值给诊断，不猜测身份。

本文件只验证元信息解析与目录/读取结果；本轮材料、索引与检索属于 V05-3B 之后。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hastings.workspace.errors import WorkspaceError
from hastings.workspace.files import Workspace
from hastings.workspace.metadata import (
    chinese_number,
    parse_chapter,
    parse_chapters,
)

# -- 中文编号 ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1, "一"),
        (3, "三"),
        (10, "十"),
        (11, "十一"),
        (20, "二十"),
        (21, "二十一"),
        (100, "一百"),
        (101, "一百零一"),
        (110, "一百一十"),
        (111, "一百一十一"),
        (1000, "一千"),
        (1001, "一千零一"),
    ],
)
def test_chinese_number_boundaries(value: int, expected: str) -> None:
    assert chinese_number(value) == expected


# -- 章节显示名 -------------------------------------------------------------


def test_regular_chapter_takes_number_from_filename() -> None:
    meta = parse_chapter("正文/0003 书房里的脚印.md", "# 书房里的脚印\n")

    assert meta.number == 3
    assert meta.title == "书房里的脚印"
    assert meta.display_title == "第三章 书房里的脚印"
    assert meta.chapter_type == "regular"


def test_missing_chapter_does_not_shift_later_numbers() -> None:
    metas = parse_chapters(
        "雪山旅馆",
        [
            ("正文/0001 暴雪来客.md", "# 暴雪来客\n"),
            ("正文/0003 书房里的脚印.md", "# 书房里的脚印\n"),
        ],
    )

    assert [meta.display_title for meta in metas] == [
        "第一章 暴雪来客",
        "第三章 书房里的脚印",
    ]


def test_numbered_h2_heading_wins_over_h1() -> None:
    meta = parse_chapter("正文/0003 脚印.md", "## 第三章 书房里的脚印\n\n正文。\n")

    assert meta.title == "书房里的脚印"
    assert meta.display_title == "第三章 书房里的脚印"


def test_repeated_book_title_falls_back_to_filename() -> None:
    metas = parse_chapters(
        "雪山旅馆",
        [
            ("正文/0001 暴雪来客.md", "# 雪山旅馆\n\n正文。\n"),
            ("正文/0002 夜访.md", "# 雪山旅馆\n\n正文。\n"),
        ],
    )

    assert [meta.display_title for meta in metas] == ["第一章 暴雪来客", "第二章 夜访"]
    assert all(any("重复" in item for item in meta.warnings) for meta in metas)


def test_h1_equal_to_work_name_falls_back_to_filename() -> None:
    metas = parse_chapters("雪山旅馆", [("正文/0001 暴雪来客.md", "# 雪山旅馆\n")])

    assert metas[0].display_title == "第一章 暴雪来客"
    assert any("作品名" in item for item in metas[0].warnings)


def test_title_number_conflict_keeps_filename_number() -> None:
    meta = parse_chapter("正文/0003 雪停.md", "# 第五章 雪停\n")

    assert meta.display_title == "第三章 雪停"
    assert any("第五章" in item for item in meta.warnings)


def test_unnumbered_file_does_not_invent_number() -> None:
    meta = parse_chapter("正文/雪停.md", "# 雪停\n")

    assert meta.number is None
    assert meta.display_title == "雪停"
    assert any("编号" in item for item in meta.warnings)


def test_heading_number_does_not_set_chapter_number() -> None:
    """没有四位编号时，标题里的「第三章」只给章名与诊断，不成为章序。"""
    meta = parse_chapter("正文/雪停.md", "# 第三章 雪停\n")

    assert meta.number is None
    assert meta.title == "雪停"
    assert meta.display_title == "雪停"
    assert any("第三章" in item and "四位章序" in item for item in meta.warnings)


def test_chapter_without_any_name_shows_placeholder() -> None:
    meta = parse_chapter("正文/0004.md", "")

    assert meta.title == "（未命名）"
    assert meta.display_title == "第四章（未命名）"


def test_duplicate_numbers_are_reported() -> None:
    metas = parse_chapters(
        "雪山旅馆",
        [("正文/0003 甲.md", "# 甲\n"), ("正文/0003 乙.md", "# 乙\n")],
    )

    assert all(any("两个文件" in item for item in meta.warnings) for meta in metas)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("正文/0000 序章 暴雪前的信.md", "序章 暴雪前的信"),
        ("正文/0000 序章.md", "序章"),
        ("正文/0012 尾声.md", "尾声"),
        ("正文/0012 尾声 雪停了.md", "尾声 雪停了"),
        ("正文/番外 林远的信.md", "番外 林远的信"),
    ],
)
def test_special_chapters_use_explicit_names(path: str, expected: str) -> None:
    assert parse_chapter(path, "").display_title == expected


# -- 人物标签 ---------------------------------------------------------------




def test_catalog_and_read_share_display_fields(tmp_path: Path) -> None:
    workspace = Workspace.create(tmp_path / "雪山旅馆")
    workspace.write("正文/0001 暴雪来客.md", "# 雪山旅馆\n\n正文。\n", expected_digest=None)
    catalog = workspace.catalog()
    chapter = catalog.chapters[0]

    assert chapter.display_title == "第一章 暴雪来客"
    assert chapter.chapter_number == 1
    assert any("作品名" in item for item in chapter.metadata_warnings)
    assert workspace.describe(chapter.path) == chapter
