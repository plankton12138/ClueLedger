"""作品元信息：章序与章节显示名。

章序只来自文件的四位编号，不按列表位置重新编号：缺了第二章时，第三章仍然显示为
「第三章」。显示名优先采用开头明确的章节标题，其次采用有意义的一级标题，最后回退
文件名；与作品名相同或跨章重复的一级标题多半是书名，回退时留下诊断而不静默采用。

"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal

__all__ = [
    "ChapterMeta",
    "ChapterType",
    "chinese_number",
    "filename_without_order",
    "parse_chapter",
    "parse_chapters",
]

ChapterType = Literal["regular", "prologue", "epilogue", "extra"]

PLACEHOLDER_TITLE = "（未命名）"

_ORDER = re.compile(r"^(\d{4})(?!\d)")
_H1 = re.compile(r"^#\s+(.+?)\s*#*\s*$")
_H2 = re.compile(r"^##\s+(.+?)\s*#*\s*$")
_NUMBERED = re.compile(
    r"^第\s*([0-9０-９]+|[〇零一二三四五六七八九十百千两]+)\s*[章回节]"
    r"\s*[、,，.．:：\-—·]?\s*(.*)$"
)
_SPECIAL = re.compile(
    r"^(序章|序幕|楔子|引子|尾声|终章|后记|番外)(?:\s*[、,，.．:：\-—·]?\s*(.*))?$"
)
_SPECIAL_TYPES: dict[str, ChapterType] = {
    "序章": "prologue",
    "序幕": "prologue",
    "楔子": "prologue",
    "引子": "prologue",
    "尾声": "epilogue",
    "终章": "epilogue",
    "后记": "epilogue",
    "番外": "extra",
}
_TYPE_LABELS: dict[ChapterType, str] = {"prologue": "序章", "epilogue": "尾声", "extra": "番外"}

#: 标题只在开头这些行里找：章名应当在正文之前。
_HEADING_WINDOW = 20
#: 元信息只在文件开头这么大范围内解析；超出的按正文处理，避免整份文档被当成配置。
_METADATA_MAX_CHARS = 2000
_METADATA_MAX_LINES = 40

_CHINESE_DIGITS = {
    "〇": 0,
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CHINESE_UNITS = {"十": 10, "百": 100, "千": 1000}
_DIGITS_TEXT = "零一二三四五六七八九"
_UNITS_TEXT = ("千", "百", "十", "")


def chinese_number(value: int) -> str:
    """阿拉伯数字转章节用中文序号；只覆盖 1—9999，超出时原样返回数字。"""
    if not 0 < value <= 9999:
        return str(value)
    parts: list[str] = []
    zero_pending = False
    for index, unit in enumerate(_UNITS_TEXT):
        base = 10 ** (3 - index)
        digit = value // base % 10
        if digit == 0:
            if parts and value % base:
                zero_pending = True
            continue
        if zero_pending:
            parts.append("零")
            zero_pending = False
        parts.append(_DIGITS_TEXT[digit] + unit)
    text = "".join(parts)
    # 10—19 读作「十」「十一」，不写成「一十」。
    return text[1:] if text.startswith("一十") else text


@dataclass(frozen=True, slots=True)
class ChapterMeta:
    """一章的显示信息：纯章名、带章序的显示名、编号与诊断。"""

    path: str
    title: str
    display_title: str
    number: int | None
    chapter_type: ChapterType
    warnings: tuple[str, ...] = ()


def parse_chapter(path: str, text: str) -> ChapterMeta:
    """解析单章；跨文件的重复编号与重复书名由 :func:`parse_chapters` 补齐。"""
    signals = _scan_chapter(path, text)
    return _finish_chapter(signals, signals.warnings)


def filename_without_order(filename: str) -> str:
    """去掉文件名开头的四位编号与分隔符，其余部分（含「序章」这类标记）原样保留。

    导入时一级标题若是书名，回退用它而不是整条文件名：编号是存储用的，再拼一次会变成
    「0001 0001 暴雪来客.md」；而「序章」这类标记属于章名，去掉就丢了章节类型。
    """
    stem = PurePosixPath(filename).stem
    order = _ORDER.match(stem)
    base = stem[len(order.group(0)) :] if order else stem
    return base.strip(" -_·")


def parse_chapters(work_name: str, items: Iterable[tuple[str, str]]) -> tuple[ChapterMeta, ...]:
    """解析整本正文：先各自取候选，再统一判断重复书名与重复章序。"""
    signals = [_scan_chapter(path, text) for path, text in items]
    title_counts = Counter(
        _fold(item.heading_title)
        for item in signals
        if item.source == "heading" and item.heading_title
    )
    number_counts = Counter(
        item.number for item in signals if item.kind == "regular" and item.number is not None
    )
    folded_work = _fold(work_name)
    metas: list[ChapterMeta] = []
    for item in signals:
        warnings = list(item.warnings)
        name = item.name
        if item.source == "heading" and item.heading_title:
            folded = _fold(item.heading_title)
            if title_counts[folded] > 1:
                warnings.append(
                    f"一级标题「{item.heading_title}」在多章重复，已改用文件名中的章名"
                    "；确认是书名时请改成各章自己的标题。"
                )
                name = item.filename_name
            elif folded_work and folded == folded_work:
                warnings.append(
                    f"一级标题「{item.heading_title}」与作品名相同，已改用文件名中的章名"
                    "；这一行更像书名，不是章名。"
                )
                name = item.filename_name
        if item.kind == "regular" and item.number is not None and number_counts[item.number] > 1:
            warnings.append(
                f"正文里有第{chinese_number(item.number)}章的两个文件；"
                "显示沿用文件名，请改成不同章序。"
            )
        metas.append(_finish_chapter(item, warnings, name=name))
    return tuple(metas)


@dataclass(frozen=True, slots=True)
class _ChapterSignals:
    path: str
    kind: ChapterType
    number: int | None
    name: str
    source: Literal["explicit", "heading", "filename"]
    heading_title: str | None
    filename_name: str
    warnings: tuple[str, ...]


def _scan_chapter(path: str, text: str) -> _ChapterSignals:
    filename = PurePosixPath(path).name
    stem = PurePosixPath(filename).stem
    order = _ORDER.match(filename)
    file_number = int(order.group(1)) if order else None
    # 去掉编号时按 stem 截取，避免把扩展名带进章名。
    base = stem[len(order.group(0)) :] if order else stem
    filename_kind, _, filename_name = _split_marker(base.strip(" -_·"))

    explicit: tuple[ChapterType | None, int | None, str] | None = None
    plain_heading: str | None = None
    for line in text.split("\n")[:_HEADING_WINDOW]:
        h2 = _H2.match(line)
        if h2:
            kind, heading_number, name = _split_marker(h2.group(1))
            if kind or heading_number is not None:
                explicit = (kind, heading_number, name)
                break
            continue
        h1 = _H1.match(line)
        if h1:
            kind, heading_number, name = _split_marker(h1.group(1))
            if kind or heading_number is not None:
                explicit = (kind, heading_number, name)
                break
            if plain_heading is None:
                plain_heading = h1.group(1).strip()

    warnings: list[str] = []
    kind = filename_kind or (explicit[0] if explicit else None) or "regular"
    if filename_kind and explicit and explicit[0] and explicit[0] != filename_kind:
        warnings.append("文件名与标题的章节类型不一致，显示沿用文件名。")
    if (
        file_number is not None
        and explicit
        and explicit[1] is not None
        and explicit[1] != file_number
    ):
        warnings.append(
            f"标题写的是第{chinese_number(explicit[1])}章，文件名编号是"
            f"第{chinese_number(file_number)}章；显示沿用文件名编号。"
        )
    # 章序只取文件名编号：标题里的「第三章」用来提取章名与给诊断，不改章序。
    # 否则同一本书会出现「标题写的章」与「文件排第几」两套顺序，缺章时更难对齐。
    if file_number is None and kind == "regular":
        if explicit and explicit[1] is not None:
            warnings.append(
                f"标题写的是第{chinese_number(explicit[1])}章，文件名没有四位章序；"
                "显示不编造编号，需要章序时把文件重命名为「0005 章名.md」。"
            )
        else:
            warnings.append(
                "文件名没有四位章序，显示不编造编号；需要章序时把文件重命名为「0005 章名.md」。"
            )

    if explicit:
        return _ChapterSignals(
            path=path,
            kind=kind,
            number=file_number,
            name=explicit[2],
            source="explicit",
            heading_title=None,
            filename_name=filename_name,
            warnings=tuple(warnings),
        )
    if plain_heading:
        return _ChapterSignals(
            path=path,
            kind=kind,
            number=file_number,
            name=plain_heading,
            source="heading",
            heading_title=plain_heading,
            filename_name=filename_name,
            warnings=tuple(warnings),
        )
    return _ChapterSignals(
        path=path,
        kind=kind,
        number=file_number,
        name=filename_name,
        source="filename",
        heading_title=None,
        filename_name=filename_name,
        warnings=tuple(warnings),
    )


def _finish_chapter(
    signals: _ChapterSignals, warnings: Iterable[str], *, name: str | None = None
) -> ChapterMeta:
    title = (signals.name if name is None else name).strip()
    display = _display_title(signals.kind, signals.number, title)
    return ChapterMeta(
        path=signals.path,
        title=title or PLACEHOLDER_TITLE,
        display_title=display,
        number=signals.number,
        chapter_type=signals.kind,
        warnings=tuple(warnings),
    )


def _display_title(kind: ChapterType, number: int | None, name: str) -> str:
    if kind == "regular":
        if number is None:
            return name or PLACEHOLDER_TITLE
        prefix = f"第{chinese_number(number)}章"
        return f"{prefix} {name}" if name else f"{prefix}{PLACEHOLDER_TITLE}"
    label = _TYPE_LABELS[kind]
    return f"{label} {name}" if name else label


def _split_marker(text: str) -> tuple[ChapterType | None, int | None, str]:
    """把「序章 暴雪前的信」「第三章 书房里的脚印」拆成类型、章序与纯章名。"""
    clean = text.strip(" -_·")
    special = _SPECIAL.match(clean)
    if special:
        return _SPECIAL_TYPES[special.group(1)], None, (special.group(2) or "").strip()
    numbered = _NUMBERED.match(clean)
    if numbered:
        return None, _number_value(numbered.group(1)), numbered.group(2).strip()
    return None, None, clean


def _number_value(token: str) -> int | None:
    text = token.strip().translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    if text.isdigit():
        return int(text)
    total = 0
    digit: int | None = None
    for char in text:
        if char in _CHINESE_DIGITS:
            digit = _CHINESE_DIGITS[char]
        elif char in _CHINESE_UNITS:
            total += (1 if digit is None else digit) * _CHINESE_UNITS[char]
            digit = None
        else:
            return None
    return total + (digit or 0)


def _fold(text: str) -> str:
    return " ".join(text.split()).casefold()
